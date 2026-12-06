"""Opt-in local Harrier-OSS-v1-0.6B ONNX semantic embedding engine and Hybrid RRF fusion (CMP-SEMANTIC-EMBEDDING-ENGINE).

Graduated from EXP-2026-009 via DLT-2026-115-HYBRID-SEMANTIC-8B5F (DEC-INDEX-HYBRID-SEMANTIC-RRF):
- Uses onnxruntime + tokenizers + numpy when installed via ``eidos-ai[semantic]`` with 0.0ms overhead when absent.
- Enforces right-padding (``direction="right"``, ``pad_id=151643``, ``<|endoftext|>``) for in-graph ``sentence_embedding`` pooling.
- Formats queries with the canonical pre-trained ``sts_query`` instruction prefix (``Instruct: Retrieve semantically similar text\\nQuery: ``).
- Persists content-addressed 1,024-dim float32 vectors in ``spec_embeddings`` keyed by spec-only ``content_sha256``
  (isolated from post-sync AST ``code_symbols`` so source-code edits incur 0.0ms re-embedding overhead).
- Executes sub-millisecond SQLite BLOB + NumPy BLAS cosine similarity scans and gated Reciprocal Rank Fusion (RRF)
  with explicit entity ID pinning (+1.0), multi-term AND boost (+0.25), k0=20, w_lex=1.0, w_sem=0.50, and tau_min=0.50.

Internal pipeline stages are organized acyclically under ``DEC-ARCH-MODULAR-COMPONENT-COHESION``:
- ``semantic_model.py``: ONNX artifact provisioning, protobuf GQA pruning, session cache, and query encoding.
- ``semantic_sync.py``: index status telemetry, lockfile coordination, batch sync, and detached worker lifecycle.
- ``semantic.py``: backwards-compatible facade, CLI progress reporter, cosine scan, and Hybrid RRF fusion.
"""

from __future__ import annotations

