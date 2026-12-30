"""Advisory SQLite cache locking, containment validation, and transaction primitives (CMP-GRAPH-STORAGE).

Layer 0 leaf module (zero sibling or workspace imports, zero ``sqlite3.connect`` calls):
- Monkeypatch-safe facade hook resolution (``_resolve_storage_facade``).
- Simple repository-root containment and direct symlink/junction/loop validation (``ValidatedCacheDb``, ``validate_cache_db``).
- Re-entrant per-thread/process + OS advisory locking (``_advisory_db_lock``, ``fcntl.flock`` on POSIX, ``msvcrt.LK_NBLCK`` retry on Windows).
- Backing DB/repo-root resolution and ``BEGIN IMMEDIATE`` / nested ``SAVEPOINT`` transaction management.
"""

from __future__ import annotations

import contextlib
import errno
import os
import sqlite3
import stat
import sys
import threading
import time
import uuid
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar, cast

_T = TypeVar("_T")

_FACADE_DEFAULTS: dict[str, Any] = {}


def _resolve_storage_facade(name: str, local_val: _T) -> _T:
    """Resolve ``name`` honoring monkeypatches applied to ``eidos.core.index.graph.storage``."""
    facade = sys.modules.get("eidos.core.index.graph.storage")
    default_val = _FACADE_DEFAULTS.get(name, local_val)
    if facade is not None:
        facade_val = getattr(facade, name, default_val)
        if facade_val is not default_val:
            return cast(_T, facade_val)
    return local_val


_PROCESS_DB_LOCKS_GUARD = threading.Lock()
_PROCESS_DB_LOCKS: dict[Path, threading.RLock] = {}
_HELD_DB_LOCKS = threading.local()
_WIN_DB_LOCK_OFFSET = 4096
_READONLY_ERRNOS: frozenset[int] = frozenset({errno.EACCES, errno.EROFS, errno.EPERM})


def _is_memory_db_path(db_path: Path | None) -> bool:
    """Return True when ``db_path`` is ``None`` or designates an in-memory SQLite database."""
    return db_path is None or str(db_path) == ":memory:" or Path(db_path).name == ":memory:"


