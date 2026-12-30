"""Full-text FTS5 BM25 lexical search, symbol lookup, and repo-map projection (CMP-FTS-QUERY-ENGINE)."""

from __future__ import annotations

import math
import posixpath
import re
import sqlite3
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.indexer import CodeSymbol, get_ast_indexer
from eidos.core.index.ast.lexers import blank_comments_outside_strings
from eidos.core.index.graph.storage import (
    _INACTIVE_STATUS_SQL_LIST,
    escape_sql_like,
    has_active_entity_views,
    iter_sqlite_chunks,
    parse_json_dict,
    provenance_to_confidence,
    resolve_repo_root_from_conn,
)
from eidos.core.index.graph.storage import (
    NON_AST_SYMBOL_KINDS as _NON_AST_SYMBOL_KINDS,
)
from eidos.core.index.graph.storage import (
    resolve_symbol_locations_in_db as resolve_symbol_locations_in_db,
)
from eidos.core.spec.models import ENTITY_PREFIX_REGISTRY

# FTS5 ``bm25()`` weights are positional over *every* declared column of ``specs_fts``, including the UNINDEXED
# ``entity_id`` column, so the first weight must be a placeholder. Order: entity_id, title, jtbd_or_rule, body_text,
# keywords, symbols. Short, high-signal fields outrank long prose bodies (DEC-INDEX-FTS-RETRIEVAL-HYGIENE).
FTS_COLUMN_WEIGHTS: tuple[float, ...] = (0.0, 4.0, 2.0, 1.0, 2.0, 2.0)

# Entity types that get_tiered_context_slice can surface from a task prompt. Restricting the BM25 candidate pool to
# these types keeps historical SpecDeltas and explorations from consuming the top-k slots while allowing personas
# and design entities to expand to their governing capabilities and containers.
PRIMARY_TASK_SLICE_ENTITY_TYPES: tuple[str, ...] = (
    "tech/container",
    "tech/component",
    "tech/contract",
    "product/capability",
    "product/policy",
    "invariant",
    "product/domain",
    "design/system",
)

SECONDARY_TASK_SLICE_ENTITY_TYPES: tuple[str, ...] = (
    "product/persona",
    "design/client",
    "design/ui-component",
    "design/screen",
    "design/flow",
)

TASK_SLICE_ENTITY_TYPES: tuple[str, ...] = (
    *PRIMARY_TASK_SLICE_ENTITY_TYPES,
    *SECONDARY_TASK_SLICE_ENTITY_TYPES,
)

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_IDENTIFIER_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_ENTITY_ID_TOKEN_RE = re.compile(
    rf"\b(?:{'|'.join(re.escape(p.rstrip('-')) for p in ENTITY_PREFIX_REGISTRY)})-[A-Za-z0-9_-]+\b",
    re.IGNORECASE,
)

_FTS_STOP_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "both",
        "but",
        "by",
        "can",
        "do",
        "does",
        "each",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "make",
        "more",
        "must",
        "no",
        "not",
        "of",
        "on",
        "only",
        "or",
        "other",
        "our",
        "out",
        "over",
        "per",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "up",
        "use",
        "using",
        "very",
        "via",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "will",
        "with",
        "within",
        "without",
        "would",
    }
)


def split_identifier(token: str) -> list[str]:
    """Split a snake_case / camelCase / PascalCase identifier into lowercase sub-tokens.

    ``get_tiered_context_slice`` -> ``[get, tiered, context, slice]``; ``ArchitecturalIndex`` ->
    ``[architectural, index]``; ``HTTPServer`` -> ``[http, server]``. Plain words return ``[word]``.
    """
    if "_" not in token and token and token.isascii() and (len(token) == 1 or token.islower() or token[1:].islower()):
        return [token.lower()]
    parts: list[str] = []
    for chunk in token.split("_"):
        if chunk:
            for p in _CAMEL_BOUNDARY_RE.split(chunk):
                if p:
                    parts.append(p.lower())
    return parts


def compound_identifier_subtokens(text: str) -> str:
    """Return the de-compounded sub-tokens of every camelCase / snake_case identifier found in ``text``.

    Only compound identifiers contribute (plain words are already tokenized by ``unicode61``), so the output is a
    compact, order-preserving, de-duplicated supplement for the FTS ``symbols`` column.
    """
    seen: dict[str, None] = {}
    for ident in dict.fromkeys(_IDENTIFIER_RE.findall(text or "")):
        if "_" not in ident and (len(ident) == 1 or ident.islower() or ident[1:].islower()):
            continue
        parts = split_identifier(ident)
        if len(parts) > 1:
            for part in parts:
                seen.setdefault(part, None)
    return " ".join(seen)


