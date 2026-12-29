"""Symbol, path, and entity resolution plus incoming graph reference queries (CMP-GRAPH-TRAVERSAL-ENGINE)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.graph.storage import (
    escape_sql_like,
    is_active_entity_status,
    parse_json_dict,
    provenance_to_confidence,
    resolve_repo_root_from_conn,
)
from eidos.core.index.sync.code_graph import load_component_to_container_map
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    expand_brace_globs,
    match_path_pattern,
)

_IAC_KIND_SQL = ", ".join(f"'{k}'" for k in sorted(IAC_CONFIG_SYMBOL_KINDS))

_NON_PATH_SYMBOL_KINDS: frozenset[str] = (
    frozenset(
        {
            "class",
            "function",
            "method",
            "interface",
            "struct",
            "enum",
            "type",
            "constant",
            "variable",
            "property",
            "enum_case",
        }
    )
    | IAC_CONFIG_SYMBOL_KINDS
)

_DOUBLE_COLON_QUAL_SQL = (
    "file_path LIKE '%.php' "
    "OR file_path LIKE '%.rs' "
    "OR file_path LIKE '%.cpp' "
    "OR file_path LIKE '%.cc' "
    "OR file_path LIKE '%.cxx' "
    "OR file_path LIKE '%.hpp' "
    "OR file_path LIKE '%.hxx' "
    "OR file_path LIKE '%.hh' "
    "OR file_path LIKE '%.h' "
    "OR (file_path LIKE '%.rb' AND kind = 'constant')"
)

_FILE_QUERY_EXTS = frozenset(
    set(AstGrepIndexer.LANGUAGE_MAP.keys())
    | {
        ".cc",
        ".cxx",
        ".hxx",
        ".md",
        ".yaml",
        ".yml",
        ".json",
        ".toml",
        ".tf",
        ".tofu",
        ".hcl",
        ".sh",
        ".sql",
        ".html",
        ".css",
        ".scss",
        ".proto",
        ".graphql",
        ".gql",
    }
)


def _code_symbols_has_file_path(conn: sqlite3.Connection) -> bool:
    """Return True when ``code_symbols`` has a ``file_path`` column (False on minimal/legacy schemas)."""
    try:
        return any(
            str(r[1]).lower() == "file_path" for r in conn.execute("PRAGMA table_info(code_symbols);").fetchall()
        )
    except sqlite3.Error:
        return False


def _alternate_qualified_symbol(sym: str) -> str:
    """Return the alternate qualified separator form (``::`` <-> ``.`` on the last segment) for ``sym``."""
    if "::" in sym:
        parent, leaf = sym.rsplit("::", 1)
        return f"{parent}.{leaf}" if (parent and leaf) else sym
    if "." in sym:
        parent, leaf = sym.rsplit(".", 1)
        return f"{parent}::{leaf}" if (parent and leaf) else sym
    return sym


def _php_namespace_suffixes(sym: str) -> tuple[str, ...]:
    """Return ``sym`` and every trailing PHP backslash-namespace suffix (most-specific first)."""
    if "\\" not in sym:
        return (sym,) if sym else ()
    parts = [p.strip() for p in sym.split("\\") if p.strip()]
    return tuple("\\".join(parts[i:]) for i in range(len(parts)))


def _is_exact_or_php_suffix_symbol_match(
    sym: str,
    clean: str,
    clean_alt: str,
    *,
    is_php: bool = False,
) -> bool:
    """Return True if ``sym`` is an exact match or a case-insensitive PHP FQCN / namespace-suffix match."""
    if sym in (clean, clean_alt):
        return True
    sym_low = sym.lower()
    clean_low = clean.lower()
    alt_low = clean_alt.lower()
    if (is_php or "\\" in sym) and sym_low in (clean_low, alt_low):
        return True
    return "\\" in sym and (sym_low.endswith(f"\\{clean_low}") or sym_low.endswith(f"\\{alt_low}"))


def _resolve_php_fqcn_query(conn: sqlite3.Connection, raw_query: str) -> str | None:
    """Return normalized PHP FQCN (preserving backslashes) if ``raw_query`` matches an indexed PHP symbol."""
    raw = (raw_query or "").strip()
    if "\\" not in raw or raw.startswith((".\\", "..\\")) or (len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":"):
        return None
    cand = raw.lstrip("\\")
    if not cand or cand.lower().endswith(".md"):
        return None
    if "::" not in cand and Path(cand.replace("\\", "/")).suffix.lower() in _FILE_QUERY_EXTS:
        return None
    try:
        if "::" in cand:
            parent, leaf = cand.rsplit("::", 1)
            p_clean = parent.strip()
            l_clean = leaf.strip()
            if not p_clean or not l_clean:
                return None
            row = conn.execute(
                """
                SELECT 1 FROM code_symbols
                WHERE is_test = 0
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                  AND (
                      (
                          (parent_symbol = ? COLLATE NOCASE OR substr(parent_symbol, -(length(?) + 1)) = ? COLLATE NOCASE)
                          AND symbol = ? COLLATE NOCASE
                      )
                      OR symbol = ? COLLATE NOCASE
                      OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                  )
                LIMIT 1;
                """,
                (p_clean, p_clean, f"\\{p_clean}", l_clean, cand, cand, f"\\{cand}"),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT 1 FROM code_symbols
                WHERE is_test = 0
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                  AND (
                      symbol = ? COLLATE NOCASE
                      OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                  )
                LIMIT 1;
                """,
                (cand, cand, f"\\{cand}"),
            ).fetchone()
    except sqlite3.OperationalError:
        return None
    return cand if row is not None else None


