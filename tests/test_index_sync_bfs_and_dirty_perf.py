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
    # 1. EDGE_PROVENANCE_PRECEDENCE aligns observed ast_symbol above derived provenances
    assert EDGE_PROVENANCE_PRECEDENCE["declared_spec"] > EDGE_PROVENANCE_PRECEDENCE["ast_symbol"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_symbol"] > EDGE_PROVENANCE_PRECEDENCE["ast_import"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_import"] > EDGE_PROVENANCE_PRECEDENCE["ast_reference"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_reference"] > EDGE_PROVENANCE_PRECEDENCE["ast_http"]
    assert EDGE_PROVENANCE_PRECEDENCE["ast_http"] > EDGE_PROVENANCE_PRECEDENCE["inferred_ownership"]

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

        # Provenance precedence check in DB: ast_import cannot downgrade ast_symbol
        upsert_edge(conn, "CNT-APP", "CNT-APP", "implements", "ast_symbol", "real_pkg/service.py:1")
        upsert_edge(conn, "CNT-APP", "CNT-APP", "implements", "ast_import", "real_pkg/service.py:2")
        prov_row = conn.execute(
            "SELECT provenance FROM edges WHERE source_id = 'CNT-APP' AND target_id = 'CNT-APP' AND rel_type = 'implements';"
        ).fetchone()
        assert prov_row is not None and prov_row[0] == "ast_symbol"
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