_ARCHITECTURAL_SYNONYM_MAP: dict[str, tuple[str, ...]] = {
    "adr": ("decision", "decisions", "pol", "002"),
    "adrs": ("decision", "decisions", "pol", "002"),
    "airgapped": ("offline", "local", "zero", "ai", "call", "dependency", "pol", "004"),
    "offline": ("airgapped", "local", "zero", "ai", "call", "dependency", "pol", "004"),
    "llm": ("ai", "call", "dependency", "pol", "004"),
    "neural": ("semantic", "embedding", "onnx", "harrier"),
    "vector": ("semantic", "embedding", "onnx", "cosine"),
    "embeddings": ("semantic", "embedding", "onnx", "harrier"),
    "cyclic": ("circular", "cycle", "dag", "acyclic"),
    "circular": ("cyclic", "cycle", "dag", "acyclic"),
    "cycle": ("cyclic", "circular", "dag", "acyclic"),
    "acyclic": ("cyclic", "circular", "cycle", "dag"),
    "dag": ("cyclic", "circular", "cycle", "acyclic"),
    "orphan": ("unmapped", "untracked", "tombstone", "drift", "deletion"),
    "orphaned": ("unmapped", "untracked", "tombstone", "drift", "deletion"),
    "dangling": ("orphan", "tombstone", "broken", "reference"),
    "tombstone": ("orphan", "orphaned", "dangling", "deletion"),
    "stale": ("outdated", "dirty", "mtime", "sha256", "sync"),
    "invalidation": ("stale", "dirty", "mtime", "sha256", "cache"),
    "mtime": ("stale", "invalidation", "dirty", "cache"),
    "truncation": ("budget", "token", "guardrails", "trim", "evict"),
    "eviction": ("budget", "token", "guardrails", "trim", "pop"),
    "breaking": ("contract", "compatibility", "version", "interface"),
    "semver": ("version", "contract", "compatibility"),
}


def expand_architectural_synonyms(text: str) -> str:
    """Return deterministic Eidos architectural synonym tokens for conceptual query or keyword terms."""
    seen: dict[str, None] = {}
    for tok in re.findall(r"\w+", text or ""):
        for part in split_identifier(tok):
            for syn in _ARCHITECTURAL_SYNONYM_MAP.get(part, ()):
                seen.setdefault(syn, None)
        lowered = tok.lower()
        for syn in _ARCHITECTURAL_SYNONYM_MAP.get(lowered, ()):
            seen.setdefault(syn, None)
    return " ".join(seen)


def build_fts_match_query(text: str, operator: str = "OR", expand_synonyms: bool = False) -> str:
    """Translate a free-text prompt into a deterministic FTS5 prefix query with stop-word filtering.

    Supports ``operator="OR"`` (default) or ``operator="AND"``. Each ``\\w+`` token contributes its identifier
    sub-tokens plus, for non-snake_case tokens in ``OR`` mode, the whole lowercased token.
    When ``expand_synonyms=True`` and ``operator="OR"``, deterministic architectural synonym tokens from
    ``_ARCHITECTURAL_SYNONYM_MAP`` are appended so zero-keyword-overlap conceptual queries resolve cleanly.
    """
    op_norm = operator.strip().upper()
    if op_norm not in ("OR", "AND"):
        op_norm = "OR"
    raw_terms: dict[str, None] = {}
    filtered_terms: dict[str, None] = {}
    has_filtered_part = False
    for tok in re.findall(r"\w+", text or ""):
        parts = split_identifier(tok)
        for part in parts:
            raw_terms.setdefault(part, None)
            if len(part) > 1 and part not in _FTS_STOP_WORDS:
                filtered_terms.setdefault(part, None)
                has_filtered_part = True
        if "_" not in tok and (op_norm == "OR" or len(parts) <= 1):
            lowered = tok.lower()
            raw_terms.setdefault(lowered, None)
            if len(lowered) > 1 and lowered not in _FTS_STOP_WORDS:
                filtered_terms.setdefault(lowered, None)
                if len(parts) <= 1:
                    has_filtered_part = True
    if expand_synonyms and op_norm == "OR":
        for syn in expand_architectural_synonyms(text).split():
            if len(syn) > 1 and syn not in _FTS_STOP_WORDS:
                filtered_terms.setdefault(syn, None)
                raw_terms.setdefault(syn, None)
    active_terms = filtered_terms if has_filtered_part else raw_terms
    joiner = f" {op_norm} "
    return joiner.join(f'"{term}"*' for term in active_terms)


def _active_entities_join_and_clause(
    conn: sqlite3.Connection,
    *,
    alias: str = "e",
) -> tuple[str, str]:
    """Return ``(entity_table_name, extra_where_clause)`` enforcing active entities and active invariant parents.

    Uses the canonical SQLite ``active_entities`` / ``active_invariants`` views when present, falling back to an
    identical ``TRIM(...)`` + ``json_valid(...)`` + parent ``file_path`` predicate on minimal/legacy schemas.
    """
    if has_active_entity_views(conn):
        return (
            "active_entities",
            f"({alias}.type != 'invariant' OR EXISTS (SELECT 1 FROM active_invariants _ai WHERE _ai.id = {alias}.id))",
        )
    return (
        "entities",
        f"LOWER(TRIM(COALESCE({alias}.status, 'active'))) NOT IN ({_INACTIVE_STATUS_SQL_LIST}) "
        f"AND ({alias}.type != 'invariant' OR NOT EXISTS ("
        "SELECT 1 FROM entities _p "
        "WHERE _p.type != 'invariant' "
        f"AND LOWER(TRIM(COALESCE(_p.status, 'active'))) IN ({_INACTIVE_STATUS_SQL_LIST}) "
        "AND ("
        f"({alias}.file_path != '' AND _p.file_path = {alias}.file_path) "
        f"OR (json_valid({alias}.data_json) AND _p.id = json_extract({alias}.data_json, '$.source_id'))"
        ")))",
    )


