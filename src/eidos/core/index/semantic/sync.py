"""Semantic embedding synchronization, OS advisory locking, and data-derived completeness (CMP-SEMANTIC-EMBEDDING-ENGINE).

Internal pipeline stage under ``DEC-ARCH-MODULAR-COMPONENT-COHESION`` and
``DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC``:
- Data-derived SQL completeness and status telemetry (``is_semantic_index_complete``, ``get_semantic_index_status``).
- Pure OS advisory lock serialization (``_semantic_sync_lock``, ``_is_semantic_sync_locked_by_other``) around ONNX encoding.
- Content-addressed length-sorted batch sync (``sync_spec_embeddings``) with atomic ``_advisory_db_lock`` +
  ``_immediate_write_transaction`` SQLite commits and configurable query-time inline refresh.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import math
import os
import sqlite3
import time
from collections.abc import Callable, Generator, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import (
    _EMBEDDING_SCHEMA_VERSION_KEY,
    EMBEDDING_SCHEMA_VERSION,
    _acquire_os_file_lock,
    _advisory_db_lock,
    _immediate_write_transaction,
    _release_os_file_lock,
    _resolve_conn_db_path,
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
    _is_tokenizer_ready,
    build_spec_embedding_doc_and_sha256,
    get_semantic_engine,
    is_semantic_runtime_available,
    pack_embedding_f32,
    resolve_semantic_model_dir,
    unpack_embedding_f32,
)
from eidos.core.index.semantic.remote import (
    REMOTE_EMBED_MAX_BATCH_SIZE,
    encode_remote_texts,
    plan_remote_embed_record_batches,
    resolve_remote_embed_config,
)

_logger = logging.getLogger(__name__)

DEFAULT_SEMANTIC_MAX_INLINE_REFRESH = 10
_SEMANTIC_MAX_MISSING_GAP = 10
_SEMANTIC_MIN_COMPLETE_RATIO = 0.85
_WIN_SEMANTIC_LOCK_OFFSET = 4096
_is_conn_read_only = is_conn_read_only


def _normalize_embedding_blob(blob: bytes) -> bytes:
    """L2-normalize a little-endian float32 embedding BLOB before persisting to ``spec_embeddings``."""
    raw = bytes(blob)
    if len(raw) < 4 or len(raw) % 4 != 0:
        return raw
    vals = unpack_embedding_f32(raw)
    norm_sq = math.fsum(x * x for x in vals)
    if not math.isfinite(norm_sq) or norm_sq <= 1e-24 or abs(norm_sq - 1.0) <= 1e-5:
        return raw
    return pack_embedding_f32(vals)


def _resolve_semantic_config_settings(eidos_dir: Path) -> tuple[bool, str | None, int]:
    """Return ``(enabled, configured_variant, max_inline_refresh)`` from ``eidos.yaml`` / env / defaults."""
    resolved = Path(eidos_dir).resolve()
    try:
        from eidos.core.workspace.config import load_repo_config_with_errors

        cfg, _ = load_repo_config_with_errors(eidos_dir=resolved)
        enabled = bool(cfg.context.semantic.enabled)
        configured_variant = str(cfg.context.semantic.variant or "").strip().lower() or None
        max_inline = max(0, int(cfg.context.semantic.max_inline_refresh))
        return enabled, configured_variant, max_inline
    except (OSError, ValueError) as exc:
        _logger.debug("Unable to load semantic config for %s; falling back to defaults: %s", resolved, exc)
        raw_enabled = str(os.environ.get("EIDOS_SEMANTIC_ENABLED") or "").strip().lower()
        enabled = raw_enabled not in {"0", "false", "no", "off"}
        configured_variant = str(os.environ.get("EIDOS_SEMANTIC_VARIANT") or "").strip().lower() or None
        raw_max = str(os.environ.get("EIDOS_SEMANTIC_MAX_INLINE_REFRESH") or "").strip()
        max_inline = int(raw_max) if (raw_max.isascii() and raw_max.isdigit()) else DEFAULT_SEMANTIC_MAX_INLINE_REFRESH
        return enabled, configured_variant, max_inline


def _query_embeddable_freshness_counts(
    conn: sqlite3.Connection,
    *,
    model_id: str = HARRIER_MODEL_ID,
) -> tuple[int, int, int]:
    """Return ``(total_embeddable, covered_count, fresh_count)`` using persisted ``entities.embed_sha256``.

    Falls back cleanly to computing ``build_spec_embedding_doc_and_sha256`` only for embeddable rows whose
    ``embed_sha256`` is empty (e.g., raw SQL unit-test fixtures that bypassed ``sync_index``).
    """
    try:
        row = conn.execute(
            """
            SELECT
                COUNT(*),
                SUM(CASE WHEN s.entity_id IS NOT NULL THEN 1 ELSE 0 END),
                SUM(
                    CASE
                        WHEN e.embed_sha256 != '' AND s.content_sha256 = e.embed_sha256 AND s.model_id = ?
                        THEN 1 ELSE 0
                    END
                ),
                SUM(CASE WHEN e.embed_sha256 = '' THEN 1 ELSE 0 END)
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            LEFT JOIN spec_embeddings s ON s.entity_id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """,
            (model_id,),
        ).fetchone()
    except sqlite3.OperationalError:
        records = _collect_embeddable_spec_records(conn)
        existing = {
            str(r[0]): (str(r[1]), str(r[2]))
            for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
        }
        covered = sum(1 for rec in records if rec["entity_id"] in existing)
        fresh = sum(1 for rec in records if existing.get(rec["entity_id"]) == (rec["content_sha256"], model_id))
        return len(records), covered, fresh

    total_cnt = int(row[0] or 0) if row else 0
    covered_cnt = int(row[1] or 0) if row else 0
    fresh_cnt = int(row[2] or 0) if row else 0
    empty_hash_cnt = int(row[3] or 0) if row else 0

    if empty_hash_cnt > 0:
        empty_rows = conn.execute(
            """
            SELECT f.entity_id, e.type, e.title, e.domain, f.jtbd_or_rule, f.body_text,
                   s.content_sha256, s.model_id
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            LEFT JOIN spec_embeddings s ON s.entity_id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration')
              AND e.embed_sha256 = '';
            """
        ).fetchall()
        for r in empty_rows:
            if r[6] is None or str(r[7] or "") != model_id:
                continue
            _, computed_sha = build_spec_embedding_doc_and_sha256(
                entity_id=str(r[0] or ""),
                entity_type=str(r[1] or ""),
                title=str(r[2] or ""),
                domain=str(r[3] or ""),
                jtbd_or_rule=str(r[4] or ""),
                body_text=str(r[5] or ""),
            )
            if str(r[6]) == computed_sha:
                fresh_cnt += 1

    return total_cnt, covered_cnt, fresh_cnt


def is_semantic_index_complete(
    conn: sqlite3.Connection | None,
    *,
    model_id: str | None = HARRIER_MODEL_ID,
) -> bool:
    """Return True iff ``spec_embeddings`` meets data-derived coverage thresholds without any mutable flag."""
    if conn is None:
        return False
    try:
        if model_id is None:
            row = conn.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN s.entity_id IS NOT NULL THEN 1 ELSE 0 END)
                FROM specs_fts f
                JOIN entities e ON e.id = f.entity_id
                LEFT JOIN spec_embeddings s ON s.entity_id = f.entity_id
                WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
                """
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT
                    COUNT(*),
                    SUM(CASE WHEN s.entity_id IS NOT NULL THEN 1 ELSE 0 END)
                FROM specs_fts f
                JOIN entities e ON e.id = f.entity_id
                LEFT JOIN spec_embeddings s ON s.entity_id = f.entity_id AND s.model_id = ?
                WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
                """,
                (model_id,),
            ).fetchone()
    except sqlite3.Error:
        return False

    total_embeddable = int(row[0] or 0) if row else 0
    covered_count = int(row[1] or 0) if row else 0
    if total_embeddable <= 0 or covered_count <= 0:
        return False
    missing = max(0, total_embeddable - covered_count)
    if missing == 0:
        return True
    return missing <= _SEMANTIC_MAX_MISSING_GAP and (covered_count / total_embeddable) >= _SEMANTIC_MIN_COMPLETE_RATIO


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

    enabled, configured_variant, max_inline_refresh = _resolve_semantic_config_settings(resolved_eidos)

    model_dir = (_resolve_model_dir_fn or resolve_semantic_model_dir)(resolved_eidos)
    active_variant = _detect_installed_variant(model_dir, preferred_variant=configured_variant)
    tokenizer_ready = _is_tokenizer_ready(model_dir, active_variant=active_variant)
    model_ready = bool(active_variant and tokenizer_ready)

    sync_in_progress = (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved_eidos)

    embedded_count = 0
    total_sliceable = 0
    matching_fresh = 0
    if conn is not None:
        try:
            row = conn.execute("SELECT COUNT(*) FROM spec_embeddings;").fetchone()
            embedded_count = int(row[0]) if row else 0
            total_sliceable, _covered, matching_fresh = _query_embeddable_freshness_counts(
                conn,
                model_id=HARRIER_MODEL_ID,
            )
        except sqlite3.Error:
            pass

    stale_or_missing = max(0, total_sliceable - matching_fresh)
    is_complete = (_is_complete_fn or is_semantic_index_complete)(conn)

    remote_cfg = resolve_remote_embed_config(resolved_eidos, strict=False)
    remote_embed_configured = remote_cfg.endpoint_url is not None
    remote_embed_docs = bool(remote_embed_configured and remote_cfg.remote_embed_docs)
    local_ready = runtime_available and model_ready
    remote_usable = remote_embed_docs or (remote_embed_configured and embedded_count > 0)

    if not enabled:
        state = "disabled"
    elif not local_ready and not remote_usable:
        state = "not_installed" if not runtime_available else "not_provisioned"
    elif sync_in_progress:
        state = "syncing"
    elif embedded_count <= 0 or total_sliceable <= 0:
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
        "max_inline_refresh": max_inline_refresh,
        "model_id": HARRIER_MODEL_ID,
        "embedding_dim": HARRIER_EMBEDDING_DIM,
        "model_dir": str(model_dir),
        "model_ready": model_ready,
        "active_variant": active_variant,
        "runtime": runtime,
        "runtime_available": runtime_available,
        "remote_embed_configured": remote_embed_configured,
        "remote_embed_docs": remote_embed_docs,
        "embedded_entities": embedded_count,
        "total_embeddable_entities": total_sliceable,
        "total_sliceable_entities": total_sliceable,
        "fresh_entities": matching_fresh,
        "fresh_embeddings": matching_fresh,
        "stale_or_missing_entities": stale_or_missing,
        "stale_or_missing_embeddings": stale_or_missing,
        "is_complete": is_complete,
        "hybrid_rrf": {
            "k0": HYBRID_RRF_K0,
            "w_lex": HYBRID_RRF_W_LEX,
            "w_sem": HYBRID_RRF_W_SEM,
            "tau_min": HYBRID_RRF_TAU_MIN,
        },
    }


def _is_semantic_sync_locked_by_other(eidos_dir: Path) -> bool:
    """Return True if another process or open descriptor currently holds ``eidos/.cache/semantic_sync.lock``."""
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
            return False
        except OSError:
            return False
        finally:
            if probe_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(probe_fd)


@contextlib.contextmanager
def _semantic_sync_lock(eidos_dir: Path, *, non_blocking: bool = False) -> Generator[bool, None, None]:
    """Serialize concurrent Harrier ONNX encoding on ``eidos/.cache/semantic_sync.lock``."""
    lock_path = Path(eidos_dir).resolve() / ".cache" / "semantic_sync.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o666)
    locked = False
    try:
        acquired = _acquire_os_file_lock(fd, blocking=not non_blocking, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        if not acquired:
            yield False
            return
        locked = True
        _write_lock_payload(fd, f"{os.getpid()}\n".encode())
        yield True
    finally:
        if locked:
            _release_os_file_lock(fd, clear_payload=True, win_offset=_WIN_SEMANTIC_LOCK_OFFSET)
        with contextlib.suppress(OSError):
            os.close(fd)


def _collect_embeddable_spec_records(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Collect active living specification and invariant records (excluding ``delta/mutation`` and ``product/exploration``)."""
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
        doc_text, content_sha = build_spec_embedding_doc_and_sha256(
            entity_id=entity_id,
            entity_type=entity_type,
            title=str(row[2] or ""),
            domain=str(row[3] or ""),
            jtbd_or_rule=str(row[5] or ""),
            body_text=str(row[6] or ""),
        )
        records.append(
            {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "doc_text": doc_text,
                "content_sha256": content_sha,
            }
        )
    return records