def resolve_blast_radius_targets(
    conn: sqlite3.Connection,
    symbol_or_path: str,
) -> list[str]:
    """Resolve an entity ID, specification path, source file path, or AST symbol to target entity ID(s)."""
    raw_q = (symbol_or_path or "").strip()
    if not raw_q:
        return []

    row = conn.execute(
        "SELECT id FROM entities WHERE UPPER(id) = UPPER(?) LIMIT 1;",
        (raw_q,),
    ).fetchone()
    if row and row["id"]:
        return [str(row["id"])]

    php_fqcn = _resolve_php_fqcn_query(conn, raw_q)
    is_abs_unmapped = False
    if php_fqcn is not None:
        clean_path = php_fqcn
    else:
        raw_slash = raw_q.replace("\\", "/")
        is_abs_q = raw_slash.startswith("/") or (len(raw_slash) >= 2 and raw_slash[0].isalpha() and raw_slash[1] == ":")
        if is_abs_q:
            repo_root = resolve_repo_root_from_conn(conn)
            if repo_root is not None:
                p_abs = _safe_resolve_or_none(Path(raw_q))
                if p_abs is None or not p_abs.is_relative_to(repo_root):
                    return []
                raw_slash = p_abs.relative_to(repo_root).as_posix()
            else:
                is_abs_unmapped = True
        clean_path = raw_slash
        while clean_path.startswith("./"):
            clean_path = clean_path[2:]
        clean_path = clean_path.strip("/")
    if php_fqcn is None and clean_path and clean_path.lower().endswith(".md"):
        esc_clean = escape_sql_like(clean_path)
        spec_rows = conn.execute(
            """
            SELECT doc_id,
                   CASE
                       WHEN LOWER(rel_path) = LOWER(?)
                         OR LOWER('eidos/' || rel_path) = LOWER(?)
                         OR LOWER(rel_path) = LOWER('eidos/' || ?)
                       THEN 1
                       ELSE 0
                   END AS is_exact
            FROM indexed_files
            WHERE (
                LOWER(rel_path) = LOWER(?)
                OR LOWER('eidos/' || rel_path) = LOWER(?)
                OR LOWER(rel_path) = LOWER('eidos/' || ?)
                OR LOWER(rel_path) LIKE '%/' || LOWER(?) ESCAPE '\\'
            )
              AND doc_type NOT IN ('code/source', 'code/test')
              AND doc_id IS NOT NULL AND doc_id != ''
            ORDER BY is_exact DESC, length(rel_path) ASC;
            """,
            (clean_path, clean_path, clean_path, clean_path, clean_path, clean_path, esc_clean),
        ).fetchall()
        if spec_rows:
            if any(r["is_exact"] for r in spec_rows):
                spec_rows = [r for r in spec_rows if r["is_exact"]]
            return list(dict.fromkeys(str(r["doc_id"]) for r in spec_rows if r["doc_id"]))

        ent_rows = conn.execute(
            """
            SELECT id,
                   CASE
                       WHEN LOWER(replace(file_path, '\\', '/')) = LOWER(?)
                         OR LOWER('eidos/' || replace(file_path, '\\', '/')) = LOWER(?)
                         OR LOWER(replace(file_path, '\\', '/')) = LOWER('eidos/' || ?)
                       THEN 1
                       ELSE 0
                   END AS is_exact
            FROM entities
            WHERE type != 'invariant'
              AND file_path IS NOT NULL AND file_path != ''
              AND (
                  LOWER(replace(file_path, '\\', '/')) = LOWER(?)
                  OR LOWER('eidos/' || replace(file_path, '\\', '/')) = LOWER(?)
                  OR LOWER(replace(file_path, '\\', '/')) = LOWER('eidos/' || ?)
                  OR LOWER(replace(file_path, '\\', '/')) LIKE '%/' || LOWER(?) ESCAPE '\\'
              )
            ORDER BY is_exact DESC, length(file_path) ASC, id ASC;
            """,
            (clean_path, clean_path, clean_path, clean_path, clean_path, clean_path, esc_clean),
        ).fetchall()
        if ent_rows:
            if any(r["is_exact"] for r in ent_rows):
                ent_rows = [r for r in ent_rows if r["is_exact"]]
            return list(dict.fromkeys(str(r["id"]) for r in ent_rows if r["id"]))

    matches = resolve_symbol_or_path_in_db(
        conn,
        raw_q if is_abs_unmapped else (clean_path or raw_q),
        include_internal_flags=True,
    )
    if not matches:
        return []
    clean_alt = _alternate_qualified_symbol(clean_path)
    has_exact_symbol = any(
        m.get("kind") in _NON_PATH_SYMBOL_KINDS
        and _is_exact_or_php_suffix_symbol_match(
            str(m.get("symbol") or ""), clean_path, clean_alt, is_php=bool(m.get("_is_php"))
        )
        for m in matches
    )
    if has_exact_symbol:
        matches = [
            m
            for m in matches
            if m.get("kind") not in _NON_PATH_SYMBOL_KINDS
            or _is_exact_or_php_suffix_symbol_match(
                str(m.get("symbol") or ""), clean_path, clean_alt, is_php=bool(m.get("_is_php"))
            )
        ]
    comp_matches = [m for m in matches if m.get("type") == "tech/component"]
    if comp_matches:
        has_exact_comp_path = any(
            m.get("kind") in ("source_path", "owned_path", "inferred_path")
            and str(m.get("symbol") or "").rstrip("/") == clean_path
            for m in comp_matches
        )
        if has_exact_comp_path:
            comp_matches = [m for m in comp_matches if str(m.get("symbol") or "").rstrip("/") == clean_path]
        kept_comp_ids = {str(m["entity_id"]) for m in comp_matches if m.get("entity_id")}
        cmp_to_cnt = load_component_to_container_map(conn)
        suppressed_parent_cnts = {cmp_to_cnt[cid] for cid in kept_comp_ids if cmp_to_cnt.get(cid)}
        non_comp_matches = [
            m
            for m in matches
            if m.get("type") != "tech/component"
            and not (m.get("type") == "tech/container" and str(m.get("entity_id") or "") in suppressed_parent_cnts)
            and not (
                m.get("kind") == "inferred_path"
                and m.get("type") not in ("tech/container", "tech/contract", "invariant")
            )
        ]
        matches = comp_matches + non_comp_matches
    return list(dict.fromkeys(str(m["entity_id"]) for m in matches if m.get("entity_id")))


