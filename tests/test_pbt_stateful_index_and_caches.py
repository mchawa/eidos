"""Tier 1 stateful Hypothesis RuleBasedStateMachine suites for Incremental Index Sync and Storage Caches.

Covers:
1. ``IncrementalSyncStateMachine``: Git-free incremental ``ArchitecturalIndex.sync()`` vs. fresh
   ``ArchitecturalIndex(..., force_db).sync(force=True)`` oracle across Python/TypeScript source edits,
   renames/deletes, living spec edits (``source_path`` & ``invariants[].test_binding``), ``tsconfig.json``
   alias changes, test file ``INV-*`` edits, and POSIX contained equal-mtime symlink retargeting.
2. ``ParsedSpecMemCacheStateMachine`` & ``StorageCachesStateMachine``: Orthogonal stateful models validating
   ``_PARSED_SPEC_MEM_CACHE`` (``get_cached_spec_document`` mtime/size fast-path, SHA-256 invalidation,
   SQLite row hydration via mtime+size and SHA-256 fallback, and ``clone_spec_document`` isolation) and all
   5 SQLite cache pairs (``spec_validation``, ``test_binding``, ``public_surface``, ``memory_freshness``,
   ``mermaid_validation``) against pure Python dictionary oracles.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import orjson
import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test

from eidos.core.index.graph import graph_index as _graph_index_mod
from eidos.core.index.graph import storage as _storage_facade
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage_caches import (
    _PARSED_SPEC_MEM_CACHE,
    get_cached_spec_document,
    load_memory_freshness_cache,
    load_mermaid_validation_cache,
    load_public_surface_cache,
    load_spec_validation_cache,
    load_test_binding_cache,
    save_memory_freshness_cache,
    save_mermaid_validation_cache,
    save_public_surface_cache,
    save_spec_validation_cache,
    save_test_binding_cache,
)
from eidos.core.index.graph.storage_conn import open_cache_connection, open_validated_cache_connection
from eidos.core.index.graph.storage_schema import _TEST_BINDING_CACHE_VERSION

_SYNC_SETTINGS = settings(max_examples=20, stateful_step_count=10, deadline=None, derandomize=True)
_MEM_CACHE_SETTINGS = settings(max_examples=80, stateful_step_count=12, deadline=None, derandomize=True)
_CACHES_SETTINGS = settings(max_examples=50, stateful_step_count=12, deadline=None, derandomize=True)

_FIXED_SYMLINK_MTIME = 1_760_000_500.0

_SYNTH_INV_IDS: tuple[str, str] = (
    "INV-SF-DYN-0",  # eidos:fixture
    "INV-SF-DYN-1",  # eidos:fixture
)


def _canon_json(raw: Any) -> str:
    if not raw:
        return "{}"
    parsed = orjson.loads(raw) if isinstance(raw, (str, bytes)) else raw
    return json.dumps(parsed, sort_keys=True, separators=(",", ":"))


def _purge_spec_mem_cache_under(base_dir: Path) -> None:
    resolved_base = base_dir.resolve()
    for key in list(_PARSED_SPEC_MEM_CACHE):
        if key == resolved_base or key.is_relative_to(resolved_base):
            _PARSED_SPEC_MEM_CACHE.pop(key, None)


def _snapshot_sync_tables(conn: sqlite3.Connection) -> dict[str, set[tuple[Any, ...]]]:
    """Capture canonical semantic row sets across all derived sync tables."""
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
    code_couplings = {
        (
            str(r["source_entity_id"]),
            str(r["target_entity_id"]),
            str(r["source_cnt_id"]),
            str(r["target_cnt_id"]),
            str(r["provenance"]),
            str(r["src_file"]),
            int(r["line_start"]),
            str(r["target_ref"]),
        )
        for r in conn.execute(
            "SELECT source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, "
            "provenance, src_file, line_start, target_ref FROM code_couplings;"
        ).fetchall()
    }
    symbol_mappings = {
        (str(r["symbol"]), str(r["entity_id"]), str(r["kind"]))
        for r in conn.execute("SELECT symbol, entity_id, kind FROM symbol_mappings;").fetchall()
    }
    symbol_references = {
        (
            str(r["source_file"]),
            str(r["entity_id"]),
            str(r["caller_symbol"]),
            str(r["referenced_symbol"]),
            str(r["ref_kind"]),
            int(r["line_num"]),
            int(r["is_test"]),
        )
        for r in conn.execute(
            "SELECT source_file, entity_id, caller_symbol, referenced_symbol, "
            "ref_kind, line_num, is_test FROM symbol_references;"
        ).fetchall()
    }
    indexed_files = {
        (str(r["rel_path"]), str(r["sha256"]), str(r["doc_id"] or ""), str(r["doc_type"] or ""))
        for r in conn.execute("SELECT rel_path, sha256, doc_id, doc_type FROM indexed_files;").fetchall()
    }
    test_binding_cache = {
        (
            str(r["file_path"]),
            str(r["sha256"]),
            _canon_json(r["functions_json"]),
            _canon_json(r["file_tokens_json"]),
        )
        for r in conn.execute(
            "SELECT file_path, sha256, functions_json, file_tokens_json FROM test_binding_cache;"
        ).fetchall()
    }
    specs_fts = {
        (
            str(r["entity_id"]),
            str(r["title"]),
            str(r["jtbd_or_rule"]),
            str(r["body_text"]),
            str(r["keywords"]),
            str(r["symbols"]),
        )
        for r in conn.execute(
            "SELECT entity_id, title, jtbd_or_rule, body_text, keywords, symbols FROM specs_fts;"
        ).fetchall()
    }
    file_tokens_fts = {
        (str(r["rel_path"]), str(r["doc_type"]), str(r["tokens"]))
        for r in conn.execute("SELECT rel_path, doc_type, tokens FROM file_tokens_fts;").fetchall()
    }
    active_entities = {
        (str(r["id"]), str(r["type"]), str(r["status"] or ""), str(r["file_path"]))
        for r in conn.execute("SELECT id, type, status, file_path FROM active_entities;").fetchall()
    }
    active_invariants = {
        (str(r["id"]), str(r["status"] or ""), str(r["file_path"]))
        for r in conn.execute("SELECT id, status, file_path FROM active_invariants;").fetchall()
    }
    return {
        "entities": entities,
        "edges": edges,
        "code_symbols": code_symbols,
        "code_couplings": code_couplings,
        "symbol_mappings": symbol_mappings,
        "symbol_references": symbol_references,
        "indexed_files": indexed_files,
        "test_binding_cache": test_binding_cache,
        "specs_fts": specs_fts,
        "file_tokens_fts": file_tokens_fts,
        "active_entities": active_entities,
        "active_invariants": active_invariants,
    }


def _container_spec_text(cnt_id: str, title: str, source_paths: list[str], runtime: str) -> str:
    sp_lines = "\n".join(f"  - {sp}" for sp in source_paths)
    return (
        "---\n"
        "type: tech/container\n"
        f"id: {cnt_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "container_type: library\n"
        f"runtime: {runtime}\n"
        "source_path:\n"
        f"{sp_lines}\n"
        "---\n\n"
        f"# {title}\n"
    )


# =============================================================================
# Tier 1 #1: Incremental Index Sync Stateful Machine (Git-Free Oracle)
# =============================================================================

_SYNC_OBSERVED_RULES: set[str] = set()


@_SYNC_SETTINGS
class IncrementalSyncStateMachine(RuleBasedStateMachine):
    """Stateful model comparing incremental ``ArchitecturalIndex.sync()`` against fresh ``sync(force=True)``."""

    def __init__(self) -> None:
        super().__init__()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="eidos_pbt_sync_")
        self.work_base = Path(self._tmpdir.name).resolve()
        self.repo = self.work_base / "repo"
        self.eidos_dir = self.repo / "eidos"
        self.inc_db = self.eidos_dir / ".cache" / "index.db"
        self.force_db = self.work_base / "force_oracle.db"
        self._mtime_clock = 1_760_000_000.0
        self._step_seq = 0

        # Tracked workspace state for zero-no-op @precondition guards
        self.py_active: dict[int, str] = {0: "src/py_a/mod_0.py"}  # slot (0..2) -> rel_path
        self.ts_active: dict[int, str] = {0: "src/ts_app/helper_0.ts"}  # slot (0..1) -> rel_path
        self.spec_active: dict[int, str] = {0: "eidos/architecture/components/cmp-dyn-0.md"}  # slot (0..1) -> rel_path
        self.spec_alt_id: dict[int, bool] = {0: False}  # slot -> whether doc_id uses CMP-ALT-{slot}
        self.py_tests_active: set[int] = {0}  # slot (0..1)
        self.ts_test_present: bool = True
        self.tsconfig_mode: str = "v1"
        self.symlink_target: str | None = None  # None | "a" | "b"

        self._seed_workspace()
        self.idx_inc = ArchitecturalIndex(
            db_path=self.inc_db,
            repo_root=self.repo,
            eidos_dir=self.eidos_dir,
        )
        self.idx_force = ArchitecturalIndex(
            db_path=self.force_db,
            repo_root=self.repo,
            eidos_dir=self.eidos_dir,
        )
        self.idx_inc.sync()

    def _write_regular(self, rel_path: str, content: str) -> Path:
        full = self.repo / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8", newline="\n")
        self._mtime_clock += 1.0
        os.utime(full, (self._mtime_clock, self._mtime_clock))
        return full

    def _seed_workspace(self) -> None:
        self._write_regular(
            "eidos/eidos.yaml",
            "version: 1\ncontext:\n  cochange:\n    enabled: false\n",
        )
        self._write_regular(
            "eidos/system.md",
            "---\n"
            "type: product/system\n"
            "id: SYS-SF\n"
            "title: Stateful Sync System\n"
            "status: active\n"
            "archetypes:\n"
            "  - library\n"
            "---\n\n"
            "# Stateful Sync System\n",
        )
        self._write_regular(
            "eidos/domains/dom-core.md",
            "---\n"
            "type: product/domain\n"
            "id: DOM-CORE\n"
            "title: Core Domain\n"
            "status: active\n"
            "classification: core\n"
            "---\n\n"
            "# Core Domain\n",
        )
        self._write_regular(
            "eidos/architecture/containers/cnt-py-a.md",
            _container_spec_text("CNT-PY-A", "Python A", ["src/py_a/**"], "python"),
        )
        self._write_regular(
            "eidos/architecture/containers/cnt-py-b.md",
            _container_spec_text("CNT-PY-B", "Python B", ["src/py_b/**"], "python"),
        )
        self._write_regular(
            "eidos/architecture/containers/cnt-ts-app.md",
            _container_spec_text("CNT-TS-APP", "TS App", ["src/ts_app/**"], "TypeScript"),
        )
        self._write_regular(
            "eidos/architecture/containers/cnt-ts-v1.md",
            _container_spec_text("CNT-TS-V1", "TS V1", ["src/ts_v1/**"], "TypeScript"),
        )
        self._write_regular(
            "eidos/architecture/containers/cnt-ts-v2.md",
            _container_spec_text("CNT-TS-V2", "TS V2", ["src/ts_v2/**"], "TypeScript"),
        )
        self._write_regular(
            "eidos/architecture/components/cmp-dyn-0.md",
            self._render_component_spec(0, "CNT-PY-A", "py_alpha", "py_func", "active", use_alt_id=False),
        )
        self._write_regular("src/__init__.py", "")
        self._write_regular("src/py_a/__init__.py", "")
        self._write_regular("src/py_b/__init__.py", "")
        self._write_regular("src/py_a/alpha.py", "def compute_alpha(val: int) -> int:\n    return val + 1\n")
        self._write_regular("src/py_a/mod_0.py", "def run_py_0(x: int) -> int:\n    return x + 1\n")
        self._write_regular("src/py_b/beta.py", "def compute_beta(val: int) -> int:\n    return val * 2\n")
        self._write_regular("src/ts_v1/mod.ts", "export function loadMod(): number {\n  return 1;\n}\n")
        self._write_regular("src/ts_v2/mod.ts", "export function loadMod(): number {\n  return 2;\n}\n")
        self._write_regular(
            "src/ts_app/main.ts",
            'import { loadMod } from "@/mod";\nexport const out = loadMod();\n',
        )
        self._write_regular(
            "src/ts_app/helper_0.ts",
            'import { loadMod } from "@/mod";\nexport function runHelper0(): number {\n  return loadMod();\n}\n',
        )
        self._write_regular(
            "tsconfig.json",
            json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v1/*"]}}}),
        )
        self._write_regular(
            "tests/test_base.py",
            "from src.py_a.alpha import compute_alpha\n\ndef test_base_alpha():\n    assert compute_alpha(1) == 2\n",
        )
        self._write_regular(
            "tests/test_dyn_0.py",
            f'from src.py_a.alpha import compute_alpha\n\ndef test_case_0():\n    """{_SYNTH_INV_IDS[0]}"""\n    assert compute_alpha(1) >= 0\n',
        )
        self._write_regular(
            "tests/base.test.ts",
            'import { out } from "../src/ts_app/main";\ntest("base", () => {\n  expect(out).toBeDefined();\n});\n',
        )
        self._write_regular(
            "tests/dyn.test.ts",
            'import { out } from "../src/ts_app/main";\ntest("dyn_seed", () => {\n  expect(out).toBeDefined();\n});\n',
        )
        if os.name != "nt":
            target_a = self.repo / "other" / "sym_a.py"
            target_b = self.repo / "other" / "sym_b.py"
            target_a.parent.mkdir(parents=True, exist_ok=True)
            target_a.write_text("def sym_target_a() -> int:\n    return 1\n", encoding="utf-8", newline="\n")
            os.utime(target_a, (_FIXED_SYMLINK_MTIME, _FIXED_SYMLINK_MTIME))
            target_b.write_text("def sym_target_b() -> int:\n    return 2\n", encoding="utf-8", newline="\n")
            os.utime(target_b, (_FIXED_SYMLINK_MTIME, _FIXED_SYMLINK_MTIME))
            link_src = self.repo / "src" / "py_a" / "sym_link.py"
            link_src.symlink_to(Path("..") / ".." / "other" / "sym_a.py")
            self.symlink_target = "a"

    def _render_component_spec(
        self,
        slot: int,
        container: str,
        target_kind: str,
        bind_mode: str,
        status: str,
        *,
        use_alt_id: bool = False,
    ) -> str:
        inv_id = _SYNTH_INV_IDS[slot]
        doc_id = f"CMP-ALT-{slot}" if use_alt_id else f"CMP-DYN-{slot}"
        if target_kind == "py_alpha":
            source_path = "src/py_a/alpha.py"
        elif target_kind == "py_glob":
            source_path = "src/py_a/*.py"
        else:
            source_path = "src/ts_app/main.ts"

        tb_map: dict[str, str | None] = {
            "none": None,
            "py_func": f"tests/test_dyn_{slot}.py::test_case_{slot}",
            "py_param": f"tests/test_dyn_{slot}.py::test_param_{slot}[c1]",
            "ts_file": "tests/dyn.test.ts",
            "missing": f"tests/test_dyn_{slot}.py::test_nonexistent_{slot}",
        }
        tb = tb_map[bind_mode]
        tb_line = f"    test_binding: {tb}\n" if tb else ""
        return (
            "---\n"
            "type: tech/component\n"
            f"id: {doc_id}\n"
            f"title: Dynamic Component {slot} Rev {self._step_seq}\n"
            f"container: {container}\n"
            f"status: {status}\n"
            f"source_path: {source_path}\n"
            "invariants:\n"
            f"  - id: {inv_id}\n"
            f"    rule: Stateful invariant {slot} rev {self._step_seq}.\n"
            f"{tb_line}"
            "---\n\n"
            f"# Dynamic Component {slot}\n\n"
            f"Revision {self._step_seq} referencing `{source_path}`.\n"
        )

    # ------------------------------------------------------------------
    # Rules: Python source files (create / modify / rename / delete)
    # ------------------------------------------------------------------

    @precondition(lambda self: len(self.py_active) < 3)
    @rule(
        idx=st.integers(min_value=0, max_value=2),
        import_beta=st.booleans(),
        export_extra=st.booleans(),
    )
    def create_py_source(self, idx: int, import_beta: bool, export_extra: bool) -> None:
        self._step_seq += 1
        free_slots = [s for s in (0, 1, 2) if s not in self.py_active]
        slot = free_slots[idx % len(free_slots)]
        rel = f"src/py_a/mod_{slot}.py"
        imp = "from src.py_b.beta import compute_beta\n" if import_beta else ""
        ret = f"compute_beta(x) + {self._step_seq}" if import_beta else f"x + {self._step_seq}"
        extra = f"\ndef helper_py_{slot}(y: int) -> int:\n    return y * {self._step_seq}\n" if export_extra else ""
        self._write_regular(rel, f"{imp}def run_py_{slot}(x: int) -> int:\n    return {ret}\n{extra}")
        self.py_active[slot] = rel
        _SYNC_OBSERVED_RULES.add("create_py_source")

    @precondition(lambda self: bool(self.py_active))
    @rule(
        idx=st.integers(min_value=0, max_value=2),
        import_beta=st.booleans(),
        export_extra=st.booleans(),
    )
    def modify_py_source(self, idx: int, import_beta: bool, export_extra: bool) -> None:
        self._step_seq += 1
        active_slots = sorted(self.py_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.py_active[slot]
        imp = "from src.py_b.beta import compute_beta\n" if import_beta else ""
        ret = f"compute_beta(x) + {self._step_seq}" if import_beta else f"x + {self._step_seq}"
        extra = (
            f"\nclass PyWorker{slot}_{self._step_seq}:\n    def work(self) -> int:\n        return {self._step_seq}\n"
            if export_extra
            else ""
        )
        self._write_regular(rel, f"{imp}def run_py_{slot}(x: int) -> int:\n    return {ret}\n{extra}")
        _SYNC_OBSERVED_RULES.add("modify_py_source")

    @precondition(lambda self: any(p.startswith("src/py_a/mod_") for p in self.py_active.values()))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def rename_py_source(self, idx: int) -> None:
        self._step_seq += 1
        renamable = sorted(s for s, p in self.py_active.items() if p.startswith("src/py_a/mod_"))
        slot = renamable[idx % len(renamable)]
        old_rel = self.py_active[slot]
        new_rel = f"src/py_a/ren_{slot}.py"
        src_p = self.repo / old_rel
        dst_p = self.repo / new_rel
        src_p.replace(dst_p)
        self._mtime_clock += 1.0
        os.utime(dst_p, (self._mtime_clock, self._mtime_clock))
        self.py_active[slot] = new_rel
        _SYNC_OBSERVED_RULES.add("rename_py_source")

    @precondition(lambda self: bool(self.py_active))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def delete_py_source(self, idx: int) -> None:
        self._step_seq += 1
        active_slots = sorted(self.py_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.py_active.pop(slot)
        (self.repo / rel).unlink()
        _SYNC_OBSERVED_RULES.add("delete_py_source")

    @rule(import_beta=st.booleans(), add_helper=st.booleans())
    def modify_alpha_py(self, import_beta: bool, add_helper: bool) -> None:
        self._step_seq += 1
        imp = "from src.py_b.beta import compute_beta\n" if import_beta else ""
        ret = f"compute_beta(val) + {self._step_seq}" if import_beta else f"val + {self._step_seq}"
        extra = f"\ndef alpha_extra_{self._step_seq}(z: int) -> int:\n    return z\n" if add_helper else ""
        self._write_regular("src/py_a/alpha.py", f"{imp}def compute_alpha(val: int) -> int:\n    return {ret}\n{extra}")
        _SYNC_OBSERVED_RULES.add("modify_alpha_py")

    # ------------------------------------------------------------------
    # Rules: TypeScript source files (create / modify / rename / delete)
    # ------------------------------------------------------------------

    @precondition(lambda self: len(self.ts_active) < 2)
    @rule(
        idx=st.integers(min_value=0, max_value=1),
        use_alias=st.booleans(),
        export_class=st.booleans(),
    )
    def create_ts_source(self, idx: int, use_alias: bool, export_class: bool) -> None:
        self._step_seq += 1
        free_slots = [s for s in (0, 1) if s not in self.ts_active]
        slot = free_slots[idx % len(free_slots)]
        rel = f"src/ts_app/helper_{slot}.ts"
        imp_src = "@/mod" if use_alias else "../ts_v1/mod"
        cls_block = (
            f"\nexport class HelperSvc{slot} {{\n  run(): number {{ return loadMod() + {self._step_seq}; }}\n}}\n"
            if export_class
            else ""
        )
        self._write_regular(
            rel,
            f'import {{ loadMod }} from "{imp_src}";\n'
            f"export function runHelper{slot}(): number {{\n  return loadMod() + {self._step_seq};\n}}\n"
            f"{cls_block}",
        )
        self.ts_active[slot] = rel
        _SYNC_OBSERVED_RULES.add("create_ts_source")

    @precondition(lambda self: bool(self.ts_active))
    @rule(
        idx=st.integers(min_value=0, max_value=1),
        use_alias=st.booleans(),
        export_class=st.booleans(),
    )
    def modify_ts_source(self, idx: int, use_alias: bool, export_class: bool) -> None:
        self._step_seq += 1
        active_slots = sorted(self.ts_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.ts_active[slot]
        imp_src = "@/mod" if use_alias else "../ts_v2/mod"
        cls_block = f"\nexport const HELPER_REV_{slot} = {self._step_seq};\n" if export_class else ""
        self._write_regular(
            rel,
            f'import {{ loadMod }} from "{imp_src}";\n'
            f"export function runHelper{slot}(): number {{\n  return loadMod() + {self._step_seq};\n}}\n"
            f"{cls_block}",
        )
        _SYNC_OBSERVED_RULES.add("modify_ts_source")

    @precondition(lambda self: any(p.startswith("src/ts_app/helper_") for p in self.ts_active.values()))
    @rule(idx=st.integers(min_value=0, max_value=1))
    def rename_ts_source(self, idx: int) -> None:
        self._step_seq += 1
        renamable = sorted(s for s, p in self.ts_active.items() if p.startswith("src/ts_app/helper_"))
        slot = renamable[idx % len(renamable)]
        old_rel = self.ts_active[slot]
        new_rel = f"src/ts_app/moved_{slot}.ts"
        src_p = self.repo / old_rel
        dst_p = self.repo / new_rel
        src_p.replace(dst_p)
        self._mtime_clock += 1.0
        os.utime(dst_p, (self._mtime_clock, self._mtime_clock))
        self.ts_active[slot] = new_rel
        _SYNC_OBSERVED_RULES.add("rename_ts_source")

    @precondition(lambda self: bool(self.ts_active))
    @rule(idx=st.integers(min_value=0, max_value=1))
    def delete_ts_source(self, idx: int) -> None:
        self._step_seq += 1
        active_slots = sorted(self.ts_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.ts_active.pop(slot)
        (self.repo / rel).unlink()
        _SYNC_OBSERVED_RULES.add("delete_ts_source")

    # ------------------------------------------------------------------
    # Rule: tsconfig.json path aliases
    # ------------------------------------------------------------------

    @rule(idx=st.integers(min_value=0, max_value=3))
    def edit_tsconfig(self, idx: int) -> None:
        self._step_seq += 1
        all_modes = ["v1", "v2", "removed"] + (["symlink_v2"] if os.name != "nt" else [])
        choices = [m for m in all_modes if m != self.tsconfig_mode]
        target_mode = choices[idx % len(choices)]
        ts_cfg = self.repo / "tsconfig.json"
        ts_base = self.repo / "tsconfig.base.json"
        if ts_cfg.is_symlink() or ts_cfg.exists():
            ts_cfg.unlink()
        if target_mode == "v1":
            self._write_regular("tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v1/*"]}}}))
        elif target_mode == "v2":
            self._write_regular("tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v2/*"]}}}))
        elif target_mode == "symlink_v2":
            self._write_regular(
                "tsconfig.base.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/ts_v2/*"]}}})
            )
            ts_cfg.symlink_to(ts_base.name)
        self.tsconfig_mode = target_mode
        _SYNC_OBSERVED_RULES.add("edit_tsconfig")

    # ------------------------------------------------------------------
    # Rules: Living spec .md files (source_path & invariants[].test_binding)
    # ------------------------------------------------------------------

    @precondition(lambda self: len(self.spec_active) < 2)
    @rule(
        idx=st.integers(min_value=0, max_value=1),
        container=st.sampled_from(["CNT-PY-A", "CNT-TS-APP"]),
        target_kind=st.sampled_from(["py_alpha", "py_glob", "ts_main"]),
        bind_mode=st.sampled_from(["none", "py_func", "py_param", "ts_file", "missing"]),
        status=st.sampled_from(["active", "deprecated"]),
        use_alt_id=st.booleans(),
    )
    def create_spec_component(
        self,
        idx: int,
        container: str,
        target_kind: str,
        bind_mode: str,
        status: str,
        use_alt_id: bool,
    ) -> None:
        self._step_seq += 1
        free_slots = [s for s in (0, 1) if s not in self.spec_active]
        slot = free_slots[idx % len(free_slots)]
        rel = f"eidos/architecture/components/cmp-dyn-{slot}.md"
        self._write_regular(
            rel,
            self._render_component_spec(slot, container, target_kind, bind_mode, status, use_alt_id=use_alt_id),
        )
        self.spec_active[slot] = rel
        self.spec_alt_id[slot] = use_alt_id
        _SYNC_OBSERVED_RULES.add("create_spec_component")

    @precondition(lambda self: bool(self.spec_active))
    @rule(
        idx=st.integers(min_value=0, max_value=1),
        container=st.sampled_from(["CNT-PY-A", "CNT-TS-APP"]),
        target_kind=st.sampled_from(["py_alpha", "py_glob", "ts_main"]),
        bind_mode=st.sampled_from(["none", "py_func", "py_param", "ts_file", "missing"]),
        status=st.sampled_from(["active", "deprecated"]),
        use_alt_id=st.booleans(),
    )
    def modify_spec_component(
        self,
        idx: int,
        container: str,
        target_kind: str,
        bind_mode: str,
        status: str,
        use_alt_id: bool,
    ) -> None:
        self._step_seq += 1
        active_slots = sorted(self.spec_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.spec_active[slot]
        self._write_regular(
            rel,
            self._render_component_spec(slot, container, target_kind, bind_mode, status, use_alt_id=use_alt_id),
        )
        self.spec_alt_id[slot] = use_alt_id
        _SYNC_OBSERVED_RULES.add("modify_spec_component")

    @precondition(lambda self: bool(self.spec_active))
    @rule(idx=st.integers(min_value=0, max_value=1))
    def delete_spec_component(self, idx: int) -> None:
        self._step_seq += 1
        active_slots = sorted(self.spec_active)
        slot = active_slots[idx % len(active_slots)]
        rel = self.spec_active.pop(slot)
        self.spec_alt_id.pop(slot, None)
        (self.repo / rel).unlink()
        _SYNC_OBSERVED_RULES.add("delete_spec_component")

    # ------------------------------------------------------------------
    # Rules: Test files with INV-* assertions
    # ------------------------------------------------------------------

    @rule(
        slot=st.integers(min_value=0, max_value=1),
        assert_inv0=st.booleans(),
        assert_inv1=st.booleans(),
        include_param=st.booleans(),
        import_alpha=st.booleans(),
    )
    def edit_py_test(
        self,
        slot: int,
        assert_inv0: bool,
        assert_inv1: bool,
        include_param: bool,
        import_alpha: bool,
    ) -> None:
        self._step_seq += 1
        tags: list[str] = []
        if assert_inv0:
            tags.append(_SYNTH_INV_IDS[0])
        if assert_inv1:
            tags.append(_SYNTH_INV_IDS[1])
        tag_str = " ".join(tags) if tags else "no-inv"
        imports = "import pytest\n" if include_param else ""
        if import_alpha:
            imports += "from src.py_a.alpha import compute_alpha\n"
        call_expr = f"compute_alpha({self._step_seq}) >= 0" if import_alpha else f"{self._step_seq} > 0"
        body = f'{imports}\ndef test_case_{slot}():\n    """{tag_str} rev={self._step_seq}"""\n    assert {call_expr}\n'
        if include_param:
            body += (
                '\n@pytest.mark.parametrize("case", ["c1", "c2"])\n'
                f"def test_param_{slot}(case):\n"
                f'    """{tag_str} rev={self._step_seq}"""\n'
                '    assert case in ("c1", "c2")\n'
            )
        self._write_regular(f"tests/test_dyn_{slot}.py", body)
        self.py_tests_active.add(slot)
        _SYNC_OBSERVED_RULES.add("edit_py_test")

    @precondition(lambda self: bool(self.py_tests_active))
    @rule(idx=st.integers(min_value=0, max_value=1))
    def delete_py_test(self, idx: int) -> None:
        self._step_seq += 1
        active_slots = sorted(self.py_tests_active)
        slot = active_slots[idx % len(active_slots)]
        self.py_tests_active.remove(slot)
        (self.repo / f"tests/test_dyn_{slot}.py").unlink()
        _SYNC_OBSERVED_RULES.add("delete_py_test")

    @rule(inv_choice=st.sampled_from(["none", "inv0", "inv1"]))
    def edit_ts_test(self, inv_choice: str) -> None:
        self._step_seq += 1
        tag = ""
        if inv_choice == "inv0":
            tag = f"// {_SYNTH_INV_IDS[0]}\n"
        elif inv_choice == "inv1":
            tag = f"// {_SYNTH_INV_IDS[1]}\n"
        self._write_regular(
            "tests/dyn.test.ts",
            f'{tag}import {{ out }} from "../src/ts_app/main";\n'
            f'test("dyn_{self._step_seq}", () => {{ expect(out).toBeDefined(); }});\n',
        )
        self.ts_test_present = True
        _SYNC_OBSERVED_RULES.add("edit_ts_test")

    @precondition(lambda self: self.ts_test_present)
    @rule()
    def delete_ts_test(self) -> None:
        self._step_seq += 1
        (self.repo / "tests/dyn.test.ts").unlink()
        self.ts_test_present = False
        _SYNC_OBSERVED_RULES.add("delete_ts_test")

    # ------------------------------------------------------------------
    # Rules: POSIX contained symlink (equal-mtime retargeting & delete)
    # ------------------------------------------------------------------

    @precondition(lambda self: os.name != "nt")
    @rule()
    def create_or_retarget_symlink(self) -> None:
        self._step_seq += 1
        target_a = self.repo / "other" / "sym_a.py"
        target_b = self.repo / "other" / "sym_b.py"
        if not target_a.exists():
            target_a.parent.mkdir(parents=True, exist_ok=True)
            target_a.write_text("def sym_target_a() -> int:\n    return 1\n", encoding="utf-8", newline="\n")
            os.utime(target_a, (_FIXED_SYMLINK_MTIME, _FIXED_SYMLINK_MTIME))
        if not target_b.exists():
            target_b.parent.mkdir(parents=True, exist_ok=True)
            target_b.write_text("def sym_target_b() -> int:\n    return 2\n", encoding="utf-8", newline="\n")
            os.utime(target_b, (_FIXED_SYMLINK_MTIME, _FIXED_SYMLINK_MTIME))

        link_src = self.repo / "src" / "py_a" / "sym_link.py"
        next_target = "b" if self.symlink_target == "a" else "a"
        if link_src.is_symlink() or link_src.exists():
            link_src.unlink()
        link_src.symlink_to(Path("..") / ".." / "other" / f"sym_{next_target}.py")
        self.symlink_target = next_target
        _SYNC_OBSERVED_RULES.add("create_or_retarget_symlink")

    @precondition(lambda self: os.name != "nt" and self.symlink_target is not None)
    @rule()
    def delete_symlink(self) -> None:
        self._step_seq += 1
        link_src = self.repo / "src" / "py_a" / "sym_link.py"
        if link_src.is_symlink() or link_src.exists():
            link_src.unlink()
        self.symlink_target = None
        _SYNC_OBSERVED_RULES.add("delete_symlink")

    # ------------------------------------------------------------------
    # Invariant: incremental sync() == fresh sync(force=True) oracle
    # ------------------------------------------------------------------

    @invariant()
    def incremental_matches_fresh_force_oracle(self) -> None:
        self.idx_inc.sync()
        assert self.idx_inc.is_dirty() == (False, [], []), "Incremental index remained dirty immediately after sync()"
        inc_snap = _snapshot_sync_tables(self.idx_inc._get_connection())

        # Clear preserved content-addressed cache tables so force=True runs a 100% cold oracle rebuild
        force_conn = self.idx_force._get_connection()
        force_conn.execute("DELETE FROM spec_validation_cache;")
        force_conn.execute("DELETE FROM test_binding_cache;")
        force_conn.commit()
        self.idx_force.sync(force=True)
        assert self.idx_force.is_dirty() == (False, [], [])
        force_snap = _snapshot_sync_tables(self.idx_force._get_connection())

        for table_name in (
            "entities",
            "edges",
            "code_symbols",
            "code_couplings",
            "symbol_mappings",
            "symbol_references",
            "indexed_files",
            "test_binding_cache",
            "specs_fts",
            "file_tokens_fts",
            "active_entities",
            "active_invariants",
        ):
            assert inc_snap[table_name] == force_snap[table_name], (
                f"Table '{table_name}' diverged between incremental sync() and fresh sync(force=True) "
                f"(step={self._step_seq}):\n"
                f"  only_in_inc={inc_snap[table_name] - force_snap[table_name]}\n"
                f"  only_in_force={force_snap[table_name] - inc_snap[table_name]}"
            )

    def teardown(self) -> None:
        self.idx_force.close()
        self.idx_inc.close()
        _purge_spec_mem_cache_under(self.work_base)
        self._tmpdir.cleanup()


def _enable_disposable_sqlite_nosync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Disable fsync waits on disposable PBT SQLite databases without altering cache semantics."""
    real_open = _storage_facade.open_validated_cache_connection

    def _fast_open_validated(db: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real_open(db, **kwargs)
        if not kwargs.get("read_only", False) and kwargs.get("allow_ddl", True):
            with contextlib.suppress(sqlite3.Error):
                conn.execute("PRAGMA synchronous = OFF;")
        return conn

    monkeypatch.setattr(_storage_facade, "open_validated_cache_connection", _fast_open_validated)
    monkeypatch.setattr(_graph_index_mod, "open_validated_cache_connection", _fast_open_validated)


def test_pbt_incremental_sync_state_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tier 1 stateful PBT: Git-free incremental ArchitecturalIndex.sync() matches fresh sync(force=True)."""
    _enable_disposable_sqlite_nosync(monkeypatch)
    _SYNC_OBSERVED_RULES.clear()
    run_state_machine_as_test(IncrementalSyncStateMachine, settings=_SYNC_SETTINGS)
    required = {
        "create_py_source",
        "modify_py_source",
        "rename_py_source",
        "delete_py_source",
        "create_ts_source",
        "modify_ts_source",
        "rename_ts_source",
        "delete_ts_source",
        "edit_tsconfig",
        "create_spec_component",
        "modify_spec_component",
        "delete_spec_component",
        "edit_py_test",
        "delete_py_test",
        "edit_ts_test",
        "delete_ts_test",
    }
    if os.name != "nt":
        required.update({"create_or_retarget_symlink", "delete_symlink"})
    assert required.issubset(_SYNC_OBSERVED_RULES), (
        f"Non-vacuity check failed; rules never exercised: {required - _SYNC_OBSERVED_RULES}"
    )


# =============================================================================
# Tier 1 #2: Multi-Tier Storage Caches Stateful Machine
# =============================================================================

_SPEC_VAL_KEYS = ("eidos/system.md", "eidos/domains/a.md", "eidos/domains/b.md", "eidos/arch/c.md")
_TEST_BIND_KEYS = ("tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "tests/app.test.ts")
_PUB_SURF_KEYS = ("src/a.py", "src/b.py", "src/c.ts", "src/d.go")
_MEM_FRESH_KEYS = ("MEM-2026-001", "MEM-2026-002", "MEM-2026-003", "MEM-2026-004")
_MERMAID_KEYS = ("diag_sha_0", "diag_sha_1", "diag_sha_2", "diag_sha_3")
_EXTRACTOR_VERS = ("ext-v1", "ext-v2", "ext-v3")
_ENGINE_VERS = ("mmd-v1", "mmd-v2", "mmd-v3")


@dataclass
class _DiskSpecRecord:
    path: Path
    res_path: Path
    raw_bytes: bytes
    mtime_ns: int
    st_size: int
    sha256: str
    doc_id: str
    title: str | None
    tags: list[str]
    is_empty: bool


@dataclass
class _MemCacheExpectation:
    mtime_ns: int
    st_size: int
    sha256: str
    doc_id: str
    doc_type: str
    title: str | None
    frontmatter: dict[str, Any]
    body: str
    errors: list[str]


_CACHES_OBSERVED_SIGNALS: set[str] = set()


@_MEM_CACHE_SETTINGS
class ParsedSpecMemCacheStateMachine(RuleBasedStateMachine):
    """Stateful model testing ``_PARSED_SPEC_MEM_CACHE`` and ``get_cached_spec_document`` in ``storage_caches.py``."""

    def __init__(self) -> None:
        super().__init__()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="eidos_pbt_mem_cache_")
        self.work_base = Path(self._tmpdir.name).resolve()
        self.spec_dir = self.work_base / "specs"
        self.spec_dir.mkdir(parents=True, exist_ok=True)

        self._seq = 0
        self._mtime_ns_clock = 1_760_000_000_000_000_000

        # In-memory SpecDocument cache model
        self.disk_specs: dict[int, _DiskSpecRecord] = {}
        self.mem_model: dict[Path, _MemCacheExpectation] = {}

        # Seed slot 0 with a non-empty cached spec so edit/mutate/hydrate/delete rules are eligible from step 1
        self.spec_write_new_mtime(slot=0, tag="tag1")

    def _build_fixed_width_spec(self, slot: int, rev_token: str, tag: str) -> tuple[bytes, str, str, list[str], str]:
        """Build a spec Markdown document whose byte length is invariant across 6-char ``rev_token`` swaps."""
        doc_id = f"DOM-C{slot}"
        title = f"Cache Domain {slot} {rev_token}"
        body = f"# {title}\n\nBody token {rev_token} tag {tag}.\n"
        text = (
            "---\n"
            "type: product/domain\n"
            f"id: {doc_id}\n"
            f"title: {title}\n"
            "status: active\n"
            "classification: core\n"
            "tags:\n"
            f"  - {tag}\n"
            "---\n\n"
            f"{body}"
        )
        return text.encode("utf-8"), doc_id, title, [tag], body

    def _next_mtime_ns(self) -> int:
        self._mtime_ns_clock += 1_000_000_000
        return self._mtime_ns_clock

    # ------------------------------------------------------------------
    # Rules: _PARSED_SPEC_MEM_CACHE / get_cached_spec_document
    # ------------------------------------------------------------------

    @rule(
        slot=st.integers(min_value=0, max_value=2),
        tag=st.sampled_from(["tag1", "tag2", "tag3"]),
    )
    def spec_write_new_mtime(self, slot: int, tag: str) -> None:
        self._seq += 1
        fp = self.spec_dir / f"spec_{slot}.md"
        mtime_ns = self._next_mtime_ns()
        rev_tok = f"V{self._seq:05d}"
        raw, doc_id, title, tags, _body = self._build_fixed_width_spec(slot, rev_tok, tag)
        fp.write_bytes(raw)
        os.utime(fp, ns=(mtime_ns, mtime_ns))
        st_res = fp.stat()
        sha = hashlib.sha256(raw).hexdigest()
        res_fp = fp.resolve()
        self.disk_specs[slot] = _DiskSpecRecord(
            path=fp,
            res_path=res_fp,
            raw_bytes=raw,
            mtime_ns=st_res.st_mtime_ns,
            st_size=st_res.st_size,
            sha256=sha,
            doc_id=doc_id,
            title=title,
            tags=list(tags),
            is_empty=False,
        )
        doc, got_sha, got_mtime = get_cached_spec_document(fp)
        assert doc is not None
        assert got_sha == sha
        assert got_mtime == st_res.st_mtime_ns
        assert doc.doc_id == doc_id
        assert doc.title == title
        self.mem_model[res_fp] = _MemCacheExpectation(
            mtime_ns=st_res.st_mtime_ns,
            st_size=st_res.st_size,
            sha256=sha,
            doc_id=doc.doc_id,
            doc_type=doc.doc_type,
            title=doc.title,
            frontmatter=copy.deepcopy(doc.frontmatter),
            body=doc.body,
            errors=list(doc.errors),
        )
        _CACHES_OBSERVED_SIGNALS.add("spec_write_nonempty")

    @rule(slot=st.integers(min_value=0, max_value=2))
    def spec_write_empty_mtime(self, slot: int) -> None:
        self._seq += 1
        fp = self.spec_dir / f"spec_{slot}.md"
        mtime_ns = self._next_mtime_ns()
        raw = b""
        fp.write_bytes(raw)
        os.utime(fp, ns=(mtime_ns, mtime_ns))
        st_res = fp.stat()
        sha = hashlib.sha256(raw).hexdigest()
        res_fp = fp.resolve()
        self.disk_specs[slot] = _DiskSpecRecord(
            path=fp,
            res_path=res_fp,
            raw_bytes=raw,
            mtime_ns=st_res.st_mtime_ns,
            st_size=st_res.st_size,
            sha256=sha,
            doc_id=fp.stem,
            title=None,
            tags=[],
            is_empty=True,
        )
        doc, got_sha, got_mtime = get_cached_spec_document(fp)
        assert doc is not None
        assert got_sha == sha
        assert got_mtime == st_res.st_mtime_ns
        assert doc.doc_type == "unknown"
        assert doc.doc_id == fp.stem
        assert doc.errors == ["Missing YAML frontmatter block (delimited by '---')"]
        self.mem_model[res_fp] = _MemCacheExpectation(
            mtime_ns=st_res.st_mtime_ns,
            st_size=0,
            sha256=sha,
            doc_id=fp.stem,
            doc_type="unknown",
            title=None,
            frontmatter={},
            body="",
            errors=list(doc.errors),
        )
        _CACHES_OBSERVED_SIGNALS.add("spec_write_empty")

    def _rewrite_same_mtime_same_size(self, idx: int) -> tuple[_DiskSpecRecord, int, int, bytes, str, str]:
        """Rewrite a non-empty spec preserving exact ``mtime_ns`` and ``st_size``."""
        self._seq += 1
        non_empty_slots = sorted(s for s, rec in self.disk_specs.items() if not rec.is_empty)
        slot = non_empty_slots[idx % len(non_empty_slots)]
        rec = self.disk_specs[slot]
        old_mtime_ns = rec.mtime_ns
        old_size = rec.st_size
        tag = rec.tags[0] if rec.tags else "tag1"
        rev_tok = f"E{self._seq:05d}"
        new_raw, doc_id, new_title, new_tags, _body = self._build_fixed_width_spec(slot, rev_tok, tag)
        assert len(new_raw) == old_size
        new_sha = hashlib.sha256(new_raw).hexdigest()
        assert new_sha != rec.sha256

        rec.path.write_bytes(new_raw)
        os.utime(rec.path, ns=(old_mtime_ns, old_mtime_ns))
        st_after = rec.path.stat()
        assert st_after.st_mtime_ns == old_mtime_ns
        assert st_after.st_size == old_size

        updated = _DiskSpecRecord(
            path=rec.path,
            res_path=rec.res_path,
            raw_bytes=new_raw,
            mtime_ns=old_mtime_ns,
            st_size=old_size,
            sha256=new_sha,
            doc_id=doc_id,
            title=new_title,
            tags=list(new_tags),
            is_empty=False,
        )
        self.disk_specs[slot] = updated
        return updated, old_mtime_ns, old_size, new_raw, new_sha, new_title

    @precondition(lambda self: any(not s.is_empty for s in self.disk_specs.values()))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_same_mtime_fast_hit(self, idx: int) -> None:
        """Edit preserving ``(mtime_ns, st_size)`` hits ``_PARSED_SPEC_MEM_CACHE`` fast-path without ``raw_bytes``."""
        rec, old_mtime_ns, _old_size, _new_raw, _new_sha, _new_title = self._rewrite_same_mtime_same_size(idx)
        expected = self.mem_model[rec.res_path]
        doc, got_sha, got_mtime = get_cached_spec_document(rec.path)
        assert doc is not None
        assert got_sha == expected.sha256
        assert got_mtime == old_mtime_ns
        assert doc.title == expected.title
        _CACHES_OBSERVED_SIGNALS.add("spec_same_mtime_fast_hit")

    @precondition(lambda self: any(not s.is_empty for s in self.disk_specs.values()))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_same_mtime_sha_invalidate(self, idx: int) -> None:
        """Supplying ``raw_bytes`` bypasses ``(mtime_ns, st_size)`` fast-path and invalidates via SHA-256."""
        rec, old_mtime_ns, old_size, new_raw, new_sha, new_title = self._rewrite_same_mtime_same_size(idx)
        doc, got_sha, got_mtime = get_cached_spec_document(rec.path, raw_bytes=new_raw)
        assert doc is not None
        assert got_sha == new_sha
        assert got_mtime == old_mtime_ns
        assert doc.title == new_title
        self.mem_model[rec.res_path] = _MemCacheExpectation(
            mtime_ns=old_mtime_ns,
            st_size=old_size,
            sha256=new_sha,
            doc_id=doc.doc_id,
            doc_type=doc.doc_type,
            title=doc.title,
            frontmatter=copy.deepcopy(doc.frontmatter),
            body=doc.body,
            errors=list(doc.errors),
        )
        _CACHES_OBSERVED_SIGNALS.add("spec_same_mtime_sha_invalidate")

    @precondition(lambda self: bool(self.disk_specs))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_bump_mtime_only(self, idx: int) -> None:
        """Bump file mtime_ns without rewriting bytes: verifies SHA-256 hit or delayed disk refresh."""
        slots = sorted(self.disk_specs)
        slot = slots[idx % len(slots)]
        rec = self.disk_specs[slot]
        new_mtime_ns = self._next_mtime_ns()
        os.utime(rec.path, ns=(new_mtime_ns, new_mtime_ns))
        st_after = rec.path.stat()
        rec.mtime_ns = st_after.st_mtime_ns

        doc, got_sha, got_mtime = get_cached_spec_document(rec.path)
        assert doc is not None
        assert got_sha == rec.sha256
        assert got_mtime == st_after.st_mtime_ns
        assert doc.title == rec.title
        self.mem_model[rec.res_path] = _MemCacheExpectation(
            mtime_ns=st_after.st_mtime_ns,
            st_size=rec.st_size,
            sha256=rec.sha256,
            doc_id=doc.doc_id,
            doc_type=doc.doc_type,
            title=doc.title,
            frontmatter=copy.deepcopy(doc.frontmatter),
            body=doc.body,
            errors=list(doc.errors),
        )
        _CACHES_OBSERVED_SIGNALS.add("spec_bump_mtime")

    @precondition(lambda self: bool(self.disk_specs))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_mutate_returned_document(self, idx: int) -> None:
        """Mutate every mutable field on a returned SpecDocument to prove clone_spec_document isolation."""
        slots = sorted(self.disk_specs)
        slot = slots[idx % len(slots)]
        rec = self.disk_specs[slot]
        expected = self.mem_model[rec.res_path]

        doc, sha, mtime_ns = get_cached_spec_document(rec.path)
        assert doc is not None
        assert sha == expected.sha256
        assert mtime_ns == expected.mtime_ns

        doc.title = "POISONED-TITLE"
        doc.doc_id = "POISONED-ID"
        doc.frontmatter["title"] = "POISONED-FM"
        doc.frontmatter["injected_key"] = {"nested": ["boom"]}
        if isinstance(doc.frontmatter.get("tags"), list):
            doc.frontmatter["tags"].append("POISON-TAG")
        doc.errors.append("POISON-ERROR")

        doc2, sha2, mtime_ns2 = get_cached_spec_document(rec.path)
        assert doc2 is not None
        assert doc2 is not doc
        assert sha2 == expected.sha256
        assert mtime_ns2 == expected.mtime_ns
        assert doc2.title == expected.title
        assert doc2.doc_id == expected.doc_id
        assert doc2.frontmatter == expected.frontmatter
        assert doc2.errors == expected.errors
        _CACHES_OBSERVED_SIGNALS.add("spec_clone_isolation")

    def _hydrate_from_cached_row(self, idx: int, *, match_by_mtime: bool) -> None:
        """Evict mem cache and hydrate via SQLite ``cached_row`` (mtime+size fast-path or SHA-256 fallback)."""
        non_empty_slots = sorted(s for s, rec in self.disk_specs.items() if not rec.is_empty)
        slot = non_empty_slots[idx % len(non_empty_slots)]
        rec = self.disk_specs[slot]

        _PARSED_SPEC_MEM_CACHE.pop(rec.res_path, None)
        fresh_doc, fresh_sha, _ = get_cached_spec_document(rec.path, raw_bytes=rec.raw_bytes)
        assert fresh_doc is not None
        assert fresh_sha == rec.sha256
        _PARSED_SPEC_MEM_CACHE.pop(rec.res_path, None)

        row_payload = orjson.dumps(
            {
                "st_size": rec.st_size,
                "frontmatter": fresh_doc.frontmatter,
                "body": fresh_doc.body,
                "doc_type": fresh_doc.doc_type,
                "doc_id": fresh_doc.doc_id,
                "schema_ref": fresh_doc.schema_ref,
                "title": fresh_doc.title,
                "parse_errors": fresh_doc.errors,
            }
        ).decode("utf-8")
        cached_row = {
            "mtime_ns": rec.mtime_ns if match_by_mtime else rec.mtime_ns - 1,
            "sha256": rec.sha256,
            "doc_json": row_payload,
        }
        doc, got_sha, got_mtime = get_cached_spec_document(rec.path, cached_row=cached_row)
        assert doc is not None
        assert got_sha == rec.sha256
        assert got_mtime == rec.mtime_ns
        assert doc.title == rec.title
        assert doc.frontmatter == fresh_doc.frontmatter
        # Mutate returned hydrated doc to prove isolation
        doc.frontmatter["hydrated_poison"] = True
        doc.errors.append("HYDRATED-POISON")

        self.mem_model[rec.res_path] = _MemCacheExpectation(
            mtime_ns=rec.mtime_ns,
            st_size=rec.st_size,
            sha256=rec.sha256,
            doc_id=fresh_doc.doc_id,
            doc_type=fresh_doc.doc_type,
            title=fresh_doc.title,
            frontmatter=copy.deepcopy(fresh_doc.frontmatter),
            body=fresh_doc.body,
            errors=list(fresh_doc.errors),
        )
        _CACHES_OBSERVED_SIGNALS.add("spec_hydrate_mtime" if match_by_mtime else "spec_hydrate_sha")

    @precondition(lambda self: any(not s.is_empty for s in self.disk_specs.values()))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_hydrate_from_cached_row_mtime(self, idx: int) -> None:
        """Evict mem cache and hydrate via SQLite ``cached_row`` mtime+size fast-path."""
        self._hydrate_from_cached_row(idx, match_by_mtime=True)

    @precondition(lambda self: any(not s.is_empty for s in self.disk_specs.values()))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_hydrate_from_cached_row_sha(self, idx: int) -> None:
        """Evict mem cache and hydrate via SQLite ``cached_row`` SHA-256 fallback path."""
        self._hydrate_from_cached_row(idx, match_by_mtime=False)

    @precondition(lambda self: bool(self.disk_specs))
    @rule(idx=st.integers(min_value=0, max_value=2))
    def spec_delete_file(self, idx: int) -> None:
        """Delete a cached spec file on disk and verify get_cached_spec_document returns (None, '', 0)."""
        slots = sorted(self.disk_specs)
        slot = slots[idx % len(slots)]
        rec = self.disk_specs.pop(slot)
        self.mem_model.pop(rec.res_path, None)
        rec.path.unlink()
        doc, sha, mtime_ns = get_cached_spec_document(rec.path)
        assert (doc, sha, mtime_ns) == (None, "", 0)
        _CACHES_OBSERVED_SIGNALS.add("spec_delete_file")

    @invariant()
    def mem_cache_matches_model(self) -> None:
        for rec in self.disk_specs.values():
            expected_mem = self.mem_model[rec.res_path]
            cached_entry = _PARSED_SPEC_MEM_CACHE.get(rec.res_path)
            assert cached_entry is not None
            doc, got_sha, got_mtime = get_cached_spec_document(rec.path)
            assert doc is not None
            assert doc is not cached_entry[3]
            assert got_sha == expected_mem.sha256
            assert got_mtime == expected_mem.mtime_ns
            assert doc.doc_id == expected_mem.doc_id
            assert doc.doc_type == expected_mem.doc_type
            assert doc.title == expected_mem.title
            assert doc.frontmatter == expected_mem.frontmatter
            assert doc.body == expected_mem.body
            assert doc.errors == expected_mem.errors

    def teardown(self) -> None:
        _purge_spec_mem_cache_under(self.work_base)
        self._tmpdir.cleanup()


@_CACHES_SETTINGS
class StorageCachesStateMachine(RuleBasedStateMachine):
    """Stateful model testing all 5 SQLite cache pairs in ``storage_caches.py`` against pure Python dict oracles."""

    def __init__(self) -> None:
        super().__init__()
        self._tmpdir = tempfile.TemporaryDirectory(prefix="eidos_pbt_caches_")
        self.work_base = Path(self._tmpdir.name).resolve()
        self.db_path = self.work_base / "cache.db"

        # Initialize SQLite cache schema on disk and verify connection is cleanly closed
        init_conn = open_cache_connection(self.db_path)
        init_conn.execute("PRAGMA synchronous = OFF;")
        init_conn.close()

        self._seq = 0

        # Pure Python dict oracles for all 5 SQLite cache pairs
        self.spec_val_model: dict[str, tuple[int, str, str, str]] = {}
        self.test_bind_model: dict[str, tuple[int, str, str, str]] = {}
        self.test_bind_saved_nonempty: bool = False
        self.pub_surf_model: dict[str, tuple[int, int, str, str, str]] = {}
        self.active_extractor_ver: str = _EXTRACTOR_VERS[0]
        self.seen_extractor_vers: set[str] = {_EXTRACTOR_VERS[0]}
        self.mem_fresh_model: dict[str, tuple[str, str, str, str, str]] = {}
        self.mermaid_model: dict[str, tuple[str, bool, str]] = {}
        self.active_engine_ver: str = _ENGINE_VERS[0]
        self.seen_engine_vers: set[str] = {_ENGINE_VERS[0]}

    # ------------------------------------------------------------------
    # Rules: SQLite Cache Pair #1 — spec_validation_cache
    # ------------------------------------------------------------------

    @rule(
        upserts=st.lists(
            st.tuples(
                st.sampled_from(_SPEC_VAL_KEYS),
                st.integers(min_value=1, max_value=10_000),
                st.sampled_from(["sha_a", "sha_b", "sha_c"]),
                st.sampled_from(["sch_1", "sch_2"]),
            ),
            min_size=0,
            max_size=4,
        ),
        deleted_keys=st.lists(st.sampled_from(_SPEC_VAL_KEYS), min_size=0, max_size=4),
        include_overlap=st.booleans(),
    )
    def save_spec_validation_step(
        self,
        upserts: list[tuple[str, int, str, str]],
        deleted_keys: list[str],
        include_overlap: bool,
    ) -> None:
        self._seq += 1
        rows = [
            (k, mtime, sha, sch, json.dumps({"seq": self._seq, "idx": i, "k": k}))
            for i, (k, mtime, sha, sch) in enumerate(upserts)
        ]
        effective_deleted = list(deleted_keys)
        if include_overlap and rows and rows[0][0] not in effective_deleted:
            effective_deleted.append(rows[0][0])
        save_spec_validation_cache(self.db_path, rows, deleted_keys=effective_deleted)
        if not rows and not effective_deleted:
            return
        if set(effective_deleted) & {r[0] for r in rows}:
            _CACHES_OBSERVED_SIGNALS.add("overlap_spec_validation")
        for k in effective_deleted:
            self.spec_val_model.pop(k, None)
        for k, mtime, sha, sch, doc_json in rows:
            self.spec_val_model[k] = (mtime, sha, sch, doc_json)
        _CACHES_OBSERVED_SIGNALS.add("save_spec_validation")

    # ------------------------------------------------------------------
    # Rules: SQLite Cache Pair #2 — test_binding_cache
    # ------------------------------------------------------------------

    @rule(
        upserts=st.lists(
            st.tuples(
                st.sampled_from(_TEST_BIND_KEYS),
                st.integers(min_value=1, max_value=10_000),
                st.sampled_from(["tsha_1", "tsha_2", "tsha_3"]),
            ),
            min_size=0,
            max_size=4,
        ),
        deleted_keys=st.lists(st.sampled_from(_TEST_BIND_KEYS), min_size=0, max_size=4),
        include_overlap=st.booleans(),
    )
    def save_test_binding_step(
        self,
        upserts: list[tuple[str, int, str]],
        deleted_keys: list[str],
        include_overlap: bool,
    ) -> None:
        self._seq += 1
        rows = [
            (
                k,
                mtime,
                sha,
                json.dumps({f"test_fn_{i}": [f"tok_{self._seq}"]}),
                json.dumps([f"tok_{self._seq}", sha]),
            )
            for i, (k, mtime, sha) in enumerate(upserts)
        ]
        effective_deleted = list(deleted_keys)
        if include_overlap and rows and rows[0][0] not in effective_deleted:
            effective_deleted.append(rows[0][0])
        save_test_binding_cache(self.db_path, rows, deleted_keys=effective_deleted)
        if not rows and not effective_deleted:
            return
        self.test_bind_saved_nonempty = True
        if set(effective_deleted) & {r[0] for r in rows}:
            _CACHES_OBSERVED_SIGNALS.add("overlap_test_binding")
        for k in effective_deleted:
            self.test_bind_model.pop(k, None)
        for k, mtime, sha, fn_json, tok_json in rows:
            self.test_bind_model[k] = (mtime, sha, fn_json, tok_json)
        _CACHES_OBSERVED_SIGNALS.add("save_test_binding")

    # ------------------------------------------------------------------
    # Rules: SQLite Cache Pair #3 — public_surface_cache + extractor_version bump
    # ------------------------------------------------------------------

    @rule(
        upserts=st.lists(
            st.tuples(
                st.sampled_from(_PUB_SURF_KEYS),
                st.integers(min_value=1, max_value=10_000),
                st.integers(min_value=0, max_value=4096),
                st.booleans(),
            ),
            min_size=0,
            max_size=4,
        ),
        deleted_keys=st.lists(st.sampled_from(_PUB_SURF_KEYS), min_size=0, max_size=4),
        include_overlap=st.booleans(),
    )
    def save_public_surface_step(
        self,
        upserts: list[tuple[str, int, int, bool]],
        deleted_keys: list[str],
        include_overlap: bool,
    ) -> None:
        self._seq += 1
        rows: list[tuple[str, int, int, str, str] | tuple[str, int, int, str, str, str]] = []
        for i, (k, mtime, size, use_active) in enumerate(upserts):
            ver = self.active_extractor_ver if use_active else _EXTRACTOR_VERS[(self._seq + i) % len(_EXTRACTOR_VERS)]
            self.seen_extractor_vers.add(ver)
            payload = json.dumps([f"sym_{self._seq}_{i}"])
            if (self._seq + i) % 2 == 0:
                rows.append((k, mtime, size, ver, payload, f"sha_{self._seq}_{i}"))
            else:
                rows.append((k, mtime, size, ver, payload))
        effective_deleted = list(deleted_keys)
        if include_overlap and rows and rows[0][0] not in effective_deleted:
            effective_deleted.append(rows[0][0])
        save_public_surface_cache(self.db_path, rows, deleted_keys=effective_deleted)
        if not rows and not effective_deleted:
            return
        if set(effective_deleted) & {r[0] for r in rows}:
            _CACHES_OBSERVED_SIGNALS.add("overlap_public_surface")
        for k in effective_deleted:
            self.pub_surf_model.pop(k, None)
        for row in rows:
            sha = row[5] if len(row) >= 6 else ""
            self.pub_surf_model[row[0]] = (row[1], row[2], row[3], row[4], sha)
        _CACHES_OBSERVED_SIGNALS.add("save_public_surface")

    @rule(idx=st.integers(min_value=0, max_value=1))
    def bump_public_surface_extractor_version(self, idx: int) -> None:
        others = [v for v in _EXTRACTOR_VERS if v != self.active_extractor_ver]
        self.active_extractor_ver = others[idx % len(others)]
        self.seen_extractor_vers.add(self.active_extractor_ver)
        _CACHES_OBSERVED_SIGNALS.add("bump_extractor_version")

    # ------------------------------------------------------------------
    # Rules: SQLite Cache Pair #4 — memory_freshness_cache
    # ------------------------------------------------------------------

    @rule(
        upserts=st.lists(
            st.tuples(
                st.sampled_from(_MEM_FRESH_KEYS),
                st.sampled_from(["head_a", "head_b"]),
                st.sampled_from(["msha_1", "msha_2"]),
                st.sampled_from(["fresh", "stale", "expired", "unverifiable"]),
            ),
            min_size=0,
            max_size=4,
        ),
        deleted_keys=st.lists(st.sampled_from(_MEM_FRESH_KEYS), min_size=0, max_size=4),
        include_overlap=st.booleans(),
    )
    def save_memory_freshness_step(
        self,
        upserts: list[tuple[str, str, str, str]],
        deleted_keys: list[str],
        include_overlap: bool,
    ) -> None:
        self._seq += 1
        rows = [
            (mid, head, msha, freshness, f"reason_{self._seq}_{i}", f"2026-12-{(self._seq % 28) + 1:02d}")
            for i, (mid, head, msha, freshness) in enumerate(upserts)
        ]
        effective_deleted = list(deleted_keys)
        if include_overlap and rows and rows[0][0] not in effective_deleted:
            effective_deleted.append(rows[0][0])
        save_memory_freshness_cache(self.db_path, rows, deleted_keys=effective_deleted)
        if not rows and not effective_deleted:
            return
        if set(effective_deleted) & {r[0] for r in rows}:
            _CACHES_OBSERVED_SIGNALS.add("overlap_memory_freshness")
        for mid in effective_deleted:
            self.mem_fresh_model.pop(mid, None)
        for mid, head, msha, freshness, reason, checked_at in rows:
            self.mem_fresh_model[mid] = (head, msha, freshness, reason, checked_at)
        _CACHES_OBSERVED_SIGNALS.add("save_memory_freshness")

    # ------------------------------------------------------------------
    # Rules: SQLite Cache Pair #5 — mermaid_validation_cache + engine_version bump
    # ------------------------------------------------------------------

    @rule(
        rows_spec=st.lists(
            st.tuples(
                st.sampled_from(_MERMAID_KEYS),
                st.booleans(),
                st.sampled_from([0, 1, 2]),
                st.sampled_from(["", "syntax error", "unexpected token"]),
            ),
            min_size=0,
            max_size=4,
        ),
    )
    def save_mermaid_validation_step(
        self,
        rows_spec: list[tuple[str, bool, int, str]],
    ) -> None:
        self._seq += 1
        rows: list[tuple[str, str, int, str]] = []
        for i, (diag_sha, use_active, is_valid_int, err_msg) in enumerate(rows_spec):
            ver = self.active_engine_ver if use_active else _ENGINE_VERS[(self._seq + i) % len(_ENGINE_VERS)]
            self.seen_engine_vers.add(ver)
            rows.append((diag_sha, ver, is_valid_int, err_msg))
        save_mermaid_validation_cache(self.db_path, rows)
        if not rows:
            return
        for diag_sha, ver, is_valid_int, err_msg in rows:
            self.mermaid_model[diag_sha] = (ver, bool(is_valid_int), err_msg)
        _CACHES_OBSERVED_SIGNALS.add("save_mermaid_validation")

    @rule(idx=st.integers(min_value=0, max_value=1))
    def bump_mermaid_engine_version(self, idx: int) -> None:
        others = [v for v in _ENGINE_VERS if v != self.active_engine_ver]
        self.active_engine_ver = others[idx % len(others)]
        self.seen_engine_vers.add(self.active_engine_ver)
        _CACHES_OBSERVED_SIGNALS.add("bump_engine_version")

    # ------------------------------------------------------------------
    # Invariant: SQLite cache loads & in-memory spec cache strictly equal model
    # ------------------------------------------------------------------

    @invariant()
    def all_caches_match_python_dict_oracle(self) -> None:
        # 1. spec_validation_cache
        raw_sv = load_spec_validation_cache(self.db_path)
        got_sv = {
            k: (int(r["mtime_ns"]), str(r["sha256"]), str(r["schema_hash"]), str(r["doc_json"]))
            for k, r in raw_sv.items()
        }
        assert got_sv == self.spec_val_model

        # 2. test_binding_cache (+ metadata version stamp)
        raw_tb = load_test_binding_cache(self.db_path)
        got_tb = {
            k: (int(r["mtime_ns"]), str(r["sha256"]), str(r["functions_json"]), str(r["file_tokens_json"]))
            for k, r in raw_tb.items()
        }
        assert got_tb == self.test_bind_model
        if self.test_bind_saved_nonempty:
            with contextlib.closing(open_validated_cache_connection(self.db_path, read_only=True)) as ro_conn:
                meta_row = ro_conn.execute(
                    "SELECT value FROM metadata WHERE key = 'test_binding_cache_ver';"
                ).fetchone()
                assert meta_row is not None and str(meta_row[0]) == _TEST_BINDING_CACHE_VERSION

        # 3. public_surface_cache (unfiltered + every seen extractor_version)
        assert load_public_surface_cache(self.db_path) == self.pub_surf_model
        for ver in sorted(self.seen_extractor_vers):
            expected_filtered = {k: v for k, v in self.pub_surf_model.items() if v[2] == ver}
            assert load_public_surface_cache(self.db_path, extractor_version=ver) == expected_filtered

        # 4. memory_freshness_cache
        assert load_memory_freshness_cache(self.db_path) == self.mem_fresh_model

        # 5. mermaid_validation_cache (every seen engine_version)
        for ver in sorted(self.seen_engine_vers):
            expected_mmd = {k: (v[1], v[2]) for k, v in self.mermaid_model.items() if v[0] == ver}
            assert load_mermaid_validation_cache(self.db_path, ver) == expected_mmd

    def teardown(self) -> None:
        self._tmpdir.cleanup()


def test_pbt_storage_caches_state_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tier 1 stateful PBT: _PARSED_SPEC_MEM_CACHE and all 5 SQLite caches match pure Python dict oracle."""
    _enable_disposable_sqlite_nosync(monkeypatch)
    _CACHES_OBSERVED_SIGNALS.clear()
    run_state_machine_as_test(ParsedSpecMemCacheStateMachine, settings=_MEM_CACHE_SETTINGS)
    run_state_machine_as_test(StorageCachesStateMachine, settings=_CACHES_SETTINGS)
    required = {
        "spec_write_empty",
        "spec_write_nonempty",
        "spec_same_mtime_fast_hit",
        "spec_same_mtime_sha_invalidate",
        "spec_bump_mtime",
        "spec_clone_isolation",
        "spec_hydrate_mtime",
        "spec_hydrate_sha",
        "spec_delete_file",
        "save_spec_validation",
        "overlap_spec_validation",
        "save_test_binding",
        "overlap_test_binding",
        "save_public_surface",
        "overlap_public_surface",
        "bump_extractor_version",
        "save_memory_freshness",
        "overlap_memory_freshness",
        "save_mermaid_validation",
        "bump_engine_version",
    }
    assert required.issubset(_CACHES_OBSERVED_SIGNALS), (
        f"Non-vacuity check failed; cache signals never exercised: {required - _CACHES_OBSERVED_SIGNALS}"
    )
