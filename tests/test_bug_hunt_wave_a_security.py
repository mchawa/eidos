"""Wave A security & containment regression tests (A1, A2, A7 read-only SQLite, A13)."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.index.context.globs import _expand_context_file_pattern, _has_escaping_leading_prefix
from eidos.core.index.graph.graph_index import ArchitecturalIndex, get_architectural_index
from eidos.core.index.graph.storage import (
    _advisory_db_lock,
    _open_readonly_cache_connection,
    _unlink_cache_files,
    _validate_cache_db_path,
    is_conn_read_only,
    open_cache_connection,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import list_specs
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    _ambient_stop_ancestors,
    _find_symlink_below_git_root,
    _find_symlink_parent_for_config,
    init_config_file,
    load_repo_config_with_errors,
)
from eidos.core.workspace.safe_fs import safe_write_text
from eidos.core.workspace.workspace_context import find_repo_root, resolve_spec_and_repo_roots
from eidos.portal.builder import build_static_portal
from eidos.vcs.drift import detect_drift

runner = CliRunner()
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
    _git(repo, "config", "user.email", "ci@example.com")
    _git(repo, "config", "user.name", "CI Bot")


def _write_minimal_system_spec(eidos_dir: Path, sys_id: str = "SYS-DEMO", title: str = "Demo System") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: {title}\nstatus: active\narchetypes:\n  - cli\n---\n"
        f"# System: {title}\n",
        encoding="utf-8",
    )


@_POSIX_ONLY
def test_a1_pwd_cwd_symlink_bypass_blocked_in_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT (A1): In-repo symlinks under .git are never exempted via $PWD/Path.cwd() ambient stops."""
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    _init_git_repo(repo)
    _write_minimal_system_spec(repo / "eidos", "SYS-REPO", "Repo")
    _write_minimal_system_spec(outside / "eidos", "SYS-OUT", "Outside")
    _write_minimal_system_spec(outside / "nested" / "eidos", "SYS-NEST", "Nested")

    # Hostile external eidos.yaml enabling warn_only
    outside_cfg = outside / "eidos" / CONFIG_FILENAME
    outside_cfg.write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")

    # Also test an unrelated clean repo outside the symlinked cwd
    other_repo = tmp_path / "other_repo"
    _init_git_repo(other_repo)
    _write_minimal_system_spec(other_repo / "eidos", "SYS-OTHER", "Other")

    # Nested victim git repo inside outside (to verify outermost .git stop wins)
    _init_git_repo(outside / "victim_repo")
    _write_minimal_system_spec(outside / "victim_repo" / "eidos", "SYS-VICTIM", "Victim")

    sub_link = repo / "sub_link"
    sub_link.symlink_to(outside)
    eidos_link = repo / "eidos_link"
    eidos_link.symlink_to(outside / "eidos")

    # Simulate `cd -L repo/sub_link`: kernel cwd is resolved `outside`, shell $PWD is `repo/sub_link`.
    with monkeypatch.context() as mp:
        mp.chdir(outside)
        mp.setenv("PWD", str(sub_link))

        # _ambient_stop_ancestors must NOT include tainted sub_link or resolved outside
        stops = _ambient_stop_ancestors()
        assert sub_link not in stops
        assert outside not in stops
        assert outside.resolve() not in stops

        # 1. load_repo_config_with_errors with repo_root=None (explicit symlink path, relative path, and default None)
        for ed_arg in (sub_link / "eidos", Path("eidos"), None):
            cfg, errs = load_repo_config_with_errors(eidos_dir=ed_arg, repo_root=None, env={})
            assert cfg.drift.warn_only is False
            assert errs and any("symbolic link" in e.lower() for e in errs), (
                f"Expected symlink error for {ed_arg}: {errs}"
            )

        # Explicit symlinked repo_root with eidos_dir=None also fails closed
        cfg_rr, errs_rr = load_repo_config_with_errors(eidos_dir=None, repo_root=sub_link, env={})
        assert cfg_rr.drift.warn_only is False
        assert errs_rr and any("symbolic link" in e.lower() for e in errs_rr)

        # 2. safe_write_text with root=None (absolute symlink path, relative path, resolved cwd, dotdot, nested git)
        for bad_target in (
            sub_link / "pwned.txt",
            Path("pwned.txt"),
            outside / "pwned.txt",
            sub_link / "victim_repo" / "pwned.txt",
            repo / "sub_link" / ".." / "real" / "pwned.txt",
        ):
            with pytest.raises(ValueError, match="symlink"):
                safe_write_text(bad_target, "OWNED\n", root=None)
        assert not (outside / "pwned.txt").exists()
        assert not (outside / "victim_repo" / "pwned.txt").exists()

        # Explicit root pointing through an in-repo symlink (even to a real subdir inside outside) is rejected
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(sub_link / "nested" / "pwned.txt", "OWNED\n", root=sub_link / "nested")
        assert not (outside / "nested" / "pwned.txt").exists()

        # 3. init_config_file blocks both direct and CLI invocations (with and without -p)
        outside_cfg.unlink()
        for bad_dir in (sub_link / "eidos", Path("eidos"), outside / "eidos", eidos_link):
            with pytest.raises(FileExistsError, match="symbolic link"):
                init_config_file(bad_dir)
        assert not outside_cfg.exists()

        res_no_p = runner.invoke(app, ["config", "init"])
        assert res_no_p.exit_code == 1
        assert "symbolic link" in res_no_p.output.lower()
        assert not outside_cfg.exists()

        res_with_p = runner.invoke(app, ["config", "init", "-p", str(sub_link / "eidos")])
        assert res_with_p.exit_code == 1
        assert "symbolic link" in res_with_p.output.lower()
        assert not outside_cfg.exists()

        # Explicit repo_root with dotdot through symlinked PWD is still caught
        sym_dotdot = _find_symlink_parent_for_config(
            repo / "sub_link" / ".." / "real" / CONFIG_FILENAME,
            repo_root=repo,
        )
        assert sym_dotdot == sub_link

        # Unrelated clean repo outside the tainted cwd still succeeds cleanly
        created_other = init_config_file(other_repo / "eidos")
        assert created_other.is_file()

    # Nested non-symlink subdir inside in-repo symlink (`cd -L repo/sub_link/nested`)
    with monkeypatch.context() as mp:
        mp.chdir(outside / "nested")
        mp.setenv("PWD", str(sub_link / "nested"))
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(sub_link / "nested" / "pwned.txt", "OWNED\n", root=None)
        with pytest.raises(FileExistsError, match="symbolic link"):
            init_config_file(sub_link / "nested" / "eidos")
        assert not (outside / "nested" / "eidos" / CONFIG_FILENAME).exists()

    # Direct symlinked eidos dir (`cd -L repo/eidos_link`)
    outside_cfg.write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.chdir(outside / "eidos")
        mp.setenv("PWD", str(eidos_link))
        cfg_ed, errs_ed = load_repo_config_with_errors(eidos_dir=eidos_link, repo_root=None, env={})
        assert cfg_ed.drift.warn_only is False
        assert errs_ed and any("symbolic link" in e.lower() for e in errs_ed)

    # Mocked Path.cwd() directly returning repo/sub_link (even with PWD unset)
    with monkeypatch.context() as mp:
        mp.delenv("PWD", raising=False)
        mp.setattr(Path, "cwd", classmethod(lambda cls: sub_link))
        assert sub_link not in _ambient_stop_ancestors()
        assert _find_symlink_below_git_root(Path("eidos/eidos.yaml")) == sub_link
        with pytest.raises(ValueError, match="symlink"):
            safe_write_text(sub_link / "pwned2.txt", "OWNED\n", root=None)
        assert not (outside / "pwned2.txt").exists()


