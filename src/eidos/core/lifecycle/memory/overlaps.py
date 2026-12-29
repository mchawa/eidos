"""Calibrated BM25 and pre-computed Harrier semantic overlap detection for team memories (CMP-MEMORY-ENGINE)."""

from __future__ import annotations

import logging
import sqlite3
import struct
from pathlib import Path
from typing import Any

from eidos.core.index.graph.fts_query import _FTS_STOP_WORDS, FTS_COLUMN_WEIGHTS, build_fts_match_query
from eidos.core.lifecycle.memory.format import _sync_index_silently

_logger = logging.getLogger(__name__)

# Empirically calibrated thresholds from EXP-2026-012 Spike 3.
DUP_MEMORY_BM25_THRESHOLD = 13.5
SPEC_OVERLAP_BM25_THRESHOLD = 26.0
DUP_MEMORY_SEMANTIC_THRESHOLD = 0.56
SPEC_OVERLAP_SEMANTIC_THRESHOLD = 0.59


_INACTIVE_STATUS_SQL = "('deprecated', 'retired', 'archived', 'superseded', 'rejected')"
_ACTIVE_SPEC_ENTITY_SQL = (
    f"LOWER(COALESCE(e.status, 'active')) NOT IN {_INACTIVE_STATUS_SQL} "
    "AND (e.type != 'invariant' OR NOT EXISTS ("
    "SELECT 1 FROM entities _p "
    "WHERE _p.id = json_extract(e.data_json, '$.source_id') "
    f"AND LOWER(COALESCE(_p.status, 'active')) IN {_INACTIVE_STATUS_SQL}))"
)


def _load_normalized_spec_embeddings(
    conn: Any,
    *,
    exclude_id: str | None = None,
    expected_blob_len: int | None = None,
) -> list[tuple[str, str, str, str, Any]] | None:
    """Load and L2-normalize ``spec_embeddings`` rows when the semantic index is complete and consistent."""
    import numpy as np

    from eidos.core.index.semantic import HARRIER_MODEL_ID, is_semantic_index_complete, unpack_embedding_f32

    if not is_semantic_index_complete(conn):
        return None

    try:
        expected_rows = conn.execute(
            f"""
            SELECT COUNT(*) FROM entities e
            JOIN specs_fts f ON f.entity_id = e.id
            WHERE e.type IN ('agent/memory', 'product/policy', 'invariant')
              AND (e.type != 'agent/memory' OR e.status = 'active')
              AND {_ACTIVE_SPEC_ENTITY_SQL}
              AND (? IS NULL OR e.id != ?);
            """,
            (exclude_id, exclude_id),
        ).fetchone()
        expected_count = int(expected_rows[0]) if expected_rows else 0

        rows = conn.execute(
            f"""
            SELECT s.entity_id, s.embedding, e.type, e.title, e.file_path
            FROM spec_embeddings s
            JOIN entities e ON e.id = s.entity_id
            JOIN specs_fts f ON f.entity_id = e.id
            WHERE e.type IN ('agent/memory', 'product/policy', 'invariant')
              AND (e.type != 'agent/memory' OR e.status = 'active')
              AND {_ACTIVE_SPEC_ENTITY_SQL}
              AND s.model_id = ?
              AND (COALESCE(e.embed_sha256, '') = '' OR s.content_sha256 = e.embed_sha256)
              AND (? IS NULL OR e.id != ?);
            """,
            (HARRIER_MODEL_ID, exclude_id, exclude_id),
        ).fetchall()
    except sqlite3.Error:
        return None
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


_OVERLAP_STOPWORDS = _FTS_STOP_WORDS | frozenset(
    {
        "must",
        "should",
        "only",
        "also",
        "never",
        "always",
        "before",
        "after",
        "using",
        "used",
        "use",
        "make",
        "sure",
        "code",
        "does",
    }
)
DUP_MEMORY_LEXICAL_DICE_THRESHOLD = 0.55
SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD = 0.50
SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD = 0.70


def _tokenize_overlap_terms(text: str) -> set[str]:
    """Extract normalized significant alphanumeric tokens (>= 3 chars, stopwords removed) for corpus-independent overlap checks."""
    import re

    return {
        tok for tok in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(tok) >= 3 and tok not in _OVERLAP_STOPWORDS
    }


def _lexical_overlap_metrics(query_tokens: set[str], doc_tokens: set[str]) -> tuple[int, float, float]:
    """Return ``(shared_count, dice_similarity, query_coverage)`` between two token sets."""
    if not query_tokens or not doc_tokens:
        return 0, 0.0, 0.0
    shared = len(query_tokens & doc_tokens)
    if shared == 0:
        return 0, 0.0, 0.0
    dice = (2.0 * shared) / (len(query_tokens) + len(doc_tokens))
    q_cov = shared / len(query_tokens)
    return shared, dice, q_cov


def _is_lexical_duplicate(shared: int, dice: float) -> bool:
    return (shared >= 3 and dice >= DUP_MEMORY_LEXICAL_DICE_THRESHOLD) or (shared >= 2 and dice >= 0.80)


