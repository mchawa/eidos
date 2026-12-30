"""Pytest session hooks, Hypothesis profiles, and shared live-repo fixtures."""

from __future__ import annotations

import contextlib
import copy
import os
import sqlite3
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import orjson
import pytest
from hypothesis import settings as hypothesis_settings

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None  # type: ignore[assignment]

hypothesis_settings.register_profile("ci", max_examples=200, deadline=None, derandomize=True)
hypothesis_settings.register_profile("dev", max_examples=100, deadline=None, derandomize=True)
hypothesis_settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE") or ("ci" if os.environ.get("CI") else "dev"))


def pytest_sessionstart(session) -> None:
    """Pre-sync the repo's SQLite architectural index once on the xdist controller before workers fan out."""
    if hasattr(session.config, "workerinput") or getattr(session.config.option, "collectonly", False):
        return
    numprocesses = getattr(session.config.option, "numprocesses", None)
    if not numprocesses or numprocesses == 0:
        return
    eidos_dir = Path(__file__).resolve().parent.parent / "eidos"
    if not eidos_dir.is_dir():
        return
    with contextlib.suppress(Exception):
        from eidos.core.index.graph.graph_index import get_architectural_index

        idx = get_architectural_index(eidos_dir=eidos_dir)
        try:
            dirty_state = idx.is_dirty()
            if dirty_state[0]:
                idx.sync(dirty_state=dirty_state)
        finally:
            idx.close()


def _session_shared_dir(tmp_path_factory: pytest.TempPathFactory, name: str) -> Path:
    """Return a session-scoped cache directory shared across xdist workers on POSIX (per-worker on Windows)."""
    basetemp = tmp_path_factory.getbasetemp()
    if fcntl is not None and os.environ.get("PYTEST_XDIST_WORKER") and basetemp.name.startswith("popen-"):
        shared_dir = basetemp.parent / "_eidos_session_cache" / name
        shared_dir.mkdir(parents=True, exist_ok=True)
        return shared_dir
    return tmp_path_factory.mktemp(name)