import importlib.util
import math
import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index import semantic_model as _semantic_model
from eidos.core.index import semantic_sync as _semantic_sync
from eidos.core.index.semantic_model import (
    _CUSTOM_ENCODE_FNS as _CUSTOM_ENCODE_FNS,
)
from eidos.core.index.semantic_model import (
    _METADATA_FILES as _METADATA_FILES,
)
from eidos.core.index.semantic_model import (
    _SESSION_CACHE as _SESSION_CACHE,
)
from eidos.core.index.semantic_model import (
    _STDLIB_URLOPEN as _STDLIB_URLOPEN,
)
from eidos.core.index.semantic_model import (
    _VARIANT_FILES as _VARIANT_FILES,
)
from eidos.core.index.semantic_model import (
    DEFAULT_RRF_K0 as DEFAULT_RRF_K0,
)
from eidos.core.index.semantic_model import (
    DEFAULT_RRF_W_LEX as DEFAULT_RRF_W_LEX,
)
from eidos.core.index.semantic_model import (
    DEFAULT_RRF_W_SEM as DEFAULT_RRF_W_SEM,
)
from eidos.core.index.semantic_model import (
    DEFAULT_SEMANTIC_MIN_COSINE as DEFAULT_SEMANTIC_MIN_COSINE,
)
from eidos.core.index.semantic_model import (
    HARRIER_ARTIFACT_MANIFEST as HARRIER_ARTIFACT_MANIFEST,
)
from eidos.core.index.semantic_model import (
    HARRIER_DOC_MAX_LENGTH as HARRIER_DOC_MAX_LENGTH,
)
from eidos.core.index.semantic_model import (
    HARRIER_EMBEDDING_DIM as HARRIER_EMBEDDING_DIM,
)
from eidos.core.index.semantic_model import (
    HARRIER_HF_BASE_URL as HARRIER_HF_BASE_URL,
)
from eidos.core.index.semantic_model import (
    HARRIER_HF_REVISION as HARRIER_HF_REVISION,
)
from eidos.core.index.semantic_model import (
    HARRIER_MAX_BATCH_TOKENS as HARRIER_MAX_BATCH_TOKENS,
)
from eidos.core.index.semantic_model import (
    HARRIER_MAX_LENGTH as HARRIER_MAX_LENGTH,
)
from eidos.core.index.semantic_model import (
    HARRIER_MODEL_ID,
    HYBRID_RRF_K0,
    HYBRID_RRF_TAU_MIN,
    HYBRID_RRF_W_LEX,
    HYBRID_RRF_W_SEM,
    SemanticEmbeddingEngine,
    is_semantic_runtime_available,
    pack_embedding_f32,
    resolve_semantic_model_dir,
    unpack_embedding_f32,
)
from eidos.core.index.semantic_model import (
    HARRIER_PAD_TOKEN as HARRIER_PAD_TOKEN,
)
from eidos.core.index.semantic_model import (
    HARRIER_PAD_TOKEN_ID as HARRIER_PAD_TOKEN_ID,
)
from eidos.core.index.semantic_model import (
    HARRIER_QUERY_INSTRUCTION as HARRIER_QUERY_INSTRUCTION,
)
from eidos.core.index.semantic_model import (
    HARRIER_STS_INSTRUCTION as HARRIER_STS_INSTRUCTION,
)
from eidos.core.index.semantic_model import (
    _detect_installed_variant as _detect_installed_variant,
)
from eidos.core.index.semantic_model import (
    _encode_varint as _encode_varint,
)
from eidos.core.index.semantic_model import (
    _ensure_pruned_onnx_graph as _ensure_pruned_onnx_graph,
)
from eidos.core.index.semantic_model import (
    _hash_file_sha256 as _hash_file_sha256,
)
from eidos.core.index.semantic_model import (
    _is_cached_artifact_verified as _is_cached_artifact_verified,
)
from eidos.core.index.semantic_model import (
    _open_artifact_url as _open_artifact_url,
)
from eidos.core.index.semantic_model import (
    _read_varint as _read_varint,
)
from eidos.core.index.semantic_model import (
    _SafeHTTPSRedirectHandler as _SafeHTTPSRedirectHandler,
)
from eidos.core.index.semantic_model import (
    _strip_unused_gqa_outputs as _strip_unused_gqa_outputs,
)
from eidos.core.index.semantic_model import (
    compute_spec_embedding_sha256 as compute_spec_embedding_sha256,
)
from eidos.core.index.semantic_model import (
    format_harrier_query as format_harrier_query,
)
from eidos.core.index.semantic_model import (
    format_spec_embedding_document as format_spec_embedding_document,
)
from eidos.core.index.semantic_sync import (
    _SEMANTIC_MAX_INCREMENTAL_GAP,
    _is_semantic_sync_locked_by_other,
    is_semantic_index_complete,
)
from eidos.core.index.semantic_sync import (
    _SEMANTIC_MIN_COMPLETE_RATIO as _SEMANTIC_MIN_COMPLETE_RATIO,
)
from eidos.core.index.semantic_sync import (
    _WIN_SEMANTIC_LOCK_OFFSET as _WIN_SEMANTIC_LOCK_OFFSET,
)
from eidos.core.index.semantic_sync import (
    SEMANTIC_SYNC_COMPLETE_KEY as SEMANTIC_SYNC_COMPLETE_KEY,
)
from eidos.core.index.semantic_sync import (
    SEMANTIC_SYNC_LOG_NAME as SEMANTIC_SYNC_LOG_NAME,
)
from eidos.core.index.semantic_sync import (
    _build_semantic_sync_batches as _build_semantic_sync_batches,
)
from eidos.core.index.semantic_sync import (
    _clear_semantic_worker_log as _clear_semantic_worker_log,
)
from eidos.core.index.semantic_sync import (
    _collect_embeddable_spec_records as _collect_embeddable_spec_records,
)
from eidos.core.index.semantic_sync import (
    _get_semantic_worker_log_path as _get_semantic_worker_log_path,
)
from eidos.core.index.semantic_sync import (
    _is_conn_read_only as _is_conn_read_only,
)
from eidos.core.index.semantic_sync import (
    _is_lockfile_pid_alive as _is_lockfile_pid_alive,
)
from eidos.core.index.semantic_sync import (
    _is_pid_alive as _is_pid_alive,
)
from eidos.core.index.semantic_sync import (
    _nullcontext as _nullcontext,
)
from eidos.core.index.semantic_sync import (
    _release_semantic_worker_lock as _release_semantic_worker_lock,
)
from eidos.core.index.semantic_sync import (
    _semantic_sync_lock as _semantic_sync_lock,
)
from eidos.core.index.semantic_sync import (
    _try_acquire_semantic_worker_lock as _try_acquire_semantic_worker_lock,
)