def _scan_bm25_overlaps(
    conn: Any,
    query_text: str,
    *,
    exclude_id: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Scan raw FTS5 BM25 scores supplemented by corpus-size-independent lexical token similarity."""
    fts_query = build_fts_match_query(query_text, operator="OR", expand_synonyms=False)
    if not fts_query:
        return {"duplicate_memories": [], "spec_overlaps": []}

    query_tokens = _tokenize_overlap_terms(query_text)
    weights_sql = ", ".join(str(w) for w in FTS_COLUMN_WEIGHTS)
    dup_memories: list[dict[str, Any]] = []
    spec_overlaps: list[dict[str, Any]] = []

    try:
        mem_rows = conn.execute(
            f"""
            SELECT e.id, e.title, e.file_path,
                   specs_fts.title AS fts_title,
                   specs_fts.jtbd_or_rule AS fts_rule,
                   specs_fts.body_text AS fts_body,
                   bm25(specs_fts, {weights_sql}) AS raw_rank
            FROM specs_fts
            JOIN entities e ON e.id = specs_fts.entity_id
            WHERE specs_fts MATCH ?
              AND e.type = 'agent/memory'
              AND e.status = 'active'
              AND (? IS NULL OR e.id != ?)
            ORDER BY raw_rank ASC
            LIMIT 25;
            """,
            (fts_query, exclude_id, exclude_id),
        ).fetchall()
    except sqlite3.Error:
        mem_rows = []

    for row in mem_rows:
        hid = str(row["id"] or "")
        if not hid:
            continue
        bm25_score = abs(float(row["raw_rank"] or 0.0))
        cand_title_rule = f"{row['fts_title'] or row['title'] or ''} {row['fts_rule'] or ''}".strip()
        cand_full = f"{cand_title_rule} {row['fts_body'] or ''}".strip()
        shared_tr, dice_tr, _ = _lexical_overlap_metrics(query_tokens, _tokenize_overlap_terms(cand_title_rule))
        shared_full, dice_full, _ = _lexical_overlap_metrics(query_tokens, _tokenize_overlap_terms(cand_full))
        qualifying_dices = [
            dice
            for shared, dice in ((shared_tr, dice_tr), (shared_full, dice_full))
            if _is_lexical_duplicate(shared, dice)
        ]
        lexical_dup = bool(qualifying_dices)
        best_dice = max(qualifying_dices) if qualifying_dices else 0.0
        if bm25_score >= DUP_MEMORY_BM25_THRESHOLD or lexical_dup:
            dup_memories.append(
                {
                    "id": hid,
                    "title": str(row["title"] or hid),
                    "file_path": str(row["file_path"] or ""),
                    "score": round(bm25_score if bm25_score >= DUP_MEMORY_BM25_THRESHOLD else best_dice, 4),
                    "method": "bm25" if bm25_score >= DUP_MEMORY_BM25_THRESHOLD else "lexical",
                }
            )

    try:
        spec_rows = conn.execute(
            f"""
            SELECT e.id, e.type, e.title, e.file_path,
                   specs_fts.title AS fts_title,
                   specs_fts.jtbd_or_rule AS fts_rule,
                   specs_fts.body_text AS fts_body,
                   bm25(specs_fts, {weights_sql}) AS raw_rank
            FROM specs_fts
            JOIN entities e ON e.id = specs_fts.entity_id
            WHERE specs_fts MATCH ?
              AND e.type IN ('product/policy', 'invariant')
              AND {_ACTIVE_SPEC_ENTITY_SQL}
            ORDER BY raw_rank ASC
            LIMIT 25;
            """,
            (fts_query,),
        ).fetchall()
    except sqlite3.Error:
        spec_rows = []

    for row in spec_rows:
        hid = str(row["id"] or "")
        if not hid:
            continue
        bm25_score = abs(float(row["raw_rank"] or 0.0))
        cand_text = f"{row['fts_title'] or row['title'] or ''} {row['fts_rule'] or ''} {row['fts_body'] or ''}".strip()
        shared, dice, q_cov = _lexical_overlap_metrics(query_tokens, _tokenize_overlap_terms(cand_text))
        lexical_spec = shared >= 4 and (
            dice >= SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD or q_cov >= SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD
        )
        if bm25_score >= SPEC_OVERLAP_BM25_THRESHOLD or lexical_spec:
            spec_overlaps.append(
                {
                    "id": hid,
                    "type": str(row["type"] or ""),
                    "title": str(row["title"] or hid),
                    "file_path": str(row["file_path"] or ""),
                    "score": round(
                        bm25_score if bm25_score >= SPEC_OVERLAP_BM25_THRESHOLD else max(dice, q_cov),
                        4,
                    ),
                    "method": "bm25" if bm25_score >= SPEC_OVERLAP_BM25_THRESHOLD else "lexical",
                }
            )

    dup_memories.sort(key=lambda r: (0 if r["method"] == "bm25" else 1, -r["score"], r["id"]))
    spec_overlaps.sort(key=lambda r: (0 if r["method"] == "bm25" else 1, -r["score"], r["id"]))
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
                dup_pairs.append(
                    {
                        "memory_a": pair[0],
                        "memory_b": pair[1],
                        "score": dup["score"],
                        "method": dup.get("method", "bm25"),
                    }
                )
        for ov in overlaps["spec_overlaps"]:
            spec_overlaps.append(
                {
                    "memory_id": mid,
                    "spec_id": ov["id"],
                    "spec_type": ov["type"],
                    "spec_title": ov["title"],
                    "score": ov["score"],
                    "method": ov.get("method", "bm25"),
                }
            )
    dup_pairs.sort(key=lambda r: (-r["score"], r["memory_a"], r["memory_b"]))
    spec_overlaps.sort(key=lambda r: (-r["score"], r["memory_id"], r["spec_id"]))
    return dup_pairs, spec_overlaps