@contextlib.contextmanager
def _session_file_lock(lock_path: Path) -> Generator[None, None, None]:
    """Serialize one-time session fixture creation across xdist workers on POSIX."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        yield
        return
    with lock_path.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _unlink_sqlite_files(db_path: Path) -> None:
    """Remove a SQLite database and any WAL/SHM/journal/lock sidecars."""
    for suffix in ("", "-wal", "-shm", "-journal", ".lock"):
        candidate = Path(f"{db_path}{suffix}")
        with contextlib.suppress(OSError):
            candidate.unlink(missing_ok=True)


def _backup_sqlite_db(src_db: Path, dst_db: Path) -> None:
    """Copy a live WAL SQLite database cleanly into a standalone destination file."""
    src_conn = sqlite3.connect(f"{src_db.resolve().as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        dst_conn = sqlite3.connect(str(dst_db), timeout=10.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _finalize_standalone_sqlite(idx: Any) -> None:
    """Checkpoint WAL and switch to DELETE journal mode so the DB is copyable as a single file."""
    conn = idx._get_connection()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    conn.execute("PRAGMA journal_mode = DELETE;")
    idx.close()


@pytest.fixture(scope="session")
def live_repo_root() -> Path:
    """Return the resolved root directory of the live Eidos repository."""
    return Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def live_repo_index_db(tmp_path_factory: pytest.TempPathFactory, live_repo_root: Path) -> Path:
    """Build or snapshot a fresh, standalone SQLite architectural index DB once per pytest session."""
    from eidos.core.index.graph.graph_index import ArchitecturalIndex

    shared_dir = _session_shared_dir(tmp_path_factory, "live_repo_index_db")
    dst_db = shared_dir / "index.db"
    ready_marker = shared_dir / ".ready"
    if ready_marker.exists() and dst_db.is_file():
        return dst_db

    eidos_dir = live_repo_root / "eidos"
    src_db = eidos_dir / ".cache" / "index.db"

    with _session_file_lock(shared_dir / "build.lock"):
        if ready_marker.exists() and dst_db.is_file():
            return dst_db

        staging_db = shared_dir / "index.staging.db"
        _unlink_sqlite_files(staging_db)
        seeded = False

        if src_db.is_file():
            try:
                _backup_sqlite_db(src_db, staging_db)
                probe = ArchitecturalIndex(db_path=staging_db, repo_root=live_repo_root, eidos_dir=eidos_dir)
                try:
                    entity_count = probe._get_connection().execute("SELECT COUNT(*) FROM entities;").fetchone()[0]
                    if entity_count == 0:
                        probe.sync(force=True)
                    else:
                        dirty_state = probe.is_dirty()
                        if dirty_state[0]:
                            probe.sync(dirty_state=dirty_state)
                        if probe.is_dirty()[0]:
                            probe.sync(force=True)
                    _finalize_standalone_sqlite(probe)
                    seeded = True
                except Exception:
                    probe.close()
                    raise
            except Exception:
                _unlink_sqlite_files(staging_db)
                seeded = False

        if not seeded:
            idx = ArchitecturalIndex(db_path=staging_db, repo_root=live_repo_root, eidos_dir=eidos_dir)
            try:
                idx.sync(force=True)
                _finalize_standalone_sqlite(idx)
            except Exception:
                idx.close()
                _unlink_sqlite_files(staging_db)
                raise

        for suffix in ("-wal", "-shm", "-journal", ".lock"):
            with contextlib.suppress(OSError):
                Path(f"{staging_db}{suffix}").unlink(missing_ok=True)
        os.replace(staging_db, dst_db)
        ready_marker.write_text("ok", encoding="utf-8")

    return dst_db


@pytest.fixture(scope="session")
def live_portal_data(tmp_path_factory: pytest.TempPathFactory, live_repo_root: Path) -> dict[str, Any]:
    """Compute ``get_portal_data(live_repo_root / 'eidos')`` once per session (shared across xdist workers)."""
    from eidos.portal.generator import get_portal_data

    shared_dir = _session_shared_dir(tmp_path_factory, "live_portal_data")
    cache_file = shared_dir / "portal_data.json"
    if cache_file.is_file():
        return orjson.loads(cache_file.read_bytes())

    with _session_file_lock(shared_dir / "build.lock"):
        if cache_file.is_file():
            return orjson.loads(cache_file.read_bytes())

        data = get_portal_data(live_repo_root / "eidos")
        tmp_cache = shared_dir / f"portal_data.{os.getpid()}.tmp"
        tmp_cache.write_bytes(orjson.dumps(data, default=str, option=orjson.OPT_NON_STR_KEYS))
        os.replace(tmp_cache, cache_file)
        return data


@pytest.fixture
def live_portal_data_copy(live_portal_data: dict[str, Any]) -> dict[str, Any]:
    """Return an isolated deep copy of ``live_portal_data`` for tests that mutate payload keys."""
    return copy.deepcopy(live_portal_data)


def _build_shared_live_portal(
    tmp_path_factory: pytest.TempPathFactory,
    live_repo_root: Path,
    live_portal_data: dict[str, Any],
    *,
    single_file: bool,
) -> Path:
    """Build the live repository static portal once per session (chunked or single-file) reusing ``live_portal_data``."""
    import eidos.portal.builder as builder_mod

    mode_name = "live_portal_build_single" if single_file else "live_portal_build_chunked"
    shared_dir = _session_shared_dir(tmp_path_factory, mode_name)
    out_dir = shared_dir / "site"
    ready_marker = shared_dir / ".ready"
    if ready_marker.exists() and out_dir.is_dir():
        return out_dir

    live_eidos = (live_repo_root / "eidos").resolve()
    orig_get_portal_data = builder_mod.get_portal_data

    def _reuse_live_portal_data(eidos_path: Path) -> dict[str, Any]:
        if eidos_path.resolve() == live_eidos:
            return live_portal_data
        return orig_get_portal_data(eidos_path)

    with _session_file_lock(shared_dir / "build.lock"):
        if ready_marker.exists() and out_dir.is_dir():
            return out_dir

        with patch.object(builder_mod, "get_portal_data", side_effect=_reuse_live_portal_data):
            built_dir = builder_mod.build_static_portal(live_eidos, out_dir, single_file=single_file)
        assert built_dir == out_dir.resolve()
        ready_marker.write_text("ok", encoding="utf-8")

    return out_dir


@pytest.fixture(scope="session")
def live_portal_build_chunked(
    tmp_path_factory: pytest.TempPathFactory,
    live_repo_root: Path,
    live_portal_data: dict[str, Any],
) -> Path:
    """Build the default chunked static portal for the live ``eidos/`` repo once per session."""
    return _build_shared_live_portal(tmp_path_factory, live_repo_root, live_portal_data, single_file=False)


@pytest.fixture(scope="session")
def live_portal_build_single(
    tmp_path_factory: pytest.TempPathFactory,
    live_repo_root: Path,
    live_portal_data: dict[str, Any],
) -> Path:
    """Build the standalone ``--single-file`` static portal for the live ``eidos/`` repo once per session."""
    return _build_shared_live_portal(tmp_path_factory, live_repo_root, live_portal_data, single_file=True)


@pytest.fixture
def cli_runner() -> Any:
    """Return a fresh Typer ``CliRunner`` instance."""
    from typer.testing import CliRunner

    return CliRunner()


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """Return a freshly initialized Git repository under ``tmp_path / 'repo'``."""
    from tests._helpers import init_git_repo

    return init_git_repo(tmp_path / "repo")


@pytest.fixture(autouse=True)
def _close_tmp_index_instances(request: pytest.FixtureRequest) -> Generator[None, None, None]:
    """Close and evict any cached ``ArchitecturalIndex`` handles opened under a test's ``tmp_path``."""
    yield
    tmp_path = request.node.funcargs.get("tmp_path")
    if not isinstance(tmp_path, Path):
        return
    try:
        res_tmp = tmp_path.resolve()
    except OSError:
        return
    import sys

    graph_mod: Any = sys.modules.get("eidos.core.index.graph.graph_index")
    if graph_mod is None:
        return
    to_close: list[Any] = []
    with graph_mod._INDEX_LOCK:
        for key in list(graph_mod._INDEX_INSTANCES):
            inst = graph_mod._INDEX_INSTANCES.get(key)
            if inst is None:
                continue
            inst_root = getattr(inst, "eidos_dir", None) or getattr(inst, "db_path", None)
            with contextlib.suppress(OSError, ValueError):
                if inst_root is not None and Path(inst_root).resolve().is_relative_to(res_tmp):
                    graph_mod._INDEX_INSTANCES.pop(key, None)
                    if graph_mod._INDEX_INSTANCE is inst:
                        graph_mod._INDEX_INSTANCE = None
                    to_close.append(inst)
    for inst in to_close:
        with contextlib.suppress(Exception):
            inst.close()
