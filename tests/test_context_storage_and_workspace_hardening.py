"""Regression tests for Track 3B context read-only retrieval, storage recovery, workspace containment, and docs parity."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from eidos.core.index.context import build_tiered_context_slice
from eidos.core.index.context.memories import _best_path_anchor_score, resolve_memory_freshness_batch
from eidos.core.index.eval_harness import _open_readonly_connection
from eidos.core.index.graph import storage as storage_mod
from eidos.core.index.graph.fts_query import execute_fts_query
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.hotspots import compute_architectural_hotspots, detect_shadow_boundary_violations
from eidos.core.index.graph.storage import open_cache_connection
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.project_git import _list_gitignored_dirs
from eidos.core.workspace.project_globs import (
    escape_literal_bracket_segments,
    match_path_pattern,
    match_pattern_with_literal_brackets,
)
from eidos.core.workspace.project_paths import is_excluded_by_config, normalize_repo_rel_path
from eidos.core.workspace.safe_fs import safe_rmtree
from eidos.core.workspace.workspace_context import resolve_workspace_context
from eidos.plugin.agents_md import project_claude_import_block
from eidos.plugin.managed_block import BlockStatus


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "CI Bot")


def test_x1_readonly_memory_freshness_never_writes_to_index_db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """X1: resolve_memory_freshness_batch and build_tiered_context_slice never write on ?mode=ro or persist=False."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    head_sha = _git(repo, "rev-parse", "HEAD").stdout.strip()

    mem_dir = eidos_dir / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    (mem_dir / "mem-2026-001.md").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-2026-001\n"
        "title: App memory\n"
        "category: feedback\n"
        "status: active\n"
        "summary: Check src/app.py\n"
        "verified_at: '2026-01-01'\n"
        f"verified_commit: {head_sha}\n"
        "targets:\n"
        "  paths:\n"
        "    - src/app.py\n"
        "---\n"
        "# Memory: App memory\n\n"
        "## Guidance\nAlways check app.py.\n",
        encoding="utf-8",
    )

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)

    save_calls: list[tuple] = []
    orig_save = __import__(
        "eidos.core.index.context.memories", fromlist=["save_memory_freshness_cache"]
    ).save_memory_freshness_cache

    def _spy_save(*args, **kwargs):
        save_calls.append((args, kwargs))
        return orig_save(*args, **kwargs)

    monkeypatch.setattr("eidos.core.index.context.memories.save_memory_freshness_cache", _spy_save)

    ro_conn = _open_readonly_connection(idx.db_path)
    try:
        # Direct call with read-only connection must not persist
        fm = {
            "id": "MEM-2026-001",
            "verified_at": "2026-01-01",
            "verified_commit": head_sha,
            "targets": {"paths": ["src/app.py"]},
        }
        verdicts = resolve_memory_freshness_batch(
            repo,
            [("MEM-2026-001", fm)],
            {"MEM-2026-001"},
            conn=ro_conn,
            db_path=None,
            eidos_dir=eidos_dir,
        )
        assert verdicts["MEM-2026-001"][0] == "fresh"
        assert save_calls == []

        # build_tiered_context_slice with persist_memory_freshness=False on RW conn must not persist
        build_tiered_context_slice(idx, files=["src/app.py"], persist_memory_freshness=False)
        assert save_calls == []

        # build_tiered_context_slice with ro_conn must not persist
        build_tiered_context_slice(idx, files=["src/app.py"], conn=ro_conn)
        assert save_calls == []
    finally:
        ro_conn.close()

    # Bare ?mode=ro connection without PRAGMA query_only also never persists when db_path=None
    bare_ro = sqlite3.connect(f"file:{idx.db_path}?mode=ro", uri=True)
    bare_ro.row_factory = sqlite3.Row
    try:
        verdicts_bare = resolve_memory_freshness_batch(
            repo,
            [("MEM-2026-001", fm)],
            {"MEM-2026-001"},
            conn=bare_ro,
            db_path=None,
            eidos_dir=eidos_dir,
        )
        assert verdicts_bare["MEM-2026-001"][0] == "fresh"
        assert save_calls == []
    finally:
        bare_ro.close()