@_POSIX_ONLY
def test_a1_benign_host_mount_symlinks_above_repo_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A1: Benign host/mount symlinks above a git or non-git repo remain allowed, while in-repo symlinks fail."""
    real_mount = tmp_path / "real_mount"
    git_repo = real_mount / "git_service"
    _init_git_repo(git_repo)
    _write_minimal_system_spec(git_repo / "eidos", "SYS-MNT-GIT", "Mounted Git")
    (git_repo / "src").mkdir()

    nongit_proj = real_mount / "nongit_service"
    _write_minimal_system_spec(nongit_proj / "eidos", "SYS-MNT-NG", "Mounted NonGit")

    outside = tmp_path / "outside"
    outside.mkdir()
    (git_repo / "evil_in_repo").symlink_to(outside)

    mnt_link = tmp_path / "mnt_link"
    mnt_link.symlink_to(real_mount)

    # 1. Git repo under benign mount symlink (from repo root and from nested src/ subdir)
    for workdir_rel in (Path("git_service"), Path("git_service") / "src"):
        with monkeypatch.context() as mp:
            mp.chdir(real_mount / workdir_rel)
            mp.setenv("PWD", str(mnt_link / workdir_rel))

            cfg_file = init_config_file(mnt_link / "git_service" / "eidos", force=True)
            assert cfg_file.is_file()
            cfg, errs = load_repo_config_with_errors(
                eidos_dir=mnt_link / "git_service" / "eidos", repo_root=None, env={}
            )
            assert errs == []
            assert cfg.version == 1

            ok_out = safe_write_text(mnt_link / "git_service" / "src" / "ok.txt", "ok\n", root=None)
            assert ok_out.read_text(encoding="utf-8") == "ok\n"
            ok_dotdot = safe_write_text(mnt_link / "git_service" / "src" / ".." / "ok2.txt", "ok2\n", root=None)
            assert ok_dotdot.read_text(encoding="utf-8") == "ok2\n"

            # In-repo symlink beneath the benign mount is STILL rejected
            with pytest.raises(ValueError, match="symlink"):
                safe_write_text(mnt_link / "git_service" / "evil_in_repo" / "bad.txt", "NO\n", root=None)
            assert not (outside / "bad.txt").exists()

    # 2. Non-git project under benign mount symlink with PWD pointing through mnt_link
    with monkeypatch.context() as mp:
        mp.chdir(nongit_proj)
        mp.setenv("PWD", str(mnt_link / "nongit_service"))
        cfg_ng = init_config_file(mnt_link / "nongit_service" / "eidos", force=True)
        assert cfg_ng.is_file()
        _, errs_ng = load_repo_config_with_errors(
            eidos_dir=mnt_link / "nongit_service" / "eidos", repo_root=None, env={}
        )
        assert errs_ng == []
        ok_ng = safe_write_text(mnt_link / "nongit_service" / "note.txt", "ok\n", root=None)
        assert ok_ng.is_file()

    # 3. Overlong path (>255-byte segment) does not raise ENAMETOOLONG in _find_symlink_parent_for_config
    long_seg = "A" * 300
    assert _find_symlink_parent_for_config(tmp_path / long_seg / CONFIG_FILENAME) is None


@_POSIX_ONLY
def test_a2_index_db_and_sidecar_symlinks_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A2: Symlinks on .cache, index.db, and SQLite sidecars (-wal/-shm/-journal/.lock) are rejected before connect."""
    assert _validate_cache_db_path(Path(":memory:")) == Path(":memory:")

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_system_spec(eidos_dir, "SYS-A2", "A2 System")
    cache_dir = eidos_dir / ".cache"
    cache_dir.mkdir(parents=True)

    outside_db = tmp_path / "outside.db"
    db_link = cache_dir / "index.db"
    db_link.symlink_to(outside_db)

    # 1. Symlinked index.db blocked across storage, ArchitecturalIndex, singleton factory, and CLI
    with pytest.raises(ValueError, match="symbolic link"):
        _validate_cache_db_path(db_link, containment_root=eidos_dir)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(db_link)
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    with pytest.raises(ValueError, match="symbolic link"):
        get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    res_sync = runner.invoke(app, ["index", "sync", "-p", str(eidos_dir), "--json"])
    assert res_sync.exit_code == 1
    payload = json.loads(res_sync.stdout)
    assert "symbolic link" in payload["error"].lower()
    assert not outside_db.exists()
    db_link.unlink()

    # 2. Symlinked sidecars (-wal, -shm, -journal, .lock) all rejected before opening/locking
    for suffix in ("-wal", "-shm", "-journal", ".lock"):
        ext_sidecar = tmp_path / f"outside{suffix}"
        sidecar_link = Path(f"{db_link}{suffix}")
        sidecar_link.symlink_to(ext_sidecar)
        with pytest.raises(ValueError, match="symbolic link"):
            open_cache_connection(db_link)
        with pytest.raises(ValueError, match="symbolic link"), _advisory_db_lock(db_link):
            pass  # pragma: no cover
        with pytest.raises(ValueError, match="symbolic link"):
            ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
        assert not ext_sidecar.exists()
        sidecar_link.unlink()

    # 3. Symlinked .cache directory rejected
    outside_cache = tmp_path / "outside_cache"
    outside_cache.mkdir()
    cache_dir.rmdir()
    cache_dir.symlink_to(outside_cache)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(db_link)
    with pytest.raises(ValueError, match="symbolic link"):
        ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    assert list(outside_cache.iterdir()) == []
    cache_dir.unlink()

    # 4. Symlink loop on .cache or nested ancestor rejected
    loop_a = eidos_dir / "loop_a"
    loop_b = eidos_dir / "loop_b"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(loop_a / "index.db")
    with pytest.raises(ValueError, match="symbolic link loop"):
        open_cache_connection(loop_a / "nested" / "index.db")

    # 5. In-repo symlinked eidos dir and tainted $PWD cache target passed directly to open_cache_connection rejected
    ext_eidos = tmp_path / "ext_eidos"
    (ext_eidos / ".cache").mkdir(parents=True)
    sym_eidos = repo / "sym_eidos"
    sym_eidos.symlink_to(ext_eidos)
    with pytest.raises(ValueError, match="symbolic link"):
        open_cache_connection(sym_eidos / ".cache" / "index.db")
    with monkeypatch.context() as mp:
        mp.chdir(ext_eidos)
        mp.setenv("PWD", str(sym_eidos))
        with pytest.raises(ValueError, match="symbolic link"):
            open_cache_connection(ext_eidos / ".cache" / "index.db")
    assert not (ext_eidos / ".cache" / "index.db").exists()

    # 6. TOCTOU ELOOP on O_NOFOLLOW inside _advisory_db_lock raises ValueError cleanly
    cache_dir.mkdir()
    with monkeypatch.context() as mp:
        orig_open = os.open

        def _eloop_open(path_arg: str, flags: int, mode: int = 0o777) -> int:
            if str(path_arg).endswith(".lock"):
                raise OSError(errno.ELOOP, "Too many levels of symbolic links")
            return orig_open(path_arg, flags, mode)

        mp.setattr(os, "open", _eloop_open)
        with pytest.raises(ValueError, match="symbolic link"), _advisory_db_lock(db_link):
            pass  # pragma: no cover

    # 7. Mid-process swap of index.db to symlink invalidates cached handle and fails closed
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        idx.sync(force=True)
        assert idx._db_file_identity() is not None
        # Replace index.db on disk with symlink while idx holds old handle
        db_link.unlink()
        db_link.symlink_to(outside_db)
        assert idx._db_file_identity() is None
        with pytest.raises(ValueError, match="symbolic link"):
            idx._get_connection()
        assert not outside_db.exists()
    finally:
        idx.close()

    # 8. _unlink_cache_files never removes symlinked targets
    ext_target = tmp_path / "keep_me.db"
    ext_target.write_text("KEEP", encoding="utf-8")
    db_link.unlink()
    db_link.symlink_to(ext_target)
    _unlink_cache_files(db_link)
    assert db_link.is_symlink()
    assert ext_target.read_text(encoding="utf-8") == "KEEP"


