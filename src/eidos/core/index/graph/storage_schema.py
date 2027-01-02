"""Canonical SQLite cache DDL, active entity views, and atomic schema migrations (CMP-GRAPH-STORAGE).

Layer 1 module (imports ``storage_locks`` only; zero filesystem mutations, zero ``sqlite3.connect`` calls).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage_locks import (
    _FACADE_DEFAULTS,
    _advisory_db_lock,
    _immediate_write_transaction,
    _is_corrupt_database_error,
    _resolve_storage_facade,
)

INACTIVE_ENTITY_STATUSES: tuple[str, ...] = ("deprecated", "retired", "archived", "superseded", "rejected")
_INACTIVE_ENTITY_STATUSES: frozenset[str] = frozenset(INACTIVE_ENTITY_STATUSES)
_INACTIVE_STATUS_SQL_LIST: str = ", ".join(f"'{s}'" for s in INACTIVE_ENTITY_STATUSES)


def is_active_entity_status(status: Any) -> bool:
    """Return True when ``status`` represents an active living-specification entity."""
    return str(status or "active").strip().lower() not in _INACTIVE_ENTITY_STATUSES


# Canonical schema version shared across ArchitecturalIndex, SpecValidator, and DriftDetector (DLT-2026-230).
SCHEMA_VERSION = "2.29.0"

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

_TEST_BINDING_CACHE_VERSION = "5"
_CODE_SYMBOL_CACHE_VERSION = "6"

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
    payload_json TEXT NOT NULL,
    sha256 TEXT NOT NULL DEFAULT ''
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
    schema_ver = _resolve_storage_facade("SCHEMA_VERSION", SCHEMA_VERSION)
    emb_schema_ver = _resolve_storage_facade("EMBEDDING_SCHEMA_VERSION", EMBEDDING_SCHEMA_VERSION)
    existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
    user_tables = {t for t in existing_tables if not t.startswith(("sqlite_", "specs_fts_", "file_tokens_fts_"))}
    if user_tables == set(_MANAGED_TABLES) and "metadata" in existing_tables and has_active_entity_views(conn):
        row = _read_metadata_value_safe(conn, "schema_version")
        if row == schema_ver:
            tbc_val = _read_metadata_value_safe(conn, "test_binding_cache_ver")
            csc_val = _read_metadata_value_safe(conn, "code_symbol_cache_ver")
            emb_val = _read_metadata_value_safe(conn, _EMBEDDING_SCHEMA_VERSION_KEY)
            if (
                tbc_val == _TEST_BINDING_CACHE_VERSION
                and csc_val == _CODE_SYMBOL_CACHE_VERSION
                and emb_val == emb_schema_ver
                and _has_compatible_spec_embeddings_schema(conn)
            ):
                return True
    return False


def _apply_cache_schema_ddl(conn: sqlite3.Connection) -> None:
    """Initialize or migrate ``conn`` to ``SCHEMA_VERSION`` atomically (caller holds advisory lock when file-backed)."""
    is_current = _resolve_storage_facade("_is_schema_current", _is_schema_current)
    if is_current(conn):
        return
    schema_ver = _resolve_storage_facade("SCHEMA_VERSION", SCHEMA_VERSION)
    emb_schema_ver = _resolve_storage_facade("EMBEDDING_SCHEMA_VERSION", EMBEDDING_SCHEMA_VERSION)
    schema_stmts = _resolve_storage_facade("_CACHE_SCHEMA_STATEMENTS", _CACHE_SCHEMA_STATEMENTS)
    write_tx = _resolve_storage_facade("_immediate_write_transaction", _immediate_write_transaction)
    managed_set = set(_MANAGED_TABLES)
    with write_tx(conn):
        existing_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table';")}
        user_tables = {t for t in existing_tables if not t.startswith(("sqlite_", "specs_fts_", "file_tokens_fts_"))}
        has_metadata = "metadata" in existing_tables
        stored_version = _read_metadata_value_safe(conn, "schema_version") if has_metadata else None
        stored_emb_ver = _read_metadata_value_safe(conn, _EMBEDDING_SCHEMA_VERSION_KEY) if has_metadata else None
        has_spec_embeddings = "spec_embeddings" in existing_tables
        spec_embeddings_compatible = has_spec_embeddings and _has_compatible_spec_embeddings_schema(conn)

        # Path 1: All 19 managed tables present on current SCHEMA_VERSION (atomic in-place version maintenance)
        if user_tables == managed_set and has_metadata and stored_version == schema_ver:
            if not has_active_entity_views(conn):
                for view_stmt in _ACTIVE_ENTITY_VIEW_STATEMENTS:
                    conn.execute(view_stmt)
            tbc_val = _read_metadata_value_safe(conn, "test_binding_cache_ver")
            csc_val = _read_metadata_value_safe(conn, "code_symbol_cache_ver")
            needs_tbc = tbc_val != _TEST_BINDING_CACHE_VERSION
            needs_csc = csc_val != _CODE_SYMBOL_CACHE_VERSION
            needs_emb = stored_emb_ver != emb_schema_ver or not spec_embeddings_compatible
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
                    and emb_schema_ver == _INITIAL_EMBEDDING_SCHEMA_VERSION
                ):
                    # One-time non-destructive adoption on an existing current-SCHEMA_VERSION v1 database
                    conn.execute(
                        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
                        (_EMBEDDING_SCHEMA_VERSION_KEY, emb_schema_ver),
                    )
                else:
                    conn.execute("DROP TABLE IF EXISTS spec_embeddings;")
                    conn.execute(_SPEC_EMBEDDINGS_DDL)
                    conn.execute(
                        "INSERT OR REPLACE INTO metadata (key, value) VALUES (?, ?);",
                        (_EMBEDDING_SCHEMA_VERSION_KEY, emb_schema_ver),
                    )
            return

        # Path 2: Fresh DB, SCHEMA_VERSION mismatch, extra unmanaged tables, or partial managed-table subset
        extra_tables = user_tables - managed_set
        full_rebuild = bool(user_tables) and (stored_version != schema_ver or bool(extra_tables))
        preserve_embeddings = spec_embeddings_compatible and stored_emb_ver == emb_schema_ver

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

        for stmt in schema_stmts:
            conn.execute(stmt)

        conn.execute(
            "INSERT OR REPLACE INTO metadata (key, value) VALUES ('schema_version', ?);",
            (schema_ver,),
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
            (_EMBEDDING_SCHEMA_VERSION_KEY, emb_schema_ver),
        )


def ensure_cache_schema(conn: sqlite3.Connection, db_path: Path | None = None) -> None:
    """Ensure ``conn`` has the canonical ``SCHEMA_VERSION`` tables, serializing DDL on ``index.db.lock``."""
    is_current = _resolve_storage_facade("_is_schema_current", _is_schema_current)
    if is_current(conn):
        return
    resolved_db = db_path
    if resolved_db is None:
        db_list = conn.execute("PRAGMA database_list;").fetchall()
        main_file = str(db_list[0][2] or "") if db_list else ""
        if main_file and main_file != ":memory:":
            resolved_db = Path(main_file).resolve()
    advisory_lock = _resolve_storage_facade("_advisory_db_lock", _advisory_db_lock)
    apply_ddl = _resolve_storage_facade("_apply_cache_schema_ddl", _apply_cache_schema_ddl)
    if resolved_db is not None:
        with advisory_lock(resolved_db, non_blocking=False, notify_wait=True):
            apply_ddl(conn)
    else:
        apply_ddl(conn)


_FACADE_DEFAULTS.update(
    {
        "EMBEDDING_SCHEMA_VERSION": EMBEDDING_SCHEMA_VERSION,
        "SCHEMA_VERSION": SCHEMA_VERSION,
        "_CACHE_SCHEMA_STATEMENTS": _CACHE_SCHEMA_STATEMENTS,
        "_apply_cache_schema_ddl": _apply_cache_schema_ddl,
        "_is_schema_current": _is_schema_current,
        "ensure_cache_schema": ensure_cache_schema,
    }
)
