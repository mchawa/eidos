"""Embedded SQLite storage facade and pure SQL/JSON/provenance/resolver primitives (CMP-GRAPH-STORAGE).

Layer 4 public facade over the strictly acyclic ``storage_locks -> storage_schema -> storage_conn -> storage_caches -> storage``
decomposition (zero filesystem mutations and zero ``sqlite3.connect(...)`` calls in this facade; ``storage_conn.py`` is the
sole production ``sqlite3.connect(...)`` chokepoint).
"""

from __future__ import annotations

import contextlib
import os as os
import sqlite3 as sqlite3
import time as time
from collections.abc import Iterable
from pathlib import PurePath
from typing import Any, TypeVar

import orjson

from eidos.core.index.graph.storage_caches import _PARSED_SPEC_MEM_CACHE as _PARSED_SPEC_MEM_CACHE
from eidos.core.index.graph.storage_caches import _opportunistic_cache_read as _opportunistic_cache_read
from eidos.core.index.graph.storage_caches import _opportunistic_cache_write as _opportunistic_cache_write
from eidos.core.index.graph.storage_caches import _reconstruct_spec_doc_from_json as _reconstruct_spec_doc_from_json
from eidos.core.index.graph.storage_caches import clone_spec_document as clone_spec_document
from eidos.core.index.graph.storage_caches import get_cached_spec_document as get_cached_spec_document
from eidos.core.index.graph.storage_caches import load_memory_freshness_cache as load_memory_freshness_cache
from eidos.core.index.graph.storage_caches import load_mermaid_validation_cache as load_mermaid_validation_cache
from eidos.core.index.graph.storage_caches import load_public_surface_cache as load_public_surface_cache
from eidos.core.index.graph.storage_caches import load_spec_validation_cache as load_spec_validation_cache
from eidos.core.index.graph.storage_caches import load_test_binding_cache as load_test_binding_cache
from eidos.core.index.graph.storage_caches import save_memory_freshness_cache as save_memory_freshness_cache
from eidos.core.index.graph.storage_caches import save_mermaid_validation_cache as save_mermaid_validation_cache
from eidos.core.index.graph.storage_caches import save_public_surface_cache as save_public_surface_cache
from eidos.core.index.graph.storage_caches import save_spec_validation_cache as save_spec_validation_cache
from eidos.core.index.graph.storage_caches import save_test_binding_cache as save_test_binding_cache
from eidos.core.index.graph.storage_conn import _is_readonly_sqlite_error as _is_readonly_sqlite_error
from eidos.core.index.graph.storage_conn import _open_readonly_cache_connection as _open_readonly_cache_connection
from eidos.core.index.graph.storage_conn import _open_readonly_validated_db as _open_readonly_validated_db
from eidos.core.index.graph.storage_conn import _unlink_cache_files as _unlink_cache_files
from eidos.core.index.graph.storage_conn import open_cache_connection as open_cache_connection
from eidos.core.index.graph.storage_conn import open_validated_cache_connection as open_validated_cache_connection
from eidos.core.index.graph.storage_locks import _FACADE_DEFAULTS as _FACADE_DEFAULTS
from eidos.core.index.graph.storage_locks import _HELD_DB_LOCKS as _HELD_DB_LOCKS
from eidos.core.index.graph.storage_locks import _PROCESS_DB_LOCKS as _PROCESS_DB_LOCKS
from eidos.core.index.graph.storage_locks import _PROCESS_DB_LOCKS_GUARD as _PROCESS_DB_LOCKS_GUARD
from eidos.core.index.graph.storage_locks import _READONLY_ERRNOS as _READONLY_ERRNOS
from eidos.core.index.graph.storage_locks import _WIN_DB_LOCK_OFFSET as _WIN_DB_LOCK_OFFSET
from eidos.core.index.graph.storage_locks import ValidatedCacheDb as ValidatedCacheDb
from eidos.core.index.graph.storage_locks import _acquire_os_file_lock as _acquire_os_file_lock
from eidos.core.index.graph.storage_locks import _advisory_db_lock as _advisory_db_lock
from eidos.core.index.graph.storage_locks import _clear_lock_payload as _clear_lock_payload
from eidos.core.index.graph.storage_locks import _db_lock_path as _db_lock_path
from eidos.core.index.graph.storage_locks import _format_lock_wait_message as _format_lock_wait_message
from eidos.core.index.graph.storage_locks import _get_process_db_lock as _get_process_db_lock
from eidos.core.index.graph.storage_locks import _immediate_write_transaction as _immediate_write_transaction
from eidos.core.index.graph.storage_locks import _is_corrupt_database_error as _is_corrupt_database_error
from eidos.core.index.graph.storage_locks import _is_memory_db_path as _is_memory_db_path
from eidos.core.index.graph.storage_locks import _is_readonly_os_error as _is_readonly_os_error
from eidos.core.index.graph.storage_locks import _read_lock_holder as _read_lock_holder
from eidos.core.index.graph.storage_locks import _release_os_file_lock as _release_os_file_lock
from eidos.core.index.graph.storage_locks import _resolve_conn_db_path as _resolve_conn_db_path
from eidos.core.index.graph.storage_locks import _resolve_storage_facade as _resolve_storage_facade
from eidos.core.index.graph.storage_locks import _try_os_lock as _try_os_lock
from eidos.core.index.graph.storage_locks import _validate_cache_db_path as _validate_cache_db_path
from eidos.core.index.graph.storage_locks import _write_lock_holder as _write_lock_holder
from eidos.core.index.graph.storage_locks import _write_lock_payload as _write_lock_payload
from eidos.core.index.graph.storage_locks import resolve_repo_root_from_conn as resolve_repo_root_from_conn
from eidos.core.index.graph.storage_locks import validate_cache_db as validate_cache_db
from eidos.core.index.graph.storage_schema import _ACTIVE_ENTITY_VIEW_STATEMENTS as _ACTIVE_ENTITY_VIEW_STATEMENTS
from eidos.core.index.graph.storage_schema import _CACHE_SCHEMA_DDL as _CACHE_SCHEMA_DDL
from eidos.core.index.graph.storage_schema import _CACHE_SCHEMA_STATEMENTS as _CACHE_SCHEMA_STATEMENTS
from eidos.core.index.graph.storage_schema import _CODE_SYMBOL_CACHE_VERSION as _CODE_SYMBOL_CACHE_VERSION
from eidos.core.index.graph.storage_schema import _EMBEDDING_SCHEMA_VERSION_KEY as _EMBEDDING_SCHEMA_VERSION_KEY
from eidos.core.index.graph.storage_schema import _INACTIVE_ENTITY_STATUSES as _INACTIVE_ENTITY_STATUSES
from eidos.core.index.graph.storage_schema import _INACTIVE_STATUS_SQL_LIST as _INACTIVE_STATUS_SQL_LIST
from eidos.core.index.graph.storage_schema import _INITIAL_EMBEDDING_SCHEMA_VERSION as _INITIAL_EMBEDDING_SCHEMA_VERSION
from eidos.core.index.graph.storage_schema import _MANAGED_TABLES as _MANAGED_TABLES
from eidos.core.index.graph.storage_schema import _MANAGED_VIEWS as _MANAGED_VIEWS
from eidos.core.index.graph.storage_schema import _SPEC_EMBEDDINGS_DDL as _SPEC_EMBEDDINGS_DDL
from eidos.core.index.graph.storage_schema import _SPEC_EMBEDDINGS_SCHEMA as _SPEC_EMBEDDINGS_SCHEMA
from eidos.core.index.graph.storage_schema import _TEST_BINDING_CACHE_VERSION as _TEST_BINDING_CACHE_VERSION
from eidos.core.index.graph.storage_schema import EMBEDDING_SCHEMA_VERSION as EMBEDDING_SCHEMA_VERSION
from eidos.core.index.graph.storage_schema import INACTIVE_ENTITY_STATUSES as INACTIVE_ENTITY_STATUSES
from eidos.core.index.graph.storage_schema import SCHEMA_VERSION as SCHEMA_VERSION
from eidos.core.index.graph.storage_schema import _apply_cache_schema_ddl as _apply_cache_schema_ddl
from eidos.core.index.graph.storage_schema import (
    _has_compatible_spec_embeddings_schema as _has_compatible_spec_embeddings_schema,
)
from eidos.core.index.graph.storage_schema import _is_schema_current as _is_schema_current
from eidos.core.index.graph.storage_schema import _read_metadata_value_safe as _read_metadata_value_safe
from eidos.core.index.graph.storage_schema import ensure_cache_schema as ensure_cache_schema
from eidos.core.index.graph.storage_schema import has_active_entity_views as has_active_entity_views
from eidos.core.index.graph.storage_schema import is_active_entity_status as is_active_entity_status

_T = TypeVar("_T")

SQLITE_IN_CHUNK = 400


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