def test_x2_readonly_fts_preserves_semantic_query_encoding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """X2: allow_refresh=False skips inline embedding refresh while preserving real eidos_dir for encode_semantic_query."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"
    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)

    refresh_calls: list[Path] = []
    encode_calls: list[tuple[str, Path | None]] = []

    monkeypatch.setattr(
        "eidos.core.index.semantic._refresh_stale_embeddings_for_query",
        lambda _conn, ed: refresh_calls.append(ed),
    )
    monkeypatch.setattr("eidos.core.index.semantic.is_semantic_index_complete", lambda _conn: True)

    def _fake_encode(text: str, ed: Path | None):
        encode_calls.append((text, ed))
        return [1.0, 0.0]

    monkeypatch.setattr("eidos.core.index.semantic.encode_semantic_query", _fake_encode)
    monkeypatch.setattr("eidos.core.index.semantic.query_semantic_embeddings", lambda *_a, **_k: [])

    ro_conn = _open_readonly_connection(idx.db_path)
    try:
        execute_fts_query(ro_conn, "architecture", eidos_dir=eidos_dir, allow_refresh=False)
        assert refresh_calls == []
        assert encode_calls and encode_calls[-1][1] == eidos_dir

        encode_calls.clear()
        build_tiered_context_slice(
            idx,
            task="architecture",
            use_semantic=True,
            persist_memory_freshness=False,
            conn=ro_conn,
        )
        assert refresh_calls == []
        assert any(ed == eidos_dir for _, ed in encode_calls)
    finally:
        ro_conn.close()


def test_x3_cap_owned_direct_invariant_populates_components_at_anchor(tmp_path: Path) -> None:
    """X3: Querying a CAP-*-owned direct invariant expands implementing components even at --tier anchor."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"

    cnt = eidos_dir / "architecture" / "containers" / "billing.md"
    cnt.parent.mkdir(parents=True, exist_ok=True)
    cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/billing/\n"
        "---\n"
        "# Container: Billing Service\n",
        encoding="utf-8",
    )
    sample_inv_id = "-".join(("INV", "SAMPLE", "INVOICE", "RULE"))
    cap = eidos_dir / "capabilities" / "invoicing.md"
    cap.parent.mkdir(parents=True, exist_ok=True)
    cap.write_text(
        "---\n"
        "type: product/capability\n"
        "id: CAP-INVOICING\n"
        "title: Invoicing\n"
        "status: active\n"
        "domain: DOM-CORE\n"
        "technical:\n"
        "  containers:\n"
        "    - CNT-BILLING\n"
        "  invariants:\n"
        f"    - id: {sample_inv_id}\n"
        "      rule: Invoices must be immutable once finalized.\n"
        "      test_binding: tests/test_invoice.py::test_immutable\n"
        "---\n"
        "# Capability: Invoicing\n",
        encoding="utf-8",
    )
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_invoice.py").write_text("def test_immutable():\n    assert True\n", encoding="utf-8")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)

    anchor_slice = build_tiered_context_slice(idx, component=sample_inv_id, tier="anchor")
    comp_ids = [c["id"] for c in anchor_slice.components]
    assert "CNT-BILLING" in comp_ids
    assert anchor_slice.token_estimate > 0


