"""Calibrated BM25 and pre-computed Harrier semantic overlap detection for team memories (CMP-MEMORY-ENGINE)."""

from __future__ import annotations

import logging
import sqlite3
import struct
from pathlib import Path
from typing import Any

from eidos.core.index.graph.fts_query import FTS_COLUMN_WEIGHTS, build_fts_match_query
from eidos.core.lifecycle.memory.format import _sync_index_silently

_logger = logging.getLogger(__name__)

# Empirically calibrated thresholds from EXP-2026-012 Spike 3.
DUP_MEMORY_BM25_THRESHOLD = 13.5
SPEC_OVERLAP_BM25_THRESHOLD = 26.0
DUP_MEMORY_SEMANTIC_THRESHOLD = 0.56
SPEC_OVERLAP_SEMANTIC_THRESHOLD = 0.59


def _load_normalized_spec_embeddings(
    conn: Any,
    *,
    exclude_id: str | None = None,
    expected_blob_len: int | None = None,
) -> list[tuple[str, str, str, str, Any]] | None:
    """Load and L2-normalize ``spec_embeddings`` rows when the semantic index is complete and consistent."""
    import numpy as np

    from eidos.core.index.semantic import is_semantic_index_complete, unpack_embedding_f32

    if not is_semantic_index_complete(conn):
        return None

    expected_rows = conn.execute(
        """
        SELECT COUNT(*) FROM entities e
        JOIN specs_fts f ON f.entity_id = e.id
        WHERE e.type IN ('agent/memory', 'product/policy', 'invariant')
          AND (e.type != 'agent/memory' OR e.status = 'active')
          AND (? IS NULL OR e.id != ?);
        """,
        (exclude_id, exclude_id),
    ).fetchone()
    expected_count = int(expected_rows[0]) if expected_rows else 0

    rows = conn.execute(
        """
        SELECT s.entity_id, s.embedding, e.type, e.title, e.file_path
        FROM spec_embeddings s
        JOIN entities e ON e.id = s.entity_id
        WHERE e.type IN ('agent/memory', 'product/policy', 'invariant')
          AND (e.type != 'agent/memory' OR e.status = 'active')
          AND (? IS NULL OR e.id != ?);
        """,
        (exclude_id, exclude_id),
    ).fetchall()
    if len(rows) < expected_count:
        return None

    expected_dim: int | None = (expected_blob_len // 4) if expected_blob_len is not None else None
    out: list[tuple[str, str, str, str, Any]] = []
    for row in rows:
        blob = row["embedding"]
        if not isinstance(blob, (bytes, bytearray, memoryview)) or len(blob) == 0 or len(blob) % 4 != 0:
            return None
        if expected_blob_len is not None and len(blob) != expected_blob_len:
            return None
        try:
            vec = np.asarray(unpack_embedding_f32(blob), dtype=np.float32)
        except (ValueError, TypeError, struct.error):
            return None
        if expected_dim is None:
            expected_dim = int(vec.shape[0])
        elif int(vec.shape[0]) != expected_dim:
            return None
        v_norm = float(np.linalg.norm(vec))
        if v_norm <= 1e-12:
            return None
        out.append(
            (
                str(row["entity_id"]),
                str(row["type"]),
                str(row["title"] or row["entity_id"]),
                str(row["file_path"] or ""),
                vec / v_norm,
            )
        )
    return out


def _scan_precomputed_semantic_overlaps(
    conn: Any,
    eidos_dir: Path,
    query_text: str,
    *,
    exclude_id: str | None = None,
) -> dict[str, list[dict[str, Any]]] | None:
    """Scan pre-computed ``spec_embeddings`` BLOBs (encoding only 1 query) without ever re-embedding specs."""
    try:
        import numpy as np

        from eidos.core.index.semantic import (
            get_semantic_engine,
            is_semantic_index_complete,
            unpack_embedding_f32,
        )
    except ImportError:  # pragma: no cover
        return None

    if not is_semantic_index_complete(conn):
        return None
    engine = get_semantic_engine(eidos_dir)
    if engine is None:
        return None

    try:
        q_blob = engine.encode_texts([query_text], is_query=True)[0]
        expected_blob_len = len(q_blob)
        q_vec = np.asarray(unpack_embedding_f32(q_blob), dtype=np.float32)
        q_norm = float(np.linalg.norm(q_vec))
        if q_norm <= 1e-12:
            return None
        q_vec = q_vec / q_norm
    except Exception as exc:  # pragma: no cover
        # onnxruntime pybind11 and tokenizers Rust FFI exceptions inherit directly from Exception
        _logger.debug("Semantic query encoding failed during memory overlap scan; falling back to lexical: %s", exc)
        return None

    loaded = _load_normalized_spec_embeddings(conn, exclude_id=exclude_id, expected_blob_len=expected_blob_len)
    if loaded is None:
        return None

    dup_memories: list[dict[str, Any]] = []
    spec_overlaps: list[dict[str, Any]] = []
    for eid, etype, etitle, epath, uvec in loaded:
        cos = float(np.dot(uvec, q_vec))
        if etype == "agent/memory" and cos >= DUP_MEMORY_SEMANTIC_THRESHOLD:
            dup_memories.append(
                {
                    "id": eid,
                    "title": etitle,
                    "file_path": epath,
                    "score": round(cos, 4),
                    "method": "semantic",
                }
            )
        elif etype in ("product/policy", "invariant") and cos >= SPEC_OVERLAP_SEMANTIC_THRESHOLD:
            spec_overlaps.append(
                {
                    "id": eid,
                    "type": etype,
                    "title": etitle,
                    "file_path": epath,
                    "score": round(cos, 4),
                    "method": "semantic",
                }
            )

    dup_memories.sort(key=lambda r: (-r["score"], r["id"]))
    spec_overlaps.sort(key=lambda r: (-r["score"], r["id"]))
    return {"duplicate_memories": dup_memories[:3], "spec_overlaps": spec_overlaps[:3]}


def _scan_bm25_overlaps(
    conn: Any,
    query_text: str,
    *,
    exclude_id: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Scan raw FTS5 BM25 scores (without synthetic -1000/-50 search boosts) against calibrated Spike 3 thresholds."""
    fts_query = build_fts_match_query(query_text, operator="OR", expand_synonyms=False)
    if not fts_query:
        return {"duplicate_memories": [], "spec_overlaps": []}

    weights_sql = ", ".join(str(w) for w in FTS_COLUMN_WEIGHTS)
    dup_memories: list[dict[str, Any]] = []
    spec_overlaps: list[dict[str, Any]] = []

    try:
        mem_rows = conn.execute(
            f"""
            SELECT e.id, e.title, e.file_path, bm25(specs_fts, {weights_sql}) AS raw_rank
            FROM specs_fts
            JOIN entities e ON e.id = specs_fts.entity_id
            WHERE specs_fts MATCH ?
              AND e.type = 'agent/memory'
              AND e.status = 'active'
              AND (? IS NULL OR e.id != ?)
            ORDER BY raw_rank ASC
            LIMIT 5;
            """,
            (fts_query, exclude_id, exclude_id),
        ).fetchall()
    except sqlite3.Error:
        mem_rows = []

    for row in mem_rows:
        hid = str(row["id"] or "")
        if not hid:
            continue
        score = abs(float(row["raw_rank"] or 0.0))
        if score >= DUP_MEMORY_BM25_THRESHOLD:
            dup_memories.append(
                {
                    "id": hid,
                    "title": str(row["title"] or hid),
                    "file_path": str(row["file_path"] or ""),
                    "score": round(score, 2),
                    "method": "bm25",
                }
            )

    try:
        spec_rows = conn.execute(
            f"""
            SELECT e.id, e.type, e.title, e.file_path, bm25(specs_fts, {weights_sql}) AS raw_rank
            FROM specs_fts
            JOIN entities e ON e.id = specs_fts.entity_id
            WHERE specs_fts MATCH ?
              AND e.type IN ('product/policy', 'invariant')
            ORDER BY raw_rank ASC
            LIMIT 5;
            """,
            (fts_query,),
        ).fetchall()
    except sqlite3.Error:
        spec_rows = []

    for row in spec_rows:
        hid = str(row["id"] or "")
        if not hid:
            continue
        score = abs(float(row["raw_rank"] or 0.0))
        if score >= SPEC_OVERLAP_BM25_THRESHOLD:
            spec_overlaps.append(
                {
                    "id": hid,
                    "type": str(row["type"] or ""),
                    "title": str(row["title"] or hid),
                    "file_path": str(row["file_path"] or ""),
                    "score": round(score, 2),
                    "method": "bm25",
                }
            )

    return {"duplicate_memories": dup_memories[:3], "spec_overlaps": spec_overlaps[:3]}


def detect_memory_overlaps(
    eidos_dir: Path,
    title: str,
    summary: str,
    *,
    exclude_id: str | None = None,
    use_semantic: bool = True,
) -> dict[str, list[dict[str, Any]]]:
    """Detect potential duplicate ``MEM-*`` notes and overlaps with formal ``POL-*``/``INV-*`` specs."""
    query_text = f"{title.strip()} {summary.strip()}".strip()
    if not query_text:
        return {"duplicate_memories": [], "spec_overlaps": []}

    idx = _sync_index_silently(eidos_dir)
    conn = idx._get_connection()

    if use_semantic:
        sem_result = _scan_precomputed_semantic_overlaps(conn, eidos_dir, query_text, exclude_id=exclude_id)
        if sem_result is not None:
            return sem_result
    return _scan_bm25_overlaps(conn, query_text, exclude_id=exclude_id)


def _audit_overlaps_for_active_memories(
    conn: Any,
    active_entries: list[dict[str, Any]],
    *,
    use_semantic: bool = True,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute non-blocking duplicate memory pairs and formal spec overlaps across active memories."""
    if not active_entries:
        return [], []

    # Fast pre-computed semantic BLOB scan (0 ONNX inference calls!) when embeddings are complete
    if use_semantic:
        try:
            import numpy as np

            loaded = _load_normalized_spec_embeddings(conn)
            if loaded is not None:
                active_ids = {e["id"] for e in active_entries}
                mem_vecs = [
                    (eid, etitle, uvec)
                    for eid, etype, etitle, _epath, uvec in loaded
                    if etype == "agent/memory" and eid in active_ids
                ]
                spec_vecs = [
                    (eid, etype, etitle, uvec)
                    for eid, etype, etitle, _epath, uvec in loaded
                    if etype in ("product/policy", "invariant")
                ]
                if len(mem_vecs) == len(active_entries):
                    dup_pairs: list[dict[str, Any]] = []
                    for i in range(len(mem_vecs)):
                        for j in range(i + 1, len(mem_vecs)):
                            cos = float(np.dot(mem_vecs[i][2], mem_vecs[j][2]))
                            if cos >= DUP_MEMORY_SEMANTIC_THRESHOLD:
                                a_id, b_id = sorted((mem_vecs[i][0], mem_vecs[j][0]))
                                dup_pairs.append(
                                    {"memory_a": a_id, "memory_b": b_id, "score": round(cos, 4), "method": "semantic"}
                                )
                    spec_overlaps: list[dict[str, Any]] = []
                    for mid, _mtitle, mvec in mem_vecs:
                        for sid, stype, stitle, svec in spec_vecs:
                            cos = float(np.dot(mvec, svec))
                            if cos >= SPEC_OVERLAP_SEMANTIC_THRESHOLD:
                                spec_overlaps.append(
                                    {
                                        "memory_id": mid,
                                        "spec_id": sid,
                                        "spec_type": stype,
                                        "spec_title": stitle,
                                        "score": round(cos, 4),
                                        "method": "semantic",
                                    }
                                )
                    dup_pairs.sort(key=lambda r: (-r["score"], r["memory_a"], r["memory_b"]))
                    spec_overlaps.sort(key=lambda r: (-r["score"], r["memory_id"], r["spec_id"]))
                    return dup_pairs, spec_overlaps
        except (ImportError, sqlite3.Error, ValueError, TypeError, struct.error, OSError) as exc:
            _logger.debug("Semantic audit overlap scan unavailable; falling back to lexical: %s", exc)

    # Deterministic FTS5 BM25 fallback
    seen_pairs: set[tuple[str, str]] = set()
    dup_pairs = []
    spec_overlaps = []
    for entry in active_entries:
        mid = entry["id"]
        q = f"{entry['title']} {entry['summary']}".strip()
        if not q:
            continue
        overlaps = _scan_bm25_overlaps(conn, q, exclude_id=mid)
        for dup in overlaps["duplicate_memories"]:
            pair = (min(mid, dup["id"]), max(mid, dup["id"]))
            if pair not in seen_pairs:
                seen_pairs.add(pair)
                dup_pairs.append({"memory_a": pair[0], "memory_b": pair[1], "score": dup["score"], "method": "bm25"})
        for ov in overlaps["spec_overlaps"]:
            spec_overlaps.append(
                {
                    "memory_id": mid,
                    "spec_id": ov["id"],
                    "spec_type": ov["type"],
                    "spec_title": ov["title"],
                    "score": ov["score"],
                    "method": "bm25",
                }
            )
    dup_pairs.sort(key=lambda r: (-r["score"], r["memory_a"], r["memory_b"]))
    spec_overlaps.sort(key=lambda r: (-r["score"], r["memory_id"], r["spec_id"]))
    return dup_pairs, spec_overlaps