def execute_incoming_references(
    conn: sqlite3.Connection,
    target_id_or_path: str,
) -> list[dict[str, Any]]:
    """Find all incoming graph edges pointing to an entity ID or file path."""
    target = target_id_or_path.strip().replace("\\", "/")
    while target.startswith("./"):
        target = target[2:]
    target_clean = target.strip("/")
    esc_target = escape_sql_like(target_clean)
    row = conn.execute(
        """
        SELECT doc_id,
               CASE
                   WHEN LOWER(rel_path) = LOWER(?)
                     OR LOWER('eidos/' || rel_path) = LOWER(?)
                     OR LOWER(rel_path) = LOWER('eidos/' || ?)
                   THEN 1
                   ELSE 0
               END AS is_exact
        FROM indexed_files
        WHERE (
            LOWER(rel_path) = LOWER(?)
            OR LOWER('eidos/' || rel_path) = LOWER(?)
            OR LOWER(rel_path) = LOWER('eidos/' || ?)
            OR LOWER(rel_path) LIKE '%/' || LOWER(?) ESCAPE '\\'
        )
          AND doc_type NOT IN ('code/source', 'code/test')
          AND doc_id IS NOT NULL AND doc_id != ''
        ORDER BY is_exact DESC, length(rel_path) ASC
        LIMIT 1;
        """,
        (target_clean, target_clean, target_clean, target_clean, target_clean, target_clean, esc_target),
    ).fetchone()
    if row and row["doc_id"]:
        target = str(row["doc_id"])
    else:
        ent_row = conn.execute(
            "SELECT id FROM entities WHERE UPPER(id) = UPPER(?) LIMIT 1;",
            (target_clean,),
        ).fetchone()
        if ent_row and ent_row["id"]:
            target = str(ent_row["id"])
    rows = conn.execute(
        """
        SELECT e.source_id, e.rel_type, e.provenance, e.evidence, ent.type, ent.title, ent.file_path
        FROM edges e
        JOIN entities ent ON ent.id = e.source_id
        WHERE UPPER(e.target_id) = UPPER(?)
          AND e.provenance != 'git_cochange'
          AND e.rel_type NOT IN ('contains_container', 'describes_system', 'anchors_entity', 'promoted_to')
          AND ent.type != 'agent/memory'
        ORDER BY ent.type, e.source_id;
        """,
        (target,),
    ).fetchall()
    return [
        {
            "source_id": r["source_id"],
            "rel_type": r["rel_type"],
            "via_rel_type": r["rel_type"],
            "provenance": str(r["provenance"] or "declared_spec"),
            "confidence": provenance_to_confidence(str(r["provenance"] or "declared_spec")),
            "evidence": str(r["evidence"] or ""),
            "type": r["type"],
            "title": r["title"],
            "file_path": r["file_path"],
        }
        for r in rows
    ]