def test_x4_concurrent_corruption_recovery_waits_and_retries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """X4: open_cache_connection waits with bounded retry when another process holds lock and retries after release."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "index.db"
    db_path.write_text("corrupt", encoding="utf-8")

    lock_calls: list[bool] = []
    connect_calls = {"n": 0}
    rebuilt = {"done": False}
    real_connect = sqlite3.connect

    @contextlib.contextmanager
    def _fake_lock(_path: Path, *, non_blocking: bool = False, notify_wait: bool = False):
        lock_calls.append(non_blocking)
        if non_blocking and len(lock_calls) == 1:
            # First non-blocking try sees peer holding lock
            yield False
            return
        if not rebuilt["done"]:
            # Winner process finished rebuilding corrupt file and released the lock
            db_path.unlink(missing_ok=True)
            rebuilt["done"] = True
        yield True

    def _flaky_connect(*args, **kwargs):
        connect_calls["n"] += 1
        if connect_calls["n"] == 1:
            raise sqlite3.DatabaseError("file is not a database")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(storage_mod, "_advisory_db_lock", _fake_lock)
    monkeypatch.setattr(storage_mod.sqlite3, "connect", _flaky_connect)

    conn = open_cache_connection(db_path)
    try:
        assert lock_calls[:2] == [True, True]
        assert connect_calls["n"] >= 2
    finally:
        conn.close()


def test_x5_hotspots_resolves_relative_adoc_boundary_and_ratchet_refs(tmp_path: Path) -> None:
    """X5: hotspots.py threads source_file_path so relative ./container.md refs resolve in ratchets & shadow checks."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, force=True)
    eidos_dir = repo / "eidos"

    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "alpha.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-ALPHA\n"
        "title: Alpha\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/alpha/\n"
        "import_boundary:\n"
        "  deny:\n"
        "    - ./beta.md\n"
        "    - ./gamma.md\n"
        "---\n"
        "# Container: Alpha\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "beta.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BETA\n"
        "title: Beta\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/beta/\n"
        "import_boundary:\n"
        "  deny:\n"
        "    - ./alpha.md\n"
        "---\n"
        "# Container: Beta\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "gamma.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-GAMMA\n"
        "title: Gamma\n"
        "status: active\n"
        "container_type: service\n"
        "runtime: Python\n"
        "source_path: src/gamma/\n"
        "import_boundary:\n"
        "  deny:\n"
        "    - ./alpha.md\n"
        "---\n"
        "# Container: Gamma\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "alpha-svc.md").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-ALPHA-SVC\n"
        "title: Alpha Svc\n"
        "container: CNT-ALPHA\n"
        "status: active\n"
        "source_path: src/alpha/svc.py\n"
        "---\n"
        "# Component: Alpha Svc\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "arch.md").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-MAIN\n"
        "title: Main Architecture\n"
        "status: active\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: ./containers/alpha.md\n"
        "      target: ./containers/beta.md\n"
        "      max_imports: 3\n"
        "---\n"
        "# Architecture: Main\n",
        encoding="utf-8",
    )
    (repo / "src" / "alpha").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "beta").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "gamma").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "alpha" / "svc.py").write_text("def a() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "beta" / "svc.py").write_text("def b() -> int:\n    return 2\n", encoding="utf-8")
    (repo / "src" / "gamma" / "svc.py").write_text("def g() -> int:\n    return 3\n", encoding="utf-8")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)
    conn = idx._get_connection()

    hotspots = compute_architectural_hotspots(conn, repo, eidos_dir, limit=10)
    by_id = {h["entity_id"]: h for h in hotspots}
    assert by_id["CMP-ALPHA-SVC"]["ratchet_debt_count"] == 3

    # Verify relative ./gamma.md & ./alpha.md deny rules detect shadow boundary violation when cochange exists
    # (while CNT-ALPHA <-> CNT-BETA is excluded because its relative ratchet_baseline entry also resolved!)
    conn.execute(
        "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES ('status', 'ok'), ('total_weighted_commits', '10.0');"
    )
    conn.execute(
        "INSERT OR REPLACE INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts) "
        "VALUES ('src/alpha/svc.py', 5, 5.0, 1700000000), ('src/beta/svc.py', 5, 5.0, 1700000000), ('src/gamma/svc.py', 5, 5.0, 1700000000);"
    )
    conn.execute(
        "INSERT OR REPLACE INTO git_cochange_pairs (file_a, file_b, cochange_count, weighted_score, last_commit_ts) "
        "VALUES ('src/alpha/svc.py', 'src/beta/svc.py', 5, 5.0, 1700000000), ('src/alpha/svc.py', 'src/gamma/svc.py', 5, 5.0, 1700000000);"
    )
    conn.commit()
    shadows = detect_shadow_boundary_violations(conn, repo_root=repo)
    assert any({s["container_a"], s["container_b"]} == {"CNT-ALPHA", "CNT-GAMMA"} for s in shadows)
    assert not any({s["container_a"], s["container_b"]} == {"CNT-ALPHA", "CNT-BETA"} for s in shadows)


