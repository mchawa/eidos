"""Differential and property-based equivalence invariant tests.

Verifies executable equivalence oracles across paired execution paths:
- Incremental index sync vs. fresh forced rebuild
- Live uncommitted drift detection vs. committed base..head snapshot drift detection
- SpecValidator import-boundary & config validation parity with detect_drift and config loaders
- Pure property-based algebraic, monotonicity, precedence, and bucketing invariants for evaluate_boundary_rules
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson
from hypothesis import example, given, settings
from hypothesis import strategies as st

from eidos.core.index.graph import graph_index as gi_mod
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.spec.boundary_validator import evaluate_boundary_rules, format_boundary_violation_message
from eidos.core.spec.parser import safe_dump_yaml, safe_load_yaml
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import load_repo_config_with_errors, parse_config_yaml_text
from eidos.core.workspace.config_validation import validate_config_data
from eidos.vcs.drift import detect_drift
from tests._helpers import commit_all as _commit_all
from tests._helpers import init_git_repo as _init_git_repo
from tests._helpers import run_git as _git
from tests._helpers import write_text as _write

_BOUNDARY_MSG_RE = re.compile(r"^Import boundary violation \[[^\]]+\]: ([A-Z0-9_-]+) -> ([A-Z0-9_-]+)\b")


def _close_indexes_under(base_dir: Path) -> None:
    """Close and evict any singleton ArchitecturalIndex handles rooted under ``base_dir`` (Windows hygiene)."""
    resolved_base = base_dir.resolve()
    to_close: list[ArchitecturalIndex] = []
    with gi_mod._INDEX_LOCK:
        for key in list(gi_mod._INDEX_INSTANCES):
            if key == resolved_base or key.is_relative_to(resolved_base):
                inst = gi_mod._INDEX_INSTANCES.pop(key, None)
                if inst is not None:
                    to_close.append(inst)
        cur = gi_mod._INDEX_INSTANCE
        if cur is not None and (cur.root == resolved_base or cur.root.is_relative_to(resolved_base)):
            to_close.append(cur)
            gi_mod._INDEX_INSTANCE = None
    for inst in to_close:
        inst.close()


def _system_md(sys_id: str, title: str = "Equivalence System") -> str:
    return (
        "---\n"
        "type: product/system\n"
        f"id: {sys_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "archetypes:\n"
        "  - library\n"
        "---\n\n"
        f"# {title}\n"
    )


def _domain_md(dom_id: str = "DOM-CORE", title: str = "Core Domain") -> str:
    return (
        "---\n"
        "type: product/domain\n"
        f"id: {dom_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "classification: core\n"
        "---\n\n"
        f"# {title}\n"
    )


def _container_md(
    cnt_id: str,
    title: str,
    source_paths: list[str],
    *,
    runtime: str = "python",
    tier: str | None = None,
    deny: list[str] | None = None,
    allow: list[str] | None = None,
    body: str = "",
) -> str:
    lines = [
        "---",
        "type: tech/container",
        f"id: {cnt_id}",
        f"title: {title}",
        "status: active",
        "container_type: library",
        f"runtime: {runtime}",
    ]
    if tier:
        lines.append(f"tier: {tier}")
    lines.append("source_path:")
    for sp in source_paths:
        lines.append(f"  - {sp}")
    if deny or allow:
        lines.append("import_boundary:")
        if allow:
            lines.append("  allow:")
            for item in allow:
                lines.append(f"    - {item}")
        if deny:
            lines.append("  deny:")
            for item in deny:
                lines.append(f"    - {item}")
    lines.extend(["---", "", f"# {title}", "", body or f"Container {cnt_id}."])
    return "\n".join(lines) + "\n"


def _canon_json(raw: Any) -> str:
    if not raw:
        return "{}"
    parsed = orjson.loads(raw) if isinstance(raw, (str, bytes)) else raw
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"))


def _snapshot_index_tables(conn: sqlite3.Connection) -> dict[str, set[tuple[Any, ...]]]:
    """Capture canonical semantic sets for entities, edges, code_symbols, and git_cochange_pairs."""
    entities = {
        (
            str(r["id"]),
            str(r["type"]),
            str(r["title"]),
            str(r["status"] or ""),
            str(r["domain"] or ""),
            str(r["file_path"]),
            _canon_json(r["data_json"]),
            str(r["embed_sha256"]),
        )
        for r in conn.execute(
            "SELECT id, type, title, status, domain, file_path, data_json, embed_sha256 FROM entities;"
        ).fetchall()
    }
    edges = {
        (
            str(r["source_id"]),
            str(r["target_id"]),
            str(r["rel_type"]),
            str(r["provenance"]),
            str(r["evidence"]),
        )
        for r in conn.execute("SELECT source_id, target_id, rel_type, provenance, evidence FROM edges;").fetchall()
    }
    code_symbols = {
        (
            str(r["file_path"]),
            str(r["symbol"]),
            str(r["kind"]),
            str(r["parent_symbol"]),
            int(r["line_start"]),
            int(r["line_end"]),
            str(r["signature"]),
            str(r["entity_id"]),
            int(r["is_primary"]),
            int(r["is_test"]),
        )
        for r in conn.execute(
            "SELECT file_path, symbol, kind, parent_symbol, line_start, line_end, "
            "signature, entity_id, is_primary, is_test FROM code_symbols;"
        ).fetchall()
    }
    git_cochange_pairs = {
        (
            str(r["file_a"]),
            str(r["file_b"]),
            int(r["cochange_count"]),
            round(float(r["weighted_score"]), 6),
            int(r["last_commit_ts"]),
        )
        for r in conn.execute(
            "SELECT file_a, file_b, cochange_count, weighted_score, last_commit_ts FROM git_cochange_pairs;"
        ).fetchall()
    }
    indexed_files = {
        (str(r["rel_path"]), str(r["doc_type"] or ""))
        for r in conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall()
    }
    return {
        "entities": entities,
        "edges": edges,
        "code_symbols": code_symbols,
        "git_cochange_pairs": git_cochange_pairs,
        "indexed_files": indexed_files,
    }


def _write_param_component(eidos_dir: Path, *, test_binding: str | None) -> None:
    tb_line = f"    test_binding: {test_binding}\n" if test_binding else ""
    _write(
        eidos_dir / "architecture" / "components" / "cmp-param.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-PARAM\n"
        "title: Param Component\n"
        "container: CNT-PY-A\n"
        "status: active\n"
        "source_path: src/py_a/alpha.py\n"
        "invariants:\n"
        "  - id: INV-P2-PARAM\n"  # eidos:fixture
        "    rule: Parametrized invariant binding stays synced across spec-only edits.\n"
        f"{tb_line}"
        "---\n\n"
        "# Param Component\n",
    )


def _write_infra_component(eidos_dir: Path, *, bind_yaml_as_test: bool, status: str = "active") -> None:
    inv_block = ""
    if bind_yaml_as_test:
        inv_block = (
            "invariants:\n"
            "  - id: INV-P2-YAML-CFG\n"  # eidos:fixture
            "    rule: ConfigMap YAML fixture remains valid.\n"
            "    test_binding: configs/cfg.yaml\n"
        )
    _write(
        eidos_dir / "architecture" / "components" / "cmp-infra.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-INFRA\n"
        "title: Infra Config\n"
        "container: CNT-INFRA\n"
        f"status: {status}\n"
        "source_path: configs/cfg.yaml\n"
        f"{inv_block}"
        "---\n\n"
        "# Infra Config\n",
    )


def _seed_phase2_sync_origin(origin: Path) -> int:
    """Create a read-only origin Git repository with Python, TS, YAML, and co-change history."""
    _init_git_repo(origin)
    _write(origin / ".gitignore", "**/eidos/.cache/\n")
    eidos_dir = origin / "eidos"
    _write(eidos_dir / "system.md", _system_md("SYS-SYNC", "Sync Equivalence System"))
    _write(eidos_dir / "domains" / "dom-core.md", _domain_md("DOM-CORE", "Core"))
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-py-a.md",
        _container_md("CNT-PY-A", "Python A", ["src/py_a/**"], runtime="python"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-py-b.md",
        _container_md("CNT-PY-B", "Python B", ["src/py_b/**"], runtime="python"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-py-o.md",
        _container_md("CNT-PY-O", "Python Filler", ["src/py_o/**"], runtime="python"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-ts-app.md",
        _container_md("CNT-TS-APP", "TS App", ["src/ts_app/**"], runtime="TypeScript"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-ts-v1.md",
        _container_md("CNT-TS-V1", "TS V1", ["src/ts_v1/**"], runtime="TypeScript"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-ts-v2.md",
        _container_md("CNT-TS-V2", "TS V2", ["src/ts_v2/**"], runtime="TypeScript"),
    )
    _write(
        eidos_dir / "architecture" / "containers" / "cnt-infra.md",
        _container_md("CNT-INFRA", "Infra", ["configs/**"], runtime="yaml"),
    )
    _write_infra_component(eidos_dir, bind_yaml_as_test=False)

    _write(origin / "src" / "__init__.py", "")
    _write(origin / "src" / "py_a" / "__init__.py", "")
    _write(origin / "src" / "py_a" / "alpha.py", "def compute_alpha(val: int) -> int:\n    return val + 1\n")
    _write(origin / "src" / "py_b" / "__init__.py", "")
    _write(origin / "src" / "py_b" / "beta.py", "def compute_beta(val: int) -> int:\n    return val * 2\n")
    _write(origin / "src" / "py_o" / "__init__.py", "")
    _write(origin / "src" / "py_o" / "filler.py", "FILLER = 0\n")
    _write(origin / "src" / "ts_v1" / "mod.ts", "export function loadMod(): number {\n  return 1;\n}\n")
    _write(origin / "src" / "ts_v2" / "mod.ts", "export function loadMod(): number {\n  return 2;\n}\n")
    _write(origin / "src" / "ts_app" / "main.ts", 'import { loadMod } from "@/mod";\nexport const out = loadMod();\n')
    _write(
        origin / "tsconfig.json",
        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v1/*"]}}}),
    )
    _write(
        origin / "configs" / "cfg.yaml",
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\ndata:\n  mode: prod\n",
    )
    _write(
        origin / "tests" / "test_py_a.py",
        "from src.py_a.alpha import compute_alpha\n\ndef test_alpha():\n    assert compute_alpha(1) == 2\n",
    )
    _write(
        origin / "tests" / "app.test.ts",
        'import { out } from "../src/ts_app/main";\ntest("app", () => {\n  expect(out).toBeDefined();\n});\n',
    )

    ts = 1_760_000_000
    _commit_all(origin, "init", ts=ts)
    for i in range(1, 7):
        ts += 3600
        _write(origin / "src" / "py_o" / f"filler_{i % 3}.py", f"FILLER = {i}\n")
        _commit_all(origin, f"filler {i}", ts=ts)
    for j in range(1, 4):
        ts += 3600
        _write(
            origin / "src" / "py_a" / "alpha.py", f"def compute_alpha(val: int) -> int:\n    return val + {10 + j}\n"
        )
        _write(origin / "src" / "py_b" / "beta.py", f"def compute_beta(val: int) -> int:\n    return val * {10 + j}\n")
        _commit_all(origin, f"cochange {j}", ts=ts)
    return ts


def test_inv_index_incremental_force_equivalence() -> None:
    """INV-INDEX-INCREMENTAL-FORCE-EQUIVALENCE: Incremental sync() produces identical SQLite graph tables to fresh sync(force=True)."""
    op_strategy = st.one_of(
        st.tuples(st.just("add_py_src"), st.integers(0, 2), st.booleans()),
        st.tuples(st.just("mod_py_src"), st.integers(1, 5), st.booleans()),
        st.tuples(st.just("rename_py_src"), st.integers(0, 2)),
        st.tuples(st.just("del_py_src"), st.integers(0, 2)),
        st.tuples(st.just("toggle_py_test"), st.integers(0, 1), st.booleans()),
        st.tuples(st.just("mod_ts_src"), st.integers(1, 4), st.booleans()),
        st.tuples(st.just("rename_del_ts_test"), st.sampled_from(["create", "rename", "delete"])),
        st.tuples(st.just("edit_tsconfig"), st.sampled_from(["v1", "v2", "symlink_v2", "remove"])),
        st.tuples(st.just("edit_pkg_imports"), st.sampled_from(["v1", "v2", "remove"])),
        st.tuples(st.just("yaml_mode"), st.sampled_from(["promote_test", "demote_source"]), st.booleans()),
        st.tuples(
            st.just("toggle_gitattributes"),
            st.sampled_from(["mark_root", "mark_subdir", "clear_root", "delete_subdir"]),
            st.booleans(),
        ),
        st.tuples(st.just("commit_cochange"), st.integers(1, 4)),
        st.tuples(st.just("rollover_cochange_window"), st.integers(2, 4)),
        st.tuples(st.just("edit_symlink_test"), st.integers(1, 4)),
        st.tuples(st.just("retarget_symlink_equal_mtime"), st.booleans()),
        st.tuples(
            st.just("edit_param_test_binding"),
            st.sampled_from(["case1", "case2", "baz", "missing", "clear"]),
        ),
        st.tuples(
            st.just("unshallow"),
        ),
    )

    observed_signals: set[str] = set()

    with tempfile.TemporaryDirectory() as origin_td:
        origin = Path(origin_td) / "origin_repo"
        base_ts = _seed_phase2_sync_origin(origin)
        origin_uri = origin.as_uri()

        @settings(max_examples=12, deadline=None, derandomize=True)
        @given(
            start_shallow=st.booleans(),
            ops=st.lists(op_strategy, min_size=2, max_size=5),
        )
        @example(
            start_shallow=True,
            ops=[
                ("edit_tsconfig", "v2"),
                ("yaml_mode", "promote_test", True),
                ("add_py_src", 0, True),
                ("rename_py_src", 0),
                ("commit_cochange", 1),
                ("unshallow",),
                ("toggle_gitattributes", "mark_root", True),
                ("toggle_gitattributes", "clear_root", False),
                ("yaml_mode", "demote_source", False),
            ],
        )
        @example(
            start_shallow=False,
            ops=[
                ("yaml_mode", "promote_test", False),
                ("mod_ts_src", 2, True),
                ("edit_pkg_imports", "v2"),
                ("toggle_gitattributes", "mark_subdir", False),
                ("toggle_gitattributes", "delete_subdir", False),
                ("rename_del_ts_test", "create"),
                ("rename_del_ts_test", "rename"),
                ("edit_tsconfig", "symlink_v2"),
                ("del_py_src", 0),
            ],
        )
        @example(
            start_shallow=False,
            ops=[
                ("rollover_cochange_window", 3),
                ("edit_symlink_test", 1),
                ("retarget_symlink_equal_mtime", True),
                ("retarget_symlink_equal_mtime", False),
                ("edit_param_test_binding", "case1"),
                ("edit_param_test_binding", "baz"),
                ("edit_param_test_binding", "case2"),
                ("edit_param_test_binding", "missing"),
                ("edit_param_test_binding", "clear"),
            ],
        )
        def _check(start_shallow: bool, ops: list[tuple[Any, ...]]) -> None:
            with tempfile.TemporaryDirectory() as work_td:
                work_base = Path(work_td)
                repo = work_base / "clone_repo"
                clone_args = ["clone", "--quiet"]
                if start_shallow:
                    clone_args.extend(["--depth", "2"])
                clone_args.extend([origin_uri, str(repo)])
                _git(work_base, *clone_args)
                _git(repo, "config", "user.name", "Eidos Equivalence Test")
                _git(repo, "config", "user.email", "equiv@eidos.dev")
                _git(repo, "config", "commit.gpgsign", "false")

                eidos_dir = repo / "eidos"
                cur_ts = base_ts
                is_shallow = start_shallow
                step_seq = 0

                idx_inc = ArchitecturalIndex(
                    db_path=eidos_dir / ".cache" / "index.db",
                    repo_root=repo,
                    eidos_dir=eidos_dir,
                )
                try:
                    idx_inc.sync()

                    for op in ops:
                        step_seq += 1
                        kind = op[0]
                        if kind == "add_py_src":
                            _, slot, import_beta = op
                            imp = "from src.py_b.beta import compute_beta\n" if import_beta else ""
                            body = f"return compute_beta(x) + {step_seq}" if import_beta else f"return x + {step_seq}"
                            _write(
                                repo / "src" / "py_a" / f"extra_{slot}.py",
                                f"{imp}def extra_fn_{slot}(x: int) -> int:\n    {body}\n",
                            )
                        elif kind == "mod_py_src":
                            _, ver, cross_imp = op
                            imp = "from src.py_b.beta import compute_beta\n" if cross_imp else ""
                            ret = f"compute_beta(val) + {ver + step_seq}" if cross_imp else f"val + {ver + step_seq}"
                            _write(
                                repo / "src" / "py_a" / "alpha.py",
                                f"{imp}def compute_alpha(val: int) -> int:\n    return {ret}\n"
                                f"def helper_v{ver}(x: int) -> int:\n    return x\n",
                            )
                        elif kind == "rename_py_src":
                            _, slot = op
                            src_f = repo / "src" / "py_a" / f"extra_{slot}.py"
                            dst_f = repo / "src" / "py_a" / f"moved_{slot}.py"
                            if not src_f.exists():
                                _write(src_f, f"def seed_{slot}() -> int:\n    return {step_seq}\n")
                                idx_inc.sync()
                            src_f.replace(dst_f)
                        elif kind == "del_py_src":
                            _, slot = op
                            for stem in (f"extra_{slot}.py", f"moved_{slot}.py"):
                                target = repo / "src" / "py_a" / stem
                                if target.exists():
                                    target.unlink()
                        elif kind == "toggle_py_test":
                            _, slot, present = op
                            tpath = repo / "tests" / f"test_extra_{slot}.py"
                            if present:
                                _write(
                                    tpath,
                                    "from src.py_a.alpha import compute_alpha\n"
                                    f"def test_extra_case_{slot}():\n"
                                    f"    assert compute_alpha({step_seq}) >= 0\n",
                                )
                            elif tpath.exists():
                                tpath.unlink()
                        elif kind == "mod_ts_src":
                            _, ver, add_helper = op
                            helper_f = repo / "src" / "ts_app" / "helper.ts"
                            if add_helper:
                                _write(
                                    helper_f,
                                    'import { loadMod } from "@/mod";\n'
                                    f"export function runHelper{ver}(): number {{\n  return loadMod() + {step_seq};\n}}\n",
                                )
                            elif helper_f.exists():
                                helper_f.unlink()
                            _write(
                                repo / "src" / "ts_v1" / "mod.ts",
                                f"export function loadMod(): number {{\n  return {ver + step_seq};\n}}\n",
                            )
                        elif kind == "rename_del_ts_test":
                            _, action = op
                            t1 = repo / "tests" / "extra.test.ts"
                            t2 = repo / "tests" / "extra_moved.test.ts"
                            if action == "create":
                                _write(
                                    t1,
                                    'import { out } from "../src/ts_app/main";\n'
                                    f'test("extra_{step_seq}", () => {{ expect(out).toBeDefined(); }});\n',
                                )
                            elif action == "rename":
                                if not t1.exists():
                                    _write(
                                        t1,
                                        'import { out } from "../src/ts_app/main";\n'
                                        'test("extra_seed", () => { expect(out).toBeDefined(); });\n',
                                    )
                                    idx_inc.sync()
                                t1.replace(t2)
                            else:
                                for cand in (t1, t2):
                                    if cand.exists():
                                        cand.unlink()
                        elif kind == "edit_tsconfig":
                            _, target_mode = op
                            ts_cfg = repo / "tsconfig.json"
                            ts_base = repo / "tsconfig.base.json"
                            if ts_cfg.is_symlink() or ts_cfg.exists():
                                ts_cfg.unlink()
                            if target_mode == "v1":
                                _write(ts_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v1/*"]}}}))
                            elif target_mode == "v2":
                                _write(ts_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v2/*"]}}}))
                            elif target_mode == "symlink_v2":
                                if os.name != "nt":
                                    _write(
                                        ts_base,
                                        json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v2/*"]}}}),
                                    )
                                    ts_cfg.symlink_to(ts_base.name)
                                else:
                                    _write(
                                        ts_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v2/*"]}}})
                                    )
                        elif kind == "edit_pkg_imports":
                            _, pkg_mode = op
                            pkg_path = repo / "package.json"
                            pkg_ts = repo / "src" / "ts_app" / "pkg_client.ts"
                            if pkg_mode == "remove":
                                if pkg_path.exists():
                                    pkg_path.unlink()
                                if pkg_ts.exists():
                                    pkg_ts.unlink()
                            else:
                                tgt = "./src/ts_v1/*" if pkg_mode == "v1" else "./src/ts_v2/*"
                                _write(
                                    pkg_path,
                                    json.dumps({"name": "p2-demo", "imports": {"#mod/*": tgt}}),
                                )
                                _write(
                                    pkg_ts,
                                    'import { loadMod } from "#mod/mod";\n'
                                    f"export const pkgVal = loadMod() + {step_seq};\n",
                                )
                        elif kind == "yaml_mode":
                            _, y_mode, touch_yaml = op
                            is_test_mode = y_mode == "promote_test"
                            _write_infra_component(eidos_dir, bind_yaml_as_test=is_test_mode)
                            if touch_yaml:
                                hdr = "# INV-P2-YAML-CFG\n" if is_test_mode else ""  # eidos:fixture
                                _write(
                                    repo / "configs" / "cfg.yaml",
                                    f"{hdr}apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\n"
                                    f"data:\n  mode: step_{step_seq}\n",
                                )
                        elif kind == "toggle_gitattributes":
                            _, attr_mode, commit_attr = op
                            root_attr = repo / ".gitattributes"
                            sub_attr = repo / "src" / "py_b" / ".gitattributes"
                            if attr_mode == "mark_root":
                                _write(root_attr, f"# step {step_seq}\nsrc/py_b/beta.py linguist-generated=true\n")
                                observed_signals.add("gitattrs_toggled")
                            elif attr_mode == "mark_subdir":
                                _write(sub_attr, f"# step {step_seq}\nbeta.py linguist-generated=true\n")
                                observed_signals.add("gitattrs_toggled")
                            elif attr_mode == "clear_root":
                                _write(root_attr, f"# cleared step {step_seq}\n")
                            elif sub_attr.exists():
                                sub_attr.unlink()
                            if commit_attr and _git(repo, "status", "--porcelain").stdout.strip():
                                cur_ts += 3600
                                _commit_all(repo, f"gitattrs {attr_mode} {step_seq}", ts=cur_ts)
                        elif kind == "commit_cochange":
                            _, variant = op
                            cur_ts += 3600
                            uniq = 100 * step_seq + variant
                            _write(
                                repo / "src" / "py_a" / "alpha.py",
                                f"def compute_alpha(val: int) -> int:\n    return val + {uniq}\n",
                            )
                            _write(
                                repo / "src" / "py_b" / "beta.py",
                                f"def compute_beta(val: int) -> int:\n    return val * {uniq + 1}\n",
                            )
                            _commit_all(repo, f"cochange op {step_seq}", ts=cur_ts)
                        elif kind == "rollover_cochange_window":
                            _, n_filler = op
                            cfg_path = eidos_dir / "eidos.yaml"
                            if not cfg_path.exists():
                                _write(
                                    cfg_path,
                                    "version: 1\ncontext:\n  cochange:\n    window_commits: 6\n",
                                )
                                idx_inc.sync()
                            for k_fill in range(n_filler):
                                cur_ts += 3600
                                _write(
                                    repo / "src" / "py_o" / "filler_rollover.py",
                                    f"ROLLOVER = {step_seq * 10 + k_fill}\n",
                                )
                                _commit_all(repo, f"rollover filler {step_seq}_{k_fill}", ts=cur_ts)
                            observed_signals.add("cochange_window_rollover")
                        elif kind == "edit_symlink_test":
                            _, variant = op
                            if os.name != "nt":
                                real_test = repo / "other" / "test_real_sym.py"
                                link_test = repo / "tests" / "test_sym_link.py"
                                if not real_test.exists():
                                    _write(real_test, "def test_real_sym():\n    assert 1 == 1\n")
                                if not link_test.is_symlink():
                                    link_test.parent.mkdir(parents=True, exist_ok=True)
                                    link_test.symlink_to(Path("..") / "other" / "test_real_sym.py")
                                    idx_inc.sync()
                                prev_mtime = real_test.stat().st_mtime
                                _write(
                                    real_test,
                                    f"def test_real_sym():\n    assert {step_seq + variant} >= 0\n",
                                )
                                bumped = prev_mtime + 2.0
                                os.utime(real_test, (bumped, bumped))
                                observed_signals.add("symlink_test_edited")
                        elif kind == "retarget_symlink_equal_mtime":
                            _, pick_b = op
                            if os.name != "nt":
                                target_a = repo / "other" / "sym_a.py"
                                target_b = repo / "other" / "sym_b.py"
                                link_src = repo / "src" / "py_a" / "sym_link.py"
                                fixed_mtime = 1_760_000_500.0
                                if not target_a.exists():
                                    _write(target_a, "def sym_target_a() -> int:\n    return 1\n")
                                    os.utime(target_a, (fixed_mtime, fixed_mtime))
                                if not target_b.exists():
                                    _write(target_b, "def sym_target_b() -> int:\n    return 2\n")
                                    os.utime(target_b, (fixed_mtime, fixed_mtime))
                                if not link_src.is_symlink():
                                    link_src.symlink_to(Path("..") / ".." / "other" / "sym_a.py")
                                    idx_inc.sync()
                                link_src.unlink()
                                rel_target = Path("..") / ".." / "other" / ("sym_b.py" if pick_b else "sym_a.py")
                                link_src.symlink_to(rel_target)
                                observed_signals.add("symlink_retargeted_equal_mtime")
                        elif kind == "edit_param_test_binding":
                            _, mode = op
                            param_test = repo / "tests" / "test_param_equiv.py"
                            if not param_test.exists():
                                _write(
                                    param_test,
                                    "import pytest\n\n"
                                    '@pytest.mark.parametrize("case", ["case1", "case2"])\n'
                                    "def test_bar(case):\n"
                                    '    """INV-P2-PARAM"""\n'  # eidos:fixture
                                    '    assert case in ("case1", "case2")\n\n'
                                    "def test_baz():\n"
                                    '    """INV-P2-PARAM"""\n'  # eidos:fixture
                                    "    assert True\n",
                                )
                                idx_inc.sync()
                            tb_map: dict[str, str | None] = {
                                "case1": "tests/test_param_equiv.py::test_bar[case1]",
                                "case2": "tests/test_param_equiv.py::test_bar[case2]",
                                "baz": "tests/test_param_equiv.py::test_baz",
                                "missing": "tests/test_param_equiv.py::test_missing",
                                "clear": None,
                            }
                            _write_param_component(eidos_dir, test_binding=tb_map[mode])
                            observed_signals.add("param_test_binding_edited")
                        elif kind == "unshallow" and is_shallow:
                            _git(repo, "fetch", "--unshallow", "--quiet")
                            is_shallow = False
                            observed_signals.add("unshallowed")

                        idx_inc.sync()

                    assert idx_inc.is_dirty() == (False, [], []), (
                        f"Incremental index remained dirty after sync for ops={ops!r}"
                    )
                    inc_snap = _snapshot_index_tables(idx_inc._get_connection())
                finally:
                    idx_inc.close()

                force_db = work_base / "force_oracle.db"
                idx_force = ArchitecturalIndex(
                    db_path=force_db,
                    repo_root=repo,
                    eidos_dir=eidos_dir,
                )
                try:
                    idx_force.sync(force=True)
                    force_snap = _snapshot_index_tables(idx_force._get_connection())
                finally:
                    idx_force.close()

                if inc_snap["git_cochange_pairs"]:
                    observed_signals.add("cochange_pairs")
                if any(e[3] == "git_cochange" for e in inc_snap["edges"]):
                    observed_signals.add("cochange_edges")
                if any(e[:3] == ("CNT-TS-APP", "CNT-TS-V2", "depends_on") for e in inc_snap["edges"]):
                    observed_signals.add("ts_v2_dep")
                if any(s[0] == "configs/cfg.yaml" for s in inc_snap["code_symbols"]):
                    observed_signals.add("yaml_symbols")

                for table_name in ("entities", "edges", "code_symbols", "git_cochange_pairs", "indexed_files"):
                    assert inc_snap[table_name] == force_snap[table_name], (
                        f"Table '{table_name}' diverged between incremental sync() and fresh sync(force=True) "
                        f"(start_shallow={start_shallow}, ops={ops!r}):\n"
                        f"  only_in_inc={inc_snap[table_name] - force_snap[table_name]}\n"
                        f"  only_in_force={force_snap[table_name] - inc_snap[table_name]}"
                    )

        _check()

    required_signals = {
        "unshallowed",
        "cochange_pairs",
        "cochange_edges",
        "ts_v2_dep",
        "yaml_symbols",
        "gitattrs_toggled",
        "cochange_window_rollover",
        "param_test_binding_edited",
    }
    if os.name != "nt":
        required_signals.update({"symlink_test_edited", "symlink_retargeted_equal_mtime"})
    assert required_signals.issubset(observed_signals), (
        f"Non-vacuity check failed; missing signals: {required_signals - observed_signals}"
    )


def test_cochange_live_subdir_gitattributes_unexclude_equivalence(tmp_path: Path) -> None:
    """Adding an uncommitted subdir .gitattributes that un-excludes previously filtered files must trigger dirty sync."""
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "cochange_unexclude"
    _init_git_repo(repo)
    init_repository(repo, title="Unexclude Demo")
    eidos_dir = repo / "eidos"
    _write(repo / ".gitattributes", "src/b/*.py linguist-generated=true\n")
    base_ts = 1_736_000_000
    _commit_all(repo, "init gitattributes", ts=base_ts)
    for idx_i in range(6):
        _write(repo / "src" / "a" / "foo.py", f"def foo() -> int:\n    return {idx_i}\n")
        _write(repo / "src" / "b" / "bar.py", f"def bar() -> int:\n    return {idx_i * 2}\n")
        _commit_all(repo, f"cochange {idx_i}", ts=base_ts + (idx_i + 1) * 3600)

    idx_inc = ArchitecturalIndex(db_path=tmp_path / "inc.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx_inc.sync()
        snap_before = _snapshot_index_tables(idx_inc._get_connection())
        assert {(r[0], r[1], r[2]) for r in snap_before["git_cochange_pairs"]} == set()

        # Uncommitted subdir .gitattributes un-excludes src/b/bar.py -> must mark cochange dirty and match force=True
        _write(repo / "src" / "b" / ".gitattributes", "bar.py -linguist-generated\n")
        assert idx_inc.is_dirty()[0] is True
        idx_inc.sync()
        assert idx_inc.is_dirty() == (False, [], [])
        inc_snap = _snapshot_index_tables(idx_inc._get_connection())
    finally:
        idx_inc.close()

    idx_force = ArchitecturalIndex(db_path=tmp_path / "force.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx_force.sync(force=True)
        force_snap = _snapshot_index_tables(idx_force._get_connection())
    finally:
        idx_force.close()

    assert {(r[0], r[1], r[2]) for r in inc_snap["git_cochange_pairs"]} == {("src/a/foo.py", "src/b/bar.py", 6)}
    assert inc_snap["git_cochange_pairs"] == force_snap["git_cochange_pairs"]


def _write_arch_with_boundaries(
    arch_path: Path,
    arch_id: str,
    *,
    tier_deny_presentation: bool = True,
    ratchet_max: int | None = None,
    ratchet_source: str = "CNT-CORE",
    ratchet_target: str = "CNT-UI",
) -> None:
    lines = [
        "---",
        "type: tech/architecture",
        f"id: {arch_id}",
        f"title: Architecture {arch_id}",
        "status: active",
        "version: 1.0.0",
        "c4_context:",
        "  actors: []",
        "  external_systems: []",
    ]
    has_bounds = tier_deny_presentation or ratchet_max is not None
    if has_bounds:
        lines.append("import_boundaries:")
        if tier_deny_presentation:
            lines.extend(
                [
                    "  tier_rules:",
                    "    core:",
                    "      deny:",
                    "        - presentation",
                    "    presentation:",
                    "      allow:",
                    "        - core",
                ]
            )
        if ratchet_max is not None:
            lines.extend(
                [
                    "  ratchet_baseline:",
                    f"    - source: {ratchet_source}",
                    f"      target: {ratchet_target}",
                    f"      max_imports: {ratchet_max}",
                    "      reason: legacy ratchet",
                ]
            )
    lines.extend(["---", "", f"# Architecture {arch_id}", ""])
    _write(arch_path, "\n".join(lines))


def _write_memory_doc(
    mem_path: Path,
    mem_id: str,
    *,
    target_entity: str,
    target_paths: list[str],
    verified_commit: str,
    expires_at: str | None = None,
) -> None:
    lines = [
        "---",
        "type: agent/memory",
        f"id: {mem_id}",
        f"title: Note {mem_id}",
        "category: feedback",
        "status: active",
        "summary: Operational note for equivalence testing.",
        "verified_at: '2026-12-28'",
        f"verified_commit: '{verified_commit}'",
    ]
    if expires_at is not None:
        lines.append(f"expires_at: '{expires_at}'")
    lines.extend(
        [
            "targets:",
            "  entities:",
            f"    - {target_entity}",
            "  paths:",
        ]
    )
    for tp in target_paths:
        lines.append(f"    - {tp}")
    lines.extend(["---", "", f"# Note {mem_id}", "", "## Guidance", "Keep boundaries clean.", ""])
    _write(mem_path, "\n".join(lines))


def _seed_phase2_drift_template(repo: Path) -> tuple[str, str, int]:
    """Create a 2-level monorepo template with co-change history, consumers, and boundaries."""
    _init_git_repo(repo)
    _write(repo / ".gitignore", "**/eidos/.cache/\n")

    for scope_root, sys_id, arch_id, dom_id, label in (
        (repo, "SYS-ROOT", "ARCH-ROOT", "DOM-CORE", "Root"),
        (repo / "services" / "team" / "sub", "SYS-SUB", "ARCH-SUB", "DOM-SUB", "Sub"),
    ):
        _write(scope_root / "eidos" / "system.md", _system_md(sys_id, f"{label} System"))
        _write(scope_root / "eidos" / "domains" / "dom-core.md", _domain_md(dom_id, f"{label} Domain"))
        _write_arch_with_boundaries(scope_root / "eidos" / "architecture" / "system-architecture.md", arch_id)
        _write(
            scope_root / "eidos" / "architecture" / "containers" / "cnt-core.md",
            _container_md("CNT-CORE", f"{label} Core", ["src/core/**"], tier="core"),
        )
        _write(
            scope_root / "eidos" / "architecture" / "containers" / "cnt-ui.md",
            _container_md("CNT-UI", f"{label} UI", ["src/ui/**"], tier="presentation"),
        )
        _write(
            scope_root / "eidos" / "architecture" / "containers" / "cnt-bg.md",
            _container_md("CNT-BG", f"{label} Bg", ["src/bg/**"], tier="core"),
        )
        _write(scope_root / "src" / "__init__.py", "")
        _write(scope_root / "src" / "core" / "__init__.py", "")
        _write(scope_root / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 1\n")
        _write(scope_root / "src" / "core" / "caller.py", "from src.core.api import compute\nOUT = compute(1)\n")
        _write(scope_root / "src" / "core" / "gen_consumer.py", "from src.core.api import compute\nGEN = compute(2)\n")
        _write(scope_root / "src" / "core" / "sibling.py", "def sibling_fn(x: int) -> int:\n    return x * 2\n")
        _write(scope_root / "src" / "ui" / "__init__.py", "")
        _write(scope_root / "src" / "ui" / "widget.py", "def render_widget(x: int) -> str:\n    return str(x)\n")
        _write(scope_root / "src" / "bg" / "__init__.py", "")
        _write(scope_root / "src" / "bg" / "noise.py", "NOISE = 0\n")
        _write(
            scope_root / "tests" / "test_sibling.py",
            "from src.core.sibling import sibling_fn\n\ndef test_sib():\n    assert sibling_fn(2) == 4\n",
        )

    sub = repo / "services" / "team" / "sub"
    ts = 1_760_000_000
    c_old = _commit_all(repo, "init template", ts=ts)
    # 35 background commits so co-change lift stays solidly > 5.0 in both c_base and c_head
    # and commit-drift staleness (> 20) can trigger cleanly
    for i in range(1, 36):
        ts += 1800
        _write(repo / "src" / "bg" / "noise.py", f"NOISE = {i}\n")
        _write(sub / "src" / "bg" / "noise.py", f"NOISE = {i}\n")
        _commit_all(repo, f"bg {i}", ts=ts)
    for j in range(1, 5):
        ts += 1800
        _write(repo / "src" / "core" / "api.py", f"def compute(x: int) -> int:\n    return x + {10 + j}\n")
        _write(repo / "src" / "core" / "sibling.py", f"def sibling_fn(x: int) -> int:\n    return x * {10 + j}\n")
        _write(sub / "src" / "core" / "api.py", f"def compute(x: int) -> int:\n    return x + {10 + j}\n")
        _write(sub / "src" / "core" / "sibling.py", f"def sibling_fn(x: int) -> int:\n    return x * {10 + j}\n")
        _commit_all(repo, f"cochange {j}", ts=ts)
    c_tpl_head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    return c_old, c_tpl_head, ts


def test_inv_drift_live_vs_snapshot_equivalence() -> None:
    """INV-DRIFT-LIVE-VS-SNAPSHOT-EQUIVALENCE: detect_drift(--uncommitted) matches detect_drift(--base/--head) on identical edits."""
    observed_signals: set[str] = set()

    with tempfile.TemporaryDirectory() as tpl_td:
        tpl_repo = Path(tpl_td) / "tpl_repo"
        c_old, c_tpl_head, base_ts = _seed_phase2_drift_template(tpl_repo)

        @settings(max_examples=10, deadline=None, derandomize=True)
        @given(
            target_scope=st.sampled_from(["root", "subproject"]),
            mark_generated=st.booleans(),
            local_sub_gitattrs=st.booleans(),
            add_real_forbidden=st.booleans(),
            add_gen_forbidden=st.booleans(),
            edit_kind=st.sampled_from(["body_only", "structural_with_spec", "structural_without_spec"]),
            memory_mode=st.sampled_from(["fresh", "expired", "stale_missing_path", "stale_commit_drift"]),
            also_edit_other_scope=st.booleans(),
            stage_changes=st.booleans(),
        )
        @example(
            target_scope="root",
            mark_generated=True,
            local_sub_gitattrs=False,
            add_real_forbidden=True,
            add_gen_forbidden=True,
            edit_kind="body_only",
            memory_mode="fresh",
            also_edit_other_scope=True,
            stage_changes=True,
        )
        @example(
            target_scope="subproject",
            mark_generated=True,
            local_sub_gitattrs=True,
            add_real_forbidden=False,
            add_gen_forbidden=True,
            edit_kind="body_only",
            memory_mode="stale_commit_drift",
            also_edit_other_scope=True,
            stage_changes=False,
        )
        @example(
            target_scope="root",
            mark_generated=False,
            local_sub_gitattrs=False,
            add_real_forbidden=False,
            add_gen_forbidden=False,
            edit_kind="structural_with_spec",
            memory_mode="expired",
            also_edit_other_scope=False,
            stage_changes=False,
        )
        def _check(
            target_scope: str,
            mark_generated: bool,
            local_sub_gitattrs: bool,
            add_real_forbidden: bool,
            add_gen_forbidden: bool,
            edit_kind: str,
            memory_mode: str,
            also_edit_other_scope: bool,
            stage_changes: bool,
        ) -> None:
            with tempfile.TemporaryDirectory() as work_td:
                work_base = Path(work_td)
                repo = work_base / "repo"
                shutil.copytree(tpl_repo, repo)
                sub = repo / "services" / "team" / "sub"
                eval_root = sub if target_scope == "subproject" else repo
                other_root = repo if target_scope == "subproject" else sub
                eval_eidos = eval_root / "eidos"

                mem_id = "MEM-2026-002-SUB" if target_scope == "subproject" else "MEM-2026-001-ROOT"
                mem_path = eval_eidos / "memory" / f"{mem_id.lower()}.md"
                if memory_mode == "fresh":
                    _write_memory_doc(
                        mem_path,
                        mem_id,
                        target_entity="CNT-CORE",
                        target_paths=["src/core/**"],
                        verified_commit=c_tpl_head,
                    )
                elif memory_mode == "expired":
                    _write_memory_doc(
                        mem_path,
                        mem_id,
                        target_entity="CNT-CORE",
                        target_paths=["src/core/**"],
                        verified_commit=c_tpl_head,
                        expires_at="2020-01-01",
                    )
                elif memory_mode == "stale_missing_path":
                    _write_memory_doc(
                        mem_path,
                        mem_id,
                        target_entity="CNT-CORE",
                        target_paths=["src/core/**", "src/core/deleted_anchor.py"],
                        verified_commit=c_tpl_head,
                    )
                else:  # stale_commit_drift (> 20 commits on src/bg/noise.py since c_old)
                    _write_memory_doc(
                        mem_path,
                        mem_id,
                        target_entity="CNT-CORE",
                        target_paths=["src/core/**", "src/bg/noise.py"],
                        verified_commit=c_old,
                    )

                if mark_generated:
                    if target_scope == "subproject" and local_sub_gitattrs:
                        _write(
                            sub / ".gitattributes",
                            "src/core/gen_bad.py linguist-generated=true\n"
                            "src/core/gen_consumer.py linguist-generated=true\n",
                        )
                    elif target_scope == "subproject":
                        _write(
                            repo / ".gitattributes",
                            "services/team/sub/src/core/gen_bad.py linguist-generated=true\n"
                            "services/team/sub/src/core/gen_consumer.py linguist-generated=true\n",
                        )
                    else:
                        _write(
                            repo / ".gitattributes",
                            "src/core/gen_bad.py linguist-generated=true\n"
                            "src/core/gen_consumer.py linguist-generated=true\n",
                        )

                c_base = _commit_all(repo, "configure scenario baseline", ts=base_ts + 7200)

                if edit_kind == "body_only":
                    _write(eval_root / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 99\n")
                else:
                    _write(
                        eval_root / "src" / "core" / "api.py",
                        "def compute(x: int) -> int:\n    return x + 99\n\n"
                        "def added_public_fn(y: int) -> int:\n    return y * 3\n",
                    )
                    if edit_kind == "structural_with_spec":
                        _write(
                            eval_eidos / "architecture" / "containers" / "cnt-core.md",
                            _container_md(
                                "CNT-CORE",
                                "Sub Core" if target_scope == "subproject" else "Root Core",
                                ["src/core/**"],
                                tier="core",
                                body="Updated container documentation covering `added_public_fn`.",
                            ),
                        )

                if add_real_forbidden:
                    _write(
                        eval_root / "src" / "core" / "real_bad.py",
                        "from src.ui.widget import render_widget\nBAD_OUT = render_widget(1)\n",
                    )
                if add_gen_forbidden:
                    _write(
                        eval_root / "src" / "core" / "gen_bad.py",
                        "from src.ui.widget import render_widget\nGEN_OUT = render_widget(2)\n",
                    )
                if also_edit_other_scope:
                    _write(
                        other_root / "src" / "core" / "api.py",
                        "def compute(x: int) -> int:\n    return x + 777\n",
                    )
                if stage_changes:
                    _git(repo, "add", "-A")

                try:
                    live = detect_drift(eval_root, eidos_dir=eval_eidos, uncommitted=True)
                    c_head = _commit_all(repo, "commit candidate edit", ts=base_ts + 10800)
                    snap = detect_drift(eval_root, eidos_dir=eval_eidos, base_ref=c_base, head_ref=c_head)
                finally:
                    _close_indexes_under(work_base)

                norm_live_bounds = sorted(
                    (str(v["source"]), str(v["target"]), int(v["observed_imports"])) for v in live.boundary_violations
                )
                norm_snap_bounds = sorted(
                    (str(v["source"]), str(v["target"]), int(v["observed_imports"])) for v in snap.boundary_violations
                )
                norm_live_tests = sorted(
                    (str(t["target"]), str(t["tier"]), int(t["tier_rank"])) for t in live.affected_tests
                )
                norm_snap_tests = sorted(
                    (str(t["target"]), str(t["tier"]), int(t["tier_rank"])) for t in snap.affected_tests
                )
                norm_live_mems = sorted(
                    (
                        str(m["id"]),
                        str(m["freshness"]),
                        str(m["relative_path"]),
                        tuple(m["matched_entities"]),
                        tuple(m["matched_paths"]),
                    )
                    for m in live.affected_memories
                )
                norm_snap_mems = sorted(
                    (
                        str(m["id"]),
                        str(m["freshness"]),
                        str(m["relative_path"]),
                        tuple(m["matched_entities"]),
                        tuple(m["matched_paths"]),
                    )
                    for m in snap.affected_memories
                )

                assert live.is_clean == snap.is_clean, (
                    f"is_clean mismatch: live={live.is_clean} (remediation={live.remediation_suggestions}) "
                    f"vs snap={snap.is_clean} (remediation={snap.remediation_suggestions})"
                )
                assert live.drift_detected == snap.drift_detected
                assert norm_live_bounds == norm_snap_bounds
                assert norm_live_tests == norm_snap_tests
                assert live.untouched_consumers == snap.untouched_consumers
                assert norm_live_mems == norm_snap_mems

                if mark_generated:
                    assert all(c["file"] != "src/core/gen_consumer.py" for c in live.untouched_consumers)

                observed_signals.add(f"clean:{live.is_clean}")
                observed_signals.add(f"scope:{target_scope}")
                if norm_live_bounds:
                    observed_signals.add("boundary_violation")
                if any(t[1] == "git_cochange_sibling_tests" for t in norm_live_tests):
                    observed_signals.add("tier4_sibling_test")
                if live.untouched_consumers:
                    observed_signals.add("untouched_consumer")
                for m in norm_live_mems:
                    observed_signals.add(f"mem:{m[1]}")

        _check()

    expected_signals = {
        "clean:True",
        "clean:False",
        "scope:root",
        "scope:subproject",
        "boundary_violation",
        "tier4_sibling_test",
        "untouched_consumer",
        "mem:fresh",
        "mem:expired",
        "mem:stale",
    }
    assert expected_signals.issubset(observed_signals), (
        f"Non-vacuity check failed; missing={expected_signals - observed_signals}"
    )


def _extract_boundary_pairs_from_messages(messages: list[str]) -> set[tuple[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for msg in messages:
        match = _BOUNDARY_MSG_RE.match(msg.strip())
        if match:
            pairs.add((match.group(1), match.group(2)))
    return pairs


def test_inv_validate_vs_drift_parity() -> None:
    """INV-VALIDATE-VS-DRIFT-PARITY: SpecValidator agrees with detect_drift on import boundaries, and validate_config_data agrees with load_repo_config_with_errors."""
    observed_boundary: set[str] = set()
    observed_config: set[str] = set()

    with tempfile.TemporaryDirectory() as git_tpl_td:
        empty_git_tpl = Path(git_tpl_td) / "empty_git"
        _init_git_repo(empty_git_tpl)
        _write(empty_git_tpl / ".gitignore", "**/eidos/.cache/\n")

        @settings(max_examples=15, deadline=None, derandomize=True)
        @given(
            rule_mode=st.sampled_from(["tier_deny", "cnt_deny", "cmp_deny", "cnt_allow_other", "no_deny"]),
            ratchet_max=st.sampled_from([None, 0, 1, 2, 3]),
            real_import_count=st.integers(min_value=0, max_value=2),
            gen_import_count=st.integers(min_value=0, max_value=1),
            mark_gen_in_gitattributes=st.booleans(),
            boundary_severity=st.sampled_from(["error", "warn", "off"]),
            leave_uncommitted=st.booleans(),
        )
        @example(
            rule_mode="tier_deny",
            ratchet_max=1,
            real_import_count=1,
            gen_import_count=1,
            mark_gen_in_gitattributes=True,
            boundary_severity="error",
            leave_uncommitted=False,
        )
        @example(
            rule_mode="cmp_deny",
            ratchet_max=None,
            real_import_count=1,
            gen_import_count=0,
            mark_gen_in_gitattributes=False,
            boundary_severity="error",
            leave_uncommitted=True,
        )
        @example(
            rule_mode="cnt_deny",
            ratchet_max=None,
            real_import_count=1,
            gen_import_count=0,
            mark_gen_in_gitattributes=False,
            boundary_severity="warn",
            leave_uncommitted=False,
        )
        def _check_boundary_parity(
            rule_mode: str,
            ratchet_max: int | None,
            real_import_count: int,
            gen_import_count: int,
            mark_gen_in_gitattributes: bool,
            boundary_severity: str,
            leave_uncommitted: bool,
        ) -> None:
            with tempfile.TemporaryDirectory() as td:
                work_base = Path(td)
                repo = work_base / "repo"
                shutil.copytree(empty_git_tpl, repo)
                eidos_dir = repo / "eidos"

                _write(eidos_dir / "system.md", _system_md("SYS-PARITY", "Parity System"))
                _write(eidos_dir / "domains" / "dom-core.md", _domain_md("DOM-CORE", "Core"))
                _write(
                    eidos_dir / "eidos.yaml",
                    f"version: 1\ndrift:\n  checks:\n    import_boundaries: {boundary_severity}\n",
                )
                ratchet_src = "CMP-CORE-SUB" if rule_mode == "cmp_deny" else "CNT-CORE"
                _write_arch_with_boundaries(
                    eidos_dir / "architecture" / "system-architecture.md",
                    "ARCH-MAIN",
                    tier_deny_presentation=(rule_mode == "tier_deny"),
                    ratchet_max=ratchet_max,
                    ratchet_source=ratchet_src,
                )
                _write(
                    eidos_dir / "architecture" / "containers" / "cnt-core.md",
                    _container_md(
                        "CNT-CORE",
                        "Core",
                        ["src/core/**"],
                        tier="core",
                        deny=["CNT-UI"] if rule_mode == "cnt_deny" else None,
                        allow=["CNT-SHARED"] if rule_mode == "cnt_allow_other" else None,
                    ),
                )
                if rule_mode == "cmp_deny":
                    _write(
                        eidos_dir / "architecture" / "components" / "cmp-core-sub.md",
                        "---\n"
                        "type: tech/component\n"
                        "id: CMP-CORE-SUB\n"
                        "title: Core Sub\n"
                        "container: CNT-CORE\n"
                        "status: active\n"
                        "source_path:\n"
                        "  - src/core/real_bad_*.py\n"
                        "  - src/core/gen_bad_*.py\n"
                        "import_boundary:\n"
                        "  deny:\n"
                        "    - CNT-UI\n"
                        "---\n\n"
                        "# Core Sub\n",
                    )
                _write(
                    eidos_dir / "architecture" / "containers" / "cnt-ui.md",
                    _container_md("CNT-UI", "UI", ["src/ui/**"], tier="presentation"),
                )
                _write(
                    eidos_dir / "architecture" / "containers" / "cnt-shared.md",
                    _container_md("CNT-SHARED", "Shared", ["src/shared/**"], tier="core"),
                )

                _write(repo / "src" / "__init__.py", "")
                _write(repo / "src" / "core" / "__init__.py", "")
                _write(repo / "src" / "ui" / "__init__.py", "")
                _write(repo / "src" / "ui" / "widget.py", "def render() -> str:\n    return 'ok'\n")
                _write(repo / "src" / "shared" / "__init__.py", "")
                _write(repo / "src" / "shared" / "util.py", "def shared_fn() -> int:\n    return 1\n")
                _write(repo / "src" / "core" / "ok.py", "from src.shared.util import shared_fn\nOK = shared_fn()\n")

                if mark_gen_in_gitattributes:
                    _write(repo / ".gitattributes", "src/core/gen_bad_*.py linguist-generated=true\n")

                ts = 1_760_000_000
                _commit_all(repo, "init base", ts=ts)

                for i in range(real_import_count):
                    _write(
                        repo / "src" / "core" / f"real_bad_{i}.py",
                        f"from src.ui.widget import render\nREAL_{i} = render()\n",
                    )
                for j in range(gen_import_count):
                    _write(
                        repo / "src" / "core" / f"gen_bad_{j}.py",
                        f"from src.ui.widget import render\nGEN_{j} = render()\n",
                    )

                if not leave_uncommitted and (real_import_count > 0 or gen_import_count > 0):
                    _commit_all(repo, "commit imports", ts=ts + 3600)

                try:
                    val_rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=True)
                    drift_res = detect_drift(repo, uncommitted=True)
                finally:
                    _close_indexes_under(work_base)

                val_error_msgs = [msg for msgs in val_rep.schema_errors.values() for msg in msgs]
                val_blocking_pairs = _extract_boundary_pairs_from_messages(val_error_msgs)
                drift_blocking_pairs = {(str(v["source"]), str(v["target"])) for v in drift_res.boundary_violations}

                val_warn_pairs = _extract_boundary_pairs_from_messages(val_rep.warnings)
                drift_warn_pairs = _extract_boundary_pairs_from_messages(drift_res.validation_warnings)

                assert bool(val_blocking_pairs) == bool(drift_blocking_pairs), (
                    f"Blocking violation verdict diverged: validator={val_blocking_pairs}, drift={drift_blocking_pairs}"
                )
                assert val_blocking_pairs == drift_blocking_pairs, (
                    f"Blocking violation pairs diverged: validator={val_blocking_pairs}, drift={drift_blocking_pairs}"
                )
                assert val_warn_pairs == drift_warn_pairs, (
                    f"Advisory boundary warning pairs diverged: validator={val_warn_pairs}, drift={drift_warn_pairs}"
                )

                observed_boundary.add(f"blocking:{bool(val_blocking_pairs)}")
                if val_warn_pairs:
                    observed_boundary.add("warn_pair")
                if ("CMP-CORE-SUB", "CNT-UI") in val_blocking_pairs:
                    observed_boundary.add("cmp_pair")

        _check_boundary_parity()

    @settings(max_examples=15, deadline=None, derandomize=True)
    @given(
        version_val=st.sampled_from([1, 2, 0, True, "1"]),
        base_ref=st.sampled_from(
            [None, "origin/main", "release/v1.4", "--upload-pack=evil", "-main", "main branch", "   ", "main\tbad", 42]
        ),
        mirror_url=st.sampled_from(
            [
                None,
                "https://mirror.example.com/models",
                "http://localhost:8080/m",
                "file:///etc/passwd",
                "ftp://mirror.example.com/m",
                "https://user:pass@mirror.example.com",
                "https://mirror.example.com/a?b=1",
                "https://mirror.example.com:99999",
                "https://mirror.example.com:",
                "https://mirror.example.com/a#frag",
                "https://mirror.example.com\\x",
                "   ",
            ]
        ),
        out_dir=st.sampled_from(
            [
                "site",
                "docs/portal",
                "./build/site",
                ".",
                "./",
                "../outside",
                "site/../../escape",
                "/abs/path",
                "C:/abs/path",
                "   ",
                "site\x07bad",
                "sym_out",
            ]
        ),
        serve_port=st.sampled_from([3000, 1, 65535, 0, -1, 65536, True, "3000"]),
        budget_anchor=st.sampled_from([300, 1, 0, -5, 9007199254740992, False, float("nan"), float("inf")]),
        expiry_days=st.sampled_from([None, 1, 36500, 0, 36501, -10]),
        tier_cap_anchor=st.sampled_from([[2, 0], [0, 0], [-1, 0], [1], [1, 2, 3], [0, 9007199254740992]]),
        keep_recent=st.sampled_from([0, 15, -1, 9007199254740992]),
        use_brace_bomb=st.booleans(),
        add_unknown_key=st.booleans(),
    )
    @example(
        version_val=1,
        base_ref="origin/main",
        mirror_url="https://mirror.example.com/models",
        out_dir="site",
        serve_port=3000,
        budget_anchor=300,
        expiry_days=90,
        tier_cap_anchor=[2, 0],
        keep_recent=15,
        use_brace_bomb=False,
        add_unknown_key=False,
    )
    @example(
        version_val=1,
        base_ref="--upload-pack=evil",
        mirror_url="file:///etc/passwd",
        out_dir="sym_out",
        serve_port=70000,
        budget_anchor=float("nan"),
        expiry_days=36501,
        tier_cap_anchor=[-1, 0],
        keep_recent=-1,
        use_brace_bomb=True,
        add_unknown_key=True,
    )
    def _check_config_parity(
        version_val: Any,
        base_ref: Any,
        mirror_url: Any,
        out_dir: str,
        serve_port: Any,
        budget_anchor: Any,
        expiry_days: Any,
        tier_cap_anchor: list[int],
        keep_recent: Any,
        use_brace_bomb: bool,
        add_unknown_key: bool,
    ) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            repo = base / "repo"
            eidos_dir = repo / "eidos"
            eidos_dir.mkdir(parents=True)
            outside = base / "outside"
            outside.mkdir()

            using_symlink_out_dir = out_dir == "sym_out" and os.name != "nt"
            if using_symlink_out_dir:
                (repo / "sym_out").symlink_to(outside)

            payload: dict[str, Any] = {
                "version": version_val,
                "drift": {"base_ref": base_ref},
                "context": {
                    "budgets": {"anchor": budget_anchor},
                    "semantic": {"model_mirror_url": mirror_url},
                },
                "memory": {
                    "default_expiry_days": expiry_days,
                    "tier_caps": {"anchor": tier_cap_anchor},
                },
                "lifecycle": {"archive": {"keep_recent": keep_recent}},
                "portal": {
                    "serve": {"port": serve_port},
                    "build": {"out_dir": out_dir},
                },
            }
            if use_brace_bomb:
                payload["workspace"] = {"exclude": ["{a,b}/{a,b}/{a,b}/{a,b}/{a,b}/{a,b}/{a,b}/{a,b}/{a,b}"]}
            if add_unknown_key:
                payload["unexpected_extra_key"] = "boom"

            yaml_text = safe_dump_yaml(payload)
            _write(eidos_dir / "eidos.yaml", yaml_text)
            parsed_yaml = safe_load_yaml(yaml_text)

            data_errs = validate_config_data(parsed_yaml, repo_root=repo)
            _cfg, load_errs = load_repo_config_with_errors(eidos_dir, repo_root=repo, env={})
            _cfg_txt, text_errs, _src = parse_config_yaml_text(yaml_text, repo_root=repo, env={})

            assert (len(data_errs) == 0) == (len(load_errs) == 0) == (len(text_errs) == 0), (
                f"Config validity split-brain:\n"
                f"  validate_config_data={data_errs}\n"
                f"  load_repo_config_with_errors={load_errs}\n"
                f"  parse_config_yaml_text={text_errs}"
            )
            assert data_errs == load_errs == text_errs
            if not using_symlink_out_dir:
                no_root_errs = validate_config_data(parsed_yaml)
                assert (len(no_root_errs) == 0) == (len(load_errs) == 0), (
                    f"No-root validate_config_data diverged: {no_root_errs} vs {load_errs}"
                )

            observed_config.add(f"valid:{len(data_errs) == 0}")

    _check_config_parity()

    assert {"blocking:True", "blocking:False", "warn_pair", "cmp_pair"}.issubset(observed_boundary), (
        f"Non-vacuity check failed on boundary parity: {observed_boundary}"
    )
    assert {"valid:True", "valid:False"}.issubset(observed_config), (
        f"Non-vacuity check failed on config parity: {observed_config}"
    )


def test_cochange_gitattributes_invalidation_and_snapshot_parity() -> None:
    """Co-change dirty checks and rebuilds track repo, subproject, .git/info/attributes, and committed snapshot .gitattributes."""
    from eidos.core.index.sync.cochange import (
        _digest_working_attr_file,
        _is_gitattributes_in_scope,
        _read_gitattributes_signature,
        is_cochange_dirty,
        sync_git_cochange,
    )

    assert _is_gitattributes_in_scope(".gitattributes", "") is True
    assert _is_gitattributes_in_scope("src/.gitattributes", "") is True
    assert _is_gitattributes_in_scope("README.md", "") is False
    assert _is_gitattributes_in_scope(".gitattributes", "services/team/sub") is True
    assert _is_gitattributes_in_scope("services/.gitattributes", "services/team/sub") is True
    assert _is_gitattributes_in_scope("services/team/sub/src/.gitattributes", "services/team/sub") is True
    assert _is_gitattributes_in_scope("services/other/.gitattributes", "services/team/sub") is False

    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        repo = base / "repo"
        _c_old, c_base, base_ts = _seed_phase2_drift_template(repo)
        sub = repo / "services" / "team" / "sub"
        sub_eidos = sub / "eidos"

        # 1. Warm live cache on subproject, then toggle subproject-level + repo-level .gitattributes & .git/info/attributes
        idx_sub = ArchitecturalIndex(db_path=sub_eidos / ".cache" / "index.db", repo_root=sub, eidos_dir=sub_eidos)
        try:
            idx_sub.sync()
            conn_sub = idx_sub._get_connection()
            assert is_cochange_dirty(conn_sub, sub) is False
            assert (
                conn_sub.execute(
                    "SELECT COUNT(*) FROM git_cochange_pairs WHERE file_b = 'src/core/sibling.py';"
                ).fetchone()[0]
                >= 1
            )

            # Subproject .gitattributes excludes sibling.py in live working tree
            _write(sub / ".gitattributes", "src/core/sibling.py linguist-generated=true\n")
            assert is_cochange_dirty(conn_sub, sub) is True
            idx_sub.sync()
            assert is_cochange_dirty(conn_sub, sub) is False
            assert (
                conn_sub.execute(
                    "SELECT COUNT(*) FROM git_cochange_pairs WHERE file_a = 'src/core/sibling.py' OR file_b = 'src/core/sibling.py';"
                ).fetchone()[0]
                == 0
            )

            # Commit subproject .gitattributes -> snapshot head_ref matches live signature identically
            c_sub_attr = _commit_all(repo, "add sub gitattributes", ts=base_ts + 3600)
            idx_sub.sync()
            assert is_cochange_dirty(conn_sub, sub, git_repo_root=sub, head_ref=c_sub_attr) is False
            assert is_cochange_dirty(conn_sub, sub, git_repo_root=sub, head_ref=None) is False
            # Older commit without .gitattributes is detected as dirty in snapshot mode
            assert is_cochange_dirty(conn_sub, sub, git_repo_root=sub, head_ref=c_base) is True

            # Unrelated sibling subproject .gitattributes does NOT mark services/team/sub dirty
            _write(repo / "services" / "other" / ".gitattributes", "*.py linguist-generated=true\n")
            assert is_cochange_dirty(conn_sub, sub) is False

            # .git/info/attributes change marks dirty and clears after sync
            info_attrs = repo / ".git" / "info" / "attributes"
            _write(info_attrs, "# custom local attribute\n")
            assert is_cochange_dirty(conn_sub, sub) is True
            idx_sub.sync()
            assert is_cochange_dirty(conn_sub, sub) is False
            info_attrs.unlink()
            assert is_cochange_dirty(conn_sub, sub) is True
            idx_sub.sync()
            assert is_cochange_dirty(conn_sub, sub) is False

            # Unstaged unlink -> sync -> staged commit deletion triggers full rebuild via commit-touched .gitattributes
            (sub / ".gitattributes").unlink()
            assert is_cochange_dirty(conn_sub, sub) is True
            idx_sub.sync()
            c_sub_del = _commit_all(repo, "delete sub gitattributes", ts=base_ts + 7200)
            res_del = sync_git_cochange(conn_sub, sub, eidos_dir=sub_eidos)
            conn_sub.commit()
            assert res_del["mode"] == "full_rebuild"
            assert (
                conn_sub.execute(
                    "SELECT COUNT(*) FROM git_cochange_pairs WHERE file_b = 'src/core/sibling.py';"
                ).fetchone()[0]
                >= 1
            )
            assert is_cochange_dirty(conn_sub, sub, git_repo_root=sub, head_ref=c_sub_del) is False
        finally:
            idx_sub.close()

        # 2. Symlinked .gitattributes is safely ignored by _digest_working_attr_file
        outside_attr = _write(base / "outside_attrs", "*.py linguist-generated=true\n")
        if os.name != "nt":
            sym_attr = repo / "sym_attrs"
            sym_attr.symlink_to(outside_attr)
            assert _digest_working_attr_file(sym_attr, containment_root=repo.resolve()) is None
        assert _digest_working_attr_file(outside_attr, containment_root=repo.resolve()) is None
        assert _digest_working_attr_file(repo / "nonexistent_attrs") is None
        assert _read_gitattributes_signature(None, repo, repo, head_sha="0" * 40) == ""

        # 3. Warm-cache uncommitted drift vs fresh-cache snapshot drift agree when .gitattributes excludes co-changed sibling
        try:
            detect_drift(repo, uncommitted=True)  # warm root cache before adding .gitattributes
            _write(repo / ".gitattributes", "src/core/sibling.py linguist-generated=true\n")
            _write(repo / "src" / "core" / "api.py", "def compute(x: int) -> int:\n    return x + 123\n")
            live_res = detect_drift(repo, uncommitted=True)
            c_head = _commit_all(repo, "mark root sibling generated and edit api", ts=base_ts + 10800)
            _close_indexes_under(base)
            shutil.rmtree(repo / "eidos" / ".cache", ignore_errors=True)
            snap_res = detect_drift(repo, base_ref=c_sub_del, head_ref=c_head)
            assert [(t["target"], t["tier"]) for t in live_res.affected_tests] == [
                (t["target"], t["tier"]) for t in snap_res.affected_tests
            ]
            assert live_res.affected_tests == []
        finally:
            _close_indexes_under(base)


# =============================================================================
# Phase 3B Pure Seam Algebra PBTs: evaluate_boundary_rules (Zero Git / SQLite)
# =============================================================================

_BOUNDARY_CONTAINERS: tuple[str, ...] = ("CNT-UI", "CNT-SVC", "CNT-CORE", "CNT-DB")
_BOUNDARY_TIERS: tuple[str, ...] = ("presentation", "service", "core", "persistence")
_BOUNDARY_CMP_TO_CNT: dict[str, str] = {
    "CMP-UI-1": "CNT-UI",
    "CMP-UI-2": "CNT-UI",
    "CMP-SVC-1": "CNT-SVC",
    "CMP-CORE-1": "CNT-CORE",
    "CMP-DB-1": "CNT-DB",
}
_BOUNDARY_ENTITIES: tuple[str, ...] = (*_BOUNDARY_CONTAINERS, *_BOUNDARY_CMP_TO_CNT.keys())


@dataclass(frozen=True)
class _RuleObj:
    allow: tuple[str, ...] = ()
    deny: tuple[str, ...] = ()
    spec_path: str = ""


def _entity_container(ent_id: str) -> str:
    return ent_id if ent_id.startswith("CNT-") else _BOUNDARY_CMP_TO_CNT.get(ent_id, "")


@st.composite
def _coupling_row_st(draw: st.DrawFn) -> dict[str, Any]:
    src_ent = draw(st.sampled_from(_BOUNDARY_ENTITIES))
    dst_ent = draw(st.sampled_from(_BOUNDARY_ENTITIES))
    src_cnt = _entity_container(src_ent)
    dst_cnt = _entity_container(dst_ent)
    src_file = draw(st.sampled_from(["src/a.py", "src/b.py", "src/c.ts", "src/d.py"]))
    line_start = draw(st.integers(min_value=1, max_value=12))
    target_ref = draw(st.sampled_from(["mod.x", "mod.y", "mod.z"]))
    provenance = draw(st.sampled_from(["ast_import", "http_call"]))
    return {
        "source_entity_id": src_ent,
        "target_entity_id": dst_ent,
        "source_cnt_id": src_cnt,
        "target_cnt_id": dst_cnt,
        "provenance": provenance,
        "src_file": src_file,
        "line_start": line_start,
        "target_ref": target_ref,
    }


@st.composite
def _disjoint_allow_deny_st(
    draw: st.DrawFn,
    universe: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    mode = draw(st.sampled_from(["allow_only", "deny_only", "both"]))
    if mode == "allow_only":
        allow = draw(st.lists(st.sampled_from(universe), min_size=1, max_size=2, unique=True))
        return allow, []
    if mode == "deny_only":
        deny = draw(st.lists(st.sampled_from(universe), min_size=1, max_size=2, unique=True))
        return [], deny
    allow = draw(st.lists(st.sampled_from(universe), min_size=1, max_size=2, unique=True))
    remaining = [u for u in universe if u not in allow]
    deny = draw(st.lists(st.sampled_from(remaining), min_size=1, max_size=2, unique=True)) if remaining else []
    return allow, deny


@st.composite
def _boundary_scenario_st(draw: st.DrawFn) -> dict[str, Any]:
    rule_focus = draw(st.sampled_from(["mixed", "tier_only", "component_only"]))

    container_tiers: dict[str, str] = {}
    for cnt in _BOUNDARY_CONTAINERS:
        tier = draw(st.sampled_from(_BOUNDARY_TIERS if rule_focus == "tier_only" else (*_BOUNDARY_TIERS, "")))
        if tier:
            container_tiers[cnt] = tier

    container_boundaries: dict[str, dict[str, Any]] = {}
    if rule_focus == "mixed":
        for cnt in _BOUNDARY_CONTAINERS:
            if draw(st.booleans()):
                allow, deny = draw(_disjoint_allow_deny_st(_BOUNDARY_CONTAINERS))
                container_boundaries[cnt] = {
                    "allow": allow,
                    "deny": deny,
                    "spec_path": f"eidos/architecture/containers/{cnt.lower()}.md",
                }

    component_boundaries: dict[str, dict[str, Any]] = {}
    if rule_focus in ("mixed", "component_only"):
        for cmp_id in _BOUNDARY_CMP_TO_CNT:
            if draw(st.booleans()):
                allow, deny = draw(_disjoint_allow_deny_st(_BOUNDARY_ENTITIES))
                component_boundaries[cmp_id] = {
                    "allow": allow,
                    "deny": deny,
                    "spec_path": f"eidos/architecture/components/{cmp_id.lower()}.md",
                }

    tier_rules: dict[str, dict[str, Any]] = {}
    if rule_focus in ("mixed", "tier_only"):
        for t in _BOUNDARY_TIERS:
            if draw(st.booleans()):
                allow, deny = draw(_disjoint_allow_deny_st(_BOUNDARY_TIERS))
                tier_rules[t] = {"allow": allow, "deny": deny}

    enforce_declared = draw(st.booleans()) if rule_focus == "mixed" else False
    all_cnt_pairs = [(s, d) for s in _BOUNDARY_CONTAINERS for d in _BOUNDARY_CONTAINERS if s != d]
    declared_pairs = draw(st.lists(st.sampled_from(all_cnt_pairs), max_size=5, unique=True))

    # Draw a compact active pair pool (1-3 pairs) so non-empty scenarios naturally accumulate
    # multiple distinct sites per pair, exercising ratchet violations (obs > max_imports >= 1),
    # exact ceiling matches, and shrink candidates while still testing empty coupling lists.
    hot_pairs = draw(
        st.lists(
            st.tuples(st.sampled_from(_BOUNDARY_ENTITIES), st.sampled_from(_BOUNDARY_ENTITIES)),
            min_size=1,
            max_size=3,
            unique=True,
        )
    )
    hot_coupling_st = st.builds(
        lambda pair, src_file, line_start, target_ref, provenance: {
            "source_entity_id": pair[0],
            "target_entity_id": pair[1],
            "source_cnt_id": _entity_container(pair[0]),
            "target_cnt_id": _entity_container(pair[1]),
            "provenance": provenance,
            "src_file": src_file,
            "line_start": line_start,
            "target_ref": target_ref,
        },
        st.sampled_from(hot_pairs),
        st.sampled_from(["src/a.py", "src/b.py", "src/c.ts", "src/d.py"]),
        st.integers(min_value=1, max_value=12),
        st.sampled_from(["mod.x", "mod.y", "mod.z"]),
        st.sampled_from(["ast_import", "http_call"]),
    )
    couplings = draw(
        st.one_of(
            st.lists(hot_coupling_st, min_size=4, max_size=12),
            st.lists(hot_coupling_st, min_size=1, max_size=6),
            st.lists(hot_coupling_st, min_size=0, max_size=2),
        )
    )
    extra_couplings = draw(st.lists(st.one_of(hot_coupling_st, _coupling_row_st()), min_size=0, max_size=4))

    active_pairs = sorted(
        {
            pair
            for c in couplings
            for pair in (
                (str(c["source_cnt_id"]), str(c["target_cnt_id"])),
                (str(c["source_entity_id"]), str(c["target_entity_id"])),
                (str(c["source_entity_id"]), str(c["target_cnt_id"])),
            )
            if pair[0] != pair[1]
        }
    )
    fallback_pool = [
        (s, d) for s in (*_BOUNDARY_ENTITIES, "CNT-RETIRED") for d in (*_BOUNDARY_ENTITIES, "CNT-GONE") if s != d
    ]
    ratchet_pair_pool = active_pairs + [p for p in fallback_pool[:6] if p not in active_pairs]
    ratchet_pairs = draw(st.lists(st.sampled_from(ratchet_pair_pool), max_size=4, unique=True))
    ratchet_list: list[dict[str, Any]] = []
    for r_src, r_dst in ratchet_pairs:
        ratchet_list.append(
            {
                "source": r_src,
                "target": r_dst,
                "max_imports": draw(st.integers(min_value=0, max_value=4)),
                "reason": f"ratchet {r_src}->{r_dst}",
                "spec_path": "eidos/architecture/system-architecture.md",
            }
        )

    perm_shift = draw(st.integers(min_value=0, max_value=11))
    ratchet_bump = draw(st.integers(min_value=1, max_value=3))
    return {
        "couplings": couplings,
        "extra_couplings": extra_couplings,
        "container_boundaries": container_boundaries,
        "component_boundaries": component_boundaries,
        "container_tiers": container_tiers,
        "component_to_container": dict(_BOUNDARY_CMP_TO_CNT),
        "tier_rules": tier_rules,
        "enforce_declared_containers": enforce_declared,
        "declared_container_pairs": declared_pairs,
        "ratchet_baseline": ratchet_list,
        "perm_shift": perm_shift,
        "ratchet_bump": ratchet_bump,
    }


def _assert_boundary_outputs_well_formed(
    violations: list[dict[str, Any]],
    shrink_candidates: list[dict[str, Any]],
    ratchet_ceilings: dict[tuple[str, str], int],
) -> None:
    viol_pairs: set[tuple[str, str]] = set()
    for v in violations:
        pair = (str(v["source"]), str(v["target"]))
        assert pair not in viol_pairs, f"Duplicate violation pair {pair}"
        viol_pairs.add(pair)
        obs = int(v["observed_imports"])
        max_imp = int(v["max_imports"])
        assert obs > max_imp >= 0
        assert obs == int(v["total_evidence"]) == len(v["evidence"])
        ev_sort_keys: list[tuple[str, int, str]] = []
        for ev_str in v["evidence"]:
            loc, sep, target_ref = str(ev_str).partition(" -> ")
            assert sep == " -> "
            src_file, colon, line_str = loc.rpartition(":")
            assert colon == ":"
            ev_sort_keys.append((src_file, int(line_str), target_ref))
        assert ev_sort_keys == sorted(ev_sort_keys)
        assert str(v["rule"]).strip() != ""
        msg = format_boundary_violation_message(v)
        assert v["rule"] in msg and v["source"] in msg and v["target"] in msg
        if pair in ratchet_ceilings:
            assert max_imp == ratchet_ceilings[pair]
        else:
            assert max_imp == 0

    shrink_pairs: set[tuple[str, str]] = set()
    for sc in shrink_candidates:
        pair = (str(sc["source"]), str(sc["target"]))
        assert pair not in shrink_pairs, f"Duplicate shrink candidate pair {pair}"
        shrink_pairs.add(pair)
        assert pair in ratchet_ceilings, f"Shrink candidate {pair} absent from ratchet_baseline"
        obs = int(sc["observed_imports"])
        max_imp = int(sc["max_imports"])
        assert max_imp == ratchet_ceilings[pair]
        assert int(sc["suggested_max_imports"]) == obs
        assert obs >= 0
        if obs == 0:
            assert sc["action"] == "remove_entry"
            assert max_imp >= 0
        else:
            assert obs < max_imp
            assert sc["action"] == f"lower max_imports to {obs}"

    assert viol_pairs.isdisjoint(shrink_pairs), (
        f"Overlap between violations and shrink candidates: {viol_pairs & shrink_pairs}"
    )


def test_pbt_evaluate_boundary_rules_algebra_and_monotonicity() -> None:
    """High-example pure PBT verifying algebra, parity, non-mutation, and monotonicity of evaluate_boundary_rules."""
    observed: set[str] = set()

    @settings(max_examples=200, deadline=None, derandomize=True)
    @given(scenario=_boundary_scenario_st())
    def _check(scenario: dict[str, Any]) -> None:
        couplings = scenario["couplings"]
        extra_couplings = scenario["extra_couplings"]
        cnt_bounds = scenario["container_boundaries"]
        cmp_bounds = scenario["component_boundaries"]
        cnt_tiers = scenario["container_tiers"]
        cmp_to_cnt = scenario["component_to_container"]
        tier_rules = scenario["tier_rules"]
        enforce_declared = scenario["enforce_declared_containers"]
        declared_pairs = scenario["declared_container_pairs"]
        ratchet_list = scenario["ratchet_baseline"]
        ratchet_ceilings = {(r["source"], r["target"]): int(r["max_imports"]) for r in ratchet_list}

        # 1. Non-mutation of caller-supplied inputs
        before = copy.deepcopy(scenario)
        violations, shrinks = evaluate_boundary_rules(
            couplings,
            container_boundaries=cnt_bounds,
            component_boundaries=cmp_bounds,
            container_tiers=cnt_tiers,
            component_to_container=cmp_to_cnt,
            tier_rules=tier_rules,
            enforce_declared_containers=enforce_declared,
            declared_container_pairs=declared_pairs,
            ratchet_baseline=ratchet_list,
            arch_id="ARCH-PURE",
            arch_spec_path="eidos/architecture/system-architecture.md",
        )
        assert scenario == before
        _assert_boundary_outputs_well_formed(violations, shrinks, ratchet_ceilings)

        # 2. Permutation invariance & duplicate-site idempotence
        if len(couplings) > 1:
            shift = scenario["perm_shift"] % len(couplings)
            permuted = list(reversed(couplings[shift:] + couplings[:shift]))
        else:
            permuted = list(couplings)
        v_perm, s_perm = evaluate_boundary_rules(
            permuted,
            container_boundaries=cnt_bounds,
            component_boundaries=cmp_bounds,
            container_tiers=cnt_tiers,
            component_to_container=cmp_to_cnt,
            tier_rules=tier_rules,
            enforce_declared_containers=enforce_declared,
            declared_container_pairs=declared_pairs,
            ratchet_baseline=ratchet_list,
            arch_id="ARCH-PURE",
            arch_spec_path="eidos/architecture/system-architecture.md",
        )
        assert (v_perm, s_perm) == (violations, shrinks)

        v_dup, s_dup = evaluate_boundary_rules(
            couplings + couplings,
            container_boundaries=cnt_bounds,
            component_boundaries=cmp_bounds,
            container_tiers=cnt_tiers,
            component_to_container=cmp_to_cnt,
            tier_rules=tier_rules,
            enforce_declared_containers=enforce_declared,
            declared_container_pairs=declared_pairs,
            ratchet_baseline=ratchet_list,
            arch_id="ARCH-PURE",
            arch_spec_path="eidos/architecture/system-architecture.md",
        )
        assert (v_dup, s_dup) == (violations, shrinks)

        # 3. Representation parity: Mapping ratchet_baseline, arch_rules wrapper, and object-style rules
        ratchet_mapping = {
            (r["source"], r["target"]): {
                "max_imports": r["max_imports"],
                "reason": r["reason"],
                "spec_path": r["spec_path"],
            }
            for r in ratchet_list
        }
        v_map, s_map = evaluate_boundary_rules(
            couplings,
            container_boundaries={
                k: _RuleObj(tuple(v["allow"]), tuple(v["deny"]), v["spec_path"]) for k, v in cnt_bounds.items()
            },
            component_boundaries={
                k: _RuleObj(tuple(v["allow"]), tuple(v["deny"]), v["spec_path"]) for k, v in cmp_bounds.items()
            },
            container_tiers=cnt_tiers,
            component_to_container=cmp_to_cnt,
            arch_rules=[
                {
                    "arch_id": "ARCH-PURE",
                    "spec_path": "eidos/architecture/system-architecture.md",
                    "tier_rules": {k: _RuleObj(tuple(v["allow"]), tuple(v["deny"])) for k, v in tier_rules.items()},
                    "enforce_declared_containers": enforce_declared,
                    "ratchet_baseline": ratchet_mapping,
                }
            ],
            declared_container_pairs=declared_pairs,
        )
        assert (v_map, s_map) == (violations, shrinks)

        # 4. Coupling monotonicity: adding couplings never cures violations or decreases observed counts
        v_more, s_more = evaluate_boundary_rules(
            couplings + extra_couplings,
            container_boundaries=cnt_bounds,
            component_boundaries=cmp_bounds,
            container_tiers=cnt_tiers,
            component_to_container=cmp_to_cnt,
            tier_rules=tier_rules,
            enforce_declared_containers=enforce_declared,
            declared_container_pairs=declared_pairs,
            ratchet_baseline=ratchet_list,
            arch_id="ARCH-PURE",
            arch_spec_path="eidos/architecture/system-architecture.md",
        )
        _assert_boundary_outputs_well_formed(v_more, s_more, ratchet_ceilings)
        viol_map_base = {(v["source"], v["target"]): int(v["observed_imports"]) for v in violations}
        viol_map_more = {(v["source"], v["target"]): int(v["observed_imports"]) for v in v_more}
        assert len(v_more) >= len(violations)
        assert set(viol_map_base).issubset(viol_map_more)
        for pair, base_obs in viol_map_base.items():
            assert viol_map_more[pair] >= base_obs
        assert sum(viol_map_more.values()) >= sum(viol_map_base.values())

        # 5. Monotonic ratchet ceiling: raising max_imports never introduces new violations
        bump = int(scenario["ratchet_bump"])
        if ratchet_list:
            bumped_ratchets = [{**r, "max_imports": int(r["max_imports"]) + bump} for r in ratchet_list]
            bumped_ceilings: dict[tuple[str, str], int] = {
                (str(r["source"]), str(r["target"])): int(r["max_imports"]) for r in bumped_ratchets
            }
            v_bump, s_bump = evaluate_boundary_rules(
                couplings,
                container_boundaries=cnt_bounds,
                component_boundaries=cmp_bounds,
                container_tiers=cnt_tiers,
                component_to_container=cmp_to_cnt,
                tier_rules=tier_rules,
                enforce_declared_containers=enforce_declared,
                declared_container_pairs=declared_pairs,
                ratchet_baseline=bumped_ratchets,
                arch_id="ARCH-PURE",
                arch_spec_path="eidos/architecture/system-architecture.md",
            )
            _assert_boundary_outputs_well_formed(v_bump, s_bump, bumped_ceilings)
            v_bump_pairs = {(v["source"], v["target"]) for v in v_bump}
            s_bump_pairs = {(s["source"], s["target"]) for s in s_bump}
            assert len(v_bump) <= len(violations)
            assert v_bump_pairs.issubset(viol_map_base)
            for pair, obs in viol_map_base.items():
                if pair in bumped_ceilings:
                    new_cap = bumped_ceilings[pair]
                    if obs <= new_cap:
                        assert pair not in v_bump_pairs
                    if obs < new_cap:
                        assert pair in s_bump_pairs

        # 6. Declared-container allowlist monotonicity
        if enforce_declared:
            all_observed_cnt_pairs = set(declared_pairs) | {
                (c["source_cnt_id"], c["target_cnt_id"]) for c in couplings if c["source_cnt_id"] != c["target_cnt_id"]
            }
            v_decl, s_decl = evaluate_boundary_rules(
                couplings,
                container_boundaries=cnt_bounds,
                component_boundaries=cmp_bounds,
                container_tiers=cnt_tiers,
                component_to_container=cmp_to_cnt,
                tier_rules=tier_rules,
                enforce_declared_containers=True,
                declared_container_pairs=all_observed_cnt_pairs,
                ratchet_baseline=ratchet_list,
                arch_id="ARCH-PURE",
                arch_spec_path="eidos/architecture/system-architecture.md",
            )
            _assert_boundary_outputs_well_formed(v_decl, s_decl, ratchet_ceilings)
            assert len(v_decl) <= len(violations)
            assert all("enforce_declared_containers" not in str(v["rule"]) for v in v_decl)

        for v in violations:
            rule_parts = [part.strip() for part in str(v["rule"]).split(",")]
            if any(p.startswith("CNT-") and ".import_boundary.deny" in p for p in rule_parts):
                observed.add("cnt_deny")
            if any(p.startswith("CNT-") and ".import_boundary.allow" in p for p in rule_parts):
                observed.add("cnt_allow")
            if any(p.startswith("CMP-") and ".import_boundary.deny" in p for p in rule_parts):
                observed.add("cmp_deny")
            if any(p.startswith("CMP-") and ".import_boundary.allow" in p for p in rule_parts):
                observed.add("cmp_allow")
            if any(".tier_rules." in p and ".deny(" in p for p in rule_parts):
                observed.add("tier_deny")
            if any(".tier_rules." in p and ".allow(" in p for p in rule_parts):
                observed.add("tier_allow")
            if any("enforce_declared_containers" in p for p in rule_parts):
                observed.add("enforce_declared")
            if int(v["max_imports"]) > 0:
                observed.add("ratchet_violation")
        for sc in shrinks:
            if int(sc["observed_imports"]) == 0:
                observed.add("shrink_remove")
            else:
                observed.add("shrink_lower")

    _check()

    required = {
        "cnt_deny",
        "cnt_allow",
        "cmp_deny",
        "cmp_allow",
        "tier_deny",
        "tier_allow",
        "enforce_declared",
        "ratchet_violation",
        "shrink_remove",
        "shrink_lower",
    }
    assert required.issubset(observed), f"Non-vacuity check failed; missing boundary signals: {required - observed}"


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    couplings=st.lists(_coupling_row_st(), min_size=1, max_size=10),
    active_ratchet_mask=st.tuples(st.booleans(), st.booleans(), st.booleans(), st.booleans()),
    high_ceiling=st.booleans(),
    cmp_allow_includes_sibling=st.booleans(),
)
def test_pbt_evaluate_boundary_rules_precedence_and_bucketing(
    couplings: list[dict[str, Any]],
    active_ratchet_mask: tuple[bool, bool, bool, bool],
    high_ceiling: bool,
    cmp_allow_includes_sibling: bool,
) -> None:
    """Verify zero-rule identity, same-container isolation, rule precedence, CMP allow semantics, and ratchet site conservation."""
    # 1. Zero rules -> always ([], [])
    assert evaluate_boundary_rules(couplings) == ([], [])

    # 2. Same-container couplings never trigger container boundaries, tier_rules, or enforce_declared_containers
    same_cnt_couplings = [
        {
            **c,
            "target_entity_id": "CMP-UI-2",
            "source_entity_id": "CMP-UI-1",
            "source_cnt_id": "CNT-UI",
            "target_cnt_id": "CNT-UI",
        }
        for c in couplings
    ]
    v_same, s_same = evaluate_boundary_rules(
        same_cnt_couplings,
        container_boundaries={"CNT-UI": {"deny": ["CNT-CORE", "CNT-UI"]}},
        container_tiers={"CNT-UI": "presentation"},
        component_to_container=_BOUNDARY_CMP_TO_CNT,
        tier_rules={"presentation": {"deny": ["presentation"]}},
        enforce_declared_containers=True,
        declared_container_pairs=[],
    )
    assert (v_same, s_same) == ([], [])

    # 3. CMP.import_boundary.allow intra-container semantics:
    #    container-only allowlist exempts same-container siblings; CMP-containing allowlist enforces them.
    cmp_allow = ["CNT-CORE", "CMP-UI-1"] if cmp_allow_includes_sibling else ["CNT-CORE"]
    v_cmp, _ = evaluate_boundary_rules(
        same_cnt_couplings,
        component_boundaries={"CMP-UI-1": {"allow": cmp_allow}},
        component_to_container=_BOUNDARY_CMP_TO_CNT,
    )
    if cmp_allow_includes_sibling:
        assert len(v_cmp) == 1
        assert (v_cmp[0]["source"], v_cmp[0]["target"]) == ("CMP-UI-1", "CMP-UI-2")
    else:
        assert v_cmp == []

    # 4. Precedence: CNT-*.import_boundary > ARCH-*.tier_rules > enforce_declared_containers
    cross_sample = [
        {
            "source_entity_id": "CMP-CORE-1",
            "target_entity_id": "CMP-UI-1",
            "source_cnt_id": "CNT-CORE",
            "target_cnt_id": "CNT-UI",
            "provenance": "ast_import",
            "src_file": "src/core/x.py",
            "line_start": 1,
            "target_ref": "ui.widget",
        }
    ]
    v_cnt_wins, _ = evaluate_boundary_rules(
        cross_sample,
        container_boundaries={"CNT-CORE": {"deny": ["CNT-UI"]}},
        container_tiers={"CNT-CORE": "core", "CNT-UI": "presentation"},
        tier_rules={"core": {"deny": ["presentation"]}},
        enforce_declared_containers=True,
        declared_container_pairs=[],
    )
    assert len(v_cnt_wins) == 1 and v_cnt_wins[0]["rule"] == "CNT-CORE.import_boundary.deny"

    v_tier_wins, _ = evaluate_boundary_rules(
        cross_sample,
        container_tiers={"CNT-CORE": "core", "CNT-UI": "presentation"},
        tier_rules={"core": {"deny": ["presentation"]}},
        enforce_declared_containers=True,
        declared_container_pairs=[],
        arch_id="ARCH-PREC",
    )
    assert len(v_tier_wins) == 1 and v_tier_wins[0]["rule"] == "ARCH-PREC.tier_rules.core.deny(presentation)"

    # 5. Multi-granularity ratchet bucketing specificity & exact site-count conservation
    #    Every distinct coupling site in CNT-CORE -> CNT-UI lands in exactly one bucket:
    #    (src_ent, dst_ent) > (src_ent, CNT-UI) > (CNT-CORE, dst_ent) > (CNT-CORE, CNT-UI).
    core_to_ui: list[dict[str, Any]] = []
    for idx, c in enumerate(couplings):
        src_ent = "CMP-CORE-1" if idx % 2 == 0 else "CNT-CORE"
        dst_ent = "CMP-UI-1" if (idx // 2) % 2 == 0 else "CNT-UI"
        core_to_ui.append(
            {
                "source_entity_id": src_ent,
                "target_entity_id": dst_ent,
                "source_cnt_id": "CNT-CORE",
                "target_cnt_id": "CNT-UI",
                "provenance": c["provenance"],
                "src_file": c["src_file"],
                "line_start": c["line_start"],
                "target_ref": c["target_ref"],
            }
        )
    cand_keys = [
        ("CMP-CORE-1", "CMP-UI-1"),
        ("CMP-CORE-1", "CNT-UI"),
        ("CNT-CORE", "CMP-UI-1"),
        ("CNT-CORE", "CNT-UI"),
    ]
    cap = 100 if high_ceiling else 0
    chosen_keys = [k for k, on in zip(cand_keys, active_ratchet_mask, strict=True) if on]
    ratchet_map = {k: cap for k in chosen_keys}

    v_bkt, s_bkt = evaluate_boundary_rules(
        core_to_ui,
        container_boundaries={"CNT-CORE": {"deny": ["CNT-UI"]}},
        component_to_container=_BOUNDARY_CMP_TO_CNT,
        ratchet_baseline=ratchet_map,
    )
    # Build expected site partition independently by specificity precedence
    expected_bucket_sites: dict[tuple[str, str], set[tuple[str, int, str, str]]] = {}
    for row in core_to_ui:
        site = (row["src_file"], int(row["line_start"]), row["target_ref"], row["provenance"])
        s_ent, d_ent = row["source_entity_id"], row["target_entity_id"]
        bucket = ("CNT-CORE", "CNT-UI")
        for cand in ((s_ent, d_ent), (s_ent, "CNT-UI"), ("CNT-CORE", d_ent), ("CNT-CORE", "CNT-UI")):
            if cand in ratchet_map:
                bucket = cand
                break
        expected_bucket_sites.setdefault(bucket, set()).add(site)

    observed_by_bucket: dict[tuple[str, str], int] = {}
    for v in v_bkt:
        observed_by_bucket[(v["source"], v["target"])] = int(v["observed_imports"])
    for sc in s_bkt:
        observed_by_bucket[(sc["source"], sc["target"])] = int(sc["observed_imports"])

    for bucket, sites in expected_bucket_sites.items():
        assert observed_by_bucket[bucket] == len(sites)
    # Conservation: total observed sites across all buckets equals sum of distinct sites per bucket
    assert sum(observed_by_bucket.values()) == sum(len(sites) for sites in expected_bucket_sites.values())