def resolve_symbol_or_path_in_db(
    conn: sqlite3.Connection,
    query: str,
    *,
    include_internal_flags: bool = False,
) -> list[dict[str, Any]]:
    """Find entity IDs matching source path or symbol."""
    cursor = conn.cursor()

    php_fqcn = _resolve_php_fqcn_query(conn, query)
    is_abs_unmapped = False
    if php_fqcn is not None:
        clean = php_fqcn
        is_explicit_path = False
        is_file_query = False
    else:
        raw_str = query.strip()
        clean = raw_str.replace("\\", "/")
        is_abs_query = clean.startswith("/") or (len(clean) >= 2 and clean[0].isalpha() and clean[1] == ":")
        if is_abs_query:
            repo_root = resolve_repo_root_from_conn(conn)
            if repo_root is not None:
                p_q = _safe_resolve_or_none(Path(raw_str))
                if p_q is None or not p_q.is_relative_to(repo_root):
                    return []
                clean = p_q.relative_to(repo_root).as_posix()
            else:
                is_abs_unmapped = True
        while clean.startswith("./"):
            clean = clean[2:]
        clean = clean.rstrip("/")
        is_explicit_path = "::" not in clean and not clean.startswith("path:") and "/" in clean
        is_file_query = is_explicit_path or ("::" not in clean and Path(clean).suffix.lower() in _FILE_QUERY_EXTS)

    clean_alt = _alternate_qualified_symbol(clean)
    esc_sym = "replace(replace(replace(rtrim(s.symbol, '/'), '\\', '\\\\'), '%', '\\%'), '_', '\\_')"
    abs_suffix_flag = 1 if is_abs_unmapped else 0

    def _run_symbol_query() -> list[sqlite3.Row]:
        cursor.execute(
            f"""
            WITH all_mappings(symbol, entity_id, kind, is_php) AS (
                SELECT symbol, entity_id, kind, 0 FROM symbol_mappings
                UNION
                SELECT symbol, entity_id, kind,
                       CASE WHEN lower(file_path) LIKE '%.php' OR instr(symbol, '\\') > 0 THEN 1 ELSE 0 END
                FROM code_symbols WHERE kind NOT IN ('import', 'namespace') AND is_test = 0
                UNION
                SELECT parent_symbol || CASE WHEN {_DOUBLE_COLON_QUAL_SQL} THEN '::' ELSE '.' END || symbol,
                       entity_id,
                       CASE WHEN lower(file_path) LIKE '%.php' OR kind IN ('constant', 'property', 'enum_case') THEN kind ELSE 'method' END,
                       CASE WHEN lower(file_path) LIKE '%.php' OR instr(parent_symbol, '\\') > 0 THEN 1 ELSE 0 END
                FROM code_symbols
                WHERE kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request') AND is_test = 0 AND parent_symbol != ''
            )
            SELECT s.symbol, s.entity_id, s.kind, s.is_php, e.type, e.title, e.file_path, e.status, e.data_json
            FROM all_mappings s
            JOIN entities e ON e.id = s.entity_id
            WHERE s.symbol = ?
               OR s.symbol = ?
               OR (s.is_php = 1 AND (s.symbol = ? COLLATE NOCASE OR s.symbol = ? COLLATE NOCASE))
               OR (rtrim(s.symbol, '/') != '' AND ? LIKE {esc_sym} || '/%' ESCAPE '\\' AND s.kind IN ('package_path', 'inferred_path'))
               OR (('eidos/' || s.symbol = ? OR s.symbol = 'eidos/' || ?) AND s.kind IN ('specification_file', 'contract_path'))
               OR (? = 1 AND rtrim(s.symbol, '/') != '' AND ? LIKE '%/' || {esc_sym} ESCAPE '\\' AND s.kind IN ('source_path', 'inferred_path', 'specification_file'))
               OR ((? LIKE '%.' || {esc_sym} ESCAPE '\\' OR ? LIKE '%::' || {esc_sym} ESCAPE '\\')
                   AND s.kind IN ('class', 'function', 'method', 'interface', 'struct', 'enum', 'constant', 'type', 'property', 'enum_case', {_IAC_KIND_SQL}))
               OR ((substr(s.symbol, -(length(?) + 1)) = ? COLLATE NOCASE OR substr(s.symbol, -(length(?) + 1)) = ? COLLATE NOCASE)
                   AND s.kind IN ('class', 'function', 'method', 'interface', 'struct', 'enum', 'constant', 'type', 'property', 'enum_case', {_IAC_KIND_SQL}))
               OR ((s.symbol = ? OR ? LIKE {esc_sym} || '::%' ESCAPE '\\') AND s.kind = 'test_binding')
            ORDER BY
                CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                CASE
                    WHEN s.symbol IN (?, ?)
                      OR (s.is_php = 1 AND (s.symbol = ? COLLATE NOCASE OR s.symbol = ? COLLATE NOCASE))
                    THEN 0
                    WHEN substr(s.symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                      OR substr(s.symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                    THEN 1
                    ELSE 2
                END,
                length(s.symbol) DESC,
                s.entity_id ASC
            LIMIT 25;
            """,
            (
                clean,
                clean_alt,
                clean,
                clean_alt,
                clean,
                clean,
                clean,
                abs_suffix_flag,
                clean,
                clean,
                clean,
                clean,
                f"\\{clean}",
                clean_alt,
                f"\\{clean_alt}",
                clean,
                clean,
                clean,
                clean_alt,
                clean,
                clean_alt,
                clean,
                f"\\{clean}",
                clean_alt,
                f"\\{clean_alt}",
            ),
        )
        return list(cursor.fetchall())

    if is_file_query:
        cursor.execute(
            f"""
            SELECT s.symbol, s.entity_id, s.kind, 0 AS is_php, e.type, e.title, e.file_path, e.status, e.data_json
            FROM symbol_mappings s
            JOIN entities e ON e.id = s.entity_id
            WHERE rtrim(s.symbol, '/') = ?
               OR (rtrim(s.symbol, '/') != '' AND ? LIKE {esc_sym} || '/%' ESCAPE '\\' AND s.kind IN ('package_path', 'inferred_path'))
               OR (('eidos/' || s.symbol = ? OR s.symbol = 'eidos/' || ?) AND s.kind IN ('specification_file', 'contract_path'))
               OR (? = 1 AND rtrim(s.symbol, '/') != '' AND ? LIKE '%/' || {esc_sym} ESCAPE '\\' AND s.kind IN ('source_path', 'inferred_path', 'specification_file'))
               OR (? LIKE {esc_sym} || '::%' ESCAPE '\\' AND s.kind = 'test_binding')
            ORDER BY
                CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                CASE WHEN rtrim(s.symbol, '/') = ? THEN 0 ELSE 1 END,
                length(s.symbol) DESC,
                s.entity_id ASC
            LIMIT 25;
            """,
            (clean, clean, clean, clean, abs_suffix_flag, clean, clean, clean),
        )
        raw_rows = list(cursor.fetchall())
    else:
        raw_rows = _run_symbol_query()

    glob_scored_matches: list[tuple[int, dict[str, Any]]] = []
    if is_file_query or "*" in clean:
        cursor.execute(
            """
            SELECT s.symbol, s.entity_id, s.kind, e.type, e.title, e.file_path, e.status, e.data_json
            FROM symbol_mappings s
            JOIN entities e ON e.id = s.entity_id
            WHERE s.kind IN ('owned_path', 'inferred_path')
               OR (s.kind = 'package_path' AND instr(s.symbol, '{') > 0);
            """
        )
        for row in cursor.fetchall():
            score = max((match_path_pattern(clean, pat) for pat in expand_brace_globs(str(row["symbol"]))), default=0)
            if score > 0:
                glob_scored_matches.append(
                    (
                        score,
                        {
                            "symbol": row["symbol"],
                            "entity_id": row["entity_id"],
                            "kind": row["kind"],
                            "type": row["type"],
                            "title": row["title"],
                            "file_path": row["file_path"],
                            "_data_json": row["data_json"],
                            "_is_active": is_active_entity_status(row["status"]),
                        },
                    )
                )

    # Slash-less queries whose suffix happens to match _FILE_QUERY_EXTS (e.g. 'Response.json', 'Worker.go')
    # fall through to code_symbols only when an exact qualified symbol matches.
    if is_file_query and not is_explicit_path and not raw_rows:
        sym_fallback_rows = _run_symbol_query()
        if any(
            r["kind"] in _NON_PATH_SYMBOL_KINDS
            and _is_exact_or_php_suffix_symbol_match(str(r["symbol"] or ""), clean, clean_alt, is_php=bool(r["is_php"]))
            for r in sym_fallback_rows
        ):
            raw_rows = sym_fallback_rows
            glob_scored_matches = []
            is_file_query = False

    exact_or_direct: list[dict[str, Any]] = []
    matched_pkg_candidates: list[tuple[int, int, dict[str, Any]]] = []
    for row in raw_rows:
        item = {
            "symbol": row["symbol"],
            "entity_id": row["entity_id"],
            "kind": row["kind"],
            "type": row["type"],
            "title": row["title"],
            "file_path": row["file_path"],
            "_data_json": row["data_json"],
            "_is_php": bool(row["is_php"]),
            "_is_active": is_active_entity_status(row["status"]),
        }
        if row["kind"] in ("package_path", "inferred_path") and str(row["symbol"]).rstrip("/") != clean:
            sym_stripped = str(row["symbol"]).rstrip("/")
            pkg_score = match_path_pattern(clean, f"{sym_stripped}/**")
            if pkg_score > 0:
                matched_pkg_candidates.append((len(sym_stripped), pkg_score, item))
        else:
            exact_or_direct.append(item)
    active_pkg_cands = [entry for entry in matched_pkg_candidates if entry[2].get("_is_active", True)]
    effective_pkg_cands = active_pkg_cands or matched_pkg_candidates
    max_pkg_prefix_len = max((sym_len for sym_len, _, _ in effective_pkg_cands), default=0)
    pkg_prefix_items: list[tuple[int, dict[str, Any]]] = [
        (pkg_score, item) for sym_len, pkg_score, item in effective_pkg_cands if sym_len >= max_pkg_prefix_len
    ]

    if (
        not is_file_query
        and ("::" in clean or "." in clean)
        and any(
            item["kind"] in _NON_PATH_SYMBOL_KINDS
            and _is_exact_or_php_suffix_symbol_match(
                str(item["symbol"] or ""), clean, clean_alt, is_php=bool(item.get("_is_php"))
            )
            for item in exact_or_direct
        )
    ):
        exact_or_direct = [
            item
            for item in exact_or_direct
            if item["kind"] not in _NON_PATH_SYMBOL_KINDS
            or _is_exact_or_php_suffix_symbol_match(
                str(item["symbol"] or ""), clean, clean_alt, is_php=bool(item.get("_is_php"))
            )
        ]

    combined_pattern_matches = pkg_prefix_items + glob_scored_matches
    if combined_pattern_matches:
        active_pat_matches = [entry for entry in combined_pattern_matches if entry[1].get("_is_active", True)]
        effective_pat_matches = active_pat_matches or combined_pattern_matches
        max_pat_score = max(s for s, _ in effective_pat_matches)
        max_dir_score = max((s for s, _ in effective_pat_matches if 500 <= s < 1000), default=0)
        # Keep only matches at the highest pattern specificity tier when package_path/owned_path compete
        effective_pat_matches.sort(
            key=lambda entry: (
                0 if entry[1].get("_is_active", True) else 1,
                -entry[0],
                0 if entry[1]["type"] == "tech/component" else 1,
                -len(str(entry[1]["symbol"])),
                entry[1]["entity_id"],
            )
        )
        filtered_pattern_items = [
            item
            for score, item in effective_pat_matches
            if (
                score >= max_dir_score
                if 500 <= score < 1000
                else (score >= max_pat_score or item["kind"] != "package_path")
            )
        ]
    else:
        filtered_pattern_items = []

    merged_candidates = exact_or_direct + filtered_pattern_items
    active_merged = [item for item in merged_candidates if item.get("_is_active", True)]
    ordered_candidates = active_merged or merged_candidates

    results: list[dict[str, Any]] = []
    seen_entities: set[str] = set()
    for item in ordered_candidates:
        if item["entity_id"] not in seen_entities:
            seen_entities.add(item["entity_id"])
            if not include_internal_flags:
                item.pop("_is_php", None)
            item.pop("_is_active", None)
            raw_json = item.pop("_data_json", None)
            item["data"] = parse_json_dict(raw_json)
            results.append(item)

    return results
