"""Phase 1.1 & 1.3 tests: ContainedPath, ValidatedCacheDb, SQLite open chokepoint, and active SQLite views."""

from __future__ import annotations

import contextlib
import dataclasses
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

import eidos.core.index.graph.graph_index as graph_index_mod
import eidos.core.index.graph.storage as storage_mod
from eidos.core.index.eval_harness import _open_readonly_connection
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import (
    EMBEDDING_SCHEMA_VERSION,
    INACTIVE_ENTITY_STATUSES,
    SCHEMA_VERSION,
    ValidatedCacheDb,
    _is_schema_current,
    ensure_cache_schema,
    has_active_entity_views,
    is_conn_read_only,
    open_validated_cache_connection,
    validate_cache_db,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.workspace_context import (
    ContainedPath,
    resolve_contained_path,
    resolve_workspace_context,
)
from eidos.vcs.snapshot import _materialize_head_snapshot

_POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/chmod test")
_NON_ROOT_POSIX = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="Requires non-root POSIX permissions enforcement",
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "phase1-test@example.com")
    _git(repo, "config", "user.name", "Phase1 Tester")


def test_contained_path_capability_and_workspace_context(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ContainedPath immutability, allow_missing semantics, symlink/escape rejection, and WorkspaceContext wiring."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    init_repository(repo, title="Phase1 ContainedPath")
    existing = repo / "src" / "app.py"
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text("print('ok')\n", encoding="utf-8")

    # 1. Existing path succeeds with allow_missing=False and returns frozen ContainedPath
    cp = resolve_contained_path(existing, root=repo)
    assert isinstance(cp, ContainedPath)
    assert cp.raw == existing
    assert cp.resolved == existing.resolve()
    assert cp.root == repo.resolve()
    with pytest.raises(dataclasses.FrozenInstanceError):
        cp.resolved = tmp_path  # type: ignore[misc]

    # 2. Missing path fails closed with FileNotFoundError unless allow_missing=True
    missing = repo / "src" / "not_yet_created.py"
    with pytest.raises(FileNotFoundError, match="does not exist"):
        resolve_contained_path(missing, root=repo, allow_missing=False)
    cp_missing = resolve_contained_path(missing, root=repo, allow_missing=True)
    assert cp_missing.raw == missing
    assert cp_missing.resolved == missing.resolve()
    assert cp_missing.root == repo.resolve()

    # 3. root=None returns root=None and still respects containment/existence
    cp_no_root = resolve_contained_path(existing, root=None)
    assert cp_no_root.root is None
    assert cp_no_root.resolved == existing.resolve()

    # 4. Relative root and WorkspaceContext.resolve_contained_path delegate cleanly
    with monkeypatch.context() as mp:
        mp.chdir(repo)
        mp.setenv("PWD", str(repo))
        cp_rel = resolve_contained_path(Path("src/app.py"), root=Path("."))
        assert cp_rel.resolved == existing.resolve()
        assert cp_rel.root == repo.resolve()

    ws = resolve_workspace_context(repo_root=repo)
    ws_cp = ws.resolve_contained_path(existing)
    assert ws_cp.resolved == existing.resolve()
    assert ws_cp.root == repo.resolve()

    # 5. Containment escape and custom error_cls fail closed
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("secret\n", encoding="utf-8")
    with pytest.raises(ValueError, match="escapes"):
        resolve_contained_path(outside_file, root=repo, allow_missing=True)
    with pytest.raises(RuntimeError, match="escapes"):
        resolve_contained_path(repo / ".." / "outside.txt", root=repo, allow_missing=True, error_cls=RuntimeError)

    # 6. OSError during existence probe (e.g. ENAMETOOLONG) raises error_cls cleanly
    overlong = repo / ("A" * 300)
    with pytest.raises(ValueError, match="could not be inspected safely"):
        resolve_contained_path(overlong, root=repo, allow_missing=False)


@_POSIX_ONLY
def test_contained_path_symlinks_dangling_tainted_pwd_and_benign_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify dangling symlinks, symlink loops, tainted $PWD fail with ValueError while benign host mounts work."""
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    _init_git_repo(repo)
    outside.mkdir()

    # Dangling symlink must raise ValueError (never FileNotFoundError), even with allow_missing=False
    dangling = repo / "dangling_link"
    dangling.symlink_to(outside / "nonexistent")
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(dangling, root=repo, allow_missing=False)
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(dangling, root=repo, allow_missing=True)

    # Symlink loop rejected
    loop_a = repo / "loop_a"
    loop_b = repo / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ValueError, match="symlink"):
        resolve_contained_path(loop_a / "child", root=repo, allow_missing=True)

    # Tainted $PWD inside git repo rejected
    sub_link = repo / "sub_link"
    sub_link.symlink_to(outside, target_is_directory=True)
    (outside / "target.txt").write_text("hi\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.chdir(outside)
        mp.setenv("PWD", str(sub_link))
        with pytest.raises(ValueError, match="symlink"):
            resolve_contained_path(Path("target.txt"), root=None)

    # Benign host mount symlink above repo remains permitted
    real_mount = tmp_path / "real_mount"
    mounted_repo = real_mount / "svc"
    _init_git_repo(mounted_repo)
    (mounted_repo / "ok.txt").write_text("mounted\n", encoding="utf-8")
    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mount, target_is_directory=True)
    cp_mnt = resolve_contained_path(mnt_link / "svc" / "ok.txt", root=mnt_link / "svc")
    assert cp_mnt.resolved == (mounted_repo / "ok.txt").resolve()
    assert cp_mnt.root == mounted_repo.resolve()


def test_validated_cache_db_and_open_chokepoint_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ValidatedCacheDb capability token, re-validation, read-only, temp destination, and ArchitecturalIndex parity."""
    # Re-export parity on graph_index facade
    for sym in (
        "INACTIVE_ENTITY_STATUSES",
        "ValidatedCacheDb",
        "has_active_entity_views",
        "open_validated_cache_connection",
        "validate_cache_db",
    ):
        assert getattr(graph_index_mod, sym) is getattr(storage_mod, sym)

    # 1. In-memory token behavior
    mem_tok = validate_cache_db(Path(":memory:"))
    assert isinstance(mem_tok, ValidatedCacheDb)
    assert mem_tok.is_memory is True
    assert validate_cache_db(mem_tok) is mem_tok
    with pytest.raises(dataclasses.FrozenInstanceError):
        mem_tok.resolved_path = tmp_path  # type: ignore[misc]
    with pytest.raises(ValueError, match="Cannot combine read_only=True with allow_temp_destination=True"):
        open_validated_cache_connection(mem_tok, read_only=True, allow_temp_destination=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        open_validated_cache_connection(mem_tok, read_only=True)
    with pytest.raises(sqlite3.OperationalError, match="in-memory"):
        open_validated_cache_connection(mem_tok, allow_ddl=False)
    with contextlib.closing(open_validated_cache_connection(mem_tok, allow_temp_destination=True)) as mem_tmp:
        mem_tmp.execute("CREATE TABLE t (x INTEGER);")
        assert mem_tmp.execute("SELECT COUNT(*) FROM t;").fetchone()[0] == 0

    corrupt_ro_db = tmp_path / "corrupt_ro.db"
    corrupt_ro_db.write_bytes(b"NOT A VALID SQLITE FILE" * 16)
    with pytest.raises(sqlite3.DatabaseError):
        open_validated_cache_connection(corrupt_ro_db, read_only=True)

    # 2. Relative raw_path re-validation works even after chdir
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    eidos_dir.mkdir(parents=True)
    with monkeypatch.context() as mp:
        mp.chdir(repo)
        mp.setenv("PWD", str(repo))
        rel_tok = validate_cache_db(Path("eidos/.cache/index.db"), containment_root=Path("eidos"))
    assert rel_tok.raw_path == Path("eidos/.cache/index.db")
    assert rel_tok.resolved_path == (eidos_dir / ".cache" / "index.db").resolve()
    assert rel_tok.containment_root == eidos_dir.resolve()
    assert rel_tok.is_memory is False

    # Open RW via capability token from a different CWD
    with monkeypatch.context() as mp:
        mp.chdir(tmp_path)
        mp.setenv("PWD", str(tmp_path))
        with contextlib.closing(open_validated_cache_connection(rel_tok)) as rw_conn:
            assert has_active_entity_views(rw_conn) is True
            assert rw_conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.28.0"

    # 3. Read-only mode: default require_current_schema=False accepts minimal DB; require_current_schema=True rejects it
    minimal_db = tmp_path / "minimal.db"
    with contextlib.closing(open_validated_cache_connection(minimal_db, allow_temp_destination=True)) as init_conn:
        init_conn.execute("CREATE TABLE sample (k TEXT);")
        init_conn.execute("INSERT INTO sample VALUES ('ok');")
        init_conn.commit()

    with contextlib.closing(open_validated_cache_connection(minimal_db, read_only=True)) as ro_min:
        assert is_conn_read_only(ro_min) is True
        assert ro_min.execute("SELECT k FROM sample;").fetchone()[0] == "ok"
    with pytest.raises(sqlite3.OperationalError, match="not initialized or outdated"):
        open_validated_cache_connection(minimal_db, read_only=True, require_current_schema=True)
    with pytest.raises(sqlite3.OperationalError, match="does not exist yet"):
        open_validated_cache_connection(tmp_path / "missing.db", read_only=True)

    # 4. allow_temp_destination supports SQLite .backup() without running Eidos DDL first
    backup_dst = tmp_path / "snap_stage" / ".cache" / "index.db"
    with (
        contextlib.closing(open_validated_cache_connection(minimal_db, read_only=True)) as src_c,
        contextlib.closing(
            open_validated_cache_connection(
                backup_dst, containment_root=tmp_path / "snap_stage", allow_temp_destination=True
            )
        ) as dst_c,
    ):
        src_c.backup(dst_c)
        assert dst_c.execute("SELECT k FROM sample;").fetchone()[0] == "ok"
        assert has_active_entity_views(dst_c) is False

    # 5. ArchitecturalIndex stores ValidatedCacheDb and opens through open_validated_cache_connection
    init_repository(repo, title="Index ValidatedDb")
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        assert isinstance(idx._validated_db, ValidatedCacheDb)
        assert idx.db_path == idx._validated_db.resolved_path
        idx.sync(force=True)
        assert has_active_entity_views(idx._get_connection()) is True
    finally:
        idx.close()

    # 6. Non-Git ancestor symlinks fail closed when containment_root=None while benign host mounts remain allowed
    if os.name != "nt":
        outside = tmp_path / "outside_non_git"
        (outside / "eidos" / ".cache").mkdir(parents=True)
        proj = tmp_path / "non_git_proj"
        proj.mkdir()
        (proj / "eidos").symlink_to(outside / "eidos", target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            validate_cache_db(proj / "eidos" / ".cache" / "index.db")
        with pytest.raises(ValueError, match="symlink"):
            open_validated_cache_connection(proj / "eidos" / ".cache" / "index.db")

        (proj / "sub").symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match="symlink"):
            validate_cache_db(proj / "sub" / "eidos" / ".cache" / "index.db")
        with pytest.raises(ValueError, match="symlink"):
            ArchitecturalIndex(eidos_dir=proj / "sub" / "eidos")

        real_mount = tmp_path / "real_mount_ng"
        (real_mount / "svc" / "eidos" / ".cache").mkdir(parents=True)
        mnt_link = tmp_path / "mnt_link_ng"
        mnt_link.symlink_to(real_mount, target_is_directory=True)
        mnt_tok = validate_cache_db(mnt_link / "svc" / "eidos" / ".cache" / "index.db")
        assert mnt_tok.resolved_path == (real_mount / "svc" / "eidos" / ".cache" / "index.db").resolve()


@_NON_ROOT_POSIX
def test_readonly_mount_chokepoint_eval_harness_and_snapshot_fallback(tmp_path: Path) -> None:
    """Verify read-only WAL mount (?mode=ro -> immutable=1), allow_readonly_fallback=False, eval_harness, and snapshot."""
    repo = tmp_path / "ro_mount_repo"
    _init_git_repo(repo)
    init_repository(repo, title="RO Chokepoint Repo")
    eidos_dir = repo / "eidos"
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "chore: init")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    db_path = idx.db_path
    idx.close()

    # Remove -shm/-wal so WAL DB in a chmod 555 dir genuinely exercises ?mode=ro -> ?mode=ro&immutable=1 fallback
    for sidecar in (Path(f"{db_path}-shm"), Path(f"{db_path}-wal")):
        if sidecar.exists():
            sidecar.unlink()

    lock_file = Path(f"{db_path}.lock")
    os.chmod(db_path, 0o444)
    if lock_file.exists():
        os.chmod(lock_file, 0o444)
    os.chmod(db_path.parent, 0o555)
    try:
        # 1. Explicit read_only=True succeeds via eager read-probe immutable=1 fallback
        with contextlib.closing(open_validated_cache_connection(db_path, read_only=True)) as ro_conn:
            assert is_conn_read_only(ro_conn) is True
            assert ro_conn.execute("SELECT COUNT(*) FROM active_entities;").fetchone()[0] >= 1

        # 2. eval_harness._open_readonly_connection works on read-only WAL mount
        with contextlib.closing(_open_readonly_connection(db_path)) as eval_ro:
            assert is_conn_read_only(eval_ro) is True
            assert eval_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        # 3. allow_readonly_fallback=False raises PermissionError/OperationalError instead of falling back
        with pytest.raises((PermissionError, sqlite3.OperationalError)):
            open_validated_cache_connection(db_path, read_only=False, allow_readonly_fallback=False)

        # 4. snapshot._materialize_head_snapshot seeds cache cleanly from read-only WAL mount via chokepoint
        td = _materialize_head_snapshot(repo, repo, eidos_dir, "eidos", "HEAD", fail_loudly=True)
        assert td is not None
        try:
            seeded_db = Path(td.name) / "eidos" / ".cache" / "index.db"
            assert seeded_db.is_file()
            with contextlib.closing(open_validated_cache_connection(seeded_db, read_only=True)) as snap_ro:
                mtimes = {r[0] for r in snap_ro.execute("SELECT mtime FROM indexed_files;").fetchall()}
                assert mtimes and mtimes == {-1.0}
        finally:
            td.cleanup()
    finally:
        os.chmod(db_path.parent, 0o755)
        if lock_file.exists():
            os.chmod(lock_file, 0o644)
        os.chmod(db_path, 0o644)


@_POSIX_ONLY
def test_validated_cache_db_toctou_and_temp_destination_symlink_rejection(tmp_path: Path) -> None:
    """Verify TOCTOU symlink swap on cached ValidatedCacheDb, containment escape, and symlinked temp dest all fail closed."""
    repo = tmp_path / "toctou_repo"
    outside = tmp_path / "outside"
    _init_git_repo(repo)
    outside.mkdir()
    eidos_dir = repo / "eidos"
    (eidos_dir / ".cache").mkdir(parents=True)
    db_file = eidos_dir / ".cache" / "index.db"

    tok = validate_cache_db(db_file, containment_root=eidos_dir)
    with contextlib.closing(open_validated_cache_connection(tok)) as conn:
        assert conn.execute("SELECT 1;").fetchone()[0] == 1

    # Swap index.db for a symlink AFTER token creation; re-opening via the token MUST still reject!
    db_file.unlink()
    outside_db = outside / "hijacked.db"
    db_file.symlink_to(outside_db)
    with pytest.raises(ValueError, match="symbolic link"):
        open_validated_cache_connection(tok)
    with pytest.raises(ValueError, match="symbolic link"):
        _open_readonly_connection(db_file)
    assert not outside_db.exists()
    db_file.unlink()

    # Temp destination inside symlinked parent fails BEFORE mkdir/connect
    sym_stage = tmp_path / "sym_stage"
    sym_stage.mkdir()
    (sym_stage / ".cache").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic link"):
        open_validated_cache_connection(
            sym_stage / ".cache" / "index.db",
            containment_root=sym_stage,
            allow_temp_destination=True,
        )
    assert not (outside / "index.db").exists()

    # Benign host mount above containment_root stays valid across re-validation
    real_mnt = tmp_path / "real_mnt"
    (real_mnt / "proj" / "eidos" / ".cache").mkdir(parents=True)
    mnt_link = tmp_path / "mnt_link_db"
    mnt_link.symlink_to(real_mnt, target_is_directory=True)
    mnt_tok = validate_cache_db(
        mnt_link / "proj" / "eidos" / ".cache" / "index.db",
        containment_root=mnt_link / "proj" / "eidos",
    )
    revalidated = validate_cache_db(mnt_tok)
    assert revalidated.resolved_path == (real_mnt / "proj" / "eidos" / ".cache" / "index.db").resolve()


def test_active_entity_and_invariant_views_lifecycle_and_migration(tmp_path: Path) -> None:
    """Verify active_entities/active_invariants SQLite views, parent status inheritance, healing, and 2.27->2.28 migration."""
    assert INACTIVE_ENTITY_STATUSES == ("deprecated", "retired", "archived", "superseded", "rejected")
    assert SCHEMA_VERSION == "2.28.0"
    assert EMBEDDING_SCHEMA_VERSION == "1"

    # 1. Minimal raw DB without init_schema reports has_active_entity_views == False cleanly
    raw_db = tmp_path / "raw_minimal.db"
    with contextlib.closing(open_validated_cache_connection(raw_db, allow_temp_destination=True)) as raw_conn:
        raw_conn.execute("CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT, status TEXT);")
        assert has_active_entity_views(raw_conn) is False
        raw_conn.execute("CREATE VIEW active_entities AS SELECT * FROM entities;")
        # Partial views (missing active_invariants) still returns False
        assert has_active_entity_views(raw_conn) is False

    # Closed connection returns False without raising
    closed_conn = open_validated_cache_connection(Path(":memory:"), allow_temp_destination=True)
    closed_conn.close()
    assert has_active_entity_views(closed_conn) is False

    # 2. Full schema DB creates both views and filters inactive entities & parent-inherited invariants
    db_path = tmp_path / "views.db"
    with contextlib.closing(open_validated_cache_connection(db_path)) as conn:
        assert has_active_entity_views(conn) is True
        assert _is_schema_current(conn) is True

        rows = [
            # Active & non-inactive entity statuses (including NULL, empty, whitespace)
            ("CMP-ACTIVE", "tech/component", "Active Comp", "active", "DOM-CORE", "eidos/c/active.md", "{}"),
            ("CMP-DRAFT", "tech/component", "Draft Comp", "draft", "DOM-CORE", "eidos/c/draft.md", "{}"),
            ("CMP-NULL", "tech/component", "Null Status", None, "DOM-CORE", "eidos/c/null.md", "{}"),
            ("CMP-BLANK", "tech/component", "Blank Status", "   ", "DOM-CORE", "eidos/c/blank.md", "{}"),
            # All 5 inactive statuses (mixed case + surrounding whitespace)
            ("CMP-DEP", "tech/component", "Deprecated", "DEPRECATED", "DOM-CORE", "eidos/c/dep.md", "{}"),
            ("CAP-RET", "product/capability", "Retired Cap", " retired ", "DOM-CORE", "eidos/c/ret.md", "{}"),
            ("POL-ARC", "product/policy", "Archived Pol", "Archived", "DOM-CORE", "eidos/c/arc.md", "{}"),
            ("CMP-SUP", "tech/component", "Superseded", "superseded", "DOM-CORE", "eidos/c/sup.md", "{}"),
            ("CAP-REJ", "product/capability", "Rejected Cap", "REJECTED", "DOM-CORE", "", "{}"),
            # Invariants: active under active parent, NULL status under active parent, orphan with empty file_path,
            # malformed data_json, inactive own status, file-colocated inactive parent, and source_id inactive parent!
            (
                "INV-SYNTH-ACTIVE-01",  # eidos:fixture
                "invariant",
                "Active Inv",
                "active",
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (
                "INV-SYNTH-NULL-02",  # eidos:fixture
                "invariant",
                "Null Status Inv",
                None,
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (
                "INV-SYNTH-ORPHAN-03",  # eidos:fixture
                "invariant",
                "Orphan Empty Path",
                "active",
                "DOM-CORE",
                "",
                "{}",
            ),
            (
                "INV-SYNTH-BADJSON-04",  # eidos:fixture
                "invariant",
                "Malformed JSON Guard",
                "active",
                "DOM-CORE",
                "eidos/c/active.md",
                "{not-valid-json",
            ),
            (
                "INV-SYNTH-OWN-DEP-05",  # eidos:fixture
                "invariant",
                "Own Deprecated",
                "deprecated",
                "DOM-CORE",
                "eidos/c/active.md",
                '{"source_id": "CMP-ACTIVE"}',
            ),
            (
                "INV-SYNTH-PARENT-FILE-06",  # eidos:fixture
                "invariant",
                "Stale Active Under Retired File",
                "active",
                "DOM-CORE",
                "eidos/c/ret.md",
                "{}",
            ),
            (
                "INV-SYNTH-PARENT-FILE-NULL-07",  # eidos:fixture
                "invariant",
                "Null Under Archived File",
                None,
                "DOM-CORE",
                "eidos/c/arc.md",
                "{}",
            ),
            (
                "INV-SYNTH-PARENT-SRCID-08",  # eidos:fixture
                "invariant",
                "Active Under Rejected source_id With Empty Path",
                "active",
                "DOM-CORE",
                "",
                '{"source_id": "CAP-REJ"}',
            ),
        ]
        conn.executemany(
            "INSERT INTO entities (id, type, title, status, domain, file_path, data_json) VALUES (?, ?, ?, ?, ?, ?, ?);",
            rows,
        )
        conn.commit()

        active_ent_ids = {r[0] for r in conn.execute("SELECT id FROM active_entities;").fetchall()}
        assert {"CMP-ACTIVE", "CMP-DRAFT", "CMP-NULL", "CMP-BLANK"} <= active_ent_ids
        assert not ({"CMP-DEP", "CAP-RET", "POL-ARC", "CMP-SUP", "CAP-REJ"} & active_ent_ids)
        assert "INV-SYNTH-OWN-DEP-05" not in active_ent_ids  # eidos:fixture

        active_inv_ids = {r[0] for r in conn.execute("SELECT id FROM active_invariants;").fetchall()}
        assert active_inv_ids == {
            "INV-SYNTH-ACTIVE-01",  # eidos:fixture
            "INV-SYNTH-NULL-02",  # eidos:fixture
            "INV-SYNTH-ORPHAN-03",  # eidos:fixture
            "INV-SYNTH-BADJSON-04",  # eidos:fixture
        }

        # 3. Dropping a view on current SCHEMA_VERSION is healed in-place (Path 1) without wiping entities!
        conn.execute("DROP VIEW active_invariants;")
        conn.commit()
        assert has_active_entity_views(conn) is False
        assert _is_schema_current(conn) is False

        ensure_cache_schema(conn, db_path=db_path)
        assert has_active_entity_views(conn) is True
        assert _is_schema_current(conn) is True
        assert conn.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] == len(rows)

        # 4. Schema migration 2.27.0 -> 2.28.0 recreates views, drops stale views, and preserves spec_embeddings!
        conn.execute("CREATE VIEW stale_legacy_view AS SELECT 1;")
        conn.execute("UPDATE metadata SET value = '2.27.0' WHERE key = 'schema_version';")
        conn.execute(
            "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, ?, ?, ?);",
            ("CMP-ACTIVE", "deadbeef", "harrier", b"\x01\x02\x03\x04"),
        )
        conn.commit()

        ensure_cache_schema(conn, db_path=db_path)
        assert conn.execute("SELECT value FROM metadata WHERE key = 'schema_version';").fetchone()[0] == "2.28.0"
        assert has_active_entity_views(conn) is True
        views_after = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'view';").fetchall()}
        assert views_after == {"active_entities", "active_invariants"}
        assert conn.execute("SELECT COUNT(*) FROM spec_embeddings WHERE entity_id = 'CMP-ACTIVE';").fetchone()[0] == 1