@_NON_ROOT_POSIX
def test_a7_readonly_cache_db_fallback_and_write_errors(tmp_path: Path) -> None:
    """A7: Pre-synced read-only index.db works cleanly via read-only URI fallback; writes/missing/outdated fail cleanly."""
    repo = tmp_path / "ro_repo"
    _init_git_repo(repo)
    init_repository(repo, title="ReadOnly Repo")
    eidos_dir = repo / "eidos"
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")

    idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
    idx.sync(force=True)
    db_path = idx.db_path
    idx.close()

    # Ensure zero leftover -shm/-wal sidecars so full read-only mount genuinely exercises ?mode=ro -> ?mode=ro&immutable=1
    for sidecar in (Path(f"{db_path}-shm"), Path(f"{db_path}-wal")):
        if sidecar.exists():
            sidecar.unlink()

    # 1. Full read-only mount (chmod 444 index.db + chmod 444 index.db.lock + chmod 555 .cache eidos)
    lock_file = Path(f"{db_path}.lock")
    os.chmod(db_path, 0o444)
    if lock_file.exists():
        os.chmod(lock_file, 0o444)
    os.chmod(db_path.parent, 0o555)
    os.chmod(eidos_dir, 0o555)
    try:
        with contextlib.closing(open_cache_connection(db_path, allow_ddl=True)) as conn_ro:
            assert is_conn_read_only(conn_ro) is True
            assert conn_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        with contextlib.closing(open_cache_connection(db_path, allow_ddl=False)) as conn_ro_noddl:
            assert is_conn_read_only(conn_ro_noddl) is True
            assert conn_ro_noddl.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1

        # Non-blocking advisory lock yields False on read-only mount; blocking lock raises PermissionError
        with _advisory_db_lock(db_path, non_blocking=True) as got_nb:
            assert got_nb is False
        with pytest.raises(PermissionError), _advisory_db_lock(db_path, non_blocking=False):
            pass  # pragma: no cover

        # All 3 read-only commands from #43 #1 succeed cleanly
        specs = list_specs(eidos_dir)
        assert any(s["type"] == "product/system" for s in specs)

        drift_res = detect_drift(repo, uncommitted=True)
        assert drift_res.is_clean is True

        portal_out = tmp_path / "portal_site"
        built = build_static_portal(eidos_dir, portal_out)
        assert (built / "index.html").is_file()

        # Explicit forced sync on read-only mount fails cleanly with PermissionError / OperationalError
        ro_idx = get_architectural_index(repo_root=repo, eidos_dir=eidos_dir, force_new=True)
        with pytest.raises((PermissionError, sqlite3.OperationalError)):
            ro_idx.sync(force=True)
        ro_idx.close()
    finally:
        os.chmod(eidos_dir, 0o755)
        os.chmod(db_path.parent, 0o755)
        if lock_file.exists():
            os.chmod(lock_file, 0o644)
        os.chmod(db_path, 0o644)

    # 2. File-only read-only (chmod 444 index.db, writable .cache)
    os.chmod(db_path, 0o444)
    try:
        with contextlib.closing(open_cache_connection(db_path, allow_ddl=True)) as conn_file_ro:
            assert is_conn_read_only(conn_file_ro) is True
            assert conn_file_ro.execute("SELECT COUNT(*) FROM entities;").fetchone()[0] >= 1
    finally:
        os.chmod(db_path, 0o644)

    # 3. Outdated/uninitialized read-only DB raises sqlite3.OperationalError (cannot run DDL)
    old_cache = tmp_path / "old_ro" / ".cache"
    old_cache.mkdir(parents=True)
    old_db = old_cache / "index.db"
    c_old = sqlite3.connect(str(old_db))
    c_old.execute("CREATE TABLE legacy (id INTEGER);")
    c_old.commit()
    c_old.close()
    os.chmod(old_db, 0o444)
    os.chmod(old_cache, 0o555)
    try:
        with pytest.raises(sqlite3.OperationalError, match="not initialized or outdated"):
            open_cache_connection(old_db, allow_ddl=True)
    finally:
        os.chmod(old_cache, 0o755)
        os.chmod(old_db, 0o644)

    # 4. Corrupt read-only DB fails fast with DatabaseError (does not spin-wait or hang)
    corrupt_cache = tmp_path / "corrupt_ro" / ".cache"
    corrupt_cache.mkdir(parents=True)
    corrupt_db = corrupt_cache / "index.db"
    corrupt_db.write_bytes(b"NOT A VALID SQLITE DATABASE" * 32)
    os.chmod(corrupt_db, 0o444)
    os.chmod(corrupt_cache, 0o555)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            open_cache_connection(corrupt_db, allow_ddl=True)
    finally:
        os.chmod(corrupt_cache, 0o755)
        os.chmod(corrupt_db, 0o644)

    # 5. Missing DB in read-only parent raises PermissionError (allow_ddl=True) / OperationalError (allow_ddl=False)
    missing_ro_dir = tmp_path / "missing_ro_eidos"
    missing_ro_dir.mkdir()
    os.chmod(missing_ro_dir, 0o555)
    try:
        missing_db = missing_ro_dir / ".cache" / "index.db"
        with pytest.raises(PermissionError):
            open_cache_connection(missing_db, allow_ddl=True)
        with pytest.raises(sqlite3.OperationalError):
            open_cache_connection(missing_db, allow_ddl=False)
        with pytest.raises(sqlite3.OperationalError):
            _open_readonly_cache_connection(missing_db, sqlite_timeout=0.5)
    finally:
        os.chmod(missing_ro_dir, 0o755)

    # 6. chmod 000 eidos/ and custom architecture/ dirs never raise unhandled PermissionError in workspace_context
    locked_repo = tmp_path / "locked_repo"
    _init_git_repo(locked_repo)
    locked_eidos = locked_repo / "eidos"
    _write_minimal_system_spec(locked_eidos, "SYS-LOCKED", "Locked")
    custom_specs = locked_repo / "custom_specs"
    (custom_specs / "architecture").mkdir(parents=True)
    os.chmod(locked_eidos, 0o000)
    os.chmod(custom_specs / "architecture", 0o000)
    try:
        assert find_repo_root(locked_repo) == locked_repo.resolve()
        spec_r, repo_r = resolve_spec_and_repo_roots(locked_eidos)
        assert spec_r == locked_eidos.resolve()
        assert repo_r == locked_repo.resolve()
        c_spec, c_repo = resolve_spec_and_repo_roots(custom_specs)
        assert c_spec == custom_specs.resolve()
        assert c_repo == locked_repo.resolve()
    finally:
        os.chmod(custom_specs / "architecture", 0o755)
        os.chmod(locked_eidos, 0o755)