_ACTIVE_PROGRESS_CALLBACK: Callable[[dict[str, Any]], None] | None = None
_SUPPRESS_AUTO_SEMANTIC_REFRESH: int = 0


def get_semantic_engine(eidos_dir: Path) -> SemanticEmbeddingEngine | None:
    """Return a cached ``SemanticEmbeddingEngine`` if runtime dependencies and model files are present."""
    return _semantic_model.get_semantic_engine(
        eidos_dir,
        _runtime_available_fn=is_semantic_runtime_available,
        _resolve_model_dir_fn=resolve_semantic_model_dir,
    )


def encode_semantic_query(text: str, eidos_dir: Path | None = None) -> bytes | None:
    """Encode a search query into a normalized float32 BLOB using the configured semantic engine or custom encoder."""
    return _semantic_model.encode_semantic_query(
        text,
        eidos_dir=eidos_dir,
        _get_engine_fn=get_semantic_engine,
    )


def setup_semantic_model(
    eidos_dir: Path,
    variant: str | None = None,
    force: bool = False,
    base_url: str | None = None,
    expected_manifest: dict[str, tuple[int | None, str]] | None = None,
) -> dict[str, Any]:
    """Download Harrier-OSS-v1-0.6B ONNX artifacts into ``eidos/.cache/models/harrier-oss-v1-0.6b/``."""
    return _semantic_model.setup_semantic_model(
        eidos_dir,
        variant=variant,
        force=force,
        base_url=base_url,
        expected_manifest=expected_manifest,
        _progress_cb=_ACTIVE_PROGRESS_CALLBACK,
        _resolve_model_dir_fn=resolve_semantic_model_dir,
    )


def _read_last_semantic_worker_error(eidos_dir: Path, *, sync_in_progress: bool | None = None) -> str | None:
    """Return a concise single-line summary of the last detached worker stderr failure, or ``None`` if clean/running."""
    return _semantic_sync._read_last_semantic_worker_error(
        eidos_dir,
        sync_in_progress=sync_in_progress,
        _is_locked_fn=_is_semantic_sync_locked_by_other,
    )


def get_semantic_index_status(conn: sqlite3.Connection | None, eidos_dir: Path) -> dict[str, Any]:
    """Return read-only telemetry for the optional semantic embedding index (`eidos index semantic status` / `eidos index status`)."""
    return _semantic_sync.get_semantic_index_status(
        conn,
        eidos_dir,
        _runtime_available_fn=is_semantic_runtime_available,
        _resolve_model_dir_fn=resolve_semantic_model_dir,
        _is_locked_fn=_is_semantic_sync_locked_by_other,
        _is_complete_fn=is_semantic_index_complete,
    )


def sync_spec_embeddings(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    force: bool = False,
    batch_size: int = 8,
    encode_fn: Callable[[list[str]], list[bytes]] | None = None,
    model_id: str = HARRIER_MODEL_ID,
    *,
    _holds_worker_lock: bool = False,
) -> dict[str, Any]:
    """Synchronize ``spec_embeddings`` using spec-only ``content_sha256`` caching and length-sorted dynamic batching."""
    return _semantic_sync.sync_spec_embeddings(
        conn,
        eidos_dir,
        force=force,
        batch_size=batch_size,
        encode_fn=encode_fn,
        model_id=model_id,
        _holds_worker_lock=_holds_worker_lock,
        _get_engine_fn=get_semantic_engine,
        _progress_cb=_ACTIVE_PROGRESS_CALLBACK,
    )


def _passes_detached_worker_preflight(conn: sqlite3.Connection, resolved_eidos: Path) -> bool:
    """Shared O(1) preflight gate before spawning a detached background semantic sync worker."""
    return _semantic_sync._passes_detached_worker_preflight(
        conn,
        resolved_eidos,
        _suppress_refresh=_SUPPRESS_AUTO_SEMANTIC_REFRESH,
        _runtime_available_fn=is_semantic_runtime_available,
        _is_locked_fn=_is_semantic_sync_locked_by_other,
    )


def _maybe_trigger_semantic_catchup_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    *,
    _skip_staleness_check: bool = False,
) -> None:
    """Trigger a non-blocking background semantic sync when a populated index is incomplete or >max_stale behind."""
    _semantic_sync._maybe_trigger_semantic_catchup_for_query(
        conn,
        eidos_dir,
        _skip_staleness_check=_skip_staleness_check,
        _preflight_fn=_passes_detached_worker_preflight,
        _spawn_fn=_spawn_detached_semantic_worker,
    )