def _is_readonly_os_error(exc: OSError) -> bool:
    """Return True when ``exc`` indicates a read-only filesystem or lack of write permission."""
    return isinstance(exc, PermissionError) or exc.errno in _READONLY_ERRNOS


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


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True if ``path`` is a symbolic link or Windows NTFS directory junction."""
    with contextlib.suppress(OSError, ValueError):
        if path.is_symlink():
            return True
    is_junc = getattr(os.path, "isjunction", None)
    if is_junc is not None:
        with contextlib.suppress(OSError, ValueError):
            if is_junc(path):
                return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None:  # pragma: no cover
        with contextlib.suppress(OSError, ValueError):
            if getattr(os.lstat(path), "st_reparse_tag", 0) == mount_tag:
                return True
    return False


def _has_symlink_loop(path: Path) -> bool:
    """Return True if ``path`` (or an ancestor) hits an ``ELOOP`` symlink cycle across Python 3.11-3.15."""
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921
    except ValueError:
        return False
    return False


@dataclass(frozen=True)
class ValidatedCacheDb:
    """Immutable capability token representing a containment- and symlink-validated SQLite cache path."""

    raw_path: Path
    resolved_path: Path
    containment_root: Path | None = None

    @property
    def is_memory(self) -> bool:
        """Return True when this capability token represents an in-memory SQLite database."""
        return _is_memory_db_path(self.resolved_path)


def _find_nearest_git_root_local(path: Path) -> Path | None:
    """Return the nearest non-symlink/junction ancestor directory containing a ``.git`` marker."""
    for anc in path.parents:
        if _is_symlink_or_junction(anc):
            continue
        with contextlib.suppress(OSError, ValueError):
            if (anc / ".git").exists():
                return anc
    return None


def _check_dotdot_popped_symlinks(uncollapsed: Path, orig_db: Path | ValidatedCacheDb) -> None:
    """Reject any symlink/junction segment that would be erased by a following ``..`` segment."""
    if ".." not in uncollapsed.parts:
        return
    anchor = uncollapsed.anchor
    cur = Path(anchor) if anchor else Path(".")
    for part in uncollapsed.parts[1 if anchor else 0 :]:
        if part in ("", "."):
            continue
        if part == "..":
            if _is_symlink_or_junction(cur):
                raise ValueError(
                    f"SQLite cache path '{orig_db}' traverses a symbolic link ('{cur}') before '..'; "
                    "refusing to operate through symlink."
                )
            cur = cur.parent
            continue
        cur = cur / part


def _check_segments_below_root(
    base_root: Path,
    uncollapsed: Path,
    norm_path: Path,
    orig_db: Path | ValidatedCacheDb,
) -> None:
    """Walk uncollapsed and normalized segments strictly below ``base_root``, rejecting any symlink or junction."""
    base_res: Path | None = None
    with contextlib.suppress(OSError, ValueError):
        if base_root.exists():
            base_res = base_root.resolve()
    anchor = uncollapsed.anchor
    scan = Path(anchor) if anchor else Path(".")
    entered = False
    depth = 0
    for part in uncollapsed.parts[1 if anchor else 0 :]:
        if part in ("", "."):
            continue
        if part == "..":
            if entered:
                if _is_symlink_or_junction(scan):
                    raise ValueError(
                        f"SQLite cache path '{orig_db}' traverses a symbolic link ('{scan}'); "
                        "refusing to operate through symlink."
                    )
                if depth == 0:
                    entered = False
                else:
                    depth -= 1
            scan = scan.parent
            continue
        scan = scan / part
        if entered:
            depth += 1
            if _is_symlink_or_junction(scan):
                raise ValueError(
                    f"SQLite cache path '{orig_db}' traverses a symbolic link ('{scan}'); "
                    "refusing to operate through symlink."
                )
        elif scan == base_root:
            entered = True
            depth = 0
        elif base_res is not None and not _is_symlink_or_junction(scan):
            with contextlib.suppress(OSError, ValueError):
                if scan.exists() and scan.resolve() == base_res:
                    entered = True
                    depth = 0

    if norm_path.is_relative_to(base_root):
        cur = base_root
        for part in norm_path.relative_to(base_root).parts:
            cur = cur / part
            if _is_symlink_or_junction(cur):
                raise ValueError(
                    f"SQLite cache path '{orig_db}' traverses a symbolic link ('{cur}'); "
                    "refusing to operate through symlink."
                )


def validate_cache_db(
    db_path: Path | ValidatedCacheDb,
    *,
    containment_root: Path | None = None,
) -> ValidatedCacheDb:
    """Validate ``db_path`` and its cache directory against symlinks, loops, and containment escapes before resolving."""
    if isinstance(db_path, ValidatedCacheDb):
        if db_path.is_memory:
            return db_path
        eff_root = containment_root if containment_root is not None else db_path.containment_root
        recheck_path = db_path.raw_path if db_path.raw_path.is_absolute() else db_path.resolved_path
        return validate_cache_db(recheck_path, containment_root=eff_root)

    if "\x00" in str(db_path):
        raise ValueError(f"SQLite cache path '{db_path}' contains a NUL byte; refusing invalid path.")

    raw_db = Path(db_path)
    if _is_memory_db_path(raw_db):
        return ValidatedCacheDb(raw_path=Path(":memory:"), resolved_path=Path(":memory:"), containment_root=None)

    uncollapsed = raw_db if raw_db.is_absolute() else (Path.cwd() / raw_db)
    norm_db = Path(os.path.normpath(str(uncollapsed)))

    for cand in (raw_db, uncollapsed, norm_db):
        if _is_symlink_or_junction(cand):
            raise ValueError(f"SQLite cache path '{db_path}' is a symbolic link; refusing to operate through symlink.")
        if _is_symlink_or_junction(cand.parent):
            raise ValueError(
                f"SQLite cache directory '{cand.parent}' is a symbolic link; refusing to operate through symlink."
            )
        if cand.parent.name == ".cache" and _is_symlink_or_junction(cand.parent.parent):
            raise ValueError(
                f"SQLite cache parent directory '{cand.parent.parent}' is a symbolic link; "
                "refusing to operate through symlink."
            )

    if _has_symlink_loop(uncollapsed) or _has_symlink_loop(uncollapsed.parent):
        raise ValueError(
            f"SQLite cache path '{db_path}' contains a symbolic link loop; refusing to operate through symlink."
        )

    _check_dotdot_popped_symlinks(uncollapsed, db_path)

    resolved_root: Path | None = None
    enforced_git_root: Path | None = None
    if containment_root is not None:
        if "\x00" in str(containment_root):
            raise ValueError(f"Containment root '{containment_root}' contains a NUL byte; refusing invalid path.")
        raw_root = Path(containment_root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        norm_root = Path(os.path.normpath(str(anchored_root)))
        if any(_is_symlink_or_junction(c) for c in (raw_root, anchored_root, norm_root)):
            raise ValueError(
                f"Containment root '{containment_root}' is a symbolic link; refusing to operate through symlink."
            )
        if _has_symlink_loop(anchored_root):
            raise ValueError(
                f"Containment root '{containment_root}' contains a symbolic link loop; "
                "refusing to operate through symlink."
            )
        _check_dotdot_popped_symlinks(anchored_root, containment_root)
        root_git = _find_nearest_git_root_local(norm_root)
        if root_git is not None and norm_root != root_git:
            _check_segments_below_root(root_git, anchored_root, norm_root, containment_root)
        _check_segments_below_root(norm_root, uncollapsed, norm_db, db_path)
        resolved_root = anchored_root.resolve()
    else:
        enforced_git_root = _find_nearest_git_root_local(norm_db)
        if enforced_git_root is not None:
            _check_segments_below_root(enforced_git_root, uncollapsed, norm_db, db_path)

    resolved_db = uncollapsed.resolve()
    if resolved_root is not None and not resolved_db.is_relative_to(resolved_root):
        raise ValueError(
            f"SQLite cache path '{db_path}' escapes containment root '{containment_root}' "
            "(resolves outside root via traversal or symbolic link)."
        )
    if enforced_git_root is not None and not resolved_db.is_relative_to(enforced_git_root.resolve()):
        raise ValueError(
            f"SQLite cache path '{db_path}' escapes repository root '{enforced_git_root}' "
            "(resolves outside root via traversal or symbolic link)."
        )

    return ValidatedCacheDb(raw_path=raw_db, resolved_path=resolved_db, containment_root=resolved_root)


def _validate_cache_db_path(
    db_path: Path | ValidatedCacheDb,
    *,
    containment_root: Path | None = None,
) -> Path:
    """Reject symlinks/junctions/loops and containment escapes on ``db_path``; return resolved Path."""
    validate_fn = _resolve_storage_facade("validate_cache_db", validate_cache_db)
    return validate_fn(db_path, containment_root=containment_root).resolved_path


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
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
        except OSError as exc:
            if non_blocking and _is_readonly_os_error(exc):
                proc_lock.release()
                proc_held = False
                yield False
                return
            raise
        acquire_lock = _resolve_storage_facade("_acquire_os_file_lock", _acquire_os_file_lock)
        release_lock = _resolve_storage_facade("_release_os_file_lock", _release_os_file_lock)
        os_locked = acquire_lock(fd, blocking=False)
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
            os_locked = acquire_lock(fd, blocking=True)
        _write_lock_holder(fd)
        held[lock_path] = 1
        yield True
    finally:
        if os_locked:
            held.pop(lock_path, None)
        if os_locked and fd >= 0:
            release_lock(fd)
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


_FACADE_DEFAULTS.update(
    {
        "_acquire_os_file_lock": _acquire_os_file_lock,
        "_advisory_db_lock": _advisory_db_lock,
        "_immediate_write_transaction": _immediate_write_transaction,
        "_release_os_file_lock": _release_os_file_lock,
        "validate_cache_db": validate_cache_db,
    }
)