@_POSIX_ONLY
def test_a13_context_glob_suppresses_escaping_symlink_synthesis(tmp_path: Path) -> None:
    """A13: _expand_context_file_pattern never synthesizes Stage-2/Stage-3 planned paths under escaping symlinks."""
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")

    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_system_spec(eidos_dir, "SYS-A13", "A13 System")
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "core.md").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\ncontainer_type: library\n"
        "status: active\nsource_path: src/\n---\n# Container: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components" / "core-mod.md").write_text(
        "---\ntype: tech/component\nid: CMP-CORE\ntitle: CoreMod\ncontainer: CNT-CORE\n"
        "status: active\nsource_path:\n  - src/**\n---\n# Component: CoreMod\n",
        encoding="utf-8",
    )

    (repo / "src" / "real_sub").mkdir(parents=True)
    (repo / "src" / "real_sub" / "mod.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")
    (repo / "src" / "escape_dir").symlink_to(outside)
    (repo / "src" / "escape_broken").symlink_to(outside / "nonexistent_dir")
    (repo / "src" / "escape_file.py").symlink_to(outside / "secret.py")
    (repo / "src" / "loop_a").symlink_to(repo / "src" / "loop_b")
    (repo / "src" / "loop_b").symlink_to(repo / "src" / "loop_a")
    (repo / "src" / "contained_dir").symlink_to(repo / "src" / "real_sub")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    idx.sync(force=True)
    conn = idx._get_connection()
    # Also seed a symbol_mappings entry pointing at src/escape_dir/** to test Stage-3 wildcard filtering
    conn.execute(
        "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
        ("src/escape_dir/**", "CMP-CORE", "source_path"),
    )
    conn.execute(
        "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, ?);",
        ("src/escape_dir/ghost.py", "CMP-CORE", "owned_path"),
    )
    conn.commit()

    try:
        # Escaping symlink directory, broken escaping symlink, escaping file symlink, and symlink loop -> []
        for escaping_pattern in (
            "src/escape_dir/*.py",
            "src/escape_dir/new_mod.py",
            "src/escape_dir/ghost.py",
            "src/escape_broken/*.py",
            "src/escape_file.py",
            "src/loop_a/*.py",
        ):
            assert _expand_context_file_pattern(repo, conn, escaping_pattern) == [], (
                f"Expected [] for escaping pattern {escaping_pattern!r}"
            )

        # Wildcard patterns never synthesize paths under src/escape_dir or src/escape_file.py
        for wild_pat in ("*/escape_dir/*.py", "src/escape_*/*.py"):
            wild_dir_matches = _expand_context_file_pattern(repo, conn, wild_pat)
            assert all(not m.startswith("src/escape_dir/") for m in wild_dir_matches), (wild_pat, wild_dir_matches)
        wild_file_matches = _expand_context_file_pattern(repo, conn, "*/escape_file.py")
        assert "src/escape_file.py" not in wild_file_matches, wild_file_matches

        # Genuine planned not-yet-created path under real src/ still synthesizes for proposed SpecDeltas
        assert _expand_context_file_pattern(repo, conn, "src/planned_new_dir/*.py") == [
            "src/planned_new_dir/_planned.py"
        ]
        # Contained intra-repo symlink still resolves cleanly
        assert _expand_context_file_pattern(repo, conn, "src/contained_dir/*.py") == ["src/contained_dir/mod.py"]
        # conn=None fallback handles Stage-2 without crashing
        assert _expand_context_file_pattern(repo, None, "src/planned_new_dir/*.py") == [
            "src/planned_new_dir/_planned.py"
        ]
        # Helper handles empty/dot segments cleanly
        assert _has_escaping_leading_prefix(repo.resolve(), ("", ".", "src", "escape_dir")) is True
        assert _has_escaping_leading_prefix(repo.resolve(), ("", ".", "src", "planned_new_dir")) is False
    finally:
        idx.close()