def _refresh_stale_embeddings_for_query(
    conn: sqlite3.Connection,
    eidos_dir: Path | None,
    max_stale: int = _SEMANTIC_MAX_INCREMENTAL_GAP,
) -> int:
    """Incrementally re-embed up to ``max_stale`` (default 10) modified specifications before a semantic query."""
    return _semantic_sync._refresh_stale_embeddings_for_query(
        conn,
        eidos_dir,
        max_stale=max_stale,
        _is_locked_fn=_is_semantic_sync_locked_by_other,
        _get_engine_fn=get_semantic_engine,
        _sync_fn=sync_spec_embeddings,
        _catchup_fn=_maybe_trigger_semantic_catchup_for_query,
    )


def _run_detached_semantic_worker(
    db_path: str | Path,
    eidos_dir: str | Path,
    lock_path: str | Path,
    lock_fd: int | None = None,
    *,
    _exit_on_error: bool = False,
) -> None:
    """Execute detached background semantic embedding synchronization while holding ``semantic_sync.lock``."""
    _semantic_sync._run_detached_semantic_worker(
        db_path,
        eidos_dir,
        lock_path,
        lock_fd=lock_fd,
        _exit_on_error=_exit_on_error,
        _sync_fn=sync_spec_embeddings,
    )


def _spawn_detached_semantic_worker(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    db_path: Path,
    *,
    _skip_staleness_check: bool = False,
    _preflight_checked: bool = False,
) -> None:
    """Spawn a lock-deduplicated detached background worker to catch up ``spec_embeddings`` on query-time drift."""
    _semantic_sync._spawn_detached_semantic_worker(
        conn,
        eidos_dir,
        db_path,
        _skip_staleness_check=_skip_staleness_check,
        _preflight_checked=_preflight_checked,
        _preflight_fn=_passes_detached_worker_preflight,
        _resolve_model_dir_fn=resolve_semantic_model_dir,
        _is_complete_fn=is_semantic_index_complete,
    )


class _semantic_cli_progress:
    """Rich progress bar context manager for ``eidos index semantic setup`` and ``eidos index semantic sync``."""

    def __init__(self, console: Any, mode: str, enabled: bool = True) -> None:
        self.console = console
        self.mode = mode
        self.enabled = enabled
        self._progress: Any = None
        self._task_id: Any = None
        self._prev_cb: Callable[[dict[str, Any]], None] | None = None

    def __enter__(self) -> _semantic_cli_progress:
        global _ACTIVE_PROGRESS_CALLBACK, _SUPPRESS_AUTO_SEMANTIC_REFRESH
        _SUPPRESS_AUTO_SEMANTIC_REFRESH += 1
        self._prev_cb = _ACTIVE_PROGRESS_CALLBACK
        if self.enabled:
            _ACTIVE_PROGRESS_CALLBACK = self._on_event
        return self

    def _ensure_progress_started(self, event: dict[str, Any]) -> None:
        if self._progress is not None:
            return
        from rich.progress import (
            BarColumn,
            DownloadColumn,
            MofNCompleteColumn,
            Progress,
            SpinnerColumn,
            TaskProgressColumn,
            TextColumn,
            TimeElapsedColumn,
            TransferSpeedColumn,
        )

        if self.mode == "setup":
            self._progress = Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.description}"),
                BarColumn(),
                DownloadColumn(),
                TransferSpeedColumn(),
                TimeElapsedColumn(),
                console=self.console,
                transient=True,
            )
            self._progress.start()
            self._task_id = self._progress.add_task(
                "Provisioning Harrier ONNX artifacts...",
                total=event.get("total_bytes") or None,
            )
        else:
            self._progress = Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.description}"),
                BarColumn(),
                MofNCompleteColumn(),
                TaskProgressColumn(),
                TimeElapsedColumn(),
                console=self.console,
                transient=True,
            )
            self._progress.start()
            self._task_id = self._progress.add_task(
                "Synchronizing semantic embeddings...",
                total=max(1, int(event.get("total") or 1)),
            )

    def _on_event(self, event: dict[str, Any]) -> None:
        phase = event.get("phase")
        if self.mode == "setup":
            if phase == "file_start":
                self._ensure_progress_started(event)
                rel_path = event.get("file", "")
                idx = event.get("file_index", 1)
                total_files = event.get("total_files", 1)
                total_bytes = event.get("total_bytes")
                self._progress.reset(
                    self._task_id,
                    total=total_bytes if total_bytes and total_bytes > 0 else None,
                    completed=0,
                    description=f"Downloading {rel_path} ({idx}/{total_files})",
                )
            elif phase == "file_chunk" and self._progress is not None and self._task_id is not None:
                self._progress.update(self._task_id, advance=int(event.get("bytes", 0)))
        elif self.mode == "sync":
            total = int(event.get("total") or 0)
            if total <= 0:
                return
            self._ensure_progress_started(event)
            if phase == "sync_start":
                self._progress.update(
                    self._task_id,
                    total=total,
                    completed=0,
                    description=f"Loading Harrier ONNX & encoding {total} specs...",
                )
            elif phase == "batch_start":
                batch_ids = event.get("batch_ids") or []
                label = (
                    f"{batch_ids[0]} .. {batch_ids[-1]}"
                    if len(batch_ids) > 1
                    else (batch_ids[0] if batch_ids else "batch")
                )
                self._progress.update(
                    self._task_id,
                    description=f"Encoding [{label}]",
                )
            elif phase == "batch_done":
                self._progress.update(
                    self._task_id,
                    advance=int(event.get("batch_size", 0)),
                )

    def __exit__(self, *_: Any) -> None:
        global _ACTIVE_PROGRESS_CALLBACK, _SUPPRESS_AUTO_SEMANTIC_REFRESH
        _SUPPRESS_AUTO_SEMANTIC_REFRESH = max(0, _SUPPRESS_AUTO_SEMANTIC_REFRESH - 1)
        _ACTIVE_PROGRESS_CALLBACK = self._prev_cb
        if self._progress is not None:
            self._progress.stop()
            self._progress = None
            self._task_id = None


