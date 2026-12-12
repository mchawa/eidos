"""Semantic embedding synchronization, locking, and detached background worker lifecycle (CMP-SEMANTIC-EMBEDDING-ENGINE).

Extracted internal pipeline stage from ``eidos.core.index.semantic`` under
``DEC-ARCH-MODULAR-COMPONENT-COHESION``:
- Index completeness and status telemetry (``is_semantic_index_complete``, ``get_semantic_index_status``).
- Cross-platform semantic sync worker lockfile and stderr log management.
- Content-addressed length-sorted batch sync (``sync_spec_embeddings``) and query-time catch-up worker spawning.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import (
    _acquire_os_file_lock,
    _clear_lock_payload,
    _release_os_file_lock,
    _write_lock_payload,
    is_conn_read_only,
)
from eidos.core.index.semantic.model import (
    _CUSTOM_ENCODE_FNS,
    HARRIER_DOC_MAX_LENGTH,
    HARRIER_EMBEDDING_DIM,
    HARRIER_MAX_BATCH_TOKENS,
    HARRIER_MODEL_ID,
    HYBRID_RRF_K0,
    HYBRID_RRF_TAU_MIN,
    HYBRID_RRF_W_LEX,
    HYBRID_RRF_W_SEM,
    SemanticEmbeddingEngine,
    _detect_installed_variant,
    format_spec_embedding_document,
    get_semantic_engine,
    is_semantic_runtime_available,
    resolve_semantic_model_dir,
)

_logger = logging.getLogger(__name__)

SEMANTIC_SYNC_COMPLETE_KEY = "semantic_sync_complete"
SEMANTIC_SYNC_LOG_NAME = "semantic_sync.log"
_SEMANTIC_MAX_INCREMENTAL_GAP = 10
_SEMANTIC_MIN_COMPLETE_RATIO = 0.85
_WIN_SEMANTIC_LOCK_OFFSET = 4096
_WIN_HANDOFF_PREFIX = "handoff"
_WIN_HANDOFF_GRACE_SECONDS = 30.0
_is_conn_read_only = is_conn_read_only


class _nullcontext:
    def __init__(self, obj: Any) -> None:
        self.obj = obj

    def __enter__(self) -> Any:
        return self.obj

    def __exit__(self, *_: Any) -> None:
        return None


def _get_semantic_worker_log_path(eidos_dir: Path) -> Path:
    """Return the path to the per-run detached semantic worker stderr log (``eidos/.cache/semantic_sync.log``)."""
    return Path(eidos_dir).resolve() / ".cache" / SEMANTIC_SYNC_LOG_NAME


def _clear_semantic_worker_log(eidos_dir: Path, *, truncate_stderr: bool = False) -> None:
    """Clear ``eidos/.cache/semantic_sync.log`` after a successful semantic sync."""
    log_path = _get_semantic_worker_log_path(eidos_dir)
    if truncate_stderr:
        import sys

        with contextlib.suppress(OSError, ValueError, AttributeError):
            sys.stderr.flush()
            stderr_fd = sys.stderr.fileno()
            if log_path.is_file() and os.path.samestat(os.fstat(stderr_fd), log_path.stat()):
                os.ftruncate(stderr_fd, 0)
                os.lseek(stderr_fd, 0, os.SEEK_SET)
                if os.name == "nt":  # pragma: no cover
                    # On Windows, redirect fd 2 to NUL before unlinking so WinError 32 does not retain a 0-byte log.
                    devnull_fd = os.open(os.devnull, os.O_WRONLY)
                    try:
                        os.dup2(devnull_fd, stderr_fd)
                    finally:
                        os.close(devnull_fd)
    with contextlib.suppress(OSError):
        log_path.unlink(missing_ok=True)


def _read_last_semantic_worker_error(
    eidos_dir: Path,
    *,
    sync_in_progress: bool | None = None,
    _is_locked_fn: Callable[[Path], bool] | None = None,
) -> str | None:
    """Return a concise single-line summary of the last detached worker stderr failure, or ``None`` if clean/running."""
    resolved = Path(eidos_dir).resolve()
    if sync_in_progress is None:
        sync_in_progress = (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved)
    if sync_in_progress:
        return None
    log_path = _get_semantic_worker_log_path(resolved)
    if not log_path.is_file() or log_path.is_symlink():
        return None
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            if size <= 0:
                return None
            fh.seek(max(0, size - 8192))
            raw = fh.read()
    except OSError:
        return None
    lines = [ln.strip() for ln in raw.decode("utf-8", errors="replace").splitlines() if ln.strip()]
    if not lines:
        return None
    summary = lines[-1]
    return summary if len(summary) <= 240 else f"{summary[:237]}..."


def is_semantic_index_complete(conn: sqlite3.Connection | None) -> bool:
    """Return True iff ``spec_embeddings`` reflects a completed semantic sync rather than an interrupted partial run."""
    if conn is None:
        return False
    try:
        emb_row = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
        if not emb_row or int(emb_row[0]) <= 0:
            return False

        marker_row = conn.execute(
            "SELECT value FROM metadata WHERE key = ?;",
            (SEMANTIC_SYNC_COMPLETE_KEY,),
        ).fetchone()
        marker = str(marker_row[0]).strip() if marker_row and marker_row[0] is not None else None
        if marker == "0":
            return False

        total_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """
        ).fetchone()
        total_embeddable = int(total_row[0]) if total_row else 0
        if total_embeddable <= 0:
            return False

        covered_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM spec_embeddings s
            JOIN entities e ON e.id = s.entity_id
            JOIN specs_fts f ON f.entity_id = s.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """
        ).fetchone()
        covered_count = int(covered_row[0]) if covered_row else 0
        if covered_count <= 0:
            return False

        missing = max(0, total_embeddable - covered_count)
        if missing == 0:
            return True
        if missing > _SEMANTIC_MAX_INCREMENTAL_GAP:
            return False
        if marker == "1":
            return True
        return total_embeddable >= 10 and (covered_count / total_embeddable) >= _SEMANTIC_MIN_COMPLETE_RATIO
    except sqlite3.Error:
        return False


def get_semantic_index_status(
    conn: sqlite3.Connection | None,
    eidos_dir: Path,
    *,
    _runtime_available_fn: Callable[[], dict[str, bool]] | None = None,
    _resolve_model_dir_fn: Callable[[Path], Path] | None = None,
    _is_locked_fn: Callable[[Path], bool] | None = None,
    _is_complete_fn: Callable[[sqlite3.Connection | None], bool] | None = None,
) -> dict[str, Any]:
    """Return read-only telemetry for the optional semantic embedding index (`eidos index semantic status` / `eidos index status`)."""
    resolved_eidos = Path(eidos_dir).resolve()
    runtime = (_runtime_available_fn or is_semantic_runtime_available)()
    runtime_available = bool(runtime.get("available"))

    enabled = True
    configured_variant: str | None = None
    try:
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=resolved_eidos)
        enabled = bool(cfg.context.semantic.enabled)
        configured_variant = str(cfg.context.semantic.variant or "").strip().lower() or None
    except (OSError, ValueError) as exc:
        _logger.debug("Unable to load semantic config for %s; defaulting to enabled: %s", resolved_eidos, exc)
        enabled = True
        configured_variant = str(os.environ.get("EIDOS_SEMANTIC_VARIANT") or "").strip().lower() or None

    model_dir = (_resolve_model_dir_fn or resolve_semantic_model_dir)(resolved_eidos)
    active_variant = _detect_installed_variant(model_dir, preferred_variant=configured_variant)
    tokenizer_ready = (model_dir / "tokenizer.json").is_file()
    model_ready = bool(active_variant and tokenizer_ready)

    sync_in_progress = (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved_eidos)
    last_sync_error = _read_last_semantic_worker_error(resolved_eidos, sync_in_progress=sync_in_progress)
    last_sync_error_log = str(_get_semantic_worker_log_path(resolved_eidos)) if last_sync_error else None

    embedded_count = 0
    total_sliceable = 0
    matching_fresh = 0
    if conn is not None:
        try:
            row = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
            embedded_count = int(row[0]) if row else 0
            spec_rows = _collect_embeddable_spec_records(conn)
            total_sliceable = len(spec_rows)
            existing_rows = {
                str(r[0]): (str(r[1]), str(r[2]))
                for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
            }
            for rec in spec_rows:
                if existing_rows.get(rec["entity_id"]) == (rec["content_sha256"], HARRIER_MODEL_ID):
                    matching_fresh += 1
        except sqlite3.Error:
            pass

    stale_or_missing = max(0, total_sliceable - matching_fresh)
    is_complete = (_is_complete_fn or is_semantic_index_complete)(conn)

    if not enabled:
        state = "disabled"
    elif not runtime_available:
        state = "not_installed"
    elif not model_ready:
        state = "not_provisioned"
    elif sync_in_progress:
        state = "syncing"
    elif embedded_count <= 0:
        state = "not_synced"
    elif not is_complete:
        state = "incomplete"
    elif stale_or_missing > 0:
        state = "stale"
    else:
        state = "ready"

    return {
        "state": state,
        "enabled": enabled,
        "sync_in_progress": sync_in_progress,
        "model_id": HARRIER_MODEL_ID,
        "embedding_dim": HARRIER_EMBEDDING_DIM,
        "model_dir": str(model_dir),
        "model_ready": model_ready,
        "active_variant": active_variant,
        "runtime": runtime,
        "runtime_available": runtime_available,
        "embedded_entities": embedded_count,
        "total_embeddable_entities": total_sliceable,
        "total_sliceable_entities": total_sliceable,
        "fresh_entities": matching_fresh,
        "fresh_embeddings": matching_fresh,
        "stale_or_missing_entities": stale_or_missing,
        "stale_or_missing_embeddings": stale_or_missing,
        "is_complete": is_complete,
        "last_sync_error": last_sync_error,
        "last_sync_error_log": last_sync_error_log,
        "hybrid_rrf": {
            "k0": HYBRID_RRF_K0,
            "w_lex": HYBRID_RRF_W_LEX,
            "w_sem": HYBRID_RRF_W_SEM,
            "tau_min": HYBRID_RRF_TAU_MIN,
        },
    }


def _try_acquire_semantic_worker_lock(lock_path: Path) -> int | None:
    """Atomically acquire ``semantic_sync.lock`` via non-blocking OS advisory lock before worker spawn."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    except OSError:
        return None
    if not _acquire_os_file_lock(fd, blocking=False, win_offset=_WIN_SEMANTIC_LOCK_OFFSET):
        with contextlib.suppress(OSError):
            os.close(fd)
        return None
    if os.name == "nt" and _is_windows_handoff_active(lock_path):  # pragma: no cover
        # Another freshly spawned Windows worker is still in the parent->child startup handoff window.
        _release_os_file_lock(fd, clear_payload=False, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        with contextlib.suppress(OSError):
            os.close(fd)
        return None
    if os.name != "nt":
        # Keep POSIX lockfile empty until the child worker writes its own PID; kernel flock already
        # enforces mutual exclusion across parent->child handoff without risking stale parent-PID poisoning.
        _clear_lock_payload(fd)
    return fd


def _is_pid_alive(pid: int) -> bool:
    """Return True iff ``pid`` (> 0) refers to a currently running OS process (POSIX and Windows-safe)."""
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover
        import ctypes

        # Never call os.kill(pid, 0) on Windows: signal 0 is CTRL_C_EVENT and can broadcast Ctrl+C to the console!
        process_query_limited = 0x1000
        still_active = 259
        error_access_denied = 5
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(process_query_limited, False, int(pid))
        if not handle:
            return int(ctypes.get_last_error()) == error_access_denied
        try:
            exit_code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return int(exit_code.value) == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError as exc:
        return exc.errno == errno.EPERM


def _is_lockfile_pid_alive(lock_path: Path) -> bool:
    """Return True if ``lock_path`` contains a live non-self PID."""
    try:
        pid_val = int(lock_path.read_text(encoding="utf-8").strip())
        if pid_val <= 0 or pid_val == os.getpid():
            return False
        return _is_pid_alive(pid_val)
    except (ValueError, OSError):
        return False


def _is_windows_handoff_active(lock_path: Path, *, now: float | None = None) -> bool:
    """Return True iff ``lock_path`` holds an unexpired Windows startup handoff marker for a live non-self PID."""
    try:
        parts = lock_path.read_text(encoding="utf-8").strip().split()
        if len(parts) != 3 or parts[0] != _WIN_HANDOFF_PREFIX:
            return False
        pid_val = int(parts[1])
        ts_val = float(parts[2])
    except (ValueError, OSError):
        return False
    if pid_val <= 0 or pid_val == os.getpid():
        return False
    current_time = time.time() if now is None else now
    if not (abs(current_time - ts_val) <= _WIN_HANDOFF_GRACE_SECONDS):
        return False
    return _is_pid_alive(pid_val)


def _release_semantic_worker_lock(fd: int, lock_path: Path) -> None:
    """Release ``semantic_sync.lock`` cleanly on failed worker startup without unlinking the shared lockfile."""
    _ = lock_path
    _release_os_file_lock(fd, clear_payload=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
    with contextlib.suppress(OSError):
        os.close(fd)


def _is_semantic_sync_locked_by_other(eidos_dir: Path) -> bool:
    """Return True if another live process or open descriptor currently holds ``eidos/.cache/semantic_sync.lock``."""
    lock_path = Path(eidos_dir).resolve() / ".cache" / "semantic_sync.lock"
    if not lock_path.is_file():
        return False
    if os.name != "nt":
        import fcntl

        probe_fd: int | None = None
        try:
            probe_fd = os.open(str(lock_path), os.O_RDONLY)
            fcntl.flock(probe_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        except OSError as exc:
            return exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
        finally:
            if probe_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(probe_fd)
    else:  # pragma: no cover
        probe_fd = None
        try:
            probe_fd = os.open(str(lock_path), os.O_RDWR)
            if not _acquire_os_file_lock(probe_fd, blocking=False, win_offset=_WIN_SEMANTIC_LOCK_OFFSET):
                return True
            _release_os_file_lock(probe_fd, clear_payload=False, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        except OSError:
            return False
        finally:
            if probe_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(probe_fd)
        return _is_windows_handoff_active(lock_path)


@contextlib.contextmanager
def _semantic_sync_lock(eidos_dir: Path) -> Generator[None, None, None]:
    """Serialize foreground and background Harrier ONNX encoding on ``eidos/.cache/semantic_sync.lock``."""
    lock_path = Path(eidos_dir).resolve() / ".cache" / "semantic_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    try:
        _acquire_os_file_lock(fd, blocking=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        locked = True
        _write_lock_payload(fd, f"{os.getpid()}\n".encode())
        yield
    finally:
        if locked:
            _release_os_file_lock(fd, clear_payload=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        with contextlib.suppress(OSError):
            os.close(fd)


def _collect_embeddable_spec_records(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Collect active living specification and invariant records (excluding ``delta/mutation`` and ``product/exploration``)."""
    from eidos.core.index.graph.fts_query import compound_identifier_subtokens

    rows = conn.execute(
        """
        SELECT f.entity_id, e.type, e.title, e.domain, e.file_path, f.jtbd_or_rule, f.body_text
        FROM specs_fts f
        JOIN entities e ON e.id = f.entity_id
        WHERE e.type NOT IN ('delta/mutation', 'product/exploration')
        ORDER BY f.entity_id;
        """
    ).fetchall()
    records: list[dict[str, str]] = []
    for row in rows:
        entity_id = str(row[0] or "")
        entity_type = str(row[1] or "")
        title = str(row[2] or "")
        domain = str(row[3] or "")
        jtbd_or_rule = str(row[5] or "")
        body_text = str(row[6] or "")
        spec_symbols = compound_identifier_subtokens(f"{title} {jtbd_or_rule} {body_text}").strip()
        doc_text = format_spec_embedding_document(
            entity_id=entity_id,
            entity_type=entity_type,
            title=title,
            domain=domain,
            jtbd_or_rule=jtbd_or_rule,
            body_text=body_text,
            spec_symbols=spec_symbols,
        )
        content_sha = hashlib.sha256(doc_text.encode("utf-8")).hexdigest()
        records.append(
            {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "doc_text": doc_text,
                "content_sha256": content_sha,
            }
        )
    return records


def _build_semantic_sync_batches(
    records: Sequence[dict[str, str]],
    batch_size: int = 8,
    max_batch_tokens: int = HARRIER_MAX_BATCH_TOKENS,
) -> list[list[dict[str, str]]]:
    """Sort records by ascending estimated token count and group under a bounded padded token budget.

    Uses a deterministic character-to-token estimate ``min(HARRIER_DOC_MAX_LENGTH, max(1, len(doc_text) // 4))``
    so length-sorted dynamic batching works identically in unit tests (custom ``encode_fn`` without
    ``tokenizer.json``) and production ONNX runs. Any document with ``>= 1024`` estimated tokens is
    encoded solo (``batch_size = 1``) so long specifications never multiply quadratic attention buffers
    across batch peers.
    """
    if not records:
        return []

    def _est_tokens(rec: dict[str, str]) -> int:
        return min(HARRIER_DOC_MAX_LENGTH, max(1, len(rec.get("doc_text", "")) // 4))

    sorted_records = sorted(records, key=lambda rec: (_est_tokens(rec), rec.get("entity_id", "")))
    max_items = min(max(1, int(batch_size)), 4)
    budget = max(1, int(max_batch_tokens))

    batches: list[list[dict[str, str]]] = []
    current_batch: list[dict[str, str]] = []
    for rec in sorted_records:
        tok = _est_tokens(rec)
        if tok >= 1024 or max_items == 1:
            if current_batch:
                batches.append(current_batch)
                current_batch = []
            batches.append([rec])
            continue
        new_len = len(current_batch) + 1
        if current_batch and (new_len > max_items or new_len * tok > budget):
            batches.append(current_batch)
            current_batch = [rec]
        else:
            current_batch.append(rec)
    if current_batch:
        batches.append(current_batch)
    return batches


def sync_spec_embeddings(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    force: bool = False,
    batch_size: int = 8,
    encode_fn: Callable[[list[str]], list[bytes]] | None = None,
    model_id: str = HARRIER_MODEL_ID,
    *,
    _holds_worker_lock: bool = False,
    _get_engine_fn: Callable[[Path], SemanticEmbeddingEngine | None] | None = None,
    _progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Synchronize ``spec_embeddings`` using spec-only ``content_sha256`` caching and length-sorted dynamic batching."""
    t0 = time.perf_counter()
    if encode_fn is None:
        engine = (_get_engine_fn or get_semantic_engine)(eidos_dir)
        if engine is None:
            raise RuntimeError(
                "Harrier ONNX runtime or model artifacts are not available. "
                "Install 'eidos-ai[semantic]' and run 'eidos index semantic setup'."
            )
        encode_fn = lambda texts: engine.encode_texts(texts, is_query=False)  # noqa: E731
        needs_sync_lock = not _holds_worker_lock
    else:
        _CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = encode_fn
        needs_sync_lock = False

    def _compute_pending() -> tuple[list[dict[str, str]], list[dict[str, str]], int]:
        recs = _collect_embeddable_spec_records(conn)
        existing_map: dict[str, tuple[str, str]] = {}
        if not force:
            for row in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall():
                existing_map[str(row[0])] = (str(row[1]), str(row[2]))
        pending: list[dict[str, str]] = []
        reused_cnt = 0
        for rec in recs:
            eid = rec["entity_id"]
            prev = existing_map.get(eid)
            if not force and prev is not None and prev[0] == rec["content_sha256"] and prev[1] == model_id:
                reused_cnt += 1
            else:
                pending.append(rec)
        return recs, pending, reused_cnt

    upserted = 0
    pruned = 0
    progress_cb = _progress_cb
    with contextlib.ExitStack() as lock_stack:
        if needs_sync_lock:
            lock_stack.enter_context(_semantic_sync_lock(eidos_dir))

        records, to_encode, reused = _compute_pending()
        total_to_encode = len(to_encode)
        if total_to_encode > 0:
            with conn:
                conn.execute(
                    "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, '0');",
                    (SEMANTIC_SYNC_COMPLETE_KEY,),
                )
        if progress_cb is not None and total_to_encode > 0:
            progress_cb({"phase": "sync_start", "total": total_to_encode})
        for batch in _build_semantic_sync_batches(to_encode, batch_size=batch_size):
            if progress_cb is not None and total_to_encode > 0:
                progress_cb(
                    {
                        "phase": "batch_start",
                        "total": total_to_encode,
                        "batch_ids": [item["entity_id"] for item in batch],
                    }
                )
            blobs = encode_fn([item["doc_text"] for item in batch])
            with conn:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding)
                    VALUES (?, ?, ?, ?);
                    """,
                    [
                        (item["entity_id"], item["content_sha256"], model_id, blob)
                        for item, blob in zip(batch, blobs, strict=True)
                    ],
                )
            upserted += len(batch)
            if progress_cb is not None and total_to_encode > 0:
                progress_cb(
                    {
                        "phase": "batch_done",
                        "total": total_to_encode,
                        "batch_size": len(batch),
                        "completed": upserted,
                    }
                )

        with conn:
            cur = conn.execute(
                """
                DELETE FROM spec_embeddings
                WHERE entity_id NOT IN (
                    SELECT id FROM entities WHERE type NOT IN ('delta/mutation', 'product/exploration')
                )
                   OR entity_id NOT IN (SELECT entity_id FROM specs_fts);
                """
            )
            pruned = max(0, cur.rowcount or 0)
            conn.execute(
                "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
                (SEMANTIC_SYNC_COMPLETE_KEY, "1" if len(records) > 0 else "0"),
            )

        if not _holds_worker_lock:
            _clear_semantic_worker_log(eidos_dir, truncate_stderr=False)

    duration_ms = (time.perf_counter() - t0) * 1000
    return {
        "model_id": model_id,
        "total_entities": len(records),
        "encoded_entities": upserted,
        "reused_entities": reused,
        "pruned_entities": pruned,
        "pruned_orphans": pruned,
        "duration_ms": round(duration_ms, 2),
    }


def _passes_detached_worker_preflight(
    conn: sqlite3.Connection,
    resolved_eidos: Path,
    *,
    _suppress_refresh: int = 0,
    _runtime_available_fn: Callable[[], dict[str, bool]] | None = None,
    _is_locked_fn: Callable[[Path], bool] | None = None,
) -> bool:
    """Shared O(1) preflight gate before spawning a detached background semantic sync worker."""
    if _suppress_refresh > 0 or "PYTEST_CURRENT_TEST" in os.environ:
        return False
    if not (_runtime_available_fn or is_semantic_runtime_available)()["available"]:
        return False
    if (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved_eidos):
        return False
    return conn.execute("SELECT 1 FROM spec_embeddings LIMIT 1;").fetchone() is not None


def _maybe_trigger_semantic_catchup_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    *,
    _skip_staleness_check: bool = False,
    _preflight_fn: Callable[[sqlite3.Connection, Path], bool] | None = None,
    _spawn_fn: Callable[..., None] | None = None,
) -> None:
    """Trigger a non-blocking background semantic sync when a populated index is incomplete or >max_stale behind."""
    if eidos_dir is None:
        return
    try:
        if _is_conn_read_only(conn):
            return
        resolved_eidos = Path(eidos_dir).resolve()
        if _CUSTOM_ENCODE_FNS.get(str(resolved_eidos)) is not None:
            return
        if not (_preflight_fn or _passes_detached_worker_preflight)(conn, resolved_eidos):
            return
        from eidos.core.index.graph.storage import _resolve_conn_db_path

        db_path = _resolve_conn_db_path(conn)
        if db_path is None:
            return
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=resolved_eidos)
        if not cfg.context.semantic.enabled:
            return
        (_spawn_fn or _spawn_detached_semantic_worker)(
            conn,
            resolved_eidos,
            db_path,
            _skip_staleness_check=_skip_staleness_check,
            _preflight_checked=True,
        )
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        _logger.warning("Failed to trigger background semantic catch-up: %s", exc)
        return


def _refresh_stale_embeddings_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    max_stale: int = _SEMANTIC_MAX_INCREMENTAL_GAP,
    *,
    _is_locked_fn: Callable[[Path], bool] | None = None,
    _get_engine_fn: Callable[[Path], SemanticEmbeddingEngine | None] | None = None,
    _sync_fn: Callable[..., dict[str, Any]] | None = None,
    _catchup_fn: Callable[..., None] | None = None,
) -> int:
    """Incrementally re-embed up to ``max_stale`` (default 10) modified specifications before a semantic query.

    When more than ``max_stale`` specifications are stale, defers re-embedding to a non-blocking
    background worker (``_maybe_trigger_semantic_catchup_for_query``) so query latency stays bounded.
    Because the subsequent ``encode_semantic_query`` call reuses the same ``_SESSION_CACHE``
    ``SemanticEmbeddingEngine`` singleton, refreshing modified specs here incurs 0.0ms of
    additional ONNX session initialization overhead.
    """
    if eidos_dir is None:
        return 0
    try:
        if _is_conn_read_only(conn):
            return 0
        has_any = conn.execute("SELECT 1 FROM spec_embeddings LIMIT 1;").fetchone() is not None
        if not has_any:
            return 0
        resolved_eidos = Path(eidos_dir).resolve()
        custom_fn = _CUSTOM_ENCODE_FNS.get(str(resolved_eidos))
        if custom_fn is None and (
            (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved_eidos)
            or (_get_engine_fn or get_semantic_engine)(resolved_eidos) is None
        ):
            return 0
        records = _collect_embeddable_spec_records(conn)
        existing = {
            str(r[0]): (str(r[1]), str(r[2]))
            for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
        }
        stale_count = sum(
            1 for rec in records if existing.get(rec["entity_id"]) != (rec["content_sha256"], HARRIER_MODEL_ID)
        )
        if 1 <= stale_count <= max_stale:
            res = (_sync_fn or sync_spec_embeddings)(conn, resolved_eidos, force=False, encode_fn=custom_fn)
            return int(res.get("encoded_entities", 0))
        if stale_count > max_stale and custom_fn is None:
            (_catchup_fn or _maybe_trigger_semantic_catchup_for_query)(conn, resolved_eidos, _skip_staleness_check=True)
    except Exception as exc:
        # onnxruntime pybind11 and tokenizers Rust FFI exceptions inherit directly from Exception
        _logger.warning("Query-time semantic refresh failed; proceeding with existing embeddings: %s", exc)
        return 0
    return 0


def _run_detached_semantic_worker(
    db_path: str | Path,
    eidos_dir: str | Path,
    lock_path: str | Path,
    lock_fd: int | None = None,
    *,
    _exit_on_error: bool = False,
    _sync_fn: Callable[..., dict[str, Any]] | None = None,
) -> None:
    """Execute detached background semantic embedding synchronization while holding ``semantic_sync.lock``."""
    resolved_db = Path(db_path).resolve()
    resolved_eidos = Path(eidos_dir).resolve()
    resolved_lock = Path(lock_path).resolve()
    conn: sqlite3.Connection | None = None
    owned_fd: int | None = None
    active_lock_fd: int | None = None
    exit_code = 0
    try:
        if lock_fd is not None and os.name != "nt":
            active_lock_fd = lock_fd
            with contextlib.suppress(OSError):
                os.set_inheritable(active_lock_fd, False)
            _write_lock_payload(active_lock_fd, f"{os.getpid()}\n".encode())
        else:
            resolved_lock.parent.mkdir(parents=True, exist_ok=True)
            owned_fd = os.open(str(resolved_lock), os.O_CREAT | os.O_RDWR, 0o666)
            _acquire_os_file_lock(owned_fd, blocking=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
            active_lock_fd = owned_fd
            _write_lock_payload(active_lock_fd, f"{os.getpid()}\n".encode())

        conn = sqlite3.connect(str(resolved_db), timeout=30.0)
        conn.execute("PRAGMA busy_timeout=30000;")
        jm_row = conn.execute("PRAGMA journal_mode;").fetchone()
        if not jm_row or str(jm_row[0]).lower() != "wal":
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute("PRAGMA journal_mode=WAL;")
        (_sync_fn or sync_spec_embeddings)(conn, resolved_eidos, force=False, _holds_worker_lock=True)
        _clear_semantic_worker_log(resolved_eidos, truncate_stderr=True)
    except BaseException:
        if not _exit_on_error:
            raise
        import sys
        import traceback

        # Flush traceback into semantic_sync.log BEFORE finally releases semantic_sync.lock
        # so readers observing an unlocked status never race against an in-flight stderr write.
        with contextlib.suppress(OSError):
            traceback.print_exc(file=sys.stderr)
            sys.stderr.flush()
        exit_code = 1
    finally:
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                conn.close()
        if active_lock_fd is not None:
            _release_os_file_lock(active_lock_fd, clear_payload=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
            with contextlib.suppress(OSError):
                os.close(active_lock_fd)
        elif owned_fd is not None:
            with contextlib.suppress(OSError):
                os.close(owned_fd)
    if exit_code:
        import sys

        sys.exit(exit_code)


def _reap_detached_worker_process(proc: Any) -> None:
    """Wait on a detached background ``Popen`` in a daemon thread so POSIX never leaks ``<defunct>`` zombies."""
    wait_fn = getattr(proc, "wait", None)
    if not callable(wait_fn) or getattr(proc, "returncode", None) is not None:
        return

    def _reaper() -> None:
        with contextlib.suppress(OSError, ValueError):
            wait_fn()

    threading.Thread(target=_reaper, name="eidos-semantic-worker-reaper", daemon=True).start()


def _spawn_detached_semantic_worker(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    db_path: Path,
    *,
    _skip_staleness_check: bool = False,
    _preflight_checked: bool = False,
    _preflight_fn: Callable[[sqlite3.Connection, Path], bool] | None = None,
    _resolve_model_dir_fn: Callable[[Path], Path] | None = None,
    _is_complete_fn: Callable[[sqlite3.Connection | None], bool] | None = None,
) -> None:
    """Spawn a lock-deduplicated detached background worker to catch up ``spec_embeddings`` on query-time drift."""
    try:
        resolved_eidos = Path(eidos_dir).resolve()
        if not _preflight_checked and not (_preflight_fn or _passes_detached_worker_preflight)(conn, resolved_eidos):
            return
        model_dir = (_resolve_model_dir_fn or resolve_semantic_model_dir)(resolved_eidos)
        if _detect_installed_variant(model_dir) is None or not (model_dir / "tokenizer.json").is_file():
            return

        if not _skip_staleness_check:
            records = _collect_embeddable_spec_records(conn)
            existing = {
                str(r[0]): (str(r[1]), str(r[2]))
                for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
            }
            stale_count = sum(
                1 for rec in records if existing.get(rec["entity_id"]) != (rec["content_sha256"], HARRIER_MODEL_ID)
            )
            if stale_count == 0 and (_is_complete_fn or is_semantic_index_complete)(conn):
                return

        lock_path = resolved_eidos / ".cache" / "semantic_sync.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = _try_acquire_semantic_worker_lock(lock_path)
        if lock_fd is None:
            return
        import subprocess
        import sys

        popen_succeeded = False
        log_path = _get_semantic_worker_log_path(resolved_eidos)
        log_file: Any = None
        try:
            inherited_fd = lock_fd if os.name != "nt" else None
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_file = open(log_path, "wb")  # noqa: SIM115
            except OSError as log_exc:
                _logger.warning("Unable to open semantic worker log %s: %s", log_path, log_exc)
                log_file = None
            worker_code = (
                "from eidos.core.index.semantic import _run_detached_semantic_worker; "
                f"_run_detached_semantic_worker({str(Path(db_path).resolve())!r}, "
                f"{str(resolved_eidos)!r}, {str(lock_path)!r}, {inherited_fd!r}, _exit_on_error=True)"
            )
            popen_kwargs: dict[str, Any] = {
                "start_new_session": True,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": log_file if log_file is not None else subprocess.DEVNULL,
            }
            if os.name == "nt":  # pragma: no cover
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(
                    subprocess, "DETACHED_PROCESS", 0x00000008
                )
            if inherited_fd is not None:
                popen_kwargs["pass_fds"] = (inherited_fd,)
            proc = subprocess.Popen([sys.executable, "-c", worker_code], **popen_kwargs)
            popen_succeeded = True
            if os.name == "nt":  # pragma: no cover
                child_pid = getattr(proc, "pid", None)
                if isinstance(child_pid, int) and child_pid > 0:
                    _write_lock_payload(lock_fd, f"{_WIN_HANDOFF_PREFIX} {child_pid} {time.time():.3f}\n".encode())
            _reap_detached_worker_process(proc)
        finally:
            if log_file is not None:
                with contextlib.suppress(OSError):
                    log_file.close()
            if not popen_succeeded:
                _release_semantic_worker_lock(lock_fd, lock_path)
            elif os.name == "nt":  # pragma: no cover
                # Release parent's byte-range lock while preserving child PID payload so child acquires it immediately.
                _release_os_file_lock(lock_fd, clear_payload=False, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
                with contextlib.suppress(OSError):
                    os.close(lock_fd)
            else:
                with contextlib.suppress(OSError):
                    os.close(lock_fd)
    except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
        _logger.warning("Failed to spawn detached semantic worker: %s", exc)
        with contextlib.suppress(OSError):
            err_log = _get_semantic_worker_log_path(Path(eidos_dir).resolve())
            err_log.parent.mkdir(parents=True, exist_ok=True)
            err_log.write_text(f"Failed to spawn detached semantic worker: {exc}\n", encoding="utf-8")
        return