def test_w1_normalize_repo_rel_path_rejects_post_collapse_drive_prefix() -> None:
    """W1: normalize_repo_rel_path flags ./C:/... and a/../C:/... as escaped and is strictly idempotent."""
    for raw in ("./C:/Windows/System32", "a/../C:/Windows/System32", "a/../D:secret.txt"):
        norm1, esc1 = normalize_repo_rel_path(raw)
        assert esc1 is True
        norm2, esc2 = normalize_repo_rel_path(norm1)
        assert esc2 is True
        assert norm2 == norm1

    norm_ok, esc_ok = normalize_repo_rel_path("./src/a/../b/file.py")
    assert (norm_ok, esc_ok) == ("src/b/file.py", False)


def test_w2_workspace_context_fails_closed_on_broken_loop_eidos_and_symlink_repo_root(tmp_path: Path) -> None:
    """W2: resolve_workspace_context flags broken/looping eidos/ symlinks and directly symlinked repo_root."""
    # Broken eidos symlink inside repo passed as eidos_dir=repo
    repo_broken = tmp_path / "repo_broken"
    repo_broken.mkdir()
    os.symlink(str(tmp_path / "does_not_exist"), repo_broken / "eidos")
    ws_broken = resolve_workspace_context(eidos_dir=repo_broken)
    assert ws_broken.is_symlink_or_escape is True
    assert ws_broken.containment_error

    # Looping eidos symlink inside repo passed as eidos_dir=repo
    repo_loop = tmp_path / "repo_loop"
    repo_loop.mkdir()
    os.symlink("eidos", repo_loop / "eidos")
    ws_loop = resolve_workspace_context(eidos_dir=repo_loop)
    assert ws_loop.is_symlink_or_escape is True

    # Directly symlinked repo_root
    real_repo = tmp_path / "real_repo"
    (real_repo / "eidos").mkdir(parents=True)
    link_repo = tmp_path / "link_repo"
    os.symlink(str(real_repo), link_repo)
    ws_root_sym = resolve_workspace_context(repo_root=link_repo, eidos_dir=link_repo / "eidos")
    assert ws_root_sym.is_symlink_or_escape is True
    assert ws_root_sym.containment_error

    # Non-Eidos repo with symlinked `specs -> docs/openapi` must NOT trigger false containment error
    non_eidos = tmp_path / "non_eidos"
    (non_eidos / "docs" / "openapi").mkdir(parents=True)
    os.symlink(str(non_eidos / "docs" / "openapi"), non_eidos / "specs")
    ws_non_eidos = resolve_workspace_context(eidos_dir=non_eidos)
    assert ws_non_eidos.is_symlink_or_escape is False


