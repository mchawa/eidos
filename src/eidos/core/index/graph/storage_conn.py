"""Sole production ``sqlite3.connect(...)`` chokepoint for Eidos cache connections (CMP-GRAPH-STORAGE).

Layer 2 module (imports ``storage_locks`` and ``storage_schema`` only):
- Enforces ``INV-SQLITE-CONNECT-CHOKEPOINT`` as the ONLY package module permitted to invoke ``sqlite3.connect(...)``.
- Routes all opens through ``ValidatedCacheDb`` containment/symlink checks, read-only ``?mode=ro`` / ``immutable=1`` fallback,
  WAL configuration, file-locked DDL, and concurrent corruption recovery.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path

from eidos.core.index.graph.storage_locks import (
    _FACADE_DEFAULTS,
    ValidatedCacheDb,
    _advisory_db_lock,
    _is_corrupt_database_error,
    _is_readonly_os_error,
    _resolve_storage_facade,
    validate_cache_db,
)
from eidos.core.index.graph.storage_schema import (
    _is_schema_current,
    ensure_cache_schema,
)


def _unlink_cache_files(db_path: Path) -> None:
    """Remove a corrupted SQLite cache database and its WAL/SHM/journal sidecar files (never following symlinks)."""
    for candidate in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), Path(f"{db_path}-journal")):
        with contextlib.suppress(OSError):
            if not candidate.is_symlink():
                candidate.unlink(missing_ok=True)


def _is_readonly_sqlite_error(exc: BaseException, db_path: Path) -> bool:
    """Return True when ``exc`` indicates a read-only database file or cache directory."""
    if isinstance(exc, OSError):
        return _is_readonly_os_error(exc)
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    msg = str(exc).lower()
    code = getattr(exc, "sqlite_errorcode", None)
    return (
        "readonly" in msg
        or "read-only" in msg
        or code == getattr(sqlite3, "SQLITE_READONLY", 8)
        or (
            ("unable to open database file" in msg or code == getattr(sqlite3, "SQLITE_CANTOPEN", 14))
            and db_path.is_file()
            and (not os.access(db_path, os.W_OK) or not os.access(db_path.parent, os.W_OK))
        )
    )


def _open_readonly_validated_db(
    validated: ValidatedCacheDb,
    *,
    sqlite_timeout: float,
    require_current_schema: bool = True,
) -> sqlite3.Connection:
    """Open a validated SQLite cache strictly read-only (`?mode=ro` with `immutable=1` fallback and `query_only`)."""
    if validated.is_memory:
        raise sqlite3.OperationalError("SQLite cache does not exist yet for in-memory database")
    db_path = validated.resolved_path
    if not db_path.is_file():
        raise sqlite3.OperationalError(f"SQLite cache does not exist yet at {db_path}")
    base_uri = db_path.as_uri()
    last_exc: sqlite3.DatabaseError | None = None
    schema_not_current = False
    for query in ("mode=ro", "mode=ro&immutable=1"):
        ro_conn: sqlite3.Connection | None = None
        try:
            ro_conn = sqlite3.connect(
                f"{base_uri}?{query}",
                uri=True,
                timeout=sqlite_timeout,
                check_same_thread=False,
            )
            ro_conn.row_factory = sqlite3.Row
            ro_conn.execute("PRAGMA query_only = ON;")
            if require_current_schema:
                is_current = _resolve_storage_facade("_is_schema_current", _is_schema_current)
                if not is_current(ro_conn):
                    ro_conn.close()
                    ro_conn = None
                    schema_not_current = True
                    break
            else:
                # Eager read probe so WAL DBs on read-only mounts trigger the immutable=1 fallback immediately.
                ro_conn.execute("SELECT 1 FROM sqlite_master LIMIT 1;").fetchone()
            return ro_conn
        except BaseException as exc:
            if ro_conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    ro_conn.close()
            if (
                query == "mode=ro"
                and isinstance(exc, sqlite3.OperationalError)
                and not _is_corrupt_database_error(exc)
                and (
                    _is_readonly_sqlite_error(exc, db_path)
                    or "unable to open database file" in str(exc).lower()
                    or getattr(exc, "sqlite_errorcode", None) == getattr(sqlite3, "SQLITE_CANTOPEN", 14)
                )
            ):
                last_exc = exc
                continue
            raise
    if schema_not_current:
        raise sqlite3.OperationalError(
            f"SQLite cache schema is not initialized or outdated at read-only path {db_path}"
        )
    raise last_exc or sqlite3.OperationalError(
        f"Failed to open read-only SQLite cache at {db_path}"
    )  # pragma: no cover


def _open_readonly_cache_connection(
    db_path: Path | ValidatedCacheDb,
    *,
    sqlite_timeout: float,
    containment_root: Path | None = None,
    require_current_schema: bool = True,
) -> sqlite3.Connection:
    """Open an existing pre-synced SQLite cache read-only (falling back to ``immutable=1`` for WAL DBs in RO dirs)."""
    validate_fn = _resolve_storage_facade("validate_cache_db", validate_cache_db)
    validated = validate_fn(db_path, containment_root=containment_root)
    return _open_readonly_validated_db(
        validated,
        sqlite_timeout=sqlite_timeout,
        require_current_schema=require_current_schema,
    )


def open_validated_cache_connection(
    db: Path | ValidatedCacheDb,
    *,
    containment_root: Path | None = None,
    read_only: bool = False,
    allow_ddl: bool = True,
    allow_readonly_fallback: bool = True,
    require_current_schema: bool | None = None,
    allow_temp_destination: bool = False,
    sqlite_timeout: float = 10.0,
) -> sqlite3.Connection:
    """Single canonical SQLite open chokepoint enforcing containment, symlink checks, RO fallback, and temp opens.

    All SQLite connections opened by runtime modules MUST route through this graph storage chokepoint (``INV-SQLITE-CONNECT-CHOKEPOINT``):
    - Containment and direct symlink validation execute BEFORE ``.resolve()``, ``mkdir()``, or ``sqlite3.connect()``.
    - ``read_only=True`` opens ``?mode=ro`` (with ``immutable=1`` fallback for WAL DBs on read-only mounts) and sets
      ``PRAGMA query_only = ON``.
    - ``allow_temp_destination=True`` opens a validated temporary backup destination (e.g. Git snapshot cache seeding)
      directly without WAL/DDL setup.
    - Read-write mode configures WAL, runs file-locked DDL, recovers corrupt caches, and falls back to read-only URI
      mode when ``allow_readonly_fallback=True`` on read-only mounts.
    """
    if read_only and allow_temp_destination:
        raise ValueError("Cannot combine read_only=True with allow_temp_destination=True.")

    validate_fn = _resolve_storage_facade("validate_cache_db", validate_cache_db)
    validated = validate_fn(db, containment_root=containment_root)
    is_memory = validated.is_memory
    db_path = validated.resolved_path

    if read_only:
        check_schema = False if require_current_schema is None else require_current_schema
        return _open_readonly_validated_db(
            validated,
            sqlite_timeout=sqlite_timeout,
            require_current_schema=check_schema,
        )

    if allow_temp_destination:
        if not is_memory and not db_path.parent.is_dir():
            db_path.parent.mkdir(parents=True, exist_ok=True)
        conn_target = ":memory:" if is_memory else str(db_path)
        temp_conn = sqlite3.connect(conn_target, timeout=sqlite_timeout, check_same_thread=False)
        temp_conn.row_factory = sqlite3.Row
        return temp_conn

    check_schema = True if require_current_schema is None else require_current_schema
    if is_memory:
        if not allow_ddl:
            raise sqlite3.OperationalError("SQLite cache does not exist yet for in-memory database")
    else:
        if not allow_ddl and not db_path.is_file():
            raise sqlite3.OperationalError(f"SQLite cache does not exist yet at {db_path}")
        if allow_ddl and not db_path.parent.is_dir():
            db_path.parent.mkdir(parents=True, exist_ok=True)

    for attempt in range(3):
        conn: sqlite3.Connection | None = None
        try:
            conn_target = ":memory:" if is_memory else str(db_path)
            conn = sqlite3.connect(conn_target, timeout=sqlite_timeout, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            if not allow_ddl:
                conn.execute("PRAGMA query_only = ON;")
                is_current = _resolve_storage_facade("_is_schema_current", _is_schema_current)
                if check_schema and not is_current(conn):
                    conn.close()
                    raise sqlite3.OperationalError(f"SQLite cache schema is not initialized at {db_path}")
                return conn
            if not is_memory:
                jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
                if not jm_row or str(jm_row[0]).lower() != "wal":
                    advisory_lock = _resolve_storage_facade("_advisory_db_lock", _advisory_db_lock)
                    with advisory_lock(db_path, non_blocking=False, notify_wait=True):
                        jm_recheck = conn.execute("PRAGMA journal_mode;").fetchone()
                        if not jm_recheck or str(jm_recheck[0]).lower() != "wal":
                            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            ensure_schema = _resolve_storage_facade("ensure_cache_schema", ensure_cache_schema)
            ensure_schema(conn, db_path=None if is_memory else db_path)
            return conn
        except (sqlite3.DatabaseError, OSError) as exc:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.close()
            if (
                allow_readonly_fallback
                and not is_memory
                and not _is_corrupt_database_error(exc)
                and _is_readonly_sqlite_error(exc, db_path)
                and db_path.is_file()
            ):
                return _open_readonly_validated_db(
                    validated,
                    sqlite_timeout=sqlite_timeout,
                    require_current_schema=check_schema,
                )
            if not allow_ddl or not isinstance(exc, sqlite3.DatabaseError):
                raise
            err_msg = str(exc).lower()
            if not is_memory and _is_corrupt_database_error(exc) and attempt == 0:
                if not os.access(db_path.parent, os.W_OK):
                    raise
                advisory_lock = _resolve_storage_facade("_advisory_db_lock", _advisory_db_lock)
                unlink_cache = _resolve_storage_facade("_unlink_cache_files", _unlink_cache_files)
                with advisory_lock(db_path, non_blocking=True) as acquired:
                    if acquired:
                        unlink_cache(db_path)
                        continue
                deadline = time.monotonic() + min(max(sqlite_timeout, 0.05), 0.5)
                released = False
                while time.monotonic() < deadline:
                    time.sleep(0.025)
                    with advisory_lock(db_path, non_blocking=True) as acquired_retry:
                        if acquired_retry:
                            released = True
                            break
                if released:
                    continue
                raise
            if not is_memory and "schema" in err_msg and attempt < 2:
                advisory_lock = _resolve_storage_facade("_advisory_db_lock", _advisory_db_lock)
                with advisory_lock(db_path, non_blocking=False, notify_wait=True):
                    pass
                continue
            raise
        except BaseException:
            if conn is not None:
                with contextlib.suppress(sqlite3.Error):
                    conn.close()
            raise
    raise sqlite3.OperationalError(f"Failed to initialize SQLite cache at {db_path}")  # pragma: no cover


def open_cache_connection(
    db_path: Path | ValidatedCacheDb,
    *,
    allow_ddl: bool = True,
    sqlite_timeout: float = 10.0,
    containment_root: Path | None = None,
) -> sqlite3.Connection:
    """Open a WAL-configured SQLite cache connection with symlink containment, file-locked DDL, and read-only fallback.

    When ``allow_ddl=False``, never acquires ``index.db.lock`` for WAL setup or schema migrations and raises
    ``sqlite3.OperationalError`` if the database file is missing or mid-migration so opportunistic cache
    readers can fall back immediately to live disk parsing without blocking.
    """
    open_validated = _resolve_storage_facade("open_validated_cache_connection", open_validated_cache_connection)
    return open_validated(
        db_path,
        containment_root=containment_root,
        read_only=False,
        allow_ddl=allow_ddl,
        allow_readonly_fallback=True,
        require_current_schema=True,
        sqlite_timeout=sqlite_timeout,
    )


_FACADE_DEFAULTS.update(
    {
        "_unlink_cache_files": _unlink_cache_files,
        "open_cache_connection": open_cache_connection,
        "open_validated_cache_connection": open_validated_cache_connection,
    }
)
