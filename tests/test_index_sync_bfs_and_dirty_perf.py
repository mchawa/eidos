"""Invariant and regression suite for DLT-2026-231 (INV-INDEX-SYNC-BFS-AND-DIRTY-PERF)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from eidos.core.index.context.memories import resolve_memory_freshness_batch
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import EDGE_PROVENANCE_PRECEDENCE, upsert_edge
from eidos.core.index.graph.traversal import compute_governance_health, execute_k_hop_traversal
from eidos.core.index.sync.code_graph import resolve_import_target_file, resolve_import_target_files
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import add_memory
from eidos.core.lifecycle.scaffolder import create_spec


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True, env=env)
    return res.stdout.strip()


def test_inv_index_sync_bfs_and_dirty_perf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-INDEX-SYNC-BFS-AND-DIRTY-PERF across bounded BFS, symlinked dirs, eidos.yaml excludes, zombie pruning, polyglot manifests, memory cache, and provenance precedence."""
    # 1. EDGE_PROVENANCE_PRECEDENCE and _PROVENANCE_RANK_SQL_EXPR share one source of truth (INV-INDEX-EPISTEMIC-PROVENANCE)
    from eidos.core.index.graph.storage import _PROVENANCE_RANK_SQL_EXPR

    assert EDGE_PROVENANCE_PRECEDENCE["declared_spec"] > EDGE_PROVENANCE_PRECEDENCE["ast_import"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_import"] > EDGE_PROVENANCE_PRECEDENCE["ast_reference"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_reference"] > EDGE_PROVENANCE_PRECEDENCE["ast_http"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_http"] > EDGE_PROVENANCE_PRECEDENCE["ast_symbol"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_symbol"] > EDGE_PROVENANCE_PRECEDENCE["inferred_ownership"]
    for prov, rank in EDGE_PROVENANCE_PRECEDENCE.items():
        assert f"WHEN '{prov}' THEN {rank}" in _PROVENANCE_RANK_SQL_EXPR

    # 2. Pre-normalized known_files fast path matches default resolution
    known = {"src/pkg/mod.py", "src/pkg/other.py"}
    mod_map = {"pkg.mod": "src/pkg/mod.py", "pkg.other": "src/pkg/other.py"}
    assert resolve_import_target_files("src/pkg/other.py", "pkg.mod", known, mod_map, _known_normalized=True) == [
        "src/pkg/mod.py"
    ]
    assert (
        resolve_import_target_file("src/pkg/other.py", "pkg.mod", known, mod_map, _known_normalized=True)
        == "src/pkg/mod.py"
    )

    # 3. Symlinked package_path / owned_path preserves ownership and AST symbols
    sym_repo = tmp_path / "sym_repo"
    init_repository(sym_repo, title="Symlink Repo")
    (sym_repo / "real_pkg").mkdir()
    (sym_repo / "real_pkg" / "service.py").write_text(
        "def process_order(x: int) -> int:\n    return x + 1\n", encoding="utf-8"
    )
    (sym_repo / "linked_pkg").symlink_to(sym_repo / "real_pkg")
    cnt_path = create_spec(sym_repo / "eidos", "container", "CNT-APP", title="App Service")
    cnt_txt = cnt_path.read_text(encoding="utf-8").replace("source_path: src", "source_path: linked_pkg")
    if "source_path:" not in cnt_txt:
        cnt_txt = cnt_txt.replace("status: active", "status: active\nsource_path: linked_pkg")
    cnt_path.write_text(cnt_txt, encoding="utf-8")

    sym_idx = ArchitecturalIndex(
        db_path=sym_repo / "eidos" / ".cache" / "index.db", repo_root=sym_repo, eidos_dir=sym_repo / "eidos"
    )
    try:
        sym_idx.sync(force=True)
        conn = sym_idx._get_connection()
        syms = [
            (r["symbol"], r["entity_id"])
            for r in conn.execute(
                "SELECT symbol, entity_id FROM code_symbols WHERE is_test = 0 AND kind = 'function';"
            ).fetchall()
        ]
        assert ("process_order", "CNT-APP") in syms

        # Provenance precedence check in DB: ast_symbol cannot downgrade ast_import
        upsert_edge(conn, "CNT-APP", "CNT-APP", "implements", "ast_import", "real_pkg/service.py:1")
        upsert_edge(conn, "CNT-APP", "CNT-APP", "implements", "ast_symbol", "real_pkg/service.py:2")
        prov_row = conn.execute(
            "SELECT provenance FROM edges WHERE source_id = 'CNT-APP' AND target_id = 'CNT-APP' AND rel_type = 'implements';"
        ).fetchone()
        assert prov_row is not None and prov_row[0] == "ast_import"
    finally:
        sym_idx.close()

    # 4. eidos.yaml workspace.exclude add/remove parity & moving non-src package_path prunes zombies
    cfg_repo = tmp_path / "cfg_repo"
    init_repository(cfg_repo, title="Config Exclude Repo")
    (cfg_repo / "lib_custom").mkdir()
    (cfg_repo / "lib_custom" / "foo.py").write_text("def foo_fn() -> int:\n    return 1\n", encoding="utf-8")
    (cfg_repo / "lib_other").mkdir()
    (cfg_repo / "lib_other" / "bar.py").write_text("def bar_fn() -> int:\n    return 2\n", encoding="utf-8")
    cnt_c = create_spec(cfg_repo / "eidos", "container", "CNT-C", title="Custom C")
    c_txt = cnt_c.read_text(encoding="utf-8")
    if "source_path:" in c_txt:
        c_txt = c_txt.replace("source_path: src", "source_path: lib_other")
    else:
        c_txt = c_txt.replace("status: active", "status: active\nsource_path: lib_other")
    cnt_c.write_text(c_txt, encoding="utf-8")
    eidos_yaml = cfg_repo / "eidos" / "eidos.yaml"
    eidos_yaml.write_text("version: 1\nworkspace:\n  exclude:\n    - lib_other/\n", encoding="utf-8")

    cfg_idx = ArchitecturalIndex(
        db_path=cfg_repo / "eidos" / ".cache" / "index.db", repo_root=cfg_repo, eidos_dir=cfg_repo / "eidos"
    )
    try:
        cfg_idx.sync(force=True)
        conn = cfg_idx._get_connection()
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = 'lib_other/bar.py';").fetchone() is None
        )

        # Removing eidos.yaml re-populates symbol_mappings, indexed_files, and code_symbols incrementally
        eidos_yaml.unlink()
        assert cfg_idx.is_dirty()[0] is True
        cfg_idx.sync()
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = 'lib_other/bar.py';").fetchone()
            is not None
        )
        assert (
            conn.execute("SELECT symbol FROM code_symbols WHERE symbol = 'bar_fn' AND entity_id = 'CNT-C';").fetchone()
            is not None
        )

        # Moving CNT-C from lib_other to lib_custom prunes zombie lib_other/bar.py
        cnt_c.write_text(
            cnt_c.read_text(encoding="utf-8").replace("source_path: lib_other", "source_path: lib_custom"),
            encoding="utf-8",
        )
        cfg_idx.sync()
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = 'lib_other/bar.py';").fetchone() is None
        )
        assert (
            conn.execute("SELECT rel_path FROM file_tokens_fts WHERE rel_path = 'lib_other/bar.py';").fetchone() is None
        )
        assert (
            conn.execute("SELECT symbol FROM code_symbols WHERE symbol = 'foo_fn' AND entity_id = 'CNT-C';").fetchone()
            is not None
        )

        # Adding workspace.exclude back removes lib_custom/foo.py and stale symbol_mappings incrementally
        eidos_yaml.write_text("version: 1\nworkspace:\n  exclude:\n    - lib_custom/\n", encoding="utf-8")
        cfg_idx.sync()
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = 'lib_custom/foo.py';").fetchone() is None
        )
        assert (
            conn.execute(
                "SELECT symbol FROM symbol_mappings WHERE entity_id = 'CNT-C' AND symbol = 'lib_custom';"
            ).fetchone()
            is None
        )
    finally:
        cfg_idx.close()

    # 5. Polyglot manifest dirty detection: .csproj <ProjectReference> & go.mod edits mark index dirty
    net_repo = tmp_path / "net_repo"
    init_repository(net_repo, title="DotNet Repo")
    (net_repo / "src" / "Api").mkdir(parents=True)
    (net_repo / "src" / "Core").mkdir(parents=True)
    (net_repo / "src" / "Api" / "Api.cs").write_text("namespace Api { public class Controller {} }\n", encoding="utf-8")
    (net_repo / "src" / "Core" / "Core.cs").write_text("namespace Core { public class Engine {} }\n", encoding="utf-8")
    api_proj = net_repo / "src" / "Api" / "Api.csproj"
    core_proj = net_repo / "src" / "Core" / "Core.csproj"
    api_proj.write_text('<Project Sdk="Microsoft.NET.Sdk"><ItemGroup></ItemGroup></Project>\n', encoding="utf-8")
    core_proj.write_text('<Project Sdk="Microsoft.NET.Sdk"></Project>\n', encoding="utf-8")
    for cid, sp in (("CNT-API", "src/Api"), ("CNT-CORE", "src/Core")):
        p_c = create_spec(net_repo / "eidos", "container", cid, title=cid)
        txt_c = p_c.read_text(encoding="utf-8")
        if "source_path:" in txt_c:
            import re

            txt_c = re.sub(r"^source_path:.*$", f"source_path: {sp}", txt_c, flags=re.MULTILINE)
        else:
            txt_c = txt_c.replace("status: draft", f"status: active\nsource_path: {sp}")
        p_c.write_text(txt_c, encoding="utf-8")

    net_idx = ArchitecturalIndex(
        db_path=net_repo / "eidos" / ".cache" / "index.db", repo_root=net_repo, eidos_dir=net_repo / "eidos"
    )
    try:
        net_idx.sync(force=True)
        conn = net_idx._get_connection()
        assert net_idx.is_dirty()[0] is False
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'CNT-API' AND target_id = 'CNT-CORE' AND rel_type = 'depends_on';"
            ).fetchone()
            is None
        )

        api_proj.write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup><ProjectReference Include="../Core/Core.csproj" /></ItemGroup></Project>\n',
            encoding="utf-8",
        )
        assert net_idx.is_dirty()[0] is True
        net_idx.sync()
        assert net_idx.is_dirty()[0] is False
        assert (
            conn.execute(
                "SELECT 1 FROM edges WHERE source_id = 'CNT-API' AND target_id = 'CNT-CORE' AND rel_type = 'depends_on';"
            ).fetchone()
            is not None
        )
    finally:
        net_idx.close()

    # 6. Bounded shortest-path BFS on cyclic/hub graph at depth=4 + git_cochange 1-hop leaf semantics
    bfs_repo = tmp_path / "bfs_repo"
    init_repository(bfs_repo, title="BFS Repo")
    for i in range(6):
        create_spec(bfs_repo / "eidos", "container", f"CNT-N{i}", title=f"Node {i}")
    bfs_idx = ArchitecturalIndex(
        db_path=bfs_repo / "eidos" / ".cache" / "index.db", repo_root=bfs_repo, eidos_dir=bfs_repo / "eidos"
    )
    try:
        bfs_idx.sync(force=True)
        conn = bfs_idx._get_connection()
        # Dense cyclic clique + cochange leaf
        for i in range(5):
            for j in range(5):
                if i != j:
                    upsert_edge(conn, f"CNT-N{i}", f"CNT-N{j}", "depends_on", "declared_spec", "clique")
        upsert_edge(conn, "CNT-N0", "CNT-N5", "co_changed_with", "git_cochange", "cochange")
        res = execute_k_hop_traversal(conn, "CNT-N0", max_depth=4, min_confidence="inferred")
        by_id = {r["id"]: r for r in res}
        assert by_id["CNT-N0"]["depth"] == 0
        assert by_id["CNT-N1"]["depth"] == 1 and by_id["CNT-N1"]["provenance"] == "declared_spec"
        assert by_id["CNT-N5"]["depth"] == 1 and by_id["CNT-N5"]["provenance"] == "git_cochange"
        # Under min_confidence='derived', git_cochange leaf is excluded
        res_der = execute_k_hop_traversal(conn, "CNT-N0", max_depth=4, min_confidence="derived")
        assert "CNT-N5" not in {r["id"] for r in res_der}
    finally:
        bfs_idx.close()

    # 7. Memory freshness cache: db_path=None via compute_governance_health persists cache,
    #    and shallow-clone unverifiable verdicts cache & invalidate when .git/shallow changes
    mem_repo = tmp_path / "mem_repo"
    mem_repo.mkdir()
    _git(mem_repo, "init")
    init_repository(mem_repo, title="Mem Cache Repo")
    (mem_repo / "src").mkdir(exist_ok=True)
    (mem_repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(mem_repo, "add", ".")
    _git(mem_repo, "commit", "-m", "initial")
    add_memory(
        mem_repo / "eidos",
        title="Cache check note",
        category="feedback",
        summary="Verify freshness cache writes.",
        guidance="Check cache rows.",
        paths=["src/app.py"],
    )
    mem_idx = ArchitecturalIndex(
        db_path=mem_repo / "eidos" / ".cache" / "index.db", repo_root=mem_repo, eidos_dir=mem_repo / "eidos"
    )
    try:
        mem_idx.sync(force=True)
        conn = mem_idx._get_connection()
        health = compute_governance_health(conn, mem_repo, mem_repo / "eidos")
        assert health["memory_audit"]["fresh"] == 1
        assert conn.execute("SELECT COUNT(*) FROM memory_freshness_cache;").fetchone()[0] == 1

        # Simulate shallow clone with unreachable verified_commit -> cached on 1st call, 0 git merge-base calls on 2nd
        shallow_file = mem_repo / ".git" / "shallow"
        shallow_file.write_text("0000000000000000000000000000000000000000\n", encoding="utf-8")
        fm_unreach = {
            "id": "MEM-SHALLOW",
            "status": "active",
            "verified_commit": "deadbeefdeadbeefdeadbeefdeadbeefdeadbeef",
            "verified_at": "2026-01-01",
            "targets": {"paths": ["src/app.py"], "entities": []},
        }
        v1 = resolve_memory_freshness_batch(mem_repo, [("MEM-SHALLOW", fm_unreach)], set(), conn=conn)
        assert v1["MEM-SHALLOW"][0] == "unverifiable"
        assert (
            conn.execute("SELECT head_sha FROM memory_freshness_cache WHERE memory_id = 'MEM-SHALLOW';")
            .fetchone()[0]
            .endswith(f":{shallow_file.stat().st_size}")
        )

        # Second call hits SQLite cache without invoking evaluate_memory_freshness
        import eidos.core.index.context.memories as mem_mod

        called = False

        def _boom(*_a: object, **_kw: object) -> tuple[str, str]:
            nonlocal called
            called = True
            return ("unverifiable", "boom")

        monkeypatch.setattr(mem_mod, "evaluate_memory_freshness", _boom)
        v2 = resolve_memory_freshness_batch(mem_repo, [("MEM-SHALLOW", fm_unreach)], set(), conn=conn)
        assert v2["MEM-SHALLOW"][0] == "unverifiable" and called is False

        # Removing .git/shallow invalidates cached unverifiable verdict
        shallow_file.unlink()
        resolve_memory_freshness_batch(mem_repo, [("MEM-SHALLOW", fm_unreach)], set(), conn=conn)
        assert called is True
    finally:
        mem_idx.close()


def test_stage2_index_sync_edge_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover Stage 2 review fixes: polyglot manifest symmetry, worktree commondir/shallow, transient errors, symlinked literal owned_paths, bracket globs, and dot-prefixed test_binding."""
    import eidos.core.index.context.memories as mem_mod
    from eidos.core.index.context.memories import _compute_git_head_cache_key
    from eidos.core.index.sync.code_graph import _check_polyglot_manifests_dirty

    # 1. Polyglot manifests: go.mod, root Cargo.toml, 1-level subdir Cargo.toml, and workspace.exclude parity
    poly_repo = tmp_path / "poly_repo"
    init_repository(poly_repo, title="Polyglot Repo")
    (poly_repo / "go.mod").write_text("module example.com/app\ngo 1.22\n", encoding="utf-8")
    (poly_repo / "svc").mkdir()
    (poly_repo / "svc" / "Cargo.toml").write_text('[package]\nname = "svc"\nversion = "0.1.0"\n', encoding="utf-8")
    (poly_repo / "ignored_svc").mkdir()
    (poly_repo / "ignored_svc" / "Cargo.toml").write_text(
        '[package]\nname = "ignored"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (poly_repo / "eidos" / "eidos.yaml").write_text(
        "version: 1\nworkspace:\n  exclude:\n    - ignored_svc/\n", encoding="utf-8"
    )
    poly_idx = ArchitecturalIndex(
        db_path=poly_repo / "eidos" / ".cache" / "index.db", repo_root=poly_repo, eidos_dir=poly_repo / "eidos"
    )
    try:
        poly_idx.sync(force=True)
        # Must converge cleanly (no infinite dirty loop from asymmetric manifest discovery)
        assert poly_idx.is_dirty()[0] is False
        # Editing excluded manifest must NOT mark index dirty
        (poly_repo / "ignored_svc" / "Cargo.toml").write_text(
            '[package]\nname = "ignored"\nversion = "0.2.0"\n', encoding="utf-8"
        )
        assert poly_idx.is_dirty()[0] is False
        # Editing root go.mod marks index dirty and clears after sync
        (poly_repo / "go.mod").write_text("module example.com/app\ngo 1.23\n", encoding="utf-8")
        assert poly_idx.is_dirty()[0] is True
        poly_idx.sync()
        assert poly_idx.is_dirty()[0] is False
        # Editing 1-level subdir Cargo.toml marks index dirty and clears after sync
        (poly_repo / "svc" / "Cargo.toml").write_text('[package]\nname = "svc"\nversion = "0.2.0"\n', encoding="utf-8")
        assert poly_idx.is_dirty()[0] is True
        poly_idx.sync()
        assert poly_idx.is_dirty()[0] is False
        # Direct helper check with excluded dirs
        assert (
            _check_polyglot_manifests_dirty(
                poly_idx._get_connection(), poly_repo, ws_exclude=["ignored_svc/"], source_rel_paths=[]
            )[0]
            is False
        )
    finally:
        poly_idx.close()

    # 2. Symlinked parent dir for literal owned_paths + bracket-glob owned_paths + dot-prefixed test_binding
    edge_repo = tmp_path / "edge_repo"
    init_repository(edge_repo, title="Edge Paths Repo")
    (edge_repo / "real_dir").mkdir()
    (edge_repo / "real_dir" / "lit.py").write_text("def lit_fn() -> int:\n    return 1\n", encoding="utf-8")
    (edge_repo / "sym_dir").symlink_to(edge_repo / "real_dir")
    (edge_repo / "pkg_a").mkdir()
    (edge_repo / "pkg_a" / "mod.py").write_text("def br_fn() -> int:\n    return 2\n", encoding="utf-8")
    inv_dot_id = "INV-" + "DOT-TEST"
    (edge_repo / ".tests").mkdir()
    (edge_repo / ".tests" / "test_dot.py").write_text(
        f"# {inv_dot_id}\ndef test_dot_inv() -> None:\n    assert True\n", encoding="utf-8"
    )
    cmp_path = create_spec(edge_repo / "eidos", "component", "CMP-EDGE", title="Edge Component")
    cmp_txt = cmp_path.read_text(encoding="utf-8")
    cmp_txt = cmp_txt.replace(
        "status: draft\nsource_path: src",
        "status: active\nsource_path:\n  - sym_dir/lit.py\n  - pkg_a",
    )
    cmp_path.write_text(cmp_txt, encoding="utf-8")
    cap_path = create_spec(edge_repo / "eidos", "capability", "CAP-DOT", title="Dot Test Cap")
    cap_txt = cap_path.read_text(encoding="utf-8")
    cap_txt = cap_txt.replace(
        "status: draft",
        f"status: active\ninvariants:\n  - id: {inv_dot_id}\n    rule: Dot test dir retained.\n    test_binding: ./.tests/test_dot.py::test_dot_inv",
    )
    cap_path.write_text(cap_txt, encoding="utf-8")
    edge_idx = ArchitecturalIndex(
        db_path=edge_repo / "eidos" / ".cache" / "index.db", repo_root=edge_repo, eidos_dir=edge_repo / "eidos"
    )
    try:
        edge_idx.sync(force=True)
        conn = edge_idx._get_connection()
        syms = {
            r["symbol"]
            for r in conn.execute("SELECT symbol FROM code_symbols WHERE entity_id = 'CMP-EDGE';").fetchall()
        }
        assert "lit_fn" in syms
        assert "br_fn" in syms
        # Switch pkg_a -> root-level bracket glob pkg_[ab]/mod.py: incremental dirty check must retain pkg_a/mod.py and .tests/test_dot.py
        cmp_path.write_text(
            cmp_path.read_text(encoding="utf-8").replace("  - pkg_a", "  - pkg_[ab]/mod.py"),
            encoding="utf-8",
        )
        os.utime(cmp_path, (cmp_path.stat().st_atime + 2.0, cmp_path.stat().st_mtime + 2.0))
        edge_idx.sync()
        assert edge_idx.is_dirty()[0] is False
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = 'pkg_a/mod.py';").fetchone() is not None
        )
        assert (
            conn.execute("SELECT rel_path FROM indexed_files WHERE rel_path = '.tests/test_dot.py';").fetchone()
            is not None
        )
        # Code-only edit to a test file must still re-index its symbols in Phase 6 without full walk
        dot_test = edge_repo / ".tests" / "test_dot.py"
        dot_test.write_text(
            f"# {inv_dot_id}\ndef test_dot_inv() -> None:\n    assert True\n\ndef test_dot_added() -> None:\n    assert True\n",
            encoding="utf-8",
        )
        os.utime(dot_test, (dot_test.stat().st_atime + 2.0, dot_test.stat().st_mtime + 2.0))
        edge_idx.sync()
        test_syms = {
            r["symbol"]
            for r in conn.execute("SELECT symbol FROM code_symbols WHERE file_path = '.tests/test_dot.py';").fetchall()
        }
        assert "test_dot_added" in test_syms
    finally:
        edge_idx.close()

    # 3. Worktree .git file + commondir/shallow + empty .git file + transient error not cached
    wt_common = tmp_path / "wt_common"
    wt_common.mkdir()
    wt_gitdir = wt_common / "worktrees" / "wt1"
    wt_gitdir.mkdir(parents=True)
    (wt_gitdir / "commondir").write_text("../..\n", encoding="utf-8")
    common_shallow = wt_common / "shallow"
    common_shallow.write_text("0000000000000000000000000000000000000000\n", encoding="utf-8")
    wt_root = tmp_path / "wt_worktree"
    wt_root.mkdir()
    (wt_root / ".git").write_text(f"gitdir: {wt_gitdir}\n", encoding="utf-8")
    key_wt = _compute_git_head_cache_key(wt_root, "abc123")
    assert key_wt.startswith("abc123|shallow:")
    assert key_wt.endswith(f":{common_shallow.stat().st_size}")

    # Empty .git file must not raise IndexError
    empty_git = tmp_path / "empty_git"
    empty_git.mkdir()
    (empty_git / ".git").write_text("", encoding="utf-8")
    assert _compute_git_head_cache_key(empty_git, "abc123") == "abc123"

    # Transient 'could not compute...' unverifiable error must NOT be written to memory_freshness_cache
    tr_repo = tmp_path / "tr_repo"
    tr_repo.mkdir()
    _git(tr_repo, "init")
    init_repository(tr_repo, title="Transient Repo")
    (tr_repo / "src").mkdir(exist_ok=True)
    (tr_repo / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(tr_repo, "add", ".")
    _git(tr_repo, "commit", "-m", "init")
    tr_idx = ArchitecturalIndex(
        db_path=tr_repo / "eidos" / ".cache" / "index.db", repo_root=tr_repo, eidos_dir=tr_repo / "eidos"
    )
    try:
        tr_idx.sync(force=True)
        conn = tr_idx._get_connection()
        monkeypatch.setattr(
            mem_mod,
            "evaluate_memory_freshness",
            lambda *_a, **_kw: ("unverifiable", "could not compute git commit drift (git timed out)"),
        )
        fm_tr = {
            "id": "MEM-TRANSIENT",
            "status": "active",
            "verified_commit": "0000000",
            "verified_at": "2026-01-01",
            "targets": {"paths": ["src/a.py"], "entities": []},
        }
        res = resolve_memory_freshness_batch(tr_repo, [("MEM-TRANSIENT", fm_tr)], set(), conn=conn)
        assert res["MEM-TRANSIENT"][0] == "unverifiable"
        assert (
            conn.execute("SELECT 1 FROM memory_freshness_cache WHERE memory_id = 'MEM-TRANSIENT';").fetchone() is None
        )
    finally:
        tr_idx.close()


def test_polyglot_manifests_dirty_parity_with_nested_test_projects(tmp_path: Path) -> None:
    """Verify check_index_dirty and sync_index stay in parity when Go/Rust/.NET manifests live under nested code/test trees."""
    # 1. Deep .NET skeleton under a non-src container source_path (exercises both doc_type IN ('code/source', 'code/test')
    #    and Phase 6 test-discovery refresh on force=True rebuilds + co-change fast-path guard on git commits).
    dotnet_repo = tmp_path / "dotnet_deep_repo"
    dotnet_repo.mkdir()
    _git(dotnet_repo, "init")
    init_repository(dotnet_repo, title="Dotnet Deep Repo")

    skel_src = dotnet_repo / "apps" / "idp" / "skeleton" / "src"
    skel_tests = dotnet_repo / "apps" / "idp" / "skeleton" / "tests"
    skel_src.mkdir(parents=True)
    skel_tests.mkdir(parents=True)
    (skel_src / "Service.csproj").write_text('<Project Sdk="Microsoft.NET.Sdk"></Project>\n', encoding="utf-8")
    (skel_src / "Program.cs").write_text("namespace Demo; public class Program {}\n", encoding="utf-8")
    tests_csproj = skel_tests / "Tests.csproj"
    tests_csproj.write_text('<Project Sdk="Microsoft.NET.Sdk"></Project>\n', encoding="utf-8")
    (skel_tests / "AppTests.cs").write_text("namespace Demo.Tests; public class AppTests {}\n", encoding="utf-8")

    cnt_path = dotnet_repo / "eidos" / "architecture" / "containers" / "idp.md"
    cnt_path.parent.mkdir(parents=True, exist_ok=True)
    cnt_path.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-IDP\n"
        "title: IDP Templates\n"
        "status: active\n"
        "container_type: library\n"
        "runtime: .NET\n"
        "domain: DOM-CORE\n"
        "source_path:\n"
        "  - apps/idp\n"
        "---\n"
        "# IDP Templates\n",
        encoding="utf-8",
    )

    _git(dotnet_repo, "add", ".")
    _git(dotnet_repo, "commit", "-m", "init dotnet skeleton")

    idx = ArchitecturalIndex(
        db_path=dotnet_repo / "eidos" / ".cache" / "index.db",
        repo_root=dotnet_repo,
        eidos_dir=dotnet_repo / "eidos",
    )
    try:
        idx.sync()
        conn = idx._get_connection()
        doc_types = {row[0]: row[1] for row in conn.execute("SELECT rel_path, doc_type FROM indexed_files;").fetchall()}
        assert doc_types.get("apps/idp/skeleton/src/Program.cs") == "code/source"
        assert doc_types.get("apps/idp/skeleton/tests/AppTests.cs") == "code/test"
        assert idx.is_dirty() == (False, [], [])
        assert idx.sync().was_clean is True

        # force=True wipes symbol_mappings before is_dirty(), so apps/idp/.../AppTests.cs is discovered in Phase 6.
        # Phase 6 must refresh polyglot_manifests_sha256 so force=True converges cleanly in a single pass.
        idx.sync(force=True)
        assert idx.is_dirty() == (False, [], [])

        # Editing Tests.csproj AND advancing Git HEAD must NOT take the cochange-only fast path;
        # sync() must update polyglot_manifests_sha256 and settle clean immediately.
        tests_csproj.write_text(
            '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><RootNamespace>Demo.Tests</RootNamespace></PropertyGroup></Project>\n',
            encoding="utf-8",
        )
        _git(dotnet_repo, "add", ".")
        _git(dotnet_repo, "commit", "-m", "update test csproj")
        assert idx.is_dirty()[0] is True
        idx.sync()
        assert idx.is_dirty() == (False, [], [])

        # Excluding the template tree via workspace.exclude must settle clean and ignore later edits.
        (dotnet_repo / "eidos" / "eidos.yaml").write_text(
            "version: 1\nworkspace:\n  exclude:\n    - apps/idp/skeleton/**\n",
            encoding="utf-8",
        )
        idx.sync()
        assert idx.is_dirty() == (False, [], [])
        tests_csproj.write_text('<Project Sdk="Microsoft.NET.Sdk"><!-- excluded --></Project>\n', encoding="utf-8")
        assert idx.is_dirty() == (False, [], [])
    finally:
        idx.close()

    # 2. Nested Go test module (depth >= 2) and nested Rust test crate (depth >= 2)
    go_rust_repo = tmp_path / "go_rust_nested_tests"
    go_rust_repo.mkdir()
    init_repository(go_rust_repo, title="Go Rust Nested Tests")
    (go_rust_repo / "src" / "pkg").mkdir(parents=True)
    (go_rust_repo / "src" / "pkg" / "app.go").write_text("package pkg\nfunc Foo() {}\n", encoding="utf-8")
    (go_rust_repo / "src" / "lib.rs").write_text("pub fn a() {}\n", encoding="utf-8")

    go_test_dir = go_rust_repo / "tests" / "e2e" / "sub"
    go_test_dir.mkdir(parents=True)
    go_test_mod = go_test_dir / "go.mod"
    go_test_mod.write_text("module example.com/e2e\ngo 1.22\n", encoding="utf-8")
    (go_test_dir / "e2e_test.go").write_text("package sub\nfunc TestFoo() {}\n", encoding="utf-8")

    rs_test_dir = go_rust_repo / "tests" / "integ" / "sub"
    rs_test_dir.mkdir(parents=True)
    rs_test_toml = rs_test_dir / "Cargo.toml"
    rs_test_toml.write_text('[package]\nname = "integ_sub"\nversion = "0.1.0"\n', encoding="utf-8")
    (rs_test_dir / "foo_test.rs").write_text("fn test_a() {}\n", encoding="utf-8")

    gr_idx = ArchitecturalIndex(
        db_path=go_rust_repo / "eidos" / ".cache" / "index.db",
        repo_root=go_rust_repo,
        eidos_dir=go_rust_repo / "eidos",
    )
    try:
        gr_idx.sync()
        assert gr_idx.is_dirty() == (False, [], [])
        gr_idx.sync(force=True)
        assert gr_idx.is_dirty() == (False, [], [])

        go_test_mod.write_text("module example.com/e2e\ngo 1.23\n", encoding="utf-8")
        assert gr_idx.is_dirty()[0] is True
        gr_idx.sync()
        assert gr_idx.is_dirty() == (False, [], [])

        rs_test_toml.write_text('[package]\nname = "integ_sub"\nversion = "0.2.0"\n', encoding="utf-8")
        assert gr_idx.is_dirty()[0] is True
        gr_idx.sync()
        assert gr_idx.is_dirty() == (False, [], [])
    finally:
        gr_idx.close()

    # 3. Nested PHP test composer.json discovered in Phase 6 on force=True rebuild
    php_repo = tmp_path / "php_nested_test_repo"
    php_repo.mkdir()
    init_repository(php_repo, title="PHP Nested Tests")
    php_test_dir = php_repo / "apps" / "web" / "tests" / "sub"
    php_test_dir.mkdir(parents=True)
    php_composer = php_test_dir / "composer.json"
    php_composer.write_text('{"name": "demo/tests"}\n', encoding="utf-8")
    (php_test_dir / "AppTest.php").write_text("<?php class AppTest {}\n", encoding="utf-8")
    php_cnt = php_repo / "eidos" / "architecture" / "containers" / "web.md"
    php_cnt.parent.mkdir(parents=True, exist_ok=True)
    php_cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-WEB\n"
        "title: Web\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: PHP\n"
        "domain: DOM-CORE\n"
        "source_path:\n"
        "  - apps/web\n"
        "---\n"
        "# Web\n",
        encoding="utf-8",
    )
    php_idx = ArchitecturalIndex(
        db_path=php_repo / "eidos" / ".cache" / "index.db",
        repo_root=php_repo,
        eidos_dir=php_repo / "eidos",
    )
    try:
        php_idx.sync(force=True)
        assert php_idx.is_dirty() == (False, [], [])
        php_composer.write_text('{"name": "demo/tests", "version": "1.0.0"}\n', encoding="utf-8")
        assert php_idx.is_dirty()[0] is True
        php_idx.sync()
        assert php_idx.is_dirty() == (False, [], [])
    finally:
        php_idx.close()
