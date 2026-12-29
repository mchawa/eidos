"""Embedded SQLite storage, schema initialization, and connection lifecycle (CMP-GRAPH-STORAGE).

Single canonical authority for SCHEMA_VERSION, cache DDL, schema migrations,
and connection pooling with WAL mode and corruption recovery.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import hashlib
import os
import sqlite3
import sys
import threading
import time
import uuid
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Any, TypeVar

import orjson

if TYPE_CHECKING:
    from eidos.core.spec.models import SpecDocument

_T = TypeVar("_T")

SQLITE_IN_CHUNK = 400
INACTIVE_ENTITY_STATUSES: tuple[str, ...] = ("deprecated", "retired", "archived", "superseded", "rejected")
_INACTIVE_ENTITY_STATUSES: frozenset[str] = frozenset(INACTIVE_ENTITY_STATUSES)
_INACTIVE_STATUS_SQL_LIST: str = ", ".join(f"'{s}'" for s in INACTIVE_ENTITY_STATUSES)


def iter_sqlite_chunks(items: Iterable[_T], chunk_size: int = SQLITE_IN_CHUNK) -> list[list[_T]]:
    """Split ``items`` into bounded lists well below SQLite's bound-parameter and expression-tree limits."""
    seq = items if isinstance(items, list) else list(items)
    step = max(1, chunk_size)
    return [seq[i : i + step] for i in range(0, len(seq), step)]


def escape_sql_like(raw: str) -> str:
    """Escape ``\\``, ``%``, and ``_`` metacharacters for ``LIKE ? ESCAPE '\\'`` predicates."""
    return raw.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def is_conn_read_only(conn: sqlite3.Connection) -> bool:
    """Return True when ``conn`` has ``PRAGMA query_only = ON`` or was opened read-only (e.g. ``?mode=ro``)."""
    try:
        row = conn.execute("PRAGMA query_only;").fetchone()
        if row and int(row[0]) != 0:
            return True
    except sqlite3.Error:
        return False
    if conn.in_transaction:
        return False
    old_timeout: int | None = None
    in_probe_tx = False
    try:
        trow = conn.execute("PRAGMA busy_timeout;").fetchone()
        if trow is not None:
            old_timeout = int(trow[0])
        vrow = conn.execute("PRAGMA main.user_version;").fetchone()
        user_ver = int(vrow[0]) if vrow is not None else 0
        conn.execute("PRAGMA busy_timeout = 0;")
        conn.execute("BEGIN IMMEDIATE;")
        in_probe_tx = True
        conn.execute(f"PRAGMA main.user_version = {user_ver};")
        conn.execute("ROLLBACK;")
        in_probe_tx = False
        return False
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        return "readonly" in msg or "read-only" in msg
    except sqlite3.Error:
        return False
    finally:
        if in_probe_tx:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK;")
        if old_timeout is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.execute(f"PRAGMA busy_timeout = {old_timeout};")


def parse_json_dict(raw: Any) -> dict[str, Any]:
    """Safely deserialize a JSON payload into a ``dict`` (returning ``{}`` on empty, invalid, or non-dict inputs)."""
    if not raw:
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = orjson.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _json_default(obj: Any) -> str:
    if isinstance(obj, PurePath):
        return obj.as_posix()
    return str(obj)


def json_dumps(obj: Any, *, sort_keys: bool = False) -> str:
    """Serialize ``obj`` to UTF-8 JSON via ``orjson`` with ``OPT_NON_STR_KEYS`` and POSIX-normalized path serialization."""
    opts = orjson.OPT_NON_STR_KEYS | (orjson.OPT_SORT_KEYS if sort_keys else 0)
    return orjson.dumps(obj, default=_json_default, option=opts).decode("utf-8")


def is_active_entity_status(status: Any) -> bool:
    """Return True when ``status`` represents an active living-specification entity."""
    return str(status or "active").strip().lower() not in _INACTIVE_ENTITY_STATUSES


# Canonical schema version shared across ArchitecturalIndex, SpecValidator, and DriftDetector (DLT-2026-230).
SCHEMA_VERSION = "2.28.0"

# Independent embedding format version (DLT-2026-179, DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION).
# Bump whenever spec_embeddings DDL, Harrier model/revision/dim/truncation/prompt, normalization/dtype,
# or breaking specs_fts text projection changes.
EMBEDDING_SCHEMA_VERSION = "1"
_INITIAL_EMBEDDING_SCHEMA_VERSION = "1"
_EMBEDDING_SCHEMA_VERSION_KEY = "embedding_schema_ver"
_SPEC_EMBEDDINGS_SCHEMA: tuple[tuple[str, str, int, int], ...] = (
    ("entity_id", "TEXT", 0, 1),
    ("content_sha256", "TEXT", 1, 0),
    ("model_id", "TEXT", 1, 0),
    ("embedding", "BLOB", 1, 0),
)
_SPEC_EMBEDDINGS_DDL = """CREATE TABLE IF NOT EXISTS spec_embeddings (
    entity_id TEXT PRIMARY KEY,
    content_sha256 TEXT NOT NULL,
    model_id TEXT NOT NULL,
    embedding BLOB NOT NULL
);"""

# In-process parsed SpecDocument cache keyed by resolved Path -> (mtime_ns, st_size, sha256, SpecDocument)
_PARSED_SPEC_MEM_CACHE: dict[Path, tuple[int, int, str, SpecDocument]] = {}

# Every table owned by the derived index cache (dropped and rebuilt on schema version mismatch,
# except spec_embeddings when EMBEDDING_SCHEMA_VERSION and column schema match).
_MANAGED_TABLES = (
    "code_symbols",
    "symbol_references",
    "code_couplings",
    "symbol_mappings",
    "edges",
    "entities",
    "indexed_files",
    "spec_validation_cache",
    "test_binding_cache",
    "public_surface_cache",
    "mermaid_validation_cache",
    "memory_freshness_cache",
    "git_cochange_state",
    "git_file_commits",
    "git_cochange_pairs",
    "spec_embeddings",
    "specs_fts",
    "file_tokens_fts",
    "metadata",
)

_MANAGED_VIEWS: tuple[str, ...] = ("active_entities", "active_invariants")

_ACTIVE_ENTITY_VIEW_STATEMENTS: tuple[str, ...] = (
    f"""CREATE VIEW IF NOT EXISTS active_entities AS
SELECT * FROM entities
WHERE LOWER(TRIM(COALESCE(status, 'active'))) NOT IN ({_INACTIVE_STATUS_SQL_LIST});""",
    f"""CREATE VIEW IF NOT EXISTS active_invariants AS
SELECT e.* FROM entities e
WHERE e.type = 'invariant'
  AND LOWER(TRIM(COALESCE(e.status, 'active'))) NOT IN ({_INACTIVE_STATUS_SQL_LIST})
  AND NOT EXISTS (
      SELECT 1 FROM entities p
      WHERE p.type != 'invariant'
        AND LOWER(TRIM(COALESCE(p.status, 'active'))) IN ({_INACTIVE_STATUS_SQL_LIST})
        AND (
            (e.file_path != '' AND p.file_path = e.file_path)
            OR (json_valid(e.data_json) AND p.id = json_extract(e.data_json, '$.source_id'))
        )
  );""",
)

