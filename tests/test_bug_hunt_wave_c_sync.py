"""Regression tests for Wave C sync, tsconfig, polyglot manifests/imports, and Git co-change hardening (C2, C6-C10, C22)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.sync.cochange import (
    _read_git_shallow_signature,
    get_git_cochange_status,
    is_cochange_dirty,
    sync_git_cochange,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_php_import_files,
    build_module_to_file_map,
    collect_unresolved_js_ts_imports,
    resolve_import_target_file,
    resolve_import_target_files,
)
from eidos.core.index.sync.polyglot_manifests import (
    _check_polyglot_manifests_dirty,
    _discover_package_json_imports,
    _is_external_pkg_import_for_file,
    _lookup_pkg_imports_for_file,
    _resolve_local_php_rel,
    _resolve_nearest_pkg_imports_lazy,
    _resolves_pkg_import_on_disk,
    discover_php_composer_context,
)
from eidos.core.index.sync.spec_edges import index_test_bindings
from eidos.core.index.sync.ts_config import (
    TsConfigContext,
    _extract_pkg_export_target,
    _extract_pkg_export_targets,
    _resolve_nearest_ts_config_lazy,
    _resolves_js_ts_import_on_disk,
    _strip_js_ts_spec_query_hash,
    discover_ts_config_context,
)
from eidos.core.lifecycle.initializer import init_repository


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@eidos.dev", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )


def _write_container(eidos_dir: Path, filename: str, cnt_id: str, title: str, source_path: str | list[str]) -> Path:
    if isinstance(source_path, list):
        sp_block = "source_path:\n" + "".join(f"  - {s}\n" for s in source_path)
    else:
        sp_block = f"source_path: {source_path}\n"
    return _write(
        eidos_dir / "architecture" / "containers" / filename,
        f"---\ntype: tech/container\nid: {cnt_id}\ntitle: {title}\nstatus: active\n"
        f"container_type: service\nruntime: TypeScript\n{sp_block}---\n# Container: {title}\n",
    )


def test_c2_invariant_inherits_parent_spec_status(tmp_path: Path) -> None:
    """C2: _upsert_spec_invariants propagates normalized parent spec status instead of hardcoding 'active'."""
    repo = tmp_path / "c2_repo"
    init_repository(repo, title="C2 Status Repo")
    eidos_dir = repo / "eidos"

    _write(
        eidos_dir / "policies" / "pol-active.md",
        "---\ntype: product/policy\nid: POL-ACTIVE\ntitle: Active Policy\nstatus: active\n"
        "category: governance\nseverity: advisory\ninvariants:\n"
        "  - id: INV-C2-ACTIVE-POL\n"  # eidos:fixture
        "    rule: Active policy rule.\n---\n# Active Policy\n",
    )
    _write(
        eidos_dir / "policies" / "pol-retired.md",
        "---\ntype: product/policy\nid: POL-RETIRED\ntitle: Retired Policy\nstatus: retired\n"
        "category: governance\nseverity: blocking\ninvariants:\n"
        "  - id: INV-C2-RETIRED-POL\n"  # eidos:fixture
        "    rule: Retired policy rule.\n---\n# Retired Policy\n",
    )
    _write(
        eidos_dir / "policies" / "pol-deprecated.md",
        "---\ntype: product/policy\nid: POL-DEPRECATED\ntitle: Deprecated Policy\nstatus: deprecated\n"
        "category: governance\nseverity: blocking\ninvariants:\n"
        "  - id: INV-C2-DEPRECATED-POL\n"  # eidos:fixture
        "    rule: Deprecated policy rule.\n---\n# Deprecated Policy\n",
    )
    _write_container(eidos_dir, "core.md", "CNT-CORE", "Core", "src/**")
    _write(
        eidos_dir / "architecture" / "components" / "cmp-retired.md",
        "---\ntype: tech/component\nid: CMP-RETIRED\ntitle: Retired Component\ncontainer: CNT-CORE\n"
        "status: retired\nsource_path: src/legacy.py\ninvariants:\n"
        "  - id: INV-C2-RETIRED-CMP\n"  # eidos:fixture
        "    rule: Retired component rule.\n---\n# Retired Component\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        rows = dict(
            conn.execute(
                "SELECT id, status FROM entities WHERE type = 'invariant' AND id LIKE 'INV-C2-%';"  # eidos:fixture
            ).fetchall()
        )
        assert rows == {
            "INV-C2-ACTIVE-POL": "active",  # eidos:fixture
            "INV-C2-RETIRED-POL": "retired",  # eidos:fixture
            "INV-C2-DEPRECATED-POL": "deprecated",  # eidos:fixture
            "INV-C2-RETIRED-CMP": "retired",  # eidos:fixture
        }

        # Updating parent spec status from active -> deprecated propagates on incremental sync
        pol_active = eidos_dir / "policies" / "pol-active.md"
        pol_active.write_text(
            pol_active.read_text(encoding="utf-8").replace("status: active", "status: deprecated"), encoding="utf-8"
        )
        idx.sync()
        updated_status = conn.execute(
            "SELECT status FROM entities WHERE id = 'INV-C2-ACTIVE-POL';"  # eidos:fixture
        ).fetchone()[0]
        assert updated_status == "deprecated"
    finally:
        idx.close()


def test_c6_solution_tsconfig_isolates_sibling_reference_baseurl_and_rootdirs(tmp_path: Path) -> None:
    """INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION (C6): Solution-style tsconfig.json isolates each referenced config's baseUrl and rootDirs independently."""
    repo = tmp_path / "c6_repo"
    init_repository(repo, title="C6 Solution Repo")
    eidos_dir = repo / "eidos"

    _write_container(eidos_dir, "app.md", "CNT-APP", "App", "src/app.ts")
    _write_container(eidos_dir, "util.md", "CNT-UTIL", "Util", "src/util.ts")
    _write_container(eidos_dir, "scripts.md", "CNT-SCRIPTS", "Scripts", "scripts/**")

    _write(
        repo / "tsconfig.json",
        json.dumps(
            {
                "files": [],
                "references": [
                    {"path": "./tsconfig.app.json"},
                    {"path": "./tsconfig.node.json"},
                ],
            }
        ),
    )
    _write(
        repo / "tsconfig.app.json",
        json.dumps(
            {
                "compilerOptions": {
                    "paths": {"@/*": ["./src/*"]},
                    "rootDirs": ["./src", "./generated"],
                }
            }
        ),
    )
    _write(
        repo / "tsconfig.node.json",
        json.dumps(
            {
                "compilerOptions": {
                    "baseUrl": "./scripts",
                    "paths": {"@node/*": ["tools/*"]},
                    "rootDirs": ["./scripts", "./scripts_gen"],
                }
            }
        ),
    )

    _write(repo / "src" / "app.ts", 'import { u } from "@/util";\nexport const x = u;\n')
    _write(repo / "src" / "util.ts", "export const u = 1;\n")
    _write(repo / "scripts" / "src" / "util.ts", "export const u = 999;\n")
    _write(repo / "scripts" / "tools" / "cli.ts", "export const cli = 1;\n")
    _write(repo / "scripts" / "task.ts", "export const task = 1;\n")

    known = {
        "src/app.ts",
        "src/util.ts",
        "scripts/src/util.ts",
        "scripts/tools/cli.ts",
        "scripts/task.ts",
    }
    ts_ctx = discover_ts_config_context(repo, known)
    root_cfg = ts_ctx.for_file("src/app.ts")
    assert root_cfg is not None
    assert root_cfg.root_dirs == ("src", "generated")

    # tsconfig.node.json's baseUrl ("./scripts") MUST NOT leak into tsconfig.app.json's "@/*" paths
    assert (
        resolve_import_target_file("src/app.ts", "@/util", known, {}, repo_root=repo, ts_context=ts_ctx)
        == "src/util.ts"
    )
    # tsconfig.node.json's own paths STILL resolve using its own baseUrl ("./scripts")
    assert (
        resolve_import_target_file("scripts/task.ts", "@node/cli", known, {}, repo_root=repo, ts_context=ts_ctx)
        == "scripts/tools/cli.ts"
    )

    # Full sync links CNT-APP -> CNT-UTIL (not CNT-SCRIPTS)
    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        deps = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        }
        assert ("CNT-APP", "CNT-UTIL") in deps
        assert ("CNT-APP", "CNT-SCRIPTS") not in deps
    finally:
        idx.close()

    # Reverse direction: first reference has baseUrl, second reference has paths without baseUrl
    rev_repo = tmp_path / "c6_rev_repo"
    _write(
        rev_repo / "tsconfig.json",
        json.dumps({"files": [], "references": [{"path": "./tsconfig.app.json"}, {"path": "./tsconfig.node.json"}]}),
    )
    _write(rev_repo / "tsconfig.app.json", json.dumps({"compilerOptions": {"baseUrl": "./src"}}))
    _write(rev_repo / "tsconfig.node.json", json.dumps({"compilerOptions": {"paths": {"@node/*": ["./scripts/*"]}}}))
    _write(rev_repo / "scripts" / "tool.ts", "export const t = 1;\n")
    _write(rev_repo / "src" / "scripts" / "tool.ts", "export const t = 2;\n")
    rev_known = {"scripts/tool.ts", "src/scripts/tool.ts", "src/main.ts"}
    assert (
        resolve_import_target_file("src/main.ts", "@node/tool", rev_known, {}, repo_root=rev_repo) == "scripts/tool.ts"
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks required")
def test_c7_symlinked_tsconfig_dirty_check_and_cross_dir_lookup(tmp_path: Path) -> None:
    """C7: Repo-contained symlinked tsconfig.json (same-dir & cross-dir) marks dirty and resolves via lexical dir; escaping/excluded symlinks rejected."""
    # 1. Same-dir symlink: tsconfig.json -> tsconfig.base.json
    same_repo = tmp_path / "c7_same"
    init_repository(same_repo, title="C7 Same Dir")
    eidos_same = same_repo / "eidos"
    _write_container(eidos_same, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_same, "v1.md", "CNT-V1", "V1", "src/v1/**")
    _write_container(eidos_same, "v2.md", "CNT-V2", "V2", "src/v2/**")
    base_cfg = _write(
        same_repo / "tsconfig.base.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/v1/*"]}}})
    )
    (same_repo / "tsconfig.json").symlink_to(base_cfg.name)
    _write(same_repo / "src" / "v1" / "mod.ts", "export const v = 1;\n")
    _write(same_repo / "src" / "v2" / "mod.ts", "export const v = 2;\n")
    _write(same_repo / "src" / "a" / "index.ts", 'import { v } from "@/mod";\nexport const out = v;\n')

    idx_same = ArchitecturalIndex(db_path=eidos_same / ".cache" / "index.db", repo_root=same_repo, eidos_dir=eidos_same)
    try:
        idx_same.sync(force=True)
        assert idx_same.is_dirty() == (False, [], [])
        conn = idx_same._get_connection()
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-V1")}

        # Editing symlink target marks index dirty and updates couplings incrementally
        _write(base_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/v2/*"]}}}))
        assert idx_same.is_dirty()[0] is True
        idx_same.sync()
        assert idx_same.is_dirty() == (False, [], [])
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-V2")}
    finally:
        idx_same.close()

    # 2. Cross-dir symlink: tsconfig.json -> configs/tsconfig.shared.json (+ extends & target-relative fallback)
    cross_repo = tmp_path / "c7_cross"
    init_repository(cross_repo, title="C7 Cross Dir")
    eidos_cross = cross_repo / "eidos"
    _write_container(eidos_cross, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_cross, "b.md", "CNT-B", "B", "src/b/**")
    _write(
        cross_repo / "configs" / "tsconfig.base.json",
        json.dumps({"compilerOptions": {"paths": {"@base/*": ["../src/b/*"]}}}),
    )
    shared_cfg = _write(
        cross_repo / "configs" / "tsconfig.shared.json",
        json.dumps(
            {
                "extends": "./tsconfig.base.json",
                "compilerOptions": {
                    "baseUrl": "..",
                    "rootDirs": ["../src", "../gen"],
                    "paths": {
                        "@/*": ["./src/*"],
                        "@rel/*": ["../src/*"],
                    },
                },
            }
        ),
    )
    (cross_repo / "tsconfig.json").symlink_to("configs/tsconfig.shared.json")
    _write(cross_repo / "src" / "b" / "mod.ts", "export const b = 1;\n")
    _write(
        cross_repo / "src" / "a" / "index.ts",
        'import { b } from "@/b/mod";\nimport { b as br } from "@rel/b/mod";\nexport const out = [b, br];\n',
    )

    known_cross = {"src/a/index.ts", "src/b/mod.ts"}
    ctx_cross = discover_ts_config_context(cross_repo, known_cross)
    assert "" in ctx_cross.configs_by_dir
    assert ctx_cross.for_file("src/a/index.ts") is not None
    assert (
        resolve_import_target_file("src/a/index.ts", "@/b/mod", known_cross, {}, ts_context=ctx_cross) == "src/b/mod.ts"
    )
    assert (
        resolve_import_target_file("src/a/index.ts", "@rel/b/mod", known_cross, {}, ts_context=ctx_cross)
        == "src/b/mod.ts"
    )
    assert (
        resolve_import_target_file("src/a/index.ts", "@base/mod", known_cross, {}, ts_context=ctx_cross)
        == "src/b/mod.ts"
    )
    lazy_cfg = _resolve_nearest_ts_config_lazy(cross_repo, "src/a/index.ts")
    assert lazy_cfg is not None and lazy_cfg.config_dir == ""

    idx_cross = ArchitecturalIndex(
        db_path=eidos_cross / ".cache" / "index.db", repo_root=cross_repo, eidos_dir=eidos_cross
    )
    try:
        idx_cross.sync(force=True)
        assert idx_cross.is_dirty() == (False, [], [])
        conn = idx_cross._get_connection()
        assert {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        } == {("CNT-A", "CNT-B")}

        # Editing cross-dir symlink target marks dirty
        _write(shared_cfg, json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}))
        assert idx_cross.is_dirty()[0] is True
        idx_cross.sync()
        assert idx_cross.is_dirty() == (False, [], [])
    finally:
        idx_cross.close()

    # 3. Escaping, dangling, nested-subproject, and excluded symlinks are rejected
    esc_repo = tmp_path / "c7_escape"
    init_repository(esc_repo, title="C7 Escape")
    _write(
        esc_repo / "eidos" / "eidos.yaml",
        "version: 1\nworkspace:\n  exclude:\n    - ignored_dir/**\n",
    )
    nested_sub = esc_repo / "nested_sub"
    init_repository(nested_sub, title="Nested Sub")
    _write(nested_sub / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    outside = _write(
        tmp_path / "outside_tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@/*": ["./src/*"]}}})
    )
    (esc_repo / "tsconfig.json").symlink_to(outside)
    (esc_repo / "jsconfig.json").symlink_to("does_not_exist.json")
    _write(esc_repo / "ignored_dir" / "tsconfig.shared.json", json.dumps({"compilerOptions": {"baseUrl": "."}}))
    (esc_repo / "sub").mkdir()
    (esc_repo / "sub" / "tsconfig.json").symlink_to("../ignored_dir/tsconfig.shared.json")
    (esc_repo / "sub2").mkdir()
    (esc_repo / "sub2" / "tsconfig.json").symlink_to("../nested_sub/tsconfig.json")
    _write(esc_repo / "src" / "a.ts", "export const a = 1;\n")

    esc_ctx = discover_ts_config_context(
        esc_repo,
        {"src/a.ts", "sub/b.ts", "sub2/c.ts"},
        nested_roots={nested_sub.resolve()},
        ws_exclude=("ignored_dir/**",),
    )
    assert esc_ctx.configs_by_dir == {}
    idx_esc = ArchitecturalIndex(
        db_path=esc_repo / "eidos" / ".cache" / "index.db", repo_root=esc_repo, eidos_dir=esc_repo / "eidos"
    )
    try:
        idx_esc.sync(force=True)
        dirty_esc, sha_esc = _check_polyglot_manifests_dirty(
            idx_esc._get_connection(), esc_repo.resolve(), ws_exclude=("ignored_dir/**",)
        )
        assert dirty_esc is False and sha_esc == ""
    finally:
        idx_esc.close()

    # 4. Cross-dir symlinked solution tsconfig whose references & extends target lexical root dir
    sym_sol = tmp_path / "c7_sym_solution"
    _write(
        sym_sol / "configs" / "solution.json",
        json.dumps(
            {"extends": "./tsconfig.rootbase.json", "files": [], "references": [{"path": "./tsconfig.app.json"}]}
        ),
    )
    _write(
        sym_sol / "tsconfig.rootbase.json",
        json.dumps({"compilerOptions": {"paths": {"@rbase/*": ["./src/base/*"]}}}),
    )
    _write(
        sym_sol / "tsconfig.app.json",
        json.dumps({"compilerOptions": {"paths": {"@rapp/*": ["./src/app/*"]}}}),
    )
    (sym_sol / "tsconfig.json").symlink_to("configs/solution.json")
    _write(sym_sol / "src" / "base" / "b.ts", "export const b = 1;\n")
    _write(sym_sol / "src" / "app" / "a.ts", "export const a = 1;\n")
    sol_known = {"src/main.ts", "src/base/b.ts", "src/app/a.ts"}
    sol_ctx = discover_ts_config_context(sym_sol, sol_known)
    assert resolve_import_target_file("src/main.ts", "@rbase/b", sol_known, {}, ts_context=sol_ctx) == "src/base/b.ts"
    assert resolve_import_target_file("src/main.ts", "@rapp/a", sol_known, {}, ts_context=sol_ctx) == "src/app/a.ts"


def test_c8_cochange_unshallow_deepen_and_git_error_recovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C8: Co-change tracks .git/shallow signature so git fetch --unshallow / --deepen and transient git_error recover without --force."""
    from eidos.core.index.sync import cochange as cc_mod

    origin = tmp_path / "origin_repo"
    origin.mkdir()
    _git(origin, "init", "-b", "main")
    init_repository(origin, title="C8 Origin")
    eidos_dir = origin / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    for i in range(6):
        _write(origin / "src" / "o" / f"f{i % 3}.py", f"O = {i}\n")
        _git(origin, "add", ".")
        _git(origin, "commit", "-m", f"filler {i}", "--quiet")
    for i in range(5):
        _write(origin / "src" / "a" / "a.py", f"A = {i}\n")
        _write(origin / "src" / "b" / "b.py", f"B = {i}\n")
        _git(origin, "add", ".")
        _git(origin, "commit", "-m", f"coedit {i}", "--quiet")

    # 1. Shallow clone (--depth=2) -> shallow_or_young, then git fetch --unshallow with UNCHANGED HEAD -> recovers automatically
    shallow = tmp_path / "shallow_clone"
    subprocess.run(["git", "clone", "--depth", "2", f"file://{origin}", str(shallow)], check=True, capture_output=True)
    head_before = _git(shallow, "rev-parse", "HEAD").stdout.strip()
    assert _read_git_shallow_signature(shallow) != ""
    assert _read_git_shallow_signature(tmp_path) == ""

    idx = ArchitecturalIndex(
        db_path=shallow / "eidos" / ".cache" / "index.db", repo_root=shallow, eidos_dir=shallow / "eidos"
    )
    try:
        idx.sync()
        conn = idx._get_connection()
        assert get_git_cochange_status(conn)["status"] == "shallow_or_young"
        assert idx.is_dirty() == (False, [], [])

        _git(shallow, "fetch", "--unshallow", "--quiet")
        assert _git(shallow, "rev-parse", "HEAD").stdout.strip() == head_before
        assert _read_git_shallow_signature(shallow) == ""
        assert is_cochange_dirty(conn, shallow) is True
        assert idx.is_dirty()[0] is True

        # Incremental sync (force=False!) recovers to ok and projects co_changed_with edge
        idx.sync()
        assert get_git_cochange_status(conn)["status"] == "ok"
        assert get_git_cochange_status(conn)["projected_edges"] >= 1
        assert idx.is_dirty() == (False, [], [])

        # 2. Transient git_error retries cleanly on next sync_git_cochange without force=True
        real_run = subprocess.run

        def _fail_log(cmd: list[str], *args: Any, **kwargs: Any) -> Any:
            if "log" in cmd:
                return subprocess.CompletedProcess(cmd, returncode=128, stdout="", stderr="transient error")
            return real_run(cmd, *args, **kwargs)

        monkeypatch.setattr(cc_mod.subprocess, "run", _fail_log)
        err_res = sync_git_cochange(conn, shallow, eidos_dir=shallow / "eidos", force=True)
        conn.commit()
        assert err_res["mode"] == "git_error"
        assert is_cochange_dirty(conn, shallow) is False

        monkeypatch.setattr(cc_mod.subprocess, "run", real_run)
        rec_res = sync_git_cochange(conn, shallow, eidos_dir=shallow / "eidos", force=False)
        conn.commit()
        assert rec_res["mode"] == "full_rebuild"
        assert get_git_cochange_status(conn)["status"] == "ok"
        assert get_git_cochange_status(conn)["projected_edges"] >= 1
    finally:
        idx.close()

    # 3. Deepening a shallow clone (still shallow, boundary SHA changes with same file size & unchanged HEAD)
    deep_clone = tmp_path / "deepen_clone"
    subprocess.run(
        ["git", "clone", "--depth", "2", f"file://{origin}", str(deep_clone)], check=True, capture_output=True
    )
    sig_d2 = _read_git_shallow_signature(deep_clone)
    idx_d = ArchitecturalIndex(
        db_path=deep_clone / "eidos" / ".cache" / "index.db", repo_root=deep_clone, eidos_dir=deep_clone / "eidos"
    )
    try:
        idx_d.sync()
        conn_d = idx_d._get_connection()
        assert get_git_cochange_status(conn_d)["status"] == "shallow_or_young"
        _git(deep_clone, "fetch", "--deepen=6", "--quiet")
        sig_d8 = _read_git_shallow_signature(deep_clone)
        assert sig_d8 != "" and sig_d8 != sig_d2
        assert is_cochange_dirty(conn_d, deep_clone) is True
        idx_d.sync()
        assert get_git_cochange_status(conn_d)["status"] == "ok"
    finally:
        idx_d.close()


def test_c9_cochange_retains_count1_pairs_no_incremental_edge_loss(tmp_path: Path) -> None:
    """C9: Full rebuild retains count-1 pairs so incremental sync matches full rebuild without edge loss."""
    repo = tmp_path / "c9_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    init_repository(repo, title="C9 Pair Retention")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    # 6 filler commits so total commits >= 5 and lift >= 1.5
    for i in range(6):
        _write(repo / "src" / "o" / f"f{i % 3}.py", f"O = {i}\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"filler {i}", "--quiet")

    # Commit 7: 1st co-change of (a.py, b.py) -> initial full-rebuild sync MUST retain count=1
    _write(repo / "src" / "a" / "a.py", "A = 1\n")
    _write(repo / "src" / "b" / "b.py", "B = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "cochange 1", "--quiet")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        pair_1 = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_1 is not None and pair_1[0] == 1

        # Commits 8 & 9: 2nd and 3rd co-change -> incremental sync reaches count=3 and projects co_changed_with edge
        for n in (2, 3):
            _write(repo / "src" / "a" / "a.py", f"A = {n}\n")
            _write(repo / "src" / "b" / "b.py", f"B = {n}\n")
            _git(repo, "add", ".")
            _git(repo, "commit", "-m", f"cochange {n}", "--quiet")

        idx.sync()
        pair_inc = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_inc is not None and pair_inc[0] == 3
        inc_edges = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'git_cochange';"
            ).fetchall()
        }
        assert any(
            frozenset((s, t)) == frozenset(("CNT-A", "CNT-B")) and rt == "co_changed_with" for s, t, rt in inc_edges
        )

        # Full rebuild produces identical count and edges
        idx.sync(force=True)
        pair_full = conn.execute(
            "SELECT cochange_count FROM git_cochange_pairs WHERE file_a = 'src/a/a.py' AND file_b = 'src/b/b.py';"
        ).fetchone()
        assert pair_full is not None and pair_full[0] == 3
        full_edges = {
            (r["source_id"], r["target_id"], r["rel_type"])
            for r in conn.execute(
                "SELECT source_id, target_id, rel_type FROM edges WHERE provenance = 'git_cochange';"
            ).fetchall()
        }
        assert inc_edges == full_edges
    finally:
        idx.close()


def test_c10_manifest_change_reprojects_and_deduplicates_cochange_edges(tmp_path: Path) -> None:
    """C10: Adding tsconfig.json (or package.json imports) triggers co-change edge reprojection to deduplicate against new static depends_on."""
    repo = tmp_path / "c10_repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    init_repository(repo, title="C10 Dedup")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "a.md", "CNT-A", "A", "src/a/**")
    _write_container(eidos_dir, "b.md", "CNT-B", "B", "src/b/**")
    _write_container(eidos_dir, "o.md", "CNT-O", "O", "src/o/**")

    for i in range(6):
        _write(repo / "src" / "o" / f"f{i % 3}.ts", f"export const o = {i};\n")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"filler {i}", "--quiet")

    for i in range(5):
        _write(repo / "src" / "b" / "mod.ts", f"export const b = {i};\n")
        _write(repo / "src" / "a" / "index.ts", f'import {{ b }} from "@b/mod";\nexport const a = b + {i};\n')
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", f"coedit {i}", "--quiet")

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync()
        conn = idx._get_connection()
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE rel_type = 'depends_on';").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] >= 1

        # Add tsconfig.json without committing (HEAD unchanged) -> incremental sync adds depends_on and deduplicates co_changed_with!
        _write(repo / "tsconfig.json", json.dumps({"compilerOptions": {"paths": {"@b/*": ["./src/b/*"]}}}))
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        deps = {
            (r["source_id"], r["target_id"])
            for r in conn.execute("SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';").fetchall()
        }
        assert ("CNT-A", "CNT-B") in deps
        assert conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0] == 0
    finally:
        idx.close()


def test_c22_package_json_imports_nested_exports_trailing_slash_query_hash(tmp_path: Path) -> None:
    """C22.1-C22.4: package.json imports, nested conditional exports, trailing-slash dir-only probing, and Vite query/hash stripping."""
    # 1. C22.2: Nested conditional exports in package.json for tsconfig extends
    assert _extract_pkg_export_target(None) is None
    assert _extract_pkg_export_targets({"import": {"types": "./types.json", "default": "./base.json"}}) == [
        "./base.json",
        "./types.json",
    ]
    assert _extract_pkg_export_targets(["./first.json", {"node": {"default": "./second.json"}}]) == [
        "./first.json",
        "./second.json",
    ]

    ext_repo = tmp_path / "c22_nested_exports"
    _write(
        ext_repo / "node_modules" / "@acme" / "deep" / "package.json",
        json.dumps(
            {
                "name": "@acme/deep",
                "exports": {
                    "./base": {"import": {"types": "./configs/types.json", "default": "./configs/base.json"}},
                    ".": {"node": {"import": {"default": "./root.json"}}},
                },
            }
        ),
    )
    _write(
        ext_repo / "node_modules" / "@acme" / "deep" / "configs" / "base.json",
        json.dumps({"compilerOptions": {"paths": {"@deep/*": ["../../../../src/deep/*"]}}}),
    )
    _write(
        ext_repo / "node_modules" / "@acme" / "deep" / "root.json",
        json.dumps({"compilerOptions": {"paths": {"@deeproot/*": ["../../../src/root/*"]}}}),
    )
    _write(
        ext_repo / "node_modules" / "str-exp" / "package.json",
        json.dumps({"name": "str-exp", "exports": "./preset.json"}),
    )
    _write(
        ext_repo / "node_modules" / "str-exp" / "preset.json",
        json.dumps({"compilerOptions": {"paths": {"@strexp/*": ["../../src/strexp/*"]}}}),
    )
    _write(
        ext_repo / "tsconfig.json",
        json.dumps({"extends": ["@acme/deep/base", "@acme/deep", "str-exp"]}),
    )
    ext_known = {"src/app.ts", "src/deep/a.ts", "src/root/b.ts", "src/strexp/c.ts"}
    ext_ctx = discover_ts_config_context(ext_repo, ext_known)
    assert resolve_import_target_file("src/app.ts", "@deep/a", ext_known, {}, ts_context=ext_ctx) == "src/deep/a.ts"
    assert resolve_import_target_file("src/app.ts", "@deeproot/b", ext_known, {}, ts_context=ext_ctx) == "src/root/b.ts"
    assert resolve_import_target_file("src/app.ts", "@strexp/c", ext_known, {}, ts_context=ext_ctx) == "src/strexp/c.ts"

    # 2. C22.1: package.json "imports" (#utils/*, nested conditions, exact, trailing-slash, external, disk fallback, dirty check, non-misleading warning)
    pkg_repo = tmp_path / "c22_pkg_imports"
    init_repository(pkg_repo, title="C22 Pkg Imports")
    eidos_pkg = pkg_repo / "eidos"
    _write_container(eidos_pkg, "app.md", "CNT-APP", "App", "src/app/**")
    _write_container(eidos_pkg, "utils.md", "CNT-UTILS", "Utils", "src/utils/**")
    pkg_file = _write(
        pkg_repo / "package.json",
        json.dumps(
            {
                "name": "pkg-imports-demo",
                "version": "1.0.0",
                "imports": {
                    "#utils/*": "./src/utils/*.js",
                    "#exact": "./src/utils/exact.ts",
                    "#cond/*": {"import": {"types": "./src/utils/*.d.ts", "default": "./src/utils/*.ts"}},
                    "#legacy/": "./src/utils/",
                    "#ext/*": "external-pkg/*",
                    "#ext-exact": "lodash",
                    "#ext-slash/": "ext-dir/",
                    "#disabled/*": None,
                    "invalid-no-hash/*": "./src/utils/*",
                },
            }
        ),
    )
    _write(pkg_repo / "src" / "utils" / "fmt.ts", "export const fmt = 1;\n")
    _write(pkg_repo / "src" / "utils" / "exact.ts", "export const exact = 1;\n")
    _write(pkg_repo / "src" / "utils" / "cond.ts", "export const cond = 1;\n")
    _write(pkg_repo / "src" / "utils" / "unowned_disk.ts", "export const diskOnly = 1;\n")
    _write(
        pkg_repo / "src" / "app" / "main.ts",
        'import { fmt } from "#utils/fmt";\n'
        'import { exact } from "#exact";\n'
        'import { cond } from "#cond/cond";\n'
        'import { fmt as lfmt } from "#legacy/fmt";\n'
        'import { ext } from "#ext/foo";\n'
        'import extExact from "#ext-exact";\n'
        'import extSlash from "#ext-slash/bar";\n'
        "export const out = [fmt, exact, cond, lfmt, ext, extExact, extSlash];\n",
    )

    pkg_known = {"src/app/main.ts", "src/utils/fmt.ts", "src/utils/exact.ts", "src/utils/cond.ts"}
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#exact", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/exact.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#cond/cond", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/cond.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#legacy/fmt", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt?raw", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert (
        resolve_import_target_file("src/app/main.ts", "#utils/fmt#part", pkg_known, {}, repo_root=pkg_repo)
        == "src/utils/fmt.ts"
    )
    assert _discover_package_json_imports(None) == {}
    assert _discover_package_json_imports(tmp_path / "missing_dir") == {}
    assert _lookup_pkg_imports_for_file({}, "src/app/main.ts") == []
    assert _resolve_nearest_pkg_imports_lazy(None, "src/app/main.ts") == []
    assert _resolve_nearest_pkg_imports_lazy(tmp_path / "missing_dir", "src/app/main.ts") == []
    assert _is_external_pkg_import_for_file("src/app/main.ts", "react", pkg_repo, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "#utils/unowned_disk", None, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "react", pkg_repo, None) is False
    assert _resolves_pkg_import_on_disk("src/app/main.ts", "#utils/unowned_disk", pkg_repo, None) is True

    # Full sync resolves #utils/* into CNT-APP -> CNT-UTILS without any tsconfig.json, and emits ZERO unresolved warnings
    idx_pkg = ArchitecturalIndex(db_path=eidos_pkg / ".cache" / "index.db", repo_root=pkg_repo, eidos_dir=eidos_pkg)
    try:
        idx_pkg.sync(force=True)
        assert idx_pkg.is_dirty() == (False, [], [])
        conn_pkg = idx_pkg._get_connection()
        assert (
            "CNT-APP",
            "CNT-UTILS",
        ) in {
            (r["source_id"], r["target_id"])
            for r in conn_pkg.execute(
                "SELECT source_id, target_id FROM edges WHERE rel_type = 'depends_on';"
            ).fetchall()
        }
        summary_ok = collect_unresolved_js_ts_imports(pkg_repo, conn=conn_pkg)
        assert summary_ok.unresolved_count == 0
        assert summary_ok.format_warning() is None

        # Brownfield disk-only target via #utils/unowned_disk is suppressed, while truly missing #utils/ghost warns about package.json "imports" (NOT tsconfig.json!)
        summary_missing = collect_unresolved_js_ts_imports(
            pkg_repo,
            imports=[
                ("src/app/main.ts", "#utils/unowned_disk", 1),
                ("src/app/main.ts", "#utils/ghost", 2),
                ("src/app/main.ts", "#ext/sub", 3),
                ("src/app/main.ts", "#ext-exact", 4),
            ],
            known_files=pkg_known,
        )
        assert summary_missing.unresolved_count == 1
        assert summary_missing.sample_specifiers == ("#utils/ghost",)
        warn_hash = summary_missing.format_warning()
        assert warn_hash is not None
        assert 'package.json "imports"' in warn_hash
        assert "tsconfig.json" not in warn_hash

        # Unrelated package.json version edit does NOT dirty polyglot_manifests_sha256
        pkg_data = json.loads(pkg_file.read_text(encoding="utf-8"))
        pkg_data["version"] = "1.0.1"
        _write(pkg_file, json.dumps(pkg_data))
        assert idx_pkg.is_dirty()[0] is False

        # Editing package.json "imports" DOES dirty polyglot_manifests_sha256 and clears after sync
        pkg_data["imports"]["#extra/*"] = "./src/utils/*"
        _write(pkg_file, json.dumps(pkg_data))
        assert idx_pkg.is_dirty()[0] is True
        idx_pkg.sync()
        assert idx_pkg.is_dirty() == (False, [], [])
    finally:
        idx_pkg.close()

    # 3. C22.3: Trailing slash ./foo/ probes ONLY directory barrels (foo/index.*), NEVER sibling file foo.ts
    slash_repo = tmp_path / "c22_slash"
    _write(
        slash_repo / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["./src/*"]}}})
    )
    _write(slash_repo / "src" / "app.ts", "export const a = 1;\n")
    _write(slash_repo / "src" / "foo.ts", "export const fooFile = 1;\n")
    _write(slash_repo / "src" / "foo" / "index.ts", "export const fooBarrel = 1;\n")
    _write(slash_repo / "src" / "bar.ts", "export const barFile = 1;\n")
    _write(slash_repo / "src" / "index.ts", "export const srcIndex = 1;\n")
    _write(slash_repo / "src.ts", "export const rootSrcFile = 1;\n")

    slash_known = {
        "src/app.ts",
        "src/foo.ts",
        "src/foo/index.ts",
        "src/bar.ts",
        "src/index.ts",
        "src.ts",
        "src/sub/child.ts",
    }
    slash_mod_map = build_module_to_file_map(slash_known)
    slash_ctx = discover_ts_config_context(slash_repo, slash_known)
    slash_cfg = slash_ctx.for_file("src/app.ts")

    assert (
        resolve_import_target_file("src/app.ts", "./foo/", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert resolve_import_target_file("src/app.ts", "./bar/", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    assert (
        resolve_import_target_file("src/app.ts", "./", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/index.ts"
    )
    assert (
        resolve_import_target_file("src/sub/child.ts", "..", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/index.ts"
    )
    assert (
        resolve_import_target_file(
            "src/sub/child.ts",
            "..",
            {"src/sub/child.ts", "src.ts"},
            build_module_to_file_map({"src/sub/child.ts", "src.ts"}),
        )
        is None
    )
    assert (
        resolve_import_target_file("src/app.ts", "@/foo/", slash_known, slash_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert resolve_import_target_file("src/app.ts", "@/bar/", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    assert (
        resolve_import_target_file(
            "src/app.ts", "src/bar/", slash_known, slash_mod_map, ts_context=TsConfigContext(None, {})
        )
        is None
    )
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./bar/", slash_repo.resolve(), slash_cfg) is False
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo/", slash_repo.resolve(), slash_cfg) is True

    # 4. C22.4: Vite/bundler ?query and #fragment suffixes stripped before resolution & unresolved classification
    assert _strip_js_ts_spec_query_hash("") == ""
    assert _strip_js_ts_spec_query_hash("./foo.ts?raw") == "./foo.ts"
    assert _strip_js_ts_spec_query_hash("./a.css?inline") == "./a.css"
    assert _strip_js_ts_spec_query_hash("./x#hash") == "./x"
    assert _strip_js_ts_spec_query_hash("./x?raw#hash") == "./x"
    assert _strip_js_ts_spec_query_hash("#utils/fmt#section") == "#utils/fmt"

    vite_known = {"src/app.ts", "src/foo.ts", "src/foo/index.ts", "src/x.ts", "src/a.css"}
    vite_mod_map = build_module_to_file_map(vite_known)
    assert (
        resolve_import_target_file("src/app.ts", "./foo.ts?raw", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/foo.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./a.css?inline", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/a.css"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./x#hash", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/x.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./foo/?raw", vite_known, vite_mod_map, ts_context=slash_ctx)
        == "src/foo/index.ts"
    )
    assert (
        resolve_import_target_file("src/app.ts", "./bar/?raw", slash_known, slash_mod_map, ts_context=slash_ctx) is None
    )
    assert resolve_import_target_file("src/app.ts", "?virtual", vite_known, vite_mod_map, ts_context=slash_ctx) is None
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo.ts?raw", slash_repo.resolve(), slash_cfg) is True
    assert _resolves_js_ts_import_on_disk("src/app.ts", "./foo.ts#hash", slash_repo.resolve(), slash_cfg) is True
    assert _resolves_js_ts_import_on_disk("src/app.ts", "?virtual", slash_repo.resolve(), slash_cfg) is False

    # Static assets with ?inline or #hash are NOT flagged as unresolved when not in known_files
    vite_diag = collect_unresolved_js_ts_imports(
        slash_repo,
        imports=[
            ("src/app.ts", "./foo.ts?raw", 1),
            ("src/app.ts", "./styles.css?inline", 2),
            ("src/app.ts", "./logo.svg#icon", 3),
            ("src/app.ts", "./missing_mod.ts#frag", 4),
        ],
        known_files={"src/app.ts", "src/foo.ts"},
    )
    assert vite_diag.unresolved_count == 1
    assert vite_diag.sample_specifiers == ("./missing_mod.ts#frag",)


def test_c22_php_relative_and_host_path_resolution(tmp_path: Path) -> None:
    """C22.5: PHP relative ./ and ../ specifiers resolve cleanly without src/src double-prefixing; escaping host paths rejected."""
    repo = tmp_path / "c22_php"
    _write(repo / "src" / "a.php", "<?php\nrequire_once __DIR__ . '/helper.php';\n")
    _write(repo / "src" / "helper.php", "<?php\nfunction help(): void {}\n")
    _write(repo / "util.php", "<?php\nfunction util(): void {}\n")
    _write(repo / "missing.php", "<?php\nfunction root_only(): void {}\n")
    outside = _write(tmp_path / "outside.php", "<?php\nfunction secret(): void {}\n")

    known = {"src/a.php", "src/helper.php", "util.php", "missing.php"}
    ctx = discover_php_composer_context(repo, known)

    # Clean relative ./ and ../ specifiers (including backslashes) resolve against src/a.php's parent
    assert _resolve_php_import_files("src/a.php", "./helper.php", ctx) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "../util.php", ctx) == ["util.php"]
    assert _resolve_php_import_files("src/a.php", ".\\helper.php", ctx) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "..\\util.php", ctx) == ["util.php"]
    # Explicit ./missing.php must NOT falsely fall back to repo-root missing.php
    assert _resolve_php_import_files("src/a.php", "./missing.php", ctx) == []
    # Unprefixed repo-relative include falls back to repo root without double-prefixing src/src/
    assert _resolve_php_import_files("src/a.php", "src/helper.php", ctx) == ["src/helper.php"]
    # Repo-contained absolute path preserved when repo_root is provided
    assert resolve_import_target_files("src/a.php", str(repo / "src" / "helper.php"), known, {}, repo_root=repo) == [
        "src/helper.php"
    ]
    # Escaping absolute host paths and Windows drive paths rejected cleanly
    assert _resolve_php_import_files("src/a.php", str(outside), ctx) == []
    assert _resolve_php_import_files("src/a.php", "/etc/passwd", ctx) == []
    assert _resolve_php_import_files("src/a.php", "C:/Windows/secret.php", ctx) == []
    assert _resolve_php_import_files("src/a.php", "../../outside.php", ctx) == []

    # Without repo_root (eff_root=None): relative resolves, absolute & escaping .. rejected
    ctx_no_root = discover_php_composer_context(None, known)
    assert _resolve_php_import_files("src/a.php", "./helper.php", ctx_no_root) == ["src/helper.php"]
    assert _resolve_php_import_files("src/a.php", "../util.php", ctx_no_root) == ["util.php"]
    assert _resolve_php_import_files("src/a.php", "/src/helper.php", ctx_no_root) == []
    assert _resolve_php_import_files("src/a.php", "C:/src/helper.php", ctx_no_root) == []
    assert _resolve_php_import_files("src/a.php", "../../outside.php", ctx_no_root) == []
    assert _resolve_local_php_rel("   ", Path("src"), None, known, set()) is None


def test_c22_yaml_source_to_test_promotion_clears_stale_symbols(tmp_path: Path) -> None:
    """C22.6: Promoting a .yaml file from code/source to code/test clears stale is_test=0 code_symbols."""
    repo = tmp_path / "c22_yaml"
    init_repository(repo, title="C22 YAML Promotion")
    eidos_dir = repo / "eidos"
    _write_container(eidos_dir, "infra.md", "CNT-INFRA", "Infra", ["configs/cfg.yaml"])
    _write(
        eidos_dir / "architecture" / "components" / "cmp-a.md",
        "---\ntype: tech/component\nid: CMP-A\ntitle: Config A\ncontainer: CNT-INFRA\n"
        "status: active\nsource_path: configs/cfg.yaml\n---\n# Config A\n",
    )
    cfg_yaml = _write(
        repo / "configs" / "cfg.yaml",
        "apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\ndata:\n  mode: prod\n",
    )

    idx = ArchitecturalIndex(db_path=eidos_dir / ".cache" / "index.db", repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        conn = idx._get_connection()
        syms_before = conn.execute(
            "SELECT symbol, kind, entity_id, is_test FROM code_symbols WHERE file_path = 'configs/cfg.yaml';"
        ).fetchall()
        assert any(r["symbol"] == "ConfigMap.mycfg" and r["is_test"] == 0 for r in syms_before)
        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'configs/cfg.yaml';").fetchone()[0]
            == "code/source"
        )

        # Promote configs/cfg.yaml to code/test via explicit invariant test_binding AND edit cfg.yaml so Phase 4 processes it
        _write(
            eidos_dir / "architecture" / "components" / "cmp-a.md",
            "---\ntype: tech/component\nid: CMP-A\ntitle: Config A\ncontainer: CNT-INFRA\n"
            "status: active\nsource_path: configs/cfg.yaml\ninvariants:\n"
            "  - id: INV-C22-YAML-CFG\n"  # eidos:fixture
            "    rule: ConfigMap fixture stays valid.\n"
            "    test_binding: configs/cfg.yaml\n"
            "---\n# Config A\n",
        )
        _write(
            cfg_yaml,
            "# INV-C22-YAML-CFG\napiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: mycfg\ndata:\n  mode: test\n",  # eidos:fixture
        )
        idx.sync()

        assert (
            conn.execute("SELECT doc_type FROM indexed_files WHERE rel_path = 'configs/cfg.yaml';").fetchone()[0]
            == "code/test"
        )
        syms_after = conn.execute(
            "SELECT symbol, kind, entity_id, is_test FROM code_symbols WHERE file_path = 'configs/cfg.yaml';"
        ).fetchall()
        assert syms_after == []

        # Direct index_test_bindings call on .yaml also clears any stale code_symbols row
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test) "
            "VALUES ('configs/cfg.yaml', 'ConfigMap.mycfg', 'k8s_resource', '', 1, 5, '', 'CMP-A', 1, 0);"
        )
        conn.commit()
        index_test_bindings(conn, get_ast_indexer(), cfg_yaml, "configs/cfg.yaml")
        conn.commit()
        assert (
            conn.execute("SELECT COUNT(*) FROM code_symbols WHERE file_path = 'configs/cfg.yaml';").fetchone()[0] == 0
        )
    finally:
        idx.close()


def test_wave_c_edge_branches_worktree_shallow_and_pkg_imports_fallback(tmp_path: Path) -> None:
    """Cover linked worktree & oversized .git/shallow signatures, symlinked/subdir/excluded package.json imports, and reverse test imports."""
    from eidos.core.index.sync.polyglot_imports import PolyglotImportContext, build_reverse_test_import_map
    from eidos.core.index.sync.polyglot_manifests import _parse_package_json_imports

    # 1. Linked worktree, directory .git/shallow, and >64KB .git/shallow fallback in _read_git_shallow_signature
    wt_origin = tmp_path / "wt_origin"
    wt_origin.mkdir()
    _git(wt_origin, "init", "-b", "main")
    _write(wt_origin / "a.py", "A = 1\n")
    _git(wt_origin, "add", ".")
    _git(wt_origin, "commit", "-m", "init", "--quiet")
    wt_dir = tmp_path / "wt_linked"
    _git(wt_origin, "worktree", "add", "-b", "wt-b", str(wt_dir), "HEAD")
    try:
        (wt_origin / ".git" / "shallow").write_bytes(b"a" * 70000)
        sig_big = _read_git_shallow_signature(wt_dir)
        assert sig_big.startswith("70000:")
        (wt_origin / ".git" / "shallow").unlink()
        (wt_origin / ".git" / "shallow").mkdir()
        assert _read_git_shallow_signature(wt_origin) == ""
        (wt_origin / ".git" / "shallow").rmdir()
    finally:
        _git(wt_origin, "worktree", "remove", "--force", str(wt_dir))

    # 2. Empty/invalid-only package.json imports, subdir & symlinked package.json, ws_exclude, and reverse test map
    assert _parse_package_json_imports({"imports": {"not-hash": "./a.ts", "#null": None}}, "") is None

    mono = tmp_path / "pkg_mono"
    init_repository(mono, title="Pkg Mono")
    eidos_mono = mono / "eidos"
    _write_container(eidos_mono, "app.md", "CNT-APP", "App", "sub/**")
    _write(eidos_mono / "eidos.yaml", "version: 1\nworkspace:\n  exclude:\n    - ignored_pkg/**\n")
    _write(mono / "ignored_pkg" / "package.json", json.dumps({"imports": {"#ign/*": "./src/*"}}))
    shared_pkg = _write(mono / "configs" / "pkg.json", json.dumps({"imports": {"#sub/*": ["./src/*", "../sub/src/*"]}}))
    (mono / "sub").mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        (mono / "sub" / "package.json").symlink_to("../configs/pkg.json")
    else:
        _write(mono / "sub" / "package.json", shared_pkg.read_text(encoding="utf-8"))
    _write(mono / "sub" / "src" / "helper.ts", "export const h = 1;\n")
    _write(mono / "sub" / "src" / "entry.ts", 'import { h } from "#sub/helper";\nexport const e = h;\n')
    _write(
        mono / "sub" / "tests" / "entry.test.ts",
        'import { h } from "#sub/helper";\nexport function t() { return h; }\n',
    )

    discovered = _discover_package_json_imports(
        mono,
        {"sub/src/entry.ts", "ignored_pkg/src/x.ts"},
        ws_exclude=("ignored_pkg/**",),
    )
    assert "sub" in discovered and "ignored_pkg" not in discovered
    assert _resolve_nearest_pkg_imports_lazy(mono, "sub/src/entry.ts")

    # poly_ctx with package_imports_by_dir=None populates package_imports_by_dir cleanly in collect_unresolved_js_ts_imports
    bare_ts_ctx = discover_ts_config_context(mono, {"sub/src/entry.ts", "sub/src/helper.ts"})
    assert bare_ts_ctx.package_imports_by_dir is None
    poly_ctx = PolyglotImportContext(
        repo_root=mono.resolve(),
        known_files={"sub/src/entry.ts", "sub/src/helper.ts"},
        module_to_file=build_module_to_file_map({"sub/src/entry.ts", "sub/src/helper.ts"}),
        go_modules=[],
        go_files_by_dir={},
        rust_crates={},
        php_context=None,
        ns_to_files={},
        file_declared_ns={},
        ts_context=bare_ts_ctx,
    )
    s_poly = collect_unresolved_js_ts_imports(
        mono,
        poly_ctx=poly_ctx,
        imports=[("sub/src/entry.ts", "#sub/helper", 1)],
    )
    assert s_poly.unresolved_count == 0

    idx_mono = ArchitecturalIndex(db_path=eidos_mono / ".cache" / "index.db", repo_root=mono, eidos_dir=eidos_mono)
    try:
        idx_mono.sync(force=True)
        rev_map = build_reverse_test_import_map(idx_mono._get_connection(), repo_root=mono)
        assert "sub/tests/entry.test.ts" in rev_map.get("sub/src/helper.ts", set())
    finally:
        idx_mono.close()