def query_semantic_embeddings(
    conn: sqlite3.Connection,
    query_embedding: bytes | Sequence[float],
    limit: int = 20,
    include_types: Sequence[str] | set[str] | None = None,
    exclude_types: Sequence[str] | set[str] = (),
    tau_min: float = HYBRID_RRF_TAU_MIN,
) -> list[dict[str, Any]]:
    """Scan ``spec_embeddings`` in SQLite via NumPy BLAS (or stdlib fallback) and return top cosine matches."""
    q_blob = query_embedding if isinstance(query_embedding, (bytes, bytearray)) else pack_embedding_f32(query_embedding)
    if not q_blob or len(q_blob) % 4 != 0:
        return []

    type_clauses: list[str] = ["e.type NOT IN ('delta/mutation', 'product/exploration')"]
    type_params: list[str] = []
    if include_types is not None:
        inc = list(include_types)
        if not inc:
            return []
        type_clauses.append(f"e.type IN ({','.join('?' for _ in inc)})")
        type_params.extend(inc)
    exc = list(exclude_types or ())
    if exc:
        type_clauses.append(f"e.type NOT IN ({','.join('?' for _ in exc)})")
        type_params.extend(exc)
    where_sql = " AND ".join(type_clauses)

    try:
        rows = conn.execute(
            f"""
            SELECT e.id, e.type, e.title, e.domain, e.file_path, e.data_json, s.embedding
            FROM spec_embeddings s
            JOIN entities e ON e.id = s.entity_id
            WHERE {where_sql}
            ORDER BY e.id;
            """,
            tuple(type_params),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    if not rows:
        return []

    dim = len(q_blob) // 4
    valid_rows = [r for r in rows if len(r[6]) == len(q_blob)]
    if not valid_rows:
        return []

    has_np = importlib.util.find_spec("numpy") is not None
    scores: list[float]
    if has_np:
        import numpy as np

        q_vec = np.frombuffer(q_blob, dtype="<f4")
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm > 1e-12:
            q_vec = q_vec / q_norm
        matrix = np.frombuffer(b"".join(bytes(r[6]) for r in valid_rows), dtype="<f4").reshape(len(valid_rows), dim)
        scores = [float(x) for x in (matrix @ q_vec)]
    else:
        q_tuple = unpack_embedding_f32(bytes(q_blob))
        q_norm = math.sqrt(math.fsum(x * x for x in q_tuple))
        if q_norm > 1e-12:
            q_tuple = tuple(x / q_norm for x in q_tuple)
        scores = []
        for r in valid_rows:
            d_tuple = unpack_embedding_f32(bytes(r[6]))
            scores.append(math.fsum(a * b for a, b in zip(q_tuple, d_tuple, strict=False)))

    scored_items: list[tuple[float, Any]] = [
        (score, row) for score, row in zip(scores, valid_rows, strict=True) if score >= tau_min
    ]
    scored_items.sort(key=lambda item: (-item[0], str(item[1][0])))

    results: list[dict[str, Any]] = []
    for sem_rank, (cos_score, row) in enumerate(scored_items[:limit], start=1):
        data = orjson.loads(row[5])
        raw_sp = data.get("source_path") or ""
        source_path = raw_sp[0] if isinstance(raw_sp, list) and raw_sp else (raw_sp if isinstance(raw_sp, str) else "")
        results.append(
            {
                "id": row[0],
                "type": row[1],
                "title": row[2],
                "domain": row[3],
                "source_path": source_path,
                "file_path": row[4],
                "rank": -float(cos_score),
                "semantic_score": round(float(cos_score), 6),
                "semantic_rank": sem_rank,
                "match_source": "semantic",
                "data": data,
            }
        )
    return results


def fuse_hybrid_rrf(
    lex_results: list[dict[str, Any]],
    sem_results: list[dict[str, Any]],
    *,
    explicit_ids: Sequence[str] = (),
    and_matched_ids: set[str] | Sequence[str] = (),
    limit: int = 10,
    k0: int = HYBRID_RRF_K0,
    w_lex: float = HYBRID_RRF_W_LEX,
    w_sem: float = HYBRID_RRF_W_SEM,
    tau_min: float = HYBRID_RRF_TAU_MIN,
) -> list[dict[str, Any]]:
    """Fuse FTS5 BM25 lexical results and Harrier semantic results via gated Reciprocal Rank Fusion (RRF)."""
    if not sem_results:
        return lex_results[:limit]

    explicit_upper = {str(eid).upper() for eid in explicit_ids if eid}
    and_set = set(and_matched_ids or ())

    by_id: dict[str, dict[str, Any]] = {}
    lex_rank_map: dict[str, int] = {}
    sem_rank_map: dict[str, int] = {}
    sem_score_map: dict[str, float] = {}

    for idx, item in enumerate(lex_results, start=1):
        eid = str(item["id"])
        by_id[eid] = dict(item)
        lex_rank_map[eid] = idx

    for idx, item in enumerate(sem_results, start=1):
        cos_val = float(item.get("semantic_score", -float(item.get("rank", 0.0))))
        if cos_val < tau_min:
            continue
        eid = str(item["id"])
        if eid not in by_id:
            by_id[eid] = dict(item)
        sem_rank_map[eid] = idx
        sem_score_map[eid] = cos_val

    if not sem_rank_map:
        return lex_results[:limit]

    fused: list[tuple[float, int, str, dict[str, Any]]] = []
    for eid, entry in by_id.items():
        score = 0.0
        l_rank = lex_rank_map.get(eid)
        s_rank = sem_rank_map.get(eid)
        if eid.upper() in explicit_upper or (l_rank is not None and float(entry.get("rank", 0.0)) <= -900.0):
            score += 1.0
        if eid in and_set:
            score += 0.25
        if l_rank is not None:
            score += w_lex / (k0 + l_rank)
        if s_rank is not None:
            score += w_sem / (k0 + s_rank)

        if l_rank is not None and s_rank is not None:
            entry["match_source"] = "hybrid"
            entry["bm25_rank"] = l_rank
            entry["lexical_rank"] = l_rank
            entry["semantic_rank"] = s_rank
            entry["semantic_score"] = round(sem_score_map[eid], 6)
        elif s_rank is not None:
            entry["match_source"] = "semantic"
            entry["semantic_rank"] = s_rank
            entry["semantic_score"] = round(sem_score_map[eid], 6)
        else:
            entry["match_source"] = "lexical"
            entry["bm25_rank"] = l_rank
            entry["lexical_rank"] = l_rank

        entry["rrf_score"] = round(score, 6)
        tie_rank = l_rank if l_rank is not None else (1000 + (s_rank or 999))
        fused.append((score, tie_rank, eid, entry))

    fused.sort(key=lambda item: (-item[0], item[1], item[2]))
    return [item[3] for item in fused[:limit]]