def execute_fts_query(
    conn: sqlite3.Connection,
    text: str,
    limit: int = 10,
    include_types: tuple[str, ...] | list[str] | None = None,
    exclude_types: tuple[str, ...] | list[str] = (),
    use_semantic: bool = True,
    eidos_dir: Path | None = None,
    query_embedding: Any | None = None,
    *,
    allow_refresh: bool = True,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    """Execute a column-weighted BM25 ranked full-text query using FTS5 with exact entity ID, multi-term AND boosting, and optional gated Hybrid RRF."""
    if limit <= 0 or not text or not text.strip():
        return []

    fts_query = build_fts_match_query(text, operator="OR", expand_synonyms=False)
    if not fts_query:
        return []
    and_query = build_fts_match_query(text, operator="AND", expand_synonyms=False)
    syn_query = build_fts_match_query(text, operator="OR", expand_synonyms=True)

    explicit_ids = list(dict.fromkeys(m.upper() for m in _ENTITY_ID_TOKEN_RE.findall(text)))

    type_clauses: list[str] = []
    type_params: list[str] = []
    if include_types is not None:
        include = list(include_types)
        if not include:
            return []
        type_clauses.append(f"e.type IN ({','.join('?' for _ in include)})")
        type_params.extend(include)
    exclude = list(exclude_types or ())
    if exclude:
        type_clauses.append(f"e.type NOT IN ({','.join('?' for _ in exclude)})")
        type_params.extend(exclude)
    entity_table = "entities"
    if active_only:
        entity_table, active_clause = _active_entities_join_and_clause(conn, alias="e")
        type_clauses.append(active_clause)
    type_sql = "".join(f" AND {clause}" for clause in type_clauses)
    weights_sql = ", ".join(repr(float(w)) for w in FTS_COLUMN_WEIGHTS)

    id_boost_sql = ""
    id_boost_params: list[str] = []
    if explicit_ids:
        explicit_json = orjson.dumps(explicit_ids).decode("utf-8")
        escaped_kw_ids = [escape_sql_like(eid) for eid in explicit_ids]
        escaped_kw_json = orjson.dumps(escaped_kw_ids).decode("utf-8")
        id_boost_sql = (
            "(CASE WHEN UPPER(e.id) IN (SELECT value FROM json_each(?)) "
            "OR EXISTS (SELECT 1 FROM json_each(?) WHERE (' ' || UPPER(f.keywords) || ' ') LIKE '% ' || value || ' %' ESCAPE '\\') "
            "THEN -1000.0 ELSE 0.0 END) + "
        )
        id_boost_params.append(explicit_json)
        id_boost_params.append(escaped_kw_json)

    cursor = conn.cursor()
    try:
        has_embeddings = False
        if use_semantic:
            try:
                from eidos.core.index.semantic import (
                    _refresh_stale_embeddings_for_query,
                    is_semantic_index_complete,
                )

                if allow_refresh and query_embedding is None and eidos_dir is not None:
                    _refresh_stale_embeddings_for_query(conn, eidos_dir)
                has_embeddings = is_semantic_index_complete(conn)
            except sqlite3.OperationalError:
                has_embeddings = False

        lex_fetch_limit = max(limit * 3, 24) if has_embeddings else limit

        and_matched_ids: set[str] = set()
        if and_query and and_query != fts_query:
            cursor.execute(
                f"""
                SELECT e.id
                FROM specs_fts f
                JOIN {entity_table} e ON e.id = f.entity_id
                WHERE specs_fts MATCH ?{type_sql};
                """,
                (and_query, *type_params),
            )
            and_matched_ids = {row["id"] for row in cursor.fetchall()}

        and_boost_sql = ""
        and_boost_params: list[str] = []
        if and_matched_ids:
            and_ids_json = orjson.dumps(sorted(and_matched_ids)).decode("utf-8")
            and_boost_sql = "(CASE WHEN e.id IN (SELECT value FROM json_each(?)) THEN -50.0 ELSE 0.0 END) + "
            and_boost_params.append(and_ids_json)

        def _fetch_fts_rows(match_expr: str, row_limit: int) -> list[dict[str, Any]]:
            cursor.execute(
                f"""
                SELECT
                    e.id, e.type, e.title, e.domain, e.file_path, e.data_json,
                    {id_boost_sql}{and_boost_sql}bm25(specs_fts, {weights_sql}) as rank
                FROM specs_fts f
                JOIN {entity_table} e ON e.id = f.entity_id
                WHERE specs_fts MATCH ?{type_sql}
                ORDER BY rank, e.id
                LIMIT ?;
                """,
                (*id_boost_params, *and_boost_params, match_expr, *type_params, row_limit),
            )
            rows_out: list[dict[str, Any]] = []
            for row in cursor.fetchall():
                data = parse_json_dict(row["data_json"])
                raw_sp = data.get("source_path") or ""
                source_path = (
                    raw_sp[0] if isinstance(raw_sp, list) and raw_sp else (raw_sp if isinstance(raw_sp, str) else "")
                )
                rows_out.append(
                    {
                        "id": row["id"],
                        "type": row["type"],
                        "title": row["title"],
                        "domain": row["domain"],
                        "source_path": source_path,
                        "file_path": row["file_path"],
                        "rank": row["rank"],
                        "provenance": "fts_bm25",
                        "confidence": "observed",
                        "data": data,
                    }
                )
            return rows_out

        results = _fetch_fts_rows(fts_query, lex_fetch_limit)

        if len(results) < limit and syn_query and syn_query != fts_query:
            seen_ids = {r["id"] for r in results}
            for syn_row in _fetch_fts_rows(syn_query, lex_fetch_limit):
                if syn_row["id"] not in seen_ids:
                    results.append(syn_row)
                    seen_ids.add(syn_row["id"])
                    if len(results) >= lex_fetch_limit:
                        break

        if has_embeddings:
            from eidos.core.index.semantic import (
                DEFAULT_RRF_K0,
                DEFAULT_RRF_W_LEX,
                DEFAULT_RRF_W_SEM,
                DEFAULT_SEMANTIC_MIN_COSINE,
                encode_semantic_query,
                fuse_hybrid_rrf,
                query_semantic_embeddings,
            )

            q_vec = query_embedding if query_embedding is not None else encode_semantic_query(text, eidos_dir)
            if q_vec is not None:
                sem_hits = query_semantic_embeddings(
                    conn,
                    query_embedding=q_vec,
                    limit=max(limit * 3, 24),
                    include_types=include_types,
                    exclude_types=exclude_types,
                    tau_min=DEFAULT_SEMANTIC_MIN_COSINE,
                    active_only=active_only,
                )
                if sem_hits:
                    fused_rows = fuse_hybrid_rrf(
                        results,
                        sem_hits,
                        explicit_ids=explicit_ids,
                        and_matched_ids=and_matched_ids,
                        limit=limit,
                        k0=DEFAULT_RRF_K0,
                        w_lex=DEFAULT_RRF_W_LEX,
                        w_sem=DEFAULT_RRF_W_SEM,
                        tau_min=DEFAULT_SEMANTIC_MIN_COSINE,
                    )
                    for f_row in fused_rows:
                        msrc = str(f_row.get("match_source") or "lexical").lower()
                        if msrc == "semantic":
                            prov = "semantic_rrf"
                        elif msrc == "hybrid":
                            prov = "hybrid_rrf"
                        else:
                            prov = "fts_bm25"
                        f_row["provenance"] = prov
                        f_row["confidence"] = provenance_to_confidence(prov)
                    return fused_rows

        return results[:limit]
    except sqlite3.OperationalError:
        return []


_escape_like = escape_sql_like


def find_symbol_in_db(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Locate symbol matches and their associated living component or automated test specs across the Code Graph."""
    q_norm = (query or "").strip()
    if not q_norm:
        return []
    cursor = conn.cursor()
    q_alt = q_norm.replace("-", "_") if "-" in q_norm else q_norm.replace("_", "-")
    if "::" in q_norm:
        p_part, s_part = q_norm.rsplit("::", 1)
        q_sep_alt = f"{p_part}.{s_part}" if p_part and s_part else q_norm
    elif "." in q_norm:
        p_part, s_part = q_norm.rsplit(".", 1)
        q_sep_alt = f"{p_part}::{s_part}" if p_part and s_part else q_norm
    else:
        q_sep_alt = q_norm
    q_norm_like = f"%{_escape_like(q_norm)}%"
    q_alt_like = f"%{_escape_like(q_alt)}%"
    q_sep_alt_like = f"%{_escape_like(q_sep_alt)}%"
    if limit <= 0:
        return []
    sql_limit = max(limit * 4, limit + 25)
    cursor.execute(
        """
        WITH all_mappings(symbol, entity_id, kind, is_test) AS (
            SELECT symbol, entity_id, kind, 0 AS is_test FROM symbol_mappings
            UNION
            SELECT symbol, entity_id, kind, is_test FROM code_symbols WHERE kind NOT IN ('import', 'namespace')
            UNION
            SELECT parent_symbol || CASE
                       WHEN file_path LIKE '%.php'
                         OR file_path LIKE '%.rs'
                         OR file_path LIKE '%.cpp'
                         OR file_path LIKE '%.cc'
                         OR file_path LIKE '%.cxx'
                         OR file_path LIKE '%.hpp'
                         OR file_path LIKE '%.hxx'
                         OR file_path LIKE '%.hh'
                         OR file_path LIKE '%.h'
                         OR (file_path LIKE '%.rb' AND kind = 'constant')
                       THEN '::'
                       ELSE '.'
                   END || symbol,
                   entity_id,
                   CASE WHEN file_path LIKE '%.php' OR kind IN ('constant', 'property', 'enum_case') THEN kind ELSE 'method' END,
                   is_test
            FROM code_symbols
            WHERE kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request') AND parent_symbol != ''
        )
        SELECT s.symbol, s.entity_id, s.kind, s.is_test, e.title, e.type, e.file_path
        FROM all_mappings s
        LEFT JOIN entities e ON e.id = s.entity_id
        WHERE (e.id IS NOT NULL OR s.is_test = 1)
          AND (
              s.symbol = ?
              OR s.symbol = ?
              OR s.symbol = ?
              OR s.symbol LIKE ? ESCAPE '\\'
              OR s.symbol LIKE ? ESCAPE '\\'
              OR s.symbol LIKE ? ESCAPE '\\'
          )
        ORDER BY CASE WHEN s.symbol IN (?, ?, ?) THEN 0 ELSE 1 END, s.is_test ASC, length(s.symbol) ASC, s.symbol ASC
        LIMIT ?;
        """,
        (q_norm, q_alt, q_sep_alt, q_norm_like, q_alt_like, q_sep_alt_like, q_norm, q_alt, q_sep_alt, sql_limit),
    )
    results: list[dict[str, Any]] = []
    seen_loc_keys: set[tuple[str, str, str, int, str, str]] = set()
    for r in cursor.fetchall():
        if len(results) >= limit:
            break
        is_test_flag = bool(r["is_test"])
        rk = str(r["kind"] or "")
        sym_prov = (
            "inferred_ownership"
            if rk == "inferred_path"
            else ("declared_spec" if rk in _NON_AST_SYMBOL_KINDS else "ast_symbol")
        )
        base = {
            "symbol": r["symbol"],
            "entity_id": r["entity_id"],
            "kind": rk,
            "title": r["title"] or ("Automated Test Suite" if is_test_flag else r["entity_id"]),
            "type": r["type"] or ("code/test" if is_test_flag else ""),
            # Spec path of the owning entity (or test file path for standalone automated test symbols);
            # source coordinates live in 'location'.
            "file_path": r["file_path"],
            "is_test": is_test_flag,
            "provenance": sym_prov,
            "confidence": provenance_to_confidence(sym_prov),
        }
        locations = (
            [] if rk in _NON_AST_SYMBOL_KINDS else resolve_symbol_locations_in_db(conn, r["entity_id"], rk, r["symbol"])
        )
        if locations:
            sym_str = str(r["symbol"] or "")
            for loc in locations:
                parent_str = str(loc.get("parent_symbol") or "")
                if parent_str and sym_str.startswith(f"{parent_str}::"):
                    bare_sym = sym_str[len(parent_str) + 2 :]
                elif parent_str and sym_str.startswith(f"{parent_str}."):
                    bare_sym = sym_str[len(parent_str) + 1 :]
                else:
                    bare_sym = sym_str
                loc_key = (
                    str(r["entity_id"] or ""),
                    rk,
                    str(loc.get("file") or ""),
                    int(loc.get("line_start") or 0),
                    bare_sym.lower(),
                    parent_str.lower(),
                )
                if loc_key not in seen_loc_keys:
                    seen_loc_keys.add(loc_key)
                    row_fp = base["file_path"] or str(loc.get("file") or "")
                    results.append({**base, "file_path": row_fp, "location": loc})
        else:
            results.append({**base, "file_path": base["file_path"] or "", "location": None})
    return results[:limit]


def _filter_qualified_reference_rows(
    conn: sqlite3.Connection,
    rows: list[sqlite3.Row],
    *,
    clean: str,
    parent: str,
    leaf: str,
    include_tests: bool,
    limit: int,
) -> list[sqlite3.Row]:
    """Filter candidate ``symbol_references`` rows for a qualified ``Parent.method`` / ``Parent::method`` query."""
    if not rows:
        return []
    parent_leaf = parent.rsplit("::", 1)[-1].rsplit(".", 1)[-1].rsplit("\\", 1)[-1].strip()
    php_suffixes: list[str] = []
    if "\\" in parent:
        parts = [p.strip() for p in parent.split("\\") if p.strip()]
        php_suffixes = ["\\".join(parts[i:]) for i in range(len(parts))]
    parent_names = list(dict.fromkeys(p for p in (parent, *php_suffixes, parent_leaf) if p))
    parent_lower_set = {p.lower() for p in parent_names}
    alt_qual = f"{parent}::{leaf}" if "." in clean and "::" not in clean else f"{parent}.{leaf}"
    direct_qual_lower = {
        clean.lower(),
        alt_qual.lower(),
        *(f"{suf}::{leaf}".lower() for suf in php_suffixes),
    }

    candidate_files = sorted({str(r["source_file"] or "") for r in rows if r["source_file"]})
    test_filter = "" if include_tests else " AND is_test = 0"

    parent_ref_files: set[str] = set()
    parent_ref_callers: set[tuple[str, str]] = set()
    parent_ref_lines: set[tuple[str, int]] = set()
    if parent_names and candidate_files:
        p_ph = ",".join("?" for _ in parent_names)
        for file_chunk in iter_sqlite_chunks(candidate_files):
            f_ph = ",".join("?" for _ in file_chunk)
            try:
                for pr in conn.execute(
                    f"""
                    SELECT source_file, caller_symbol, line_num
                    FROM symbol_references
                    WHERE source_file IN ({f_ph})
                      AND referenced_symbol COLLATE NOCASE IN ({p_ph}){test_filter};
                    """,
                    (*file_chunk, *parent_names),
                ).fetchall():
                    pf = str(pr["source_file"] or "")
                    pc = str(pr["caller_symbol"] or "").strip()
                    pl = int(pr["line_num"] or 0)
                    if pf:
                        parent_ref_files.add(pf)
                        if pc:
                            parent_ref_callers.add((pf, pc))
                        if pl:
                            parent_ref_lines.add((pf, pl))
            except sqlite3.OperationalError:
                break

    parent_import_files: set[str] = set()
    same_file_other_class_leaf: dict[str, set[str]] = {}
    same_file_parent_def_files: set[str] = set()
    if candidate_files:
        p_ph = ",".join("?" for _ in parent_names) if parent_names else "?"
        for file_chunk in iter_sqlite_chunks(candidate_files):
            f_ph = ",".join("?" for _ in file_chunk)
            try:
                for ir in conn.execute(
                    f"""
                    SELECT file_path, symbol
                    FROM code_symbols
                    WHERE file_path IN ({f_ph})
                      AND kind = 'import'{test_filter};
                    """,
                    file_chunk,
                ).fetchall():
                    ifp = str(ir["file_path"] or "")
                    isym = str(ir["symbol"] or "").strip()
                    if not ifp or not isym:
                        continue
                    ileaf = isym.rsplit(".", 1)[-1].rsplit("::", 1)[-1].rsplit("\\", 1)[-1].rsplit("/", 1)[-1].strip()
                    if isym.lower() in parent_lower_set or ileaf.lower() in parent_lower_set:
                        parent_import_files.add(ifp)
                for cr in conn.execute(
                    f"""
                    SELECT file_path, parent_symbol
                    FROM code_symbols
                    WHERE file_path IN ({f_ph})
                      AND parent_symbol != ''
                      AND symbol COLLATE NOCASE = ?{test_filter};
                    """,
                    (*file_chunk, leaf),
                ).fetchall():
                    cfp = str(cr["file_path"] or "")
                    cps = str(cr["parent_symbol"] or "").strip().lower()
                    if cfp and cps:
                        same_file_other_class_leaf.setdefault(cfp, set()).add(cps)
                if parent_names:
                    for dr in conn.execute(
                        f"""
                        SELECT DISTINCT file_path
                        FROM code_symbols
                        WHERE file_path IN ({f_ph})
                          AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                          AND (symbol COLLATE NOCASE IN ({p_ph}) OR parent_symbol COLLATE NOCASE IN ({p_ph})){test_filter};
                        """,
                        (*file_chunk, *parent_names, *parent_names),
                    ).fetchall():
                        dfp = str(dr["file_path"] or "")
                        if dfp:
                            same_file_parent_def_files.add(dfp)
            except sqlite3.OperationalError:
                break

    repo_root = resolve_repo_root_from_conn(conn)
    cleaned_source_cache: dict[str, str | None] = {}
    cleaned_lines_cache: dict[str, list[str] | None] = {}

    def _file_mentions_parent(src_file: str, line_num: int | None = None) -> bool:
        if not parent_leaf or repo_root is None:
            return False
        if src_file not in cleaned_source_cache:
            target = repo_root / src_file
            try:
                raw_txt = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
            except OSError:
                raw_txt = None
            if raw_txt is not None:
                cleaned = blank_comments_outside_strings(raw_txt, Path(src_file).suffix.lower())
                cleaned_source_cache[src_file] = cleaned
                cleaned_lines_cache[src_file] = cleaned.splitlines()
            else:
                cleaned_source_cache[src_file] = None
                cleaned_lines_cache[src_file] = None
        cleaned_txt = cleaned_source_cache[src_file]
        if cleaned_txt is None:
            return False
        re_flags = re.IGNORECASE if src_file.lower().endswith(".php") else 0
        pat = rf"(?<![A-Za-z0-9_]){re.escape(parent_leaf)}(?![A-Za-z0-9_])"
        if line_num is not None and line_num > 0:
            lines = cleaned_lines_cache[src_file] or []
            if 1 <= line_num <= len(lines):
                return bool(re.search(pat, lines[line_num - 1], flags=re_flags))
            return False
        return bool(re.search(pat, cleaned_txt, flags=re_flags))

    filtered: list[sqlite3.Row] = []
    for row in rows:
        rsym_low = str(row["referenced_symbol"] or "").lower()
        src_file = str(row["source_file"] or "")
        caller_sym = str(row["caller_symbol"] or "").strip()
        line_num = int(row["line_num"] or 0)

        if rsym_low in direct_qual_lower:
            filtered.append(row)
        else:
            if "::" in caller_sym:
                caller_parent = caller_sym.rsplit("::", 1)[0].strip()
            elif "." in caller_sym:
                caller_parent = caller_sym.rsplit(".", 1)[0].strip()
            else:
                caller_parent = ""
            caller_parent_low = caller_parent.lower()
            caller_parent_leaf_low = (
                caller_parent.rsplit("::", 1)[-1].rsplit(".", 1)[-1].rsplit("\\", 1)[-1].lower()
                if caller_parent
                else ""
            )
            if (
                caller_parent_low in parent_lower_set
                or caller_parent_leaf_low in parent_lower_set
                or caller_sym.lower() in parent_lower_set
            ):
                filtered.append(row)
            elif caller_parent_low and caller_parent_low in same_file_other_class_leaf.get(src_file, ()):
                if (
                    (src_file, caller_sym) in parent_ref_callers
                    or (src_file, line_num) in parent_ref_lines
                    or _file_mentions_parent(src_file, line_num=line_num)
                ):
                    filtered.append(row)
            elif (
                src_file in parent_ref_files
                or src_file in parent_import_files
                or _file_mentions_parent(src_file)
                or (repo_root is None and src_file in same_file_parent_def_files)
            ):
                filtered.append(row)

        if len(filtered) >= limit:
            break
    return filtered


def find_references_in_db(
    conn: sqlite3.Connection,
    symbol: str,
    limit: int = 50,
    include_tests: bool = True,
) -> list[dict[str, Any]]:
    """Locate AST call, instantiation, and inheritance reference sites for ``symbol`` across governed files."""
    clean = (symbol or "").strip()
    if not clean:
        return []
    limit = max(1, int(limit))
    if "::" in clean:
        parent, leaf = clean.rsplit("::", 1)
    elif "." in clean:
        parent, leaf = clean.rsplit(".", 1)
    else:
        parent, leaf = "", clean.rsplit("\\", 1)[-1]
    parent = parent.strip()
    leaf = leaf.strip()
    if not leaf:
        return []
    test_filter = "" if include_tests else " AND sr.is_test = 0"
    try:
        if parent:
            alt_qual = f"{parent}::{leaf}" if "." in clean and "::" not in clean else f"{parent}.{leaf}"
            lookup_syms = [leaf, clean, alt_qual]
            if "\\" in parent:
                parts = [p.strip() for p in parent.split("\\") if p.strip()]
                bs = "\\"
                lookup_syms.extend(f"{bs.join(parts[i:])}::{leaf}" for i in range(len(parts)))
            lookup_syms = list(dict.fromkeys(s for s in lookup_syms if s))
            sym_ph = ",".join("?" for _ in lookup_syms)
            raw_rows = conn.execute(
                f"""
                SELECT
                    sr.source_file,
                    sr.entity_id,
                    sr.caller_symbol,
                    sr.referenced_symbol,
                    sr.ref_kind,
                    sr.line_num,
                    sr.is_test,
                    e.title AS entity_title,
                    e.type AS entity_type,
                    e.file_path AS spec_path
                FROM symbol_references sr
                LEFT JOIN entities e ON e.id = sr.entity_id
                WHERE sr.referenced_symbol COLLATE NOCASE IN ({sym_ph}){test_filter}
                ORDER BY
                    CASE
                        WHEN sr.referenced_symbol = ? THEN 0
                        WHEN LOWER(sr.referenced_symbol) != LOWER(?) THEN 1
                        WHEN sr.referenced_symbol = ? THEN 2
                        ELSE 3
                    END,
                    sr.is_test ASC,
                    sr.source_file ASC,
                    sr.line_num ASC,
                    sr.caller_symbol ASC,
                    sr.ref_kind ASC;
                """,
                (*lookup_syms, clean, leaf, leaf),
            ).fetchall()
            rows = _filter_qualified_reference_rows(
                conn,
                raw_rows,
                clean=clean,
                parent=parent,
                leaf=leaf,
                include_tests=include_tests,
                limit=limit,
            )
        else:
            rows = conn.execute(
                f"""
                SELECT
                    sr.source_file,
                    sr.entity_id,
                    sr.caller_symbol,
                    sr.referenced_symbol,
                    sr.ref_kind,
                    sr.line_num,
                    sr.is_test,
                    e.title AS entity_title,
                    e.type AS entity_type,
                    e.file_path AS spec_path
                FROM symbol_references sr
                LEFT JOIN entities e ON e.id = sr.entity_id
                WHERE sr.referenced_symbol COLLATE NOCASE = ?{test_filter}
                ORDER BY
                    CASE WHEN sr.referenced_symbol = ? THEN 0 ELSE 1 END,
                    sr.is_test ASC,
                    sr.source_file ASC,
                    sr.line_num ASC,
                    sr.caller_symbol ASC,
                    sr.ref_kind ASC
                LIMIT ?;
                """,
                (leaf, leaf, limit),
            ).fetchall()
    except sqlite3.OperationalError:
        return []

    conf = provenance_to_confidence("ast_reference")
    results: list[dict[str, Any]] = []
    for row in rows:
        is_t = bool(row["is_test"])
        results.append(
            {
                "symbol": str(row["referenced_symbol"]),
                "file": str(row["source_file"]),
                "line_num": int(row["line_num"] or 0),
                "caller_symbol": str(row["caller_symbol"] or ""),
                "ref_kind": str(row["ref_kind"] or "call"),
                "is_test": is_t,
                "entity_id": str(row["entity_id"] or ("tests" if is_t else "")),
                "entity_title": str(
                    row["entity_title"] or ("Automated Test Suite" if is_t else row["entity_id"] or "")
                ),
                "entity_type": str(row["entity_type"] or ("code/test" if is_t else "")),
                "spec_path": str(row["spec_path"] or ""),
                "provenance": "ast_reference",
                "confidence": conf,
            }
        )
    return results


def generate_repo_map_from_db(conn: sqlite3.Connection, max_tokens: int = 1500) -> str:
    """Generate a token-budgeted structural repo map outline across all indexed components for AI coding agents.

    Reconstructed entirely from the persisted ``code_symbols`` and ``code_couplings`` tables;
    source files are never re-parsed.
    """
    indexer = get_ast_indexer()
    excluded_kinds = ("import", "namespace", "http_endpoint", "http_request", *sorted(IAC_CONFIG_SYMBOL_KINDS))
    ph_excl = ",".join("?" for _ in excluded_kinds)
    rows = conn.execute(
        f"""
        SELECT file_path, entity_id, symbol, kind, parent_symbol, line_start, line_end, signature
        FROM code_symbols
        WHERE is_primary = 1
          AND is_test = 0
          AND kind NOT IN ({ph_excl})
        ORDER BY file_path, id;
        """,
        excluded_kinds,
    ).fetchall()

    symbols_by_file: dict[str, list[Any]] = {}
    file_entities: dict[str, str] = {}
    for r in rows:
        fp = r["file_path"]
        if fp not in file_entities and r["entity_id"]:
            file_entities[fp] = r["entity_id"]
        symbols_by_file.setdefault(fp, []).append(
            CodeSymbol(
                name=r["symbol"],
                kind=r["kind"],
                file_path=fp,
                line_start=r["line_start"],
                line_end=r["line_end"],
                parent_symbol=r["parent_symbol"] or None,
                signature=r["signature"] or None,
            )
        )

    file_weights: dict[str, float] = {}
    if symbols_by_file:
        file_def_syms: dict[str, set[str]] = {}
        go_dir_to_files: dict[str, list[str]] = {}
        go_entity_dir_to_files: dict[tuple[str, str], list[str]] = {}
        for fp, syms in symbols_by_file.items():
            fp_norm = fp.replace("\\", "/")
            eid = str(file_entities.get(fp, "") or "").strip()
            sym_set: set[str] = set()
            for sym in syms:
                raw_name = str(sym.name or "").strip()
                if not raw_name:
                    continue
                sym_set.add(raw_name.lower())
                if "\\" in raw_name:
                    leaf = raw_name.rsplit("\\", 1)[-1].strip().lower()
                    if leaf:
                        sym_set.add(leaf)
            file_def_syms[fp_norm] = sym_set
            if fp_norm.endswith(".go"):
                pkg_dir = posixpath.dirname(fp_norm)
                if pkg_dir:
                    go_dir_to_files.setdefault(pkg_dir, []).append(fp_norm)
                    if eid:
                        go_entity_dir_to_files.setdefault((eid, pkg_dir), []).append(fp_norm)

        ns_to_files: dict[str, list[str]] = {}
        ns_entity_to_files: dict[tuple[str, str], list[str]] = {}
        file_fan_in_callers: dict[str, set[str]] = {}
        entity_fan_in_callers: dict[str, set[str]] = {}
        ast_import_targets_by_src: dict[str, set[str]] = {}
        file_ref_ids: dict[str, set[int]] = {}
        try:
            for nr in conn.execute(
                """
                SELECT file_path, entity_id, symbol FROM code_symbols
                WHERE is_primary = 1 AND is_test = 0 AND kind = 'namespace';
                """
            ).fetchall():
                nfp = str(nr["file_path"] or "").strip().replace("\\", "/")
                neid = str(nr["entity_id"] or "").strip()
                ns_raw = str(nr["symbol"] or "").strip().lower()
                if not nfp or not ns_raw or nfp not in file_def_syms:
                    continue
                ns_key = f"namespace:{ns_raw}"
                if nfp not in ns_to_files.setdefault(ns_key, []):
                    ns_to_files[ns_key].append(nfp)
                if neid and nfp not in ns_entity_to_files.setdefault((neid, ns_key), []):
                    ns_entity_to_files[(neid, ns_key)].append(nfp)

            for cr in conn.execute(
                """
                SELECT source_entity_id, target_entity_id, provenance, src_file, target_ref
                FROM code_couplings;
                """
            ).fetchall():
                src_eid = str(cr["source_entity_id"] or "").strip()
                dst_eid = str(cr["target_entity_id"] or "").strip()
                prov = str(cr["provenance"] or "").strip()
                src_norm = str(cr["src_file"] or "").strip().replace("\\", "/")
                ref_norm = str(cr["target_ref"] or "").strip().replace("\\", "/").rstrip("/")
                if src_eid and dst_eid and src_eid != dst_eid and src_norm:
                    entity_fan_in_callers.setdefault(dst_eid, set()).add(src_norm)
                if prov != "ast_import" or not ref_norm or not src_norm or src_norm == ref_norm:
                    continue
                if ref_norm in file_def_syms:
                    target_files = [ref_norm]
                elif ref_norm.lower().startswith("namespace:"):
                    ns_key = ref_norm.lower()
                    target_files = ns_entity_to_files.get((dst_eid, ns_key)) or ns_to_files.get(ns_key) or []
                else:
                    target_files = (
                        go_entity_dir_to_files.get((dst_eid, ref_norm)) or go_dir_to_files.get(ref_norm) or []
                    )
                for tf in target_files:
                    if tf != src_norm:
                        file_fan_in_callers.setdefault(tf, set()).add(src_norm)
                        ast_import_targets_by_src.setdefault(src_norm, set()).add(tf)

            if ast_import_targets_by_src:
                for chunk in iter_sqlite_chunks(sorted(ast_import_targets_by_src)):
                    ph = ",".join("?" for _ in chunk)
                    for rr in conn.execute(
                        f"SELECT id, source_file, referenced_symbol FROM symbol_references "
                        f"WHERE is_test = 0 AND source_file IN ({ph});",
                        chunk,
                    ).fetchall():
                        sf = str(rr["source_file"] or "").strip().replace("\\", "/")
                        raw_rsym = str(rr["referenced_symbol"] or "").strip().lstrip("\\").lower()
                        if not sf or not raw_rsym:
                            continue
                        leaf_rsym = raw_rsym.rsplit("\\", 1)[-1].strip() if "\\" in raw_rsym else raw_rsym
                        rid = int(rr["id"])
                        for tf in ast_import_targets_by_src.get(sf, ()):
                            t_syms = file_def_syms.get(tf)
                            if t_syms and (raw_rsym in t_syms or (leaf_rsym and leaf_rsym in t_syms)):
                                file_ref_ids.setdefault(tf, set()).add(rid)
        except sqlite3.OperationalError:
            pass

        for fp in symbols_by_file:
            fp_norm = fp.replace("\\", "/")
            f_in = len(file_fan_in_callers.get(fp_norm, ()))
            e_in = len(entity_fan_in_callers.get(file_entities.get(fp, ""), ()))
            r_in = len(file_ref_ids.get(fp_norm, ()))
            weight = f_in * 10.0 + e_in * 2.0 + math.log1p(r_in) * 3.0
            if weight > 0.0:
                file_weights[fp] = weight

    return indexer.generate_repo_map(
        symbols_by_file,
        max_tokens=max_tokens,
        file_weights=file_weights or None,
    )