def _collect_pending_spec_records(
    conn: sqlite3.Connection,
    *,
    force: bool = False,
    model_id: str = HARRIER_MODEL_ID,
) -> tuple[int, list[dict[str, str]], int]:
    """Return ``(total_entities, pending_records, reused_count)`` using persisted ``entities.embed_sha256``."""
    if force:
        recs = _collect_embeddable_spec_records(conn)
        return len(recs), recs, 0

    try:
        total_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration');
            """
        ).fetchone()
        total_entities = int(total_row[0] or 0) if total_row else 0
        if total_entities <= 0:
            return 0, [], 0

        candidate_rows = conn.execute(
            """
            SELECT f.entity_id, e.type, e.title, e.domain, f.jtbd_or_rule, f.body_text,
                   e.embed_sha256, s.content_sha256, s.model_id
            FROM specs_fts f
            JOIN entities e ON e.id = f.entity_id
            LEFT JOIN spec_embeddings s ON s.entity_id = f.entity_id
            WHERE e.type NOT IN ('delta/mutation', 'product/exploration')
              AND (
                  e.embed_sha256 = ''
                  OR s.entity_id IS NULL
                  OR s.content_sha256 != e.embed_sha256
                  OR s.model_id != ?
              )
            ORDER BY f.entity_id;
            """,
            (model_id,),
        ).fetchall()
    except sqlite3.OperationalError:
        recs = _collect_embeddable_spec_records(conn)
        existing_map = {
            str(r[0]): (str(r[1]), str(r[2]))
            for r in conn.execute("SELECT entity_id, content_sha256, model_id FROM spec_embeddings;").fetchall()
        }
        pending = [rec for rec in recs if existing_map.get(rec["entity_id"]) != (rec["content_sha256"], model_id)]
        return len(recs), pending, len(recs) - len(pending)

    pending_records: list[dict[str, str]] = []
    for row in candidate_rows:
        entity_id = str(row[0] or "")
        entity_type = str(row[1] or "")
        doc_text, content_sha = build_spec_embedding_doc_and_sha256(
            entity_id=entity_id,
            entity_type=entity_type,
            title=str(row[2] or ""),
            domain=str(row[3] or ""),
            jtbd_or_rule=str(row[4] or ""),
            body_text=str(row[5] or ""),
        )
        # Rows with empty embed_sha256 (raw SQL test fixtures) may still match existing spec_embeddings.
        if row[6] == "" and row[7] == content_sha and str(row[8] or "") == model_id:
            continue
        pending_records.append(
            {
                "entity_id": entity_id,
                "entity_type": entity_type,
                "doc_text": doc_text,
                "content_sha256": content_sha,
            }
        )
    reused_count = max(0, total_entities - len(pending_records))
    return total_entities, pending_records, reused_count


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
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    _get_engine_fn: Callable[[Path], SemanticEmbeddingEngine | None] | None = None,
    _non_blocking_lock: bool = False,
    _max_pending: int | None = None,
) -> dict[str, Any]:
    """Synchronize ``spec_embeddings`` using persisted ``embed_sha256`` caching, dynamic batching, and atomic commits."""
    t0 = time.perf_counter()
    using_remote = False
    if encode_fn is None:
        _CUSTOM_ENCODE_FNS.pop(str(eidos_dir.resolve()), None)
        remote_cfg = resolve_remote_embed_config(eidos_dir, strict=True)
        if remote_cfg.remote_embed_docs and remote_cfg.endpoint_url is not None:
            using_remote = True
            encode_fn = lambda texts: encode_remote_texts(  # noqa: E731
                texts,
                config=remote_cfg,
                is_query=False,
                expected_dim=HARRIER_EMBEDDING_DIM,
            )
            needs_sync_lock = True
        else:
            engine = (_get_engine_fn or get_semantic_engine)(eidos_dir)
            if engine is None:
                hint = (
                    " Or configure EIDOS_SEMANTIC_REMOTE_EMBED_URL / context.semantic.remote_embed_url "
                    "for remote document embeddings."
                    if remote_cfg.remote_embed_docs
                    else ""
                )
                raise RuntimeError(
                    "Harrier ONNX runtime or model artifacts are not available. "
                    f"Install 'eidos-ai[semantic]' and run 'eidos index semantic setup'.{hint}"
                )
            encode_fn = lambda texts: engine.encode_texts(texts, is_query=False)  # noqa: E731
            needs_sync_lock = True
    else:
        _CUSTOM_ENCODE_FNS[str(eidos_dir.resolve())] = encode_fn
        needs_sync_lock = False

    db_path = _resolve_conn_db_path(conn)
    total_entities = 0
    reused = 0
    upserted = 0
    pruned = 0
    with contextlib.ExitStack() as lock_stack:
        if needs_sync_lock:
            acquired = lock_stack.enter_context(_semantic_sync_lock(eidos_dir, non_blocking=_non_blocking_lock))
            if not acquired:
                duration_ms = (time.perf_counter() - t0) * 1000
                return {
                    "model_id": model_id,
                    "total_entities": 0,
                    "encoded_entities": 0,
                    "reused_entities": 0,
                    "pruned_entities": 0,
                    "pruned_orphans": 0,
                    "duration_ms": round(duration_ms, 2),
                }

        total_entities, to_encode, reused = _collect_pending_spec_records(conn, force=force, model_id=model_id)
        total_to_encode = len(to_encode)
        if _max_pending is not None and total_to_encode > _max_pending:
            duration_ms = (time.perf_counter() - t0) * 1000
            return {
                "model_id": model_id,
                "total_entities": total_entities,
                "encoded_entities": 0,
                "reused_entities": reused,
                "pruned_entities": 0,
                "pruned_orphans": 0,
                "duration_ms": round(duration_ms, 2),
            }
        if progress_cb is not None and total_to_encode > 0:
            progress_cb(
                {
                    "phase": "sync_start",
                    "total": total_to_encode,
                    "backend": "remote" if using_remote else "local",
                }
            )
        batches = (
            plan_remote_embed_record_batches(to_encode, max_batch_size=REMOTE_EMBED_MAX_BATCH_SIZE)
            if using_remote
            else _build_semantic_sync_batches(to_encode, batch_size=batch_size)
        )
        for batch in batches:
            if progress_cb is not None and total_to_encode > 0:
                progress_cb(
                    {
                        "phase": "batch_start",
                        "total": total_to_encode,
                        "batch_ids": [item["entity_id"] for item in batch],
                    }
                )
            blobs = [_normalize_embedding_blob(b) for b in encode_fn([item["doc_text"] for item in batch])]
            with _advisory_db_lock(db_path), _immediate_write_transaction(conn):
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

        with _advisory_db_lock(db_path), _immediate_write_transaction(conn):
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(
                    "INSERT OR IGNORE INTO metadata (key, value) VALUES (?, ?);",
                    (_EMBEDDING_SCHEMA_VERSION_KEY, EMBEDDING_SCHEMA_VERSION),
                )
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

    duration_ms = (time.perf_counter() - t0) * 1000
    return {
        "model_id": model_id,
        "total_entities": total_entities,
        "encoded_entities": upserted,
        "reused_entities": reused,
        "pruned_entities": pruned,
        "pruned_orphans": pruned,
        "duration_ms": round(duration_ms, 2),
    }


def _refresh_stale_embeddings_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    max_stale: int | None = None,
    *,
    _is_locked_fn: Callable[[Path], bool] | None = None,
    _get_engine_fn: Callable[[Path], SemanticEmbeddingEngine | None] | None = None,
    _sync_fn: Callable[..., dict[str, Any]] | None = None,
) -> int:
    """Incrementally re-embed up to ``max_inline_refresh`` modified/missing specs before a semantic query.

    Checks SQLite staleness first so the common fresh-index query path incurs zero lockfile probes or engine
    lookups. When ``1 <= stale <= max_inline_refresh``, acquires ``semantic_sync.lock`` non-blockingly and
    re-checks the pending cap under the lock so concurrent foreground syncs or large pulls never stall queries.
    """
    if eidos_dir is None:
        return 0
    try:
        if _is_conn_read_only(conn):
            return 0
        has_any = conn.execute("SELECT 1 FROM spec_embeddings LIMIT 1;").fetchone() is not None
        if not has_any:
            return 0
        total_emb, _covered, fresh_cnt = _query_embeddable_freshness_counts(conn, model_id=HARRIER_MODEL_ID)
        stale_count = max(0, total_emb - fresh_cnt)
        if stale_count <= 0:
            return 0
        resolved_eidos = Path(eidos_dir).resolve()
        if max_stale is None:
            _, _, effective_max = _resolve_semantic_config_settings(resolved_eidos)
        else:
            effective_max = max(0, int(max_stale))
        if effective_max <= 0 or stale_count > effective_max:
            return 0
        if (_is_locked_fn or _is_semantic_sync_locked_by_other)(resolved_eidos):
            return 0
        custom_fn = _CUSTOM_ENCODE_FNS.get(str(resolved_eidos))
        if custom_fn is None:
            remote_cfg = resolve_remote_embed_config(resolved_eidos, strict=False)
            has_remote_doc_sync = bool(remote_cfg.remote_embed_docs and remote_cfg.endpoint_url is not None)
            if not has_remote_doc_sync and (_get_engine_fn or get_semantic_engine)(resolved_eidos) is None:
                return 0
        if _sync_fn is not None:
            res = _sync_fn(
                conn,
                resolved_eidos,
                force=False,
                encode_fn=custom_fn,
                _non_blocking_lock=True,
                _max_pending=effective_max,
            )
        else:
            res = sync_spec_embeddings(
                conn,
                resolved_eidos,
                force=False,
                encode_fn=custom_fn,
                _get_engine_fn=_get_engine_fn,
                _non_blocking_lock=True,
                _max_pending=effective_max,
            )
        return int(res.get("encoded_entities", 0))
    except Exception as exc:
        # onnxruntime pybind11 and tokenizers Rust FFI exceptions inherit directly from Exception
        _logger.warning("Query-time semantic refresh failed; proceeding with existing embeddings: %s", exc)
        return 0