# Explicit per-statement DDL tuple executed atomically inside _immediate_write_transaction
# (never conn.executescript, which implicitly commits outside transaction control).
_CACHE_SCHEMA_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS indexed_files (
    rel_path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    sha256 TEXT NOT NULL,
    doc_id TEXT,
    doc_type TEXT
);""",
    """CREATE TABLE IF NOT EXISTS spec_validation_cache (
    file_path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    doc_json TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS test_binding_cache (
    file_path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    functions_json TEXT NOT NULL,
    file_tokens_json TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS public_surface_cache (
    file_path TEXT PRIMARY KEY,
    mtime_ns INTEGER NOT NULL,
    st_size INTEGER NOT NULL,
    extractor_version TEXT NOT NULL,
    payload_json TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS mermaid_validation_cache (
    diagram_sha256 TEXT PRIMARY KEY,
    engine_version TEXT NOT NULL,
    is_valid INTEGER NOT NULL,
    error_message TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS memory_freshness_cache (
    memory_id TEXT PRIMARY KEY,
    head_sha TEXT NOT NULL,
    mem_sha256 TEXT NOT NULL,
    freshness TEXT NOT NULL,
    reason TEXT NOT NULL,
    checked_at TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS git_cochange_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS git_file_commits (
    file_path TEXT PRIMARY KEY,
    commit_count INTEGER NOT NULL,
    weighted_commits REAL NOT NULL,
    last_commit_ts INTEGER NOT NULL
);""",
    """CREATE TABLE IF NOT EXISTS git_cochange_pairs (
    file_a TEXT NOT NULL,
    file_b TEXT NOT NULL,
    cochange_count INTEGER NOT NULL,
    weighted_score REAL NOT NULL,
    last_commit_ts INTEGER NOT NULL,
    PRIMARY KEY (file_a, file_b)
);""",
    "CREATE INDEX IF NOT EXISTS idx_cochange_pairs_b ON git_cochange_pairs(file_b);",
    _SPEC_EMBEDDINGS_DDL,
    """CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    status TEXT,
    domain TEXT,
    file_path TEXT NOT NULL,
    data_json TEXT NOT NULL,
    embed_sha256 TEXT NOT NULL DEFAULT ''
);""",
    "CREATE INDEX IF NOT EXISTS idx_entities_type ON entities(type);",
    "CREATE INDEX IF NOT EXISTS idx_entities_domain ON entities(domain);",
    "CREATE INDEX IF NOT EXISTS idx_entities_file_path ON entities(file_path);",
    *_ACTIVE_ENTITY_VIEW_STATEMENTS,
    """CREATE TABLE IF NOT EXISTS edges (
    source_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    rel_type TEXT NOT NULL,
    provenance TEXT NOT NULL DEFAULT 'declared_spec',
    evidence TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_id, target_id, rel_type)
);""",
    "CREATE INDEX IF NOT EXISTS idx_edges_source ON edges(source_id);",
    "CREATE INDEX IF NOT EXISTS idx_edges_target ON edges(target_id);",
    "CREATE INDEX IF NOT EXISTS idx_edges_rel ON edges(rel_type);",
    "CREATE INDEX IF NOT EXISTS idx_edges_provenance ON edges(provenance);",
    """CREATE TABLE IF NOT EXISTS code_couplings (
    source_entity_id TEXT NOT NULL,
    target_entity_id TEXT NOT NULL,
    source_cnt_id TEXT NOT NULL DEFAULT '',
    target_cnt_id TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL,
    src_file TEXT NOT NULL,
    line_start INTEGER NOT NULL DEFAULT 0,
    target_ref TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (source_entity_id, target_entity_id, provenance, src_file, line_start, target_ref)
);""",
    "CREATE INDEX IF NOT EXISTS idx_couplings_src ON code_couplings(source_entity_id);",
    "CREATE INDEX IF NOT EXISTS idx_couplings_dst ON code_couplings(target_entity_id);",
    "CREATE INDEX IF NOT EXISTS idx_couplings_cnt ON code_couplings(source_cnt_id, target_cnt_id);",
    """CREATE TABLE IF NOT EXISTS symbol_mappings (
    symbol TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY (symbol, entity_id, kind)
);""",
    "CREATE INDEX IF NOT EXISTS idx_symbols_symbol ON symbol_mappings(symbol);",
    "CREATE INDEX IF NOT EXISTS idx_symbols_entity ON symbol_mappings(entity_id);",
    """-- AST symbol coordinates (DLT-2026-034), one row set per owning entity of the file ('is_primary' marks the
-- resolved primary owner; files declared by several entities keep rows for each). 'id' preserves AST order.
CREATE TABLE IF NOT EXISTS code_symbols (
    id INTEGER PRIMARY KEY,
    file_path TEXT NOT NULL,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    parent_symbol TEXT NOT NULL DEFAULT '',
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    signature TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 1,
    is_test INTEGER NOT NULL DEFAULT 0,
    UNIQUE (file_path, entity_id, kind, parent_symbol, symbol, line_start)
);""",
    "CREATE INDEX IF NOT EXISTS idx_code_symbols_symbol ON code_symbols(symbol);",
    "CREATE INDEX IF NOT EXISTS idx_code_symbols_file ON code_symbols(file_path);",
    "CREATE INDEX IF NOT EXISTS idx_code_symbols_entity ON code_symbols(entity_id, kind, symbol);",
    """-- Polyglot AST symbol call/instantiation/inheritance reference sites (DLT-2026-194)
CREATE TABLE IF NOT EXISTS symbol_references (
    id INTEGER PRIMARY KEY,
    source_file TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    caller_symbol TEXT NOT NULL DEFAULT '',
    referenced_symbol TEXT NOT NULL,
    ref_kind TEXT NOT NULL,
    line_num INTEGER NOT NULL DEFAULT 0,
    is_test INTEGER NOT NULL DEFAULT 0
);""",
    "CREATE INDEX IF NOT EXISTS idx_symrefs_symbol_test ON symbol_references(referenced_symbol COLLATE NOCASE, is_test);",
    "CREATE INDEX IF NOT EXISTS idx_symrefs_file ON symbol_references(source_file);",
    """-- FTS5 full-text search table for BM25 ranking
CREATE VIRTUAL TABLE IF NOT EXISTS specs_fts USING fts5(
    entity_id UNINDEXED,
    title,
    jtbd_or_rule,
    body_text,
    keywords,
    symbols,
    tokenize='porter unicode61'
);""",
    """-- FTS5 inverted token table for O(1) governed file reference discovery (DLT-2026-107)
CREATE VIRTUAL TABLE IF NOT EXISTS file_tokens_fts USING fts5(
    rel_path UNINDEXED,
    doc_type UNINDEXED,
    tokens,
    tokenize="unicode61 tokenchars '-_'"
);""",
)

_CACHE_SCHEMA_DDL = "\n\n".join(_CACHE_SCHEMA_STATEMENTS)


_PROCESS_DB_LOCKS_GUARD = threading.Lock()
_PROCESS_DB_LOCKS: dict[Path, threading.RLock] = {}
_HELD_DB_LOCKS = threading.local()


def _get_process_db_lock(lock_path: Path) -> threading.RLock:
    """Return the intra-process re-entrant mutex guarding a resolved advisory ``index.db.lock`` path."""
    with _PROCESS_DB_LOCKS_GUARD:
        lock = _PROCESS_DB_LOCKS.get(lock_path)
        if lock is None:
            lock = threading.RLock()
            _PROCESS_DB_LOCKS[lock_path] = lock
        return lock


def _db_lock_path(db_path: Path) -> Path:
    """Return the advisory lockfile path (e.g. ``index.db.lock``) guarding DDL and WAL recovery."""
    resolved = Path(db_path).resolve()
    return Path(f"{resolved}.lock")


def _read_lock_holder(lock_path: Path) -> str:
    """Read best-effort holder metadata (PID/timestamp) stored in ``index.db.lock``."""
    with contextlib.suppress(OSError):
        raw = lock_path.read_text(encoding="utf-8", errors="replace").strip()
        if raw:
            first_line = raw.splitlines()[0].strip()
            if first_line and first_line != "0":
                return first_line
    return ""


def _write_lock_payload(fd: int, payload: bytes) -> None:
    """Replace advisory lockfile bytes from offset 0 with ``payload`` without leaving stale trailing bytes."""
    with contextlib.suppress(OSError):
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            os.ftruncate(fd, 0)
        except OSError:
            cur_size = os.fstat(fd).st_size
            pad = max(0, min(cur_size, _WIN_DB_LOCK_OFFSET) - len(payload))
            if pad:
                payload = payload + (b" " * pad)
            os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, payload)


def _clear_lock_payload(fd: int) -> None:
    """Clear advisory lockfile payload cleanly without leaving trailing PID digits."""
    with contextlib.suppress(OSError):
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            os.ftruncate(fd, 0)
        except OSError:
            cur_size = os.fstat(fd).st_size
            blank_len = min(cur_size, _WIN_DB_LOCK_OFFSET)
            if blank_len > 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b" " * blank_len)


def _write_lock_holder(fd: int) -> None:
    """Record current process PID and timestamp inside the held advisory lockfile."""
    payload = f"pid={os.getpid()} started={time.time():.3f}\n".encode("ascii")
    _write_lock_payload(fd, payload)


def _format_lock_wait_message(lock_path: Path) -> str:
    """Build a human-readable stderr diagnostic when waiting on a contended ``index.db.lock``."""
    holder = _read_lock_holder(lock_path)
    if holder:
        return f"Waiting for Eidos index lock ({lock_path}, held by {holder})..."
    return f"Waiting for Eidos index lock ({lock_path})..."


_WIN_DB_LOCK_OFFSET = 4096


def _is_memory_db_path(db_path: Path | None) -> bool:
    """Return True when ``db_path`` is ``None`` or designates an in-memory SQLite database."""
    return db_path is None or str(db_path) == ":memory:" or Path(db_path).name == ":memory:"


def _acquire_os_file_lock(
    fd: int,
    *,
    blocking: bool = True,
    win_offset: int = _WIN_DB_LOCK_OFFSET,
) -> bool:
    """Acquire an OS advisory lock on ``fd``; return False if non-blocking and contended."""
    if os.name == "nt":  # pragma: no cover
        import msvcrt

        # Lock byte at offset 4096 so bytes 0..4095 stay readable without WinError 33.
        # Retry LK_NBLCK cleanly when blocking=True so long syncs never fail after CRT's 10s LK_LOCK EDEADLK cap.
        while True:
            os.lseek(fd, win_offset, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError as exc:
                if not blocking:
                    return False
                if exc.errno not in (errno.EACCES, errno.EDEADLK, errno.EAGAIN):
                    raise
                time.sleep(0.05)
    import fcntl

    flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
    try:
        fcntl.flock(fd, flags)
        return True
    except (BlockingIOError, OSError):
        if not blocking:
            return False
        raise


def _release_os_file_lock(
    fd: int,
    *,
    clear_payload: bool = False,
    win_offset: int = _WIN_DB_LOCK_OFFSET,
) -> None:
    """Release an OS advisory lock acquired via ``_acquire_os_file_lock``."""
    if os.name == "nt":  # pragma: no cover
        import msvcrt

        if clear_payload:
            _clear_lock_payload(fd)
        with contextlib.suppress(OSError):
            os.lseek(fd, win_offset, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        if clear_payload:
            _clear_lock_payload(fd)
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)


_try_os_lock = _acquire_os_file_lock
_DB_SIDECAR_SUFFIXES: tuple[str, ...] = ("-wal", "-shm", "-journal", ".lock")
_READONLY_ERRNOS: frozenset[int] = frozenset({errno.EACCES, errno.EROFS, errno.EPERM})


def _is_readonly_os_error(exc: OSError) -> bool:
    """Return True when ``exc`` indicates a read-only filesystem or lack of write permission."""
    return isinstance(exc, PermissionError) or exc.errno in _READONLY_ERRNOS


@dataclass(frozen=True)
class ValidatedCacheDb:
    """Immutable capability token representing a symlink- and sidecar-validated SQLite cache path."""

    raw_path: Path
    resolved_path: Path
    containment_root: Path | None = None

    @property
    def is_memory(self) -> bool:
        """Return True when this capability token represents an in-memory SQLite database."""
        return _is_memory_db_path(self.resolved_path)


def validate_cache_db(
    db_path: Path | ValidatedCacheDb,
    *,
    containment_root: Path | None = None,
) -> ValidatedCacheDb:
    """Validate ``db_path``, its parent dir, and SQLite sidecars against symlinks/loops/escapes before resolving."""
    if isinstance(db_path, ValidatedCacheDb):
        if db_path.is_memory:
            return db_path
        eff_root = containment_root if containment_root is not None else db_path.containment_root
        recheck_path = db_path.raw_path if db_path.raw_path.is_absolute() else db_path.resolved_path
        return validate_cache_db(recheck_path, containment_root=eff_root)

    raw_db = Path(db_path)
    if _is_memory_db_path(raw_db):
        return ValidatedCacheDb(raw_path=Path(":memory:"), resolved_path=Path(":memory:"), containment_root=None)

    from eidos.core.workspace.config import (
        _find_symlink_below_git_root,
        _find_symlink_parent_for_config,
        _find_tainted_pwd_symlink_for_path,
        _has_symlink_loop_local,
        _is_symlink_or_junction,
    )
    from eidos.core.workspace.workspace_context import (
        _infer_ambient_mount_repo_root,
        resolve_contained_path,
    )

    uncollapsed = raw_db if raw_db.is_absolute() else (Path.cwd() / raw_db)
    norm_db = Path(os.path.normpath(str(uncollapsed)))

    for cand in (raw_db, uncollapsed, norm_db):
        if _is_symlink_or_junction(cand):
            raise ValueError(f"SQLite cache path '{db_path}' is a symbolic link; refusing to operate through symlink.")
        if _is_symlink_or_junction(cand.parent):
            raise ValueError(
                f"SQLite cache directory '{cand.parent}' is a symbolic link; refusing to operate through symlink."
            )

    if _has_symlink_loop_local(uncollapsed) or _has_symlink_loop_local(uncollapsed.parent):
        raise ValueError(
            f"SQLite cache path '{db_path}' contains a symbolic link loop; refusing to operate through symlink."
        )

    tainted_git = _find_symlink_below_git_root(uncollapsed)
    if tainted_git is not None:
        raise ValueError(
            f"SQLite cache path '{db_path}' traverses a symbolic link ('{tainted_git}'); "
            "refusing to operate through symlink."
        )
    tainted_pwd = _find_tainted_pwd_symlink_for_path(raw_db, norm_db)
    if tainted_pwd is not None:
        raise ValueError(
            f"SQLite cache path '{db_path}' traverses a symbolic link ('{tainted_pwd}'); "
            "refusing to operate through symlink."
        )

    resolved_root: Path | None = None
    if containment_root is not None:
        contained = resolve_contained_path(
            uncollapsed,
            root=containment_root,
            allow_missing=True,
            error_cls=ValueError,
        )
        resolved_db = contained.resolved
        resolved_root = contained.root
    else:
        sym_parent = _find_symlink_parent_for_config(uncollapsed, repo_root=None)
        if sym_parent is not None:
            eidos_cand = uncollapsed.parent.parent if uncollapsed.parent.name == ".cache" else uncollapsed.parent
            if _infer_ambient_mount_repo_root(eidos_cand, sym_parent) is None:
                raise ValueError(
                    f"SQLite cache path '{db_path}' traverses a symbolic link ('{sym_parent}'); "
                    "refusing to operate through symlink."
                )
        resolved_db = norm_db.resolve()

    for base_db in dict.fromkeys((norm_db, resolved_db)):
        for suffix in _DB_SIDECAR_SUFFIXES:
            sidecar = Path(f"{base_db}{suffix}")
            if _is_symlink_or_junction(sidecar):
                raise ValueError(
                    f"SQLite cache sidecar '{sidecar}' is a symbolic link; refusing to operate through symlink."
                )

    return ValidatedCacheDb(raw_path=raw_db, resolved_path=resolved_db, containment_root=resolved_root)


def _validate_cache_db_path(
    db_path: Path | ValidatedCacheDb,
    *,
    containment_root: Path | None = None,
) -> Path:
    """Reject symlinks/junctions/loops on ``db_path``, its parent dir, and SQLite sidecars; return resolved Path."""
    return validate_cache_db(db_path, containment_root=containment_root).resolved_path


@contextlib.contextmanager
def _advisory_db_lock(
    db_path: Path | None,
    *,
    non_blocking: bool = False,
    notify_wait: bool = False,
) -> Generator[bool, None, None]:
    """Acquire an OS advisory file lock on ``<db_path>.lock`` (re-entrant per thread; ``fcntl.flock`` on POSIX, ``msvcrt`` on Windows).

    Records holder PID metadata in ``index.db.lock`` and emits optional ``sys.stderr`` lock-wait diagnostics before blocking.
    """
    if _is_memory_db_path(db_path):
        yield True
        return
    assert db_path is not None

    safe_db = _validate_cache_db_path(db_path)
    lock_path = _db_lock_path(safe_db)
    held: dict[Path, int] | None = getattr(_HELD_DB_LOCKS, "counts", None)
    if held is None:
        held = {}
        _HELD_DB_LOCKS.counts = held
    if held.get(lock_path, 0) > 0:
        held[lock_path] += 1
        try:
            yield True
        finally:
            remaining = held.get(lock_path, 1) - 1
            if remaining <= 0:
                held.pop(lock_path, None)
            else:
                held[lock_path] = remaining
        return

    notified = False
    proc_lock = _get_process_db_lock(lock_path)
    proc_held = proc_lock.acquire(blocking=False)
    if not proc_held:
        if non_blocking:
            yield False
            return
        if notify_wait:
            sys.stderr.write(f"{_format_lock_wait_message(lock_path)}\n")
            sys.stderr.flush()
            notified = True
        proc_held = proc_lock.acquire(blocking=True)

    fd = -1
    os_locked = False
    try:
        try:
            if not lock_path.parent.is_dir():
                lock_path.parent.mkdir(parents=True, exist_ok=True)
            open_flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(lock_path), open_flags, 0o666)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise ValueError(
                    f"SQLite cache lockfile '{lock_path}' is a symbolic link; refusing to operate through symlink."
                ) from exc
            if non_blocking and _is_readonly_os_error(exc):
                proc_lock.release()
                proc_held = False
                yield False
                return
            raise
        os_locked = _acquire_os_file_lock(fd, blocking=False)
        if not os_locked:
            if non_blocking:
                with contextlib.suppress(OSError):
                    os.close(fd)
                fd = -1
                proc_lock.release()
                proc_held = False
                yield False
                return
            if notify_wait and not notified:
                sys.stderr.write(f"{_format_lock_wait_message(lock_path)}\n")
                sys.stderr.flush()
                notified = True
            os_locked = _acquire_os_file_lock(fd, blocking=True)
        _write_lock_holder(fd)
        held[lock_path] = 1
        yield True
    finally:
        if os_locked:
            held.pop(lock_path, None)
        if os_locked and fd >= 0:
            _release_os_file_lock(fd)
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        if proc_held:
            proc_lock.release()


def _resolve_conn_db_path(conn: sqlite3.Connection, fallback_db_path: Path | None = None) -> Path | None:
    """Resolve the backing file path of a SQLite connection, returning None for in-memory databases."""
    with contextlib.suppress(sqlite3.Error):
        db_list = conn.execute("PRAGMA database_list;").fetchall()
        main_file = str(db_list[0][2] or "") if db_list else ""
        if main_file == ":memory:":
            return None
        if main_file:
            return Path(main_file).resolve()
    if fallback_db_path is not None and not _is_memory_db_path(fallback_db_path):
        return Path(fallback_db_path).resolve()
    return None


def resolve_repo_root_from_conn(conn: sqlite3.Connection, fallback: Path | None = None) -> Path | None:
    """Resolve ``repo_root`` from an explicit ``fallback`` or from ``<repo_root>/<spec_dir>/.cache/index.db``."""
    if fallback is not None:
        return Path(fallback).resolve()
    db_file = _resolve_conn_db_path(conn)
    if (
        db_file is not None
        and db_file.parent.name == ".cache"
        and db_file.parent.parent.name in ("eidos", ".spec", "specs", "spec")
    ):
        return db_file.parents[2]
    return None


@contextlib.contextmanager
def _immediate_write_transaction(conn: sqlite3.Connection) -> Generator[None, None, None]:
    """Run SQLite writes inside an explicit ``BEGIN IMMEDIATE`` transaction to avoid deferred-lock deadlocks."""
    if conn.in_transaction:
        sp_name = f"eidos_sp_{uuid.uuid4().hex}"
        conn.execute(f"SAVEPOINT {sp_name};")
        try:
            yield
            conn.execute(f"RELEASE SAVEPOINT {sp_name};")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
            with contextlib.suppress(sqlite3.Error):
                conn.execute(f"RELEASE SAVEPOINT {sp_name};")
            raise
        return
    conn.execute("BEGIN IMMEDIATE;")
    try:
        yield
        conn.commit()
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.rollback()
        raise


def _is_corrupt_database_error(exc: BaseException) -> bool:
    """Return True only when ``exc`` indicates genuine SQLite database corruption (never transient locks/DDL)."""
    corrupt_codes = {
        getattr(sqlite3, "SQLITE_CORRUPT", 11),
        getattr(sqlite3, "SQLITE_NOTADB", 26),
    }
    err_code = getattr(exc, "sqlite_errorcode", None)
    if err_code in corrupt_codes:
        return True
    err_msg = str(exc).lower()
    return any(tok in err_msg for tok in ("malformed", "not a database", "file is encrypted", "corrupt"))


def _unlink_cache_files(db_path: Path) -> None:
    """Remove a corrupted SQLite cache database and its WAL/SHM/journal sidecar files (never following symlinks)."""
    from eidos.core.workspace.config import _is_symlink_or_junction

    for candidate in (db_path, Path(f"{db_path}-wal"), Path(f"{db_path}-shm"), Path(f"{db_path}-journal")):
        with contextlib.suppress(OSError):
            if not _is_symlink_or_junction(candidate) and candidate.exists():
                candidate.unlink()


_TEST_BINDING_CACHE_VERSION = "5"
_CODE_SYMBOL_CACHE_VERSION = "6"


def _has_compatible_spec_embeddings_schema(conn: sqlite3.Connection) -> bool:
    """Verify ``spec_embeddings`` matches canonical column names, types, NOT NULL, and PRIMARY KEY."""
    rows = conn.execute("PRAGMA table_info(spec_embeddings);").fetchall()
    observed = tuple((str(r[1]), str(r[2] or "").upper(), int(r[3]), int(r[5])) for r in rows)
    return observed == _SPEC_EMBEDDINGS_SCHEMA


def _read_metadata_value_safe(conn: sqlite3.Connection, key: str) -> str | None:
    """Read a metadata value, failing closed on ancient missing-column/table schemas while propagating all other SQLite errors."""
    try:
        row = conn.execute("SELECT value FROM metadata WHERE key = ?;", (key,)).fetchone()
    except sqlite3.OperationalError as exc:
        err_msg = str(exc).lower()
        if not _is_corrupt_database_error(exc) and ("no such column" in err_msg or "no such table" in err_msg):
            return None
        raise
    return str(row[0]) if row and row[0] is not None else None


def has_active_entity_views(conn: sqlite3.Connection) -> bool:
    """Return True when both canonical ``active_entities`` and ``active_invariants`` views exist on ``conn``."""
    try:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'view' AND name IN ('active_entities', 'active_invariants');"
        ).fetchall()
    except sqlite3.Error:
        return False
    return {str(r[0]) for r in rows} >= set(_MANAGED_VIEWS)


def _is_schema_current(conn: sqlite3.Connection) -> bool:
    """Fast read-only check verifying ``conn`` already matches ``SCHEMA_VERSION``, views, and cache format versions with zero DDL."""
    existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
    user_tables = {t for t in existing_tables if not t.startswith(("sqlite_", "specs_fts_", "file_tokens_fts_"))}
    if user_tables == set(_MANAGED_TABLES) and "metadata" in existing_tables and has_active_entity_views(conn):
        row = _read_metadata_value_safe(conn, "schema_version")
        if row == SCHEMA_VERSION:
            tbc_val = _read_metadata_value_safe(conn, "test_binding_cache_ver")
            csc_val = _read_metadata_value_safe(conn, "code_symbol_cache_ver")
            emb_val = _read_metadata_value_safe(conn, _EMBEDDING_SCHEMA_VERSION_KEY)
            if (
                tbc_val == _TEST_BINDING_CACHE_VERSION
                and csc_val == _CODE_SYMBOL_CACHE_VERSION
                and emb_val == EMBEDDING_SCHEMA_VERSION
                and _has_compatible_spec_embeddings_schema(conn)
            ):
                return True
    return False


def _apply_cache_schema_ddl(conn: sqlite3.Connection) -> None:
    """Initialize or migrate ``conn`` to ``SCHEMA_VERSION`` atomically (caller holds advisory lock when file-backed)."""
    if _is_schema_current(conn):
        return
    managed_set = set(_MANAGED_TABLES)
    with _immediate_write_transaction(conn):
        existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
        user_tables = {t for t in existing_tables if not t.startswith(("sqlite_", "specs_fts_", "file_tokens_fts_"))}
        has_metadata = "metadata" in existing_tables
        stored_version = _read_metadata_value_safe(conn, "schema_version") if has_metadata else None
        stored_emb_ver = _read_metadata_value_safe(conn, _EMBEDDING_SCHEMA_VERSION_KEY) if has_metadata else None
        has_spec_embeddings = "spec_embeddings" in existing_tables
        spec_embeddings_compatible = has_spec_embeddings and _has_compatible_spec_embeddings_schema(conn)

        # Path 1: All 19 managed tables present on current SCHEMA_VERSION (atomic in-place version maintenance)
        if user_tables == managed_set and has_metadata and stored_version == SCHEMA_VERSION:
            if not has_active_entity_views(conn):
                for view_stmt in _ACTIVE_ENTITY_VIEW_STATEMENTS:
                    conn.execute(view_stmt)
            tbc_val = _read_metadata_value_safe(conn, "test_binding_cache_ver")
            csc_val = _read_metadata_value_safe(conn, "code_symbol_cache_ver")
            needs_tbc = tbc_val != _TEST_BINDING_CACHE_VERSION
            needs_csc = csc_val != _CODE_SYMBOL_CACHE_VERSION
            needs_emb = stored_emb_ver != EMBEDDING_SCHEMA_VERSION or not spec_embeddings_compatible
            if needs_tbc:
                conn.execute("DELETE FROM test_binding_cache;")
                conn.execute("UPDATE indexed_files SET mtime = -1.0, sha256 = '' WHERE doc_type = 'code/test';")
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES ('test_binding_cache_ver', ?);",
                    (_TEST_BINDING_CACHE_VERSION,),
                )
            if needs_csc:
                conn.execute("UPDATE indexed_files SET mtime = -1.0, sha256 = '' WHERE doc_type = 'code/source';")
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES ('code_symbol_cache_ver', ?);",
                    (_CODE_SYMBOL_CACHE_VERSION,),
                )
            if needs_emb:
                if (
                    stored_emb_ver is None
                    and spec_embeddings_compatible
                    and EMBEDDING_SCHEMA_VERSION == _INITIAL_EMBEDDING_SCHEMA_VERSION
                ):
                    # One-time non-destructive adoption on an existing current-SCHEMA_VERSION v1 database
                    conn.execute(
                        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
                        (_EMBEDDING_SCHEMA_VERSION_KEY, EMBEDDING_SCHEMA_VERSION),
                    )
                else:
                    conn.execute("DROP TABLE IF EXISTS spec_embeddings;")
                    conn.execute(_SPEC_EMBEDDINGS_DDL)
                    conn.execute(
                        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
                        (_EMBEDDING_SCHEMA_VERSION_KEY, EMBEDDING_SCHEMA_VERSION),
                    )
            return

        # Path 2: Fresh DB, SCHEMA_VERSION mismatch, extra unmanaged tables, or partial managed-table subset
        extra_tables = user_tables - managed_set
        full_rebuild = bool(user_tables) and (stored_version != SCHEMA_VERSION or bool(extra_tables))
        preserve_embeddings = spec_embeddings_compatible and stored_emb_ver == EMBEDDING_SCHEMA_VERSION

        if full_rebuild:
            existing_views = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'view';")}
            for view_name in sorted(existing_views | set(_MANAGED_VIEWS)):
                quoted_view = view_name.replace('"', '""')
                conn.execute(f'DROP VIEW IF EXISTS "{quoted_view}";')
            tables_to_drop = [
                t
                for t in (*_MANAGED_TABLES, *sorted(extra_tables))
                if not (preserve_embeddings and t == "spec_embeddings")
            ]
            for table in tables_to_drop:
                quoted = table.replace('"', '""')
                conn.execute(f'DROP TABLE IF EXISTS "{quoted}";')
        elif not preserve_embeddings and has_spec_embeddings:
            # Partial managed-table subset on current SCHEMA_VERSION: fail closed on unverified/mismatched embeddings
            conn.execute("DROP TABLE IF EXISTS spec_embeddings;")

        for stmt in _CACHE_SCHEMA_STATEMENTS:
            conn.execute(stmt)

        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', ?);",
            (SCHEMA_VERSION,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('test_binding_cache_ver', ?);",
            (_TEST_BINDING_CACHE_VERSION,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('code_symbol_cache_ver', ?);",
            (_CODE_SYMBOL_CACHE_VERSION,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
            (_EMBEDDING_SCHEMA_VERSION_KEY, EMBEDDING_SCHEMA_VERSION),
        )


def ensure_cache_schema(conn: sqlite3.Connection, db_path: Path | None = None) -> None:
    """Ensure ``conn`` has the canonical ``SCHEMA_VERSION`` tables, serializing DDL on ``index.db.lock``."""
    if _is_schema_current(conn):
        return
    resolved_db = db_path
    if resolved_db is None:
        db_list = conn.execute("PRAGMA database_list;").fetchall()
        main_file = str(db_list[0][2] or "") if db_list else ""
        if main_file and main_file != ":memory:":
            resolved_db = Path(main_file).resolve()
    if resolved_db is not None:
        with _advisory_db_lock(resolved_db, non_blocking=False, notify_wait=True):
            _apply_cache_schema_ddl(conn)
    else:
        _apply_cache_schema_ddl(conn)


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
                if not _is_schema_current(ro_conn):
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
    validated = validate_cache_db(db_path, containment_root=containment_root)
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
    """Single canonical SQLite open chokepoint enforcing containment, sidecar checks, RO fallback, and temp opens.

    All SQLite connections opened by runtime modules MUST route through this graph storage chokepoint (``INV-SQLITE-CONNECT-CHOKEPOINT``):
    - Containment and symlink/sidecar validation execute BEFORE ``.resolve()``, ``mkdir()``, or ``sqlite3.connect()``.
    - ``read_only=True`` opens ``?mode=ro`` (with ``immutable=1`` fallback for WAL DBs on read-only mounts) and sets
      ``PRAGMA query_only = ON``.
    - ``allow_temp_destination=True`` opens a validated temporary backup destination (e.g. Git snapshot cache seeding)
      directly without WAL/DDL setup.
    - Read-write mode configures WAL, runs file-locked DDL, recovers corrupt caches, and falls back to read-only URI
      mode when ``allow_readonly_fallback=True`` on read-only mounts.
    """
    if read_only and allow_temp_destination:
        raise ValueError("Cannot combine read_only=True with allow_temp_destination=True.")

    validated = validate_cache_db(db, containment_root=containment_root)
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
                if check_schema and not _is_schema_current(conn):
                    conn.close()
                    raise sqlite3.OperationalError(f"SQLite cache schema is not initialized at {db_path}")
                return conn
            if not is_memory:
                jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
                if not jm_row or str(jm_row[0]).lower() != "wal":
                    with _advisory_db_lock(db_path, non_blocking=False, notify_wait=True):
                        jm_recheck = conn.execute("PRAGMA journal_mode;").fetchone()
                        if not jm_recheck or str(jm_recheck[0]).lower() != "wal":
                            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute("PRAGMA synchronous = NORMAL;")
            conn.execute("PRAGMA foreign_keys = ON;")
            ensure_cache_schema(conn, db_path=None if is_memory else db_path)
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
                with _advisory_db_lock(db_path, non_blocking=True) as acquired:
                    if acquired:
                        _unlink_cache_files(db_path)
                        continue
                deadline = time.monotonic() + min(max(sqlite_timeout, 0.05), 0.5)
                released = False
                while time.monotonic() < deadline:
                    time.sleep(0.025)
                    with _advisory_db_lock(db_path, non_blocking=True) as acquired_retry:
                        if acquired_retry:
                            released = True
                            break
                if released:
                    continue
                raise
            if not is_memory and "schema" in err_msg and attempt < 2:
                with _advisory_db_lock(db_path, non_blocking=False, notify_wait=True):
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
    return open_validated_cache_connection(
        db_path,
        containment_root=containment_root,
        read_only=False,
        allow_ddl=allow_ddl,
        allow_readonly_fallback=True,
        require_current_schema=True,
        sqlite_timeout=sqlite_timeout,
    )


def clone_spec_document(doc: SpecDocument, file_path: Path | None = None) -> SpecDocument:
    """Return a defensive copy of ``doc`` with isolated frontmatter dict and error list."""
    from eidos.core.spec.models import SpecDocument as _SpecDocument

    cloned = _SpecDocument(
        file_path=file_path if file_path is not None else doc.file_path,
        frontmatter=copy.deepcopy(doc.frontmatter),
        body=doc.body,
        doc_type=doc.doc_type,
        doc_id=doc.doc_id,
        schema_ref=doc.schema_ref,
        title=doc.title,
        errors=list(doc.errors),
        _model=None,
    )
    return cloned


def _reconstruct_spec_doc_from_json(file_path: Path, raw_doc_json: str) -> SpecDocument | None:
    """Reconstruct a base SpecDocument (with parse-only errors) from a serialized spec_validation_cache payload."""
    from eidos.core.spec.models import SpecDocument as _SpecDocument

    with contextlib.suppress(ValueError, TypeError, KeyError):
        doc_data = orjson.loads(raw_doc_json)
        if not isinstance(doc_data, dict):
            return None
        parse_errs = list(doc_data.get("parse_errors", []))
        doc = _SpecDocument(
            file_path=file_path,
            frontmatter=doc_data.get("frontmatter") or {},
            body=doc_data.get("body") or "",
            doc_type=doc_data.get("doc_type") or "unknown",
            doc_id=doc_data.get("doc_id") or "unknown",
            schema_ref=doc_data.get("schema_ref"),
            title=doc_data.get("title"),
            errors=parse_errs,
        )
        _ = doc.model
        return doc
    return None


def get_cached_spec_document(
    file_path: Path,
    *,
    mtime_ns: int | None = None,
    st_size: int | None = None,
    sha256: str | None = None,
    raw_bytes: bytes | None = None,
    cached_row: sqlite3.Row | dict[str, Any] | None = None,
) -> tuple[SpecDocument | None, str, int]:
    """Return ``(SpecDocument, sha256, mtime_ns)`` using unified in-memory and SQLite spec_validation_cache state."""
    from eidos.core.spec.parser import SpecDocument, _parse_spec_content, is_root_system_spec_file
    from eidos.core.workspace.project_paths import _safe_resolve_or_none

    res_fp = _safe_resolve_or_none(file_path)
    if res_fp is None:
        return None, "", 0
    try:
        if mtime_ns is None or st_size is None:
            st = file_path.stat()
            mtime_ns = st.st_mtime_ns
            st_size = st.st_size
    except (OSError, ValueError):
        return None, "", 0

    mem_hit = _PARSED_SPEC_MEM_CACHE.get(res_fp)
    if raw_bytes is None and sha256 is None:
        if mem_hit is not None and mem_hit[0] == mtime_ns and mem_hit[1] == st_size:
            return clone_spec_document(mem_hit[3], file_path), mem_hit[2], mtime_ns
        if cached_row is not None and cached_row["mtime_ns"] == mtime_ns:
            raw_json = cached_row["doc_json"]
            with contextlib.suppress(ValueError, TypeError, KeyError):
                row_meta = orjson.loads(raw_json)
                if isinstance(row_meta, dict) and row_meta.get("st_size") == st_size:
                    reconstructed = _reconstruct_spec_doc_from_json(res_fp, raw_json)
                    if reconstructed is not None:
                        row_sha = str(cached_row["sha256"])
                        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, row_sha, reconstructed)
                        return clone_spec_document(reconstructed, file_path), row_sha, mtime_ns

    if st_size == 0 and not raw_bytes:
        empty_sha = hashlib.sha256(b"").hexdigest()
        is_root_system = is_root_system_spec_file(file_path)
        empty_doc = (
            SpecDocument(
                file_path=file_path,
                frontmatter={},
                body="",
                doc_type="product/system",
                doc_id="SYS-UNINITIALIZED",
            )
            if is_root_system
            else SpecDocument(
                file_path=file_path,
                frontmatter={},
                body="",
                doc_type="unknown",
                doc_id=file_path.stem,
                errors=["Missing YAML frontmatter block (delimited by '---')"],
            )
        )
        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, 0, empty_sha, clone_spec_document(empty_doc, res_fp))
        return empty_doc, empty_sha, mtime_ns

    if raw_bytes is None:
        try:
            raw_bytes = file_path.read_bytes()
        except OSError:
            return None, "", 0
    if not sha256:
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if mem_hit is not None and mem_hit[2] == sha256:
        _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, mem_hit[3])
        return clone_spec_document(mem_hit[3], file_path), sha256, mtime_ns

    if cached_row is not None and cached_row["sha256"] == sha256:
        reconstructed = _reconstruct_spec_doc_from_json(res_fp, cached_row["doc_json"])
        if reconstructed is not None:
            _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, reconstructed)
            return clone_spec_document(reconstructed, file_path), sha256, mtime_ns

    content = raw_bytes.decode("utf-8", errors="replace")
    doc = _parse_spec_content(file_path, content)
    _PARSED_SPEC_MEM_CACHE[res_fp] = (mtime_ns, st_size, sha256, clone_spec_document(doc, res_fp))
    return doc, sha256, mtime_ns


@contextlib.contextmanager
def _opportunistic_cache_read(db_path: Path | None) -> Generator[sqlite3.Connection | None, None, None]:
    """Open a non-blocking read-only SQLite cache connection, or yield ``None`` if ``:memory:``, missing, or contended."""
    if _is_memory_db_path(db_path):
        yield None
        return
    assert db_path is not None
    yielded = False
    try:
        with contextlib.closing(open_cache_connection(db_path, allow_ddl=False, sqlite_timeout=0.5)) as conn:
            yielded = True
            yield conn
    except (OSError, sqlite3.Error):
        if not yielded:
            yield None


@contextlib.contextmanager
def _opportunistic_cache_write(db_path: Path | None) -> Generator[sqlite3.Connection | None, None, None]:
    """Acquire non-blocking advisory DB lock and open an immediate write transaction, or yield ``None``."""
    if _is_memory_db_path(db_path):
        yield None
        return
    assert db_path is not None
    yielded = False
    try:
        with _advisory_db_lock(db_path, non_blocking=True) as acquired:
            if not acquired:
                yielded = True
                yield None
                return
            with (
                contextlib.closing(open_cache_connection(db_path, sqlite_timeout=0.5)) as conn,
                _immediate_write_transaction(conn),
            ):
                yielded = True
                yield conn
    except (OSError, sqlite3.Error):
        if not yielded:
            yield None


def load_spec_validation_cache(db_path: Path) -> dict[str, sqlite3.Row]:
    """Load cached spec validation rows from ``db_path`` without blocking on DDL locks (falls back to live disk parsing)."""
    cached_rows: dict[str, sqlite3.Row] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT file_path, mtime_ns, sha256, schema_hash, doc_json FROM spec_validation_cache;"
            ):
                cached_rows[row["file_path"]] = row
    return cached_rows


def save_spec_validation_cache(
    db_path: Path,
    to_upsert: list[tuple[str, int, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``spec_validation_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM spec_validation_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO spec_validation_cache
                (file_path, mtime_ns, sha256, schema_hash, doc_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                to_upsert,
            )


def load_test_binding_cache(db_path: Path) -> dict[str, sqlite3.Row]:
    """Load cached test binding rows from ``db_path`` without blocking on DDL locks (falls back to live disk parsing)."""
    cached_rows: dict[str, sqlite3.Row] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT file_path, mtime_ns, sha256, functions_json, file_tokens_json FROM test_binding_cache;"
            ):
                cached_rows[row["file_path"]] = row
    return cached_rows


def save_test_binding_cache(
    db_path: Path,
    to_upsert: list[tuple[str, int, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``test_binding_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM test_binding_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO test_binding_cache
                (file_path, mtime_ns, sha256, functions_json, file_tokens_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                to_upsert,
            )
        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('test_binding_cache_ver', ?);",
            (_TEST_BINDING_CACHE_VERSION,),
        )


def load_public_surface_cache(
    db_path: Path,
    *,
    extractor_version: str | None = None,
) -> dict[str, tuple[int, int, str, str]]:
    """Load cached Public Surface AST symbol rows from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[int, int, str, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            if extractor_version is not None:
                cursor = conn.execute(
                    "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json "
                    "FROM public_surface_cache WHERE extractor_version = ?;",
                    (extractor_version,),
                )
            else:
                cursor = conn.execute(
                    "SELECT file_path, mtime_ns, st_size, extractor_version, payload_json FROM public_surface_cache;"
                )
            for row in cursor:
                cached_rows[str(row["file_path"])] = (
                    int(row["mtime_ns"]),
                    int(row["st_size"]),
                    str(row["extractor_version"]),
                    str(row["payload_json"]),
                )
    return cached_rows


def save_public_surface_cache(
    db_path: Path,
    to_upsert: list[tuple[str, int, int, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``public_surface_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM public_surface_cache WHERE file_path = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO public_surface_cache
                (file_path, mtime_ns, st_size, extractor_version, payload_json)
                VALUES (?, ?, ?, ?, ?);
                """,
                to_upsert,
            )


def load_memory_freshness_cache(
    db_path: Path,
) -> dict[str, tuple[str, str, str, str, str]]:
    """Load cached HEAD-keyed team memory freshness verdicts from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[str, str, str, str, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT memory_id, head_sha, mem_sha256, freshness, reason, checked_at FROM memory_freshness_cache;"
            ):
                cached_rows[str(row["memory_id"])] = (
                    str(row["head_sha"]),
                    str(row["mem_sha256"]),
                    str(row["freshness"]),
                    str(row["reason"]),
                    str(row["checked_at"]),
                )
    return cached_rows


def save_memory_freshness_cache(
    db_path: Path,
    to_upsert: list[tuple[str, str, str, str, str, str]],
    deleted_keys: list[str] | None = None,
) -> None:
    """Opportunistically upsert and prune ``memory_freshness_cache`` entries without blocking on contended locks."""
    if not to_upsert and not deleted_keys:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        if deleted_keys:
            conn.executemany(
                "DELETE FROM memory_freshness_cache WHERE memory_id = ?;",
                [(k,) for k in deleted_keys],
            )
        if to_upsert:
            conn.executemany(
                """
                INSERT OR REPLACE INTO memory_freshness_cache
                (memory_id, head_sha, mem_sha256, freshness, reason, checked_at)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                to_upsert,
            )


def load_mermaid_validation_cache(
    db_path: Path,
    engine_version: str,
) -> dict[str, tuple[bool, str]]:
    """Load cached Mermaid syntax validation verdicts from ``db_path`` without blocking on DDL locks."""
    cached_rows: dict[str, tuple[bool, str]] = {}
    with _opportunistic_cache_read(db_path) as conn:
        if conn is not None:
            for row in conn.execute(
                "SELECT diagram_sha256, is_valid, error_message FROM mermaid_validation_cache WHERE engine_version = ?;",
                (engine_version,),
            ):
                cached_rows[str(row["diagram_sha256"])] = (bool(row["is_valid"]), str(row["error_message"] or ""))
    return cached_rows


def save_mermaid_validation_cache(
    db_path: Path,
    rows: list[tuple[str, str, int, str]],
) -> None:
    """Opportunistically persist ``mermaid_validation_cache`` verdicts without blocking on contended locks."""
    if not rows:
        return
    with _opportunistic_cache_write(db_path) as conn:
        if conn is None:
            return
        conn.executemany(
            """
            INSERT OR REPLACE INTO mermaid_validation_cache
            (diagram_sha256, engine_version, is_valid, error_message)
            VALUES (?, ?, ?, ?);
            """,
            rows,
        )


EDGE_PROVENANCE_PRECEDENCE: dict[str, int] = {
    "git_cochange": 0,
    "inferred_ownership": 1,
    "ast_symbol": 2,
    "ast_http": 3,
    "ast_reference": 4,
    "ast_import": 5,
    "declared_spec": 6,
}

PROVENANCE_TO_CONFIDENCE: dict[str, str] = {
    "declared_spec": "observed",
    "ast_symbol": "observed",
    "fts_bm25": "observed",
    "ast_import": "derived",
    "ast_http": "derived",
    "ast_reference": "derived",
    "inferred_ownership": "inferred",
    "git_cochange": "inferred",
    "semantic_rrf": "inferred",
    "hybrid_rrf": "inferred",
}

CONFIDENCE_RANK: dict[str, int] = {
    "inferred": 1,
    "derived": 2,
    "observed": 3,
}

VALID_CONFIDENCE_LEVELS: tuple[str, ...] = ("inferred", "derived", "observed")

_PROVENANCE_RANK_SQL_EXPR = (
    "CASE {col} "
    + " ".join(
        f"WHEN '{prov}' THEN {rank}" for prov, rank in sorted(EDGE_PROVENANCE_PRECEDENCE.items(), key=lambda kv: -kv[1])
    )
    + " ELSE -1 END"
)

_UPSERT_EDGE_SQL = f"""
INSERT INTO edges (source_id, target_id, rel_type, provenance, evidence)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(source_id, target_id, rel_type) DO UPDATE SET
    evidence = CASE
        WHEN {_PROVENANCE_RANK_SQL_EXPR.format(col="excluded.provenance")} > {_PROVENANCE_RANK_SQL_EXPR.format(col="edges.provenance")}
            THEN CASE WHEN excluded.evidence != '' THEN excluded.evidence ELSE edges.evidence END
        WHEN edges.evidence = '' AND excluded.evidence != ''
            THEN excluded.evidence
        ELSE edges.evidence
    END,
    provenance = CASE
        WHEN {_PROVENANCE_RANK_SQL_EXPR.format(col="excluded.provenance")} > {_PROVENANCE_RANK_SQL_EXPR.format(col="edges.provenance")}
            THEN excluded.provenance
        ELSE edges.provenance
    END;
"""


def provenance_to_confidence(provenance: str) -> str:
    """Map a canonical provenance tag to its 3-tier epistemic certainty ('observed' | 'derived' | 'inferred')."""
    return PROVENANCE_TO_CONFIDENCE.get((provenance or "").strip().lower(), "observed")


def normalize_confidence_level(min_confidence: str | None) -> str:
    """Validate and normalize a confidence threshold ('inferred' | 'derived' | 'observed')."""
    clean = (min_confidence or "inferred").strip().lower()
    if clean not in CONFIDENCE_RANK:
        raise ValueError(
            f"Invalid min_confidence '{min_confidence}' (expected one of: {', '.join(VALID_CONFIDENCE_LEVELS)})."
        )
    return clean


def allowed_provenances_for_confidence(min_confidence: str | None) -> tuple[str, ...]:
    """Return edge provenance tags meeting or exceeding ``min_confidence``."""
    threshold = CONFIDENCE_RANK[normalize_confidence_level(min_confidence)]
    return tuple(
        prov
        for prov in (
            "declared_spec",
            "ast_symbol",
            "ast_import",
            "ast_reference",
            "ast_http",
            "inferred_ownership",
            "git_cochange",
        )
        if CONFIDENCE_RANK[PROVENANCE_TO_CONFIDENCE[prov]] >= threshold
    )


def upsert_edge(
    conn: sqlite3.Connection,
    source_id: str,
    target_id: str,
    rel_type: str,
    provenance: str = "declared_spec",
    evidence: str = "",
) -> None:
    """Insert or update an edge enforcing canonical provenance precedence."""
    conn.execute(_UPSERT_EDGE_SQL, (source_id, target_id, rel_type, provenance, evidence or ""))


NON_AST_SYMBOL_KINDS: frozenset[str] = frozenset(
    {
        "specification_file",
        "contract_path",
        "test_binding",
        "package_path",
        "owned_path",
        "source_path",
        "inferred_path",
    }
)


def build_spec_path_resolver(conn: sqlite3.Connection) -> Any:
    """Build a callable resolving relative .md paths (with or without 'eidos/' prefix) to canonical entity IDs."""
    import posixpath

    from eidos.core.workspace.project import normalize_rel_path

    path_to_id: dict[str, str] = {}
    for p_id, p_fp in conn.execute("SELECT id, file_path FROM entities WHERE type != 'invariant';").fetchall():
        if p_id and p_fp:
            clean_fp = normalize_rel_path(str(p_fp)).lower()
            if clean_fp:
                path_to_id[clean_fp] = str(p_id)
                if clean_fp.startswith("eidos/"):
                    path_to_id[clean_fp[6:]] = str(p_id)
                else:
                    path_to_id[f"eidos/{clean_fp}"] = str(p_id)

    def _resolve_ref(raw_val: Any, source_file_path: str | None = None) -> str:
        val = str(raw_val or "").strip()
        if not val:
            return ""
        raw_slash = val.replace("\\", "/")
        is_explicit_relative = raw_slash.startswith(("./", "../")) or ".." in raw_slash.split("/")
        norm = normalize_rel_path(val).lower()
        if source_file_path and ("/" in norm or norm.endswith(".md")):
            base_dir = posixpath.dirname(normalize_rel_path(str(source_file_path)).lower())
            joined = posixpath.normpath(posixpath.join(base_dir, norm)) if base_dir else posixpath.normpath(norm)
            if joined in path_to_id:
                return path_to_id[joined]
            if is_explicit_relative:
                return val
        if norm in path_to_id:
            return path_to_id[norm]
        rel_tail = norm
        while rel_tail.startswith("../"):
            rel_tail = rel_tail[3:]
        if rel_tail and ("/" in rel_tail or rel_tail.endswith(".md")):
            matched_ids = {
                cand_id
                for cand_path, cand_id in path_to_id.items()
                if cand_path == rel_tail or cand_path.endswith(f"/{rel_tail}")
            }
            if len(matched_ids) == 1:
                return next(iter(matched_ids))
        return val

    return _resolve_ref


def resolve_symbol_locations_in_db(
    conn: sqlite3.Connection,
    entity_id: str,
    kind: str,
    symbol: str,
) -> list[dict[str, Any]]:
    """Resolve persisted source coordinates (one entry per definition) for an AST symbol mapping."""
    cursor = conn.cursor()
    if kind in ("method", "constant", "property", "enum_case") and "." in symbol:
        parent, name = symbol.rsplit(".", 1)
        cursor.execute(
            """
            SELECT file_path, line_start, line_end, signature, parent_symbol FROM code_symbols
            WHERE entity_id = ? AND kind = ? AND parent_symbol = ? AND symbol = ?
            ORDER BY file_path, line_start;
            """,
            (entity_id, kind, parent, name),
        )
    elif "::" in symbol:
        parent, name = symbol.rsplit("::", 1)
        cursor.execute(
            """
            SELECT file_path, line_start, line_end, signature, parent_symbol FROM code_symbols
            WHERE entity_id = ? AND kind = ?
              AND ((parent_symbol = ? AND symbol = ?) OR (parent_symbol = '' AND symbol = ?))
            ORDER BY file_path, line_start;
            """,
            (entity_id, kind, parent, name, symbol),
        )
    else:
        cursor.execute(
            """
            SELECT file_path, line_start, line_end, signature, parent_symbol FROM code_symbols
            WHERE entity_id = ? AND kind = ? AND symbol = ?
            ORDER BY file_path, line_start;
            """,
            (entity_id, kind, symbol),
        )
    return [
        {
            "file": row["file_path"],
            "line_start": row["line_start"],
            "line_end": row["line_end"],
            "signature": row["signature"],
            "parent_symbol": row["parent_symbol"] or None,
        }
        for row in cursor.fetchall()
    ]