@_POSIX_ONLY
def test_a1_tainted_pwd_with_explicit_root_init_and_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wave F A1: Tainted $PWD inside .git fails closed even with explicit root=Path('.'), init_repository, or ArchitecturalIndex()."""
    from eidos.core.lifecycle.initializer import init_repository

    repo = tmp_path / "repo_a1_wf"
    outside = tmp_path / "outside_a1_wf"
    _init_git_repo(repo)
    outside.mkdir(parents=True)
    outside_eidos = outside / "eidos"
    outside_eidos.mkdir()
    outside_gitignore = outside_eidos / ".gitignore"
    outside_gitignore.write_text("# pre-existing\n", encoding="utf-8")

    sub_link = repo / "sub_link"
    sub_link.symlink_to(outside, target_is_directory=True)

    monkeypatch.chdir(outside)
    monkeypatch.setenv("PWD", str(sub_link))

    # 1. safe_write_text with explicit root=Path(".") must fail closed and never write outside
    with pytest.raises(ValueError, match="symlink"):
        safe_write_text(Path("pwned.txt"), "OWNED\n", root=Path("."))
    assert not (outside / "pwned.txt").exists()

    # 2. init_repository(Path(".")) must fail closed (raising ValueError) without mutating outside/eidos/.gitignore
    with pytest.raises(ValueError, match="symlink"):
        init_repository(Path("."), title=None)
    assert outside_gitignore.read_text(encoding="utf-8") == "# pre-existing\n"

    # 3. ArchitecturalIndex() with no args must fail closed BEFORE creating outside/eidos/.cache
    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex()
    assert not (outside_eidos / ".cache").exists()

    # 4. Nested subdirectory under tainted $PWD (cd -L repo/sub_link/sub) must ALSO fail closed for
    #    both ArchitecturalIndex() and `eidos index sync --json`, without creating outside/eidos/.cache
    from typer.testing import CliRunner

    from eidos.cli.main import app as cli_app

    _write_minimal_system_spec(outside_eidos, sys_id="SYS-OUT", title="Out")
    nested_sub = outside / "sub"
    nested_sub.mkdir()
    monkeypatch.chdir(nested_sub)
    monkeypatch.setenv("PWD", str(sub_link / "sub"))

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex()
    assert not (outside_eidos / ".cache").exists()

    res_sync = CliRunner().invoke(cli_app, ["index", "sync", "--json"])
    assert res_sync.exit_code != 0, res_sync.output
    assert not (outside_eidos / ".cache").exists()


@_POSIX_ONLY
def test_a2_symlinked_repo_eidos_and_snapshot_cache_seeding_blocked(tmp_path: Path) -> None:
    """Wave F A2: Symlinked repo/eidos, repo/eidos_link, non-Git eidos_link, and eidos/.cache -> outside fail closed before mkdir or sqlite3.connect."""
    from eidos.vcs.snapshot import _materialize_head_snapshot

    repo = tmp_path / "repo_a2_wf"
    outside_eidos = tmp_path / "outside_eidos"
    outside_eidos2 = tmp_path / "outside_eidos2"
    _init_git_repo(repo)
    outside_eidos.mkdir()
    outside_eidos2.mkdir()
    _write_minimal_system_spec(outside_eidos, sys_id="SYS-EXT", title="Ext")
    _write_minimal_system_spec(outside_eidos2, sys_id="SYS-EXT2", title="Ext2")

    (repo / "eidos").symlink_to(outside_eidos, target_is_directory=True)
    (repo / "eidos_link").symlink_to(outside_eidos2, target_is_directory=True)

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(repo_root=repo)
    assert not (outside_eidos / ".cache").exists()

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=repo / "eidos_link")
    assert not (outside_eidos2 / ".cache").exists()

    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=repo)
    assert not (outside_eidos / ".cache").exists()

    # Non-Git explicit symlinked eidos_dir also fails closed before creating ext/.cache
    nongit = tmp_path / "nongit_a2"
    nongit.mkdir()
    (nongit / "eidos_link").symlink_to(outside_eidos2, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        ArchitecturalIndex(eidos_dir=nongit / "eidos_link")
    assert not (outside_eidos2 / ".cache").exists()

    # Snapshot seeding skips symlinked .cache directory instead of opening external SQLite DB
    snap_repo = tmp_path / "snap_repo_a2"
    _init_git_repo(snap_repo)
    _write_minimal_system_spec(snap_repo / "eidos", sys_id="SYS-SNAP", title="Snap")
    subprocess.run(["git", "-C", str(snap_repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(snap_repo), "commit", "-m", "init"], check=True, capture_output=True)

    ext_cache = tmp_path / "ext_cache"
    ext_cache.mkdir()
    ext_db = ext_cache / "index.db"
    ext_conn = sqlite3.connect(ext_db)
    try:
        ext_conn.execute("CREATE TABLE indexed_files (rel_path TEXT, mtime REAL);")
        ext_conn.execute("INSERT INTO indexed_files VALUES ('poisoned.py', 1.0);")
        ext_conn.commit()
    finally:
        ext_conn.close()

    (snap_repo / "eidos" / ".cache").symlink_to(ext_cache, target_is_directory=True)
    td = _materialize_head_snapshot(snap_repo, snap_repo, snap_repo / "eidos", "eidos", "HEAD", fail_loudly=True)
    assert td is not None
    try:
        assert not (Path(td.name) / "eidos" / ".cache" / "index.db").exists()
    finally:
        td.cleanup()