def test_w3_symlink_loops_do_not_crash_gitignore_agents_md_or_exclude(tmp_path: Path) -> None:
    """W3: _list_gitignored_dirs, project_claude_import_block, and is_excluded_by_config survive symlink loops."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text("ignored_dir/\nloop_dir\n", encoding="utf-8")
    (repo / "ignored_dir").mkdir()
    (repo / "ignored_dir" / "x.txt").write_text("x", encoding="utf-8")
    os.symlink("loop_dir", repo / "loop_dir")
    _git(repo, "add", ".gitignore")
    _git(repo, "commit", "-m", "init")

    ignored = _list_gitignored_dirs(repo)
    assert (repo / "ignored_dir").resolve() in ignored

    # Symlink loop CLAUDE.md -> CLAUDE.md
    os.symlink("CLAUDE.md", repo / "CLAUDE.md")
    res = project_claude_import_block(repo)
    assert res is not None
    assert res.status == BlockStatus.SKIPPED

    # is_excluded_by_config with absolute symlink loop path (including via symlinked parent dir)
    assert is_excluded_by_config(repo / "loop_dir" / "sub.py", ["loop_dir/**"], repo_root=repo) is True
    parent_alias = tmp_path / "repo_alias"
    os.symlink(str(repo), parent_alias)
    assert is_excluded_by_config(parent_alias / "loop_dir" / "sub.py", ["loop_dir/**"], repo_root=parent_alias) is True


def test_w4_match_path_pattern_preserves_literal_route_brackets() -> None:
    """W4: match_path_pattern treats [id]/[slug]/[...slug] literally while preserving genuine char classes [0-9]."""
    assert match_path_pattern("src/app/i/page.tsx", "src/app/[id]/page.tsx") == 0
    assert match_path_pattern("src/app/[id]/page.tsx", "src/app/[id]/page.tsx") > 2000
    assert match_path_pattern("src/app/[id]/5.tsx", "src/app/[id]/[0-9].tsx") > 500
    assert match_path_pattern("src/app/i/5.tsx", "src/app/[id]/[0-9].tsx") == 0
    assert match_path_pattern("src/app/[...slug]/route.ts", "src/app/[...slug]/*.ts") > 500
    assert match_path_pattern("src/app/s/route.ts", "src/app/[...slug]/*.ts") == 0
    # Idempotent bracket escaping & callers
    once = escape_literal_bracket_segments("app/[id]/*/")
    assert escape_literal_bracket_segments(once) == once
    assert match_pattern_with_literal_brackets("app/[id]/sub/", "app/[id]/*/") is True
    assert _best_path_anchor_score(["src/app/[id]/*.ts"], ["src/app/[id]/route.ts"]) > 0


def test_w5_safe_rmtree_recovers_0o000_dir_via_dir_fd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """W5: safe_rmtree recovers 0o000/read-only dirs via shutil.rmtree + contained chmod without traversing symlinks."""
    import stat

    del monkeypatch
    root = tmp_path / "root"
    locked = root / "locked"
    (locked / "sub").mkdir(parents=True)
    (locked / "sub" / "file.txt").write_text("data", encoding="utf-8")
    outside = tmp_path / "outside_w5"
    outside.mkdir()
    outside_keep = outside / "keep.txt"
    outside_keep.write_text("precious", encoding="utf-8")
    if os.name != "nt":
        (locked / "sub" / "ext_link").symlink_to(outside)
    os.chmod(locked / "sub" / "file.txt", stat.S_IRUSR)
    locked.chmod(0o000)

    try:
        assert safe_rmtree(locked, root=root) is True
        assert not locked.exists()
        assert outside_keep.read_text(encoding="utf-8") == "precious"
    finally:
        if locked.exists():
            os.chmod(locked, 0o700)

    # Edge cases: missing_ok, invalid path, root self-delete, regular file, and symlinked leaf
    assert safe_rmtree(root / "absent", root=root, missing_ok=True) is False
    with pytest.raises(FileNotFoundError):
        safe_rmtree(root / "absent", root=root, missing_ok=False)
    with pytest.raises(ValueError, match="invalid directory path"):
        safe_rmtree(Path("."), root=root)
    with pytest.raises(ValueError, match="containment root"):
        safe_rmtree(root, root=root)
    plain_f = root / "plain.txt"
    plain_f.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="not a directory"):
        safe_rmtree(plain_f, root=root)

    # Long filename exercises _build_temp_filename hash-truncation path; missing path is a no-op for _make_writable_contained
    from eidos.core.workspace.safe_fs import _make_writable_contained, safe_write_text

    long_f = root / ("a" * 240 + ".txt")
    assert safe_write_text(long_f, "ok", root=root).read_text(encoding="utf-8") == "ok"
    _make_writable_contained(root / "no_such_file_w5")

    # safe_mkdir: benign mount symlink above non-git root succeeds; symlink-to-file, broken symlink, and in-repo symlink fail
    if os.name != "nt":
        from eidos.core.workspace.safe_fs import safe_mkdir

        real_mnt = tmp_path / "real_mnt_w5"
        real_mnt.mkdir()
        sym_mnt = tmp_path / "sym_mnt_w5"
        sym_mnt.symlink_to(real_mnt)
        created = safe_mkdir(sym_mnt / "new_proj" / "sub", root=sym_mnt / "new_proj")
        assert created == (real_mnt / "new_proj" / "sub").resolve()

        sym_file = tmp_path / "sym_file_w5"
        sym_file.symlink_to(plain_f)
        with pytest.raises(ValueError, match=r"not a directory|symlink"):
            safe_mkdir(sym_file / "child", root=sym_file / "child")

        broken_mnt = tmp_path / "broken_mnt_w5"
        broken_mnt.symlink_to(tmp_path / "no_such_target_w5")
        with pytest.raises(ValueError, match="symlink"):
            safe_mkdir(broken_mnt / "child", root=broken_mnt / "child")

        git_repo = tmp_path / "git_repo_w5"
        (git_repo / ".git").mkdir(parents=True)
        (git_repo / "evil").symlink_to(real_mnt)
        with pytest.raises(ValueError, match="symlink"):
            safe_mkdir(git_repo / "evil" / "sub", root=git_repo / "evil" / "sub")


def test_w6_w7_w8_devcontainer_and_docs_parity() -> None:
    """W6-W8: Verify portable devcontainer mount, architectural-index.md API keys, and design.md --client flag."""
    repo_root = Path(__file__).resolve().parent.parent
    dc_text = (repo_root / ".devcontainer" / "devcontainer.json").read_text(encoding="utf-8")
    assert "${localEnv:HOME}${localEnv:USERPROFILE}" not in dc_text
    # Strip // comments and verify valid JSON
    stripped = "\n".join(line for line in dc_text.splitlines() if not line.lstrip().startswith("//"))
    dc_obj = json.loads(stripped)
    assert any("type=volume" in m for m in dc_obj["mounts"])

    idx_doc = (repo_root / "docs" / "concepts" / "architectural-index.md").read_text(encoding="utf-8")
    assert "from eidos.core.index.graph.graph_index import get_architectural_index" in idx_doc
    assert "n['depth']" in idx_doc
    assert "sym['symbol']" in idx_doc
    assert "sym['kind']" in idx_doc
    assert "hop_distance" not in idx_doc
    assert "symbol_name" not in idx_doc

    design_doc = (repo_root / "docs" / "concepts" / "design.md").read_text(encoding="utf-8")
    assert "eidos spec create screen SCR-CHECKOUT --client CLT-WEB-PORTAL" in design_doc


def test_inv_context_readonly_and_workspace_containment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-CONTEXT-READONLY-AND-WORKSPACE-CONTAINMENT end-to-end across Track 3B invariants."""

    def _sub(name: str) -> Path:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        return d

    with monkeypatch.context() as mp:
        test_x1_readonly_memory_freshness_never_writes_to_index_db(_sub("x1"), mp)
    with monkeypatch.context() as mp:
        test_x2_readonly_fts_preserves_semantic_query_encoding(_sub("x2"), mp)
    test_x3_cap_owned_direct_invariant_populates_components_at_anchor(_sub("x3"))
    with monkeypatch.context() as mp:
        test_x4_concurrent_corruption_recovery_waits_and_retries(_sub("x4"), mp)
    test_x5_hotspots_resolves_relative_adoc_boundary_and_ratchet_refs(_sub("x5"))
    test_w1_normalize_repo_rel_path_rejects_post_collapse_drive_prefix()
    test_w2_workspace_context_fails_closed_on_broken_loop_eidos_and_symlink_repo_root(_sub("w2"))
    test_w3_symlink_loops_do_not_crash_gitignore_agents_md_or_exclude(_sub("w3"))
    test_w4_match_path_pattern_preserves_literal_route_brackets()
    with monkeypatch.context() as mp:
        test_w5_safe_rmtree_recovers_0o000_dir_via_dir_fd(_sub("w5"), mp)
    test_w6_w7_w8_devcontainer_and_docs_parity()
