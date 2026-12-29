"""Recursive CTE k-hop blast-radius traversal, symbol/path resolution, catalog & delta impact (CMP-GRAPH-TRAVERSAL-ENGINE)."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import IAC_CONFIG_SYMBOL_KINDS
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.graph.hotspots import (
    DEFAULT_HOTSPOTS_LIMIT,
    compute_architectural_hotspots,
    detect_shadow_boundary_violations,
)
from eidos.core.index.graph.storage import (
    allowed_provenances_for_confidence,
    build_spec_path_resolver,
    escape_sql_like,
    get_cached_spec_document,
    is_active_entity_status,
    is_conn_read_only,
    json_dumps,
    parse_json_dict,
    provenance_to_confidence,
    resolve_repo_root_from_conn,
)
from eidos.core.index.sync.code_graph import load_component_to_container_map
from eidos.core.spec.models import resolve_entity_prefix_meta
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    _PLACEHOLDER_PATHS,
    _POLYGLOT_TEST_CODE_EXTS,
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    expand_brace_globs,
    extract_entity_paths,
    is_test_binding_path_allowed,
    match_path_pattern,
    normalize_rel_path,
    parse_test_binding,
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


_WALK_CERTAINTY_RANK: dict[str, int] = {
    "git_cochange": 0,
    "inferred_ownership": 1,
    "ast_http": 2,
    "ast_reference": 3,
    "ast_import": 4,
    "ast_symbol": 5,
    "declared_spec": 6,
}


def _code_symbols_has_file_path(conn: sqlite3.Connection) -> bool:
    """Return True when ``code_symbols`` has a ``file_path`` column (False on minimal/legacy schemas)."""
    try:
        return any(
            str(r[1]).lower() == "file_path" for r in conn.execute("PRAGMA table_info(code_symbols);").fetchall()
        )
    except sqlite3.Error:
        return False


def _extract_symbol_query_targets(
    conn: sqlite3.Connection,
    raw_queries: Sequence[str],
) -> tuple[set[str], list[tuple[str, str, str]]]:
    """Return ``(bare_symbols, qualified_specs)`` for raw blast-radius inputs that resolve to exact AST code symbols.

    Entity IDs, ``.md`` spec paths, and file paths are ignored so symbol-reference projection runs strictly on
    symbol-scoped queries. Each ``qualified_specs`` item is ``(full_query, parent_symbol, leaf_symbol)``.
    """
    bare_symbols: set[str] = set()
    qualified_specs: list[tuple[str, str, str]] = []
    seen_qual: set[tuple[str, str, str]] = set()
    has_fp = _code_symbols_has_file_path(conn)
    php_parent_sql = (
        "(instr(parent_symbol, '\\') > 0 OR lower(file_path) LIKE '%.php')"
        if has_fp
        else "instr(parent_symbol, '\\') > 0"
    )
    php_sym_sql = "(instr(symbol, '\\') > 0 OR lower(file_path) LIKE '%.php')" if has_fp else "instr(symbol, '\\') > 0"
    for raw in raw_queries:
        raw_q = (raw or "").strip()
        if not raw_q:
            continue
        ent_row = conn.execute(
            "SELECT 1 FROM entities WHERE UPPER(id) = UPPER(?) LIMIT 1;",
            (raw_q,),
        ).fetchone()
        if ent_row is not None:
            continue
        php_fqcn = _resolve_php_fqcn_query(conn, raw_q)
        if php_fqcn is not None:
            if "::" in php_fqcn:
                parent, leaf = php_fqcn.rsplit("::", 1)
                parent = parent.strip()
                leaf = leaf.strip()
                if parent and leaf:
                    canon_parents: list[str] = [parent]
                    for (cp,) in conn.execute(
                        """
                        SELECT DISTINCT parent_symbol FROM code_symbols
                        WHERE is_test = 0
                          AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                          AND symbol = ? COLLATE NOCASE
                          AND (
                              parent_symbol = ? COLLATE NOCASE
                              OR substr(parent_symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                          );
                        """,
                        (leaf, parent, parent, f"\\{parent}"),
                    ).fetchall():
                        cp_s = str(cp or "").strip()
                        if cp_s and cp_s not in canon_parents:
                            canon_parents.append(cp_s)
                    for cp_s in canon_parents:
                        spec = (f"{cp_s}::{leaf}", cp_s, leaf)
                        if spec not in seen_qual:
                            seen_qual.add(spec)
                            qualified_specs.append(spec)
            else:
                for suf in _php_namespace_suffixes(php_fqcn):
                    bare_symbols.add(suf)
                for (csym,) in conn.execute(
                    """
                    SELECT DISTINCT symbol FROM code_symbols
                    WHERE is_test = 0
                      AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                      AND (
                          symbol = ? COLLATE NOCASE
                          OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                      );
                    """,
                    (php_fqcn, php_fqcn, f"\\{php_fqcn}"),
                ).fetchall():
                    for suf in _php_namespace_suffixes(str(csym or "").strip()):
                        bare_symbols.add(suf)
            continue
        clean = raw_q.replace("\\", "/")
        while clean.startswith("./"):
            clean = clean[2:]
        clean = clean.strip("/")
        if not clean or clean.lower().endswith(".md") or "/" in clean:
            continue
        if "::" not in clean and Path(clean).suffix.lower() in _FILE_QUERY_EXTS:
            exact_file_row = conn.execute(
                """
                SELECT 1 FROM symbol_mappings
                WHERE symbol = ?
                  AND kind IN ('source_path', 'owned_path', 'inferred_path', 'specification_file', 'test_binding')
                LIMIT 1;
                """,
                (clean,),
            ).fetchone()
            if exact_file_row is not None:
                continue
        if "::" in clean or "." in clean:
            sep = "::" if "::" in clean else "."
            parent, leaf = clean.rsplit(sep, 1)
            parent = parent.strip()
            leaf = leaf.strip()
            if not parent or not leaf:
                continue
            row = conn.execute(
                f"""
                SELECT 1 FROM code_symbols
                WHERE is_test = 0
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                  AND (
                      (
                          (
                              parent_symbol = ?
                              OR (
                                  {php_parent_sql}
                                  AND (
                                      parent_symbol = ? COLLATE NOCASE
                                      OR substr(parent_symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                                  )
                              )
                          )
                          AND (
                              symbol = ?
                              OR ({php_parent_sql} AND symbol = ? COLLATE NOCASE)
                          )
                      )
                      OR symbol = ?
                      OR (
                          {php_sym_sql}
                          AND (
                              symbol = ? COLLATE NOCASE
                              OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                          )
                      )
                  )
                LIMIT 1;
                """,
                (parent, parent, parent, f"\\{parent}", leaf, leaf, clean, clean, clean, f"\\{clean}"),
            ).fetchone()
            if row is not None:
                spec = (clean, parent, leaf)
                if spec not in seen_qual:
                    seen_qual.add(spec)
                    qualified_specs.append(spec)
        else:
            row = conn.execute(
                f"""
                SELECT 1 FROM code_symbols
                WHERE is_test = 0
                  AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                  AND (
                      symbol = ?
                      OR (
                          {php_sym_sql}
                          AND (
                              symbol = ? COLLATE NOCASE
                              OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                          )
                      )
                  )
                LIMIT 1;
                """,
                (clean, clean, clean, f"\\{clean}"),
            ).fetchone()
            if row is not None:
                bare_symbols.add(clean)
    return bare_symbols, qualified_specs


def _project_symbol_reference_callers(
    conn: sqlite3.Connection,
    raw_queries: Sequence[str],
    seed_ids: Sequence[str],
    best_by_node: dict[str, dict[str, Any]],
) -> None:
    """Merge direct non-test ``symbol_references`` callers as depth-1 ``ast_reference`` neighbors for symbol queries."""
    bare_symbols, qualified_specs = _extract_symbol_query_targets(conn, raw_queries)
    if not bare_symbols and not qualified_specs:
        return

    lookup_names: set[str] = set(bare_symbols)
    qual_by_leaf: dict[str, list[tuple[str, str]]] = {}
    qual_by_leaf_ci: dict[str, list[tuple[str, str]]] = {}
    qualified_full_names: set[str] = set()
    for full_q, parent, leaf in qualified_specs:
        lookup_names.add(full_q)
        lookup_names.add(leaf)
        qualified_full_names.add(full_q)
        for suf_p in _php_namespace_suffixes(parent)[1:]:
            short_qual = f"{suf_p}::{leaf}"
            lookup_names.add(short_qual)
            qualified_full_names.add(short_qual)
        qual_by_leaf.setdefault(leaf, []).append((full_q, parent))
        qual_by_leaf_ci.setdefault(leaf.lower(), []).append((full_q, parent))

    sym_list = sorted(lookup_names)
    sym_ph = ",".join("?" for _ in sym_list)
    try:
        ref_rows = conn.execute(
            f"""
            SELECT sr.source_file, sr.entity_id, sr.caller_symbol, sr.referenced_symbol, sr.ref_kind, sr.line_num,
                   ent.type, ent.title, ent.domain, ent.file_path, ent.status, ent.data_json
            FROM symbol_references sr
            JOIN entities ent ON ent.id = sr.entity_id
            WHERE sr.is_test = 0
              AND sr.entity_id != ''
              AND sr.referenced_symbol COLLATE NOCASE IN ({sym_ph})
              AND ent.type IN ('tech/component', 'tech/container')
            ORDER BY CASE WHEN ent.type = 'tech/component' THEN 0 ELSE 1 END,
                     sr.entity_id ASC, sr.source_file ASC, sr.line_num ASC;
            """,
            sym_list,
        ).fetchall()
    except sqlite3.Error:
        return
    if not ref_rows:
        return

    seed_set = set(seed_ids)
    parent_ref_files: dict[str, set[str]] = {}
    parent_ref_files_ci: dict[str, set[str]] = {}
    qual_coupled_entities: dict[str, set[str]] = {}
    qual_coupled_entities_ci: dict[str, set[str]] = {}
    if qual_by_leaf:
        parent_names = sorted({pk for _, p, _ in qualified_specs if p for pk in _php_namespace_suffixes(p) if pk})
        if parent_names:
            p_ph = ",".join("?" for _ in parent_names)
            for p_sym, p_file in conn.execute(
                f"""
                SELECT referenced_symbol, source_file FROM symbol_references
                WHERE is_test = 0
                  AND referenced_symbol COLLATE NOCASE IN ({p_ph});
                """,
                parent_names,
            ).fetchall():
                p_str = str(p_sym)
                f_str = str(p_file)
                parent_ref_files.setdefault(p_str, set()).add(f_str)
                parent_ref_files_ci.setdefault(p_str.lower(), set()).add(f_str)
        has_fp = _code_symbols_has_file_path(conn)
        php_parent_sql = (
            "(instr(parent_symbol, '\\') > 0 OR lower(file_path) LIKE '%.php')"
            if has_fp
            else "instr(parent_symbol, '\\') > 0"
        )
        php_sym_sql = (
            "(instr(symbol, '\\') > 0 OR lower(file_path) LIKE '%.php')" if has_fp else "instr(symbol, '\\') > 0"
        )
        for full_q, parent, leaf in qualified_specs:
            q_seeds = {
                str(r[0])
                for r in conn.execute(
                    f"""
                    SELECT DISTINCT entity_id FROM code_symbols
                    WHERE is_test = 0
                      AND kind NOT IN ('import', 'namespace', 'http_endpoint', 'http_request')
                      AND (
                          (
                              (
                                  parent_symbol = ?
                                  OR (
                                      {php_parent_sql}
                                      AND (
                                          parent_symbol = ? COLLATE NOCASE
                                          OR substr(parent_symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                                      )
                                  )
                              )
                              AND (
                                  symbol = ?
                                  OR ({php_parent_sql} AND symbol = ? COLLATE NOCASE)
                              )
                          )
                          OR symbol = ?
                          OR (
                              {php_sym_sql}
                              AND (
                                  symbol = ? COLLATE NOCASE
                                  OR substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE
                              )
                          )
                      );
                    """,
                    (parent, parent, parent, f"\\{parent}", leaf, leaf, full_q, full_q, full_q, f"\\{full_q}"),
                ).fetchall()
                if r[0]
            }
            if not q_seeds:
                continue
            qs_ph = ",".join("?" for _ in q_seeds)
            coupled: set[str] = set()
            for (cid,) in conn.execute(
                f"""
                SELECT DISTINCT source_id FROM edges
                WHERE target_id IN ({qs_ph})
                  AND rel_type IN ('depends_on', 'consumes_api')
                  AND provenance IN ('ast_import', 'ast_http', 'declared_spec')
                UNION
                SELECT DISTINCT source_entity_id FROM code_couplings
                WHERE target_entity_id IN ({qs_ph});
                """,
                (*q_seeds, *q_seeds),
            ).fetchall():
                if cid:
                    coupled.add(str(cid))
            qual_coupled_entities.setdefault(leaf, set()).update(coupled)
            qual_coupled_entities_ci.setdefault(leaf.lower(), set()).update(coupled)

    bare_symbols_lower = {s.lower() for s in bare_symbols}
    qualified_full_lower = {s.lower() for s in qualified_full_names}
    php_bare_lower = {suf.lower() for s in bare_symbols if "\\" in s for suf in _php_namespace_suffixes(s)}
    php_qual_leaf_lower = {leaf.lower() for full_q, parent, leaf in qualified_specs if "\\" in full_q or "\\" in parent}
    grouped: dict[str, list[sqlite3.Row]] = {}
    claimed_component_files: set[str] = set()
    matched_component_containers: set[str] = set()
    for row in ref_rows:
        eid = str(row["entity_id"] or "")
        if not eid or eid in seed_set or not is_active_entity_status(row["status"]):
            continue
        rsym = str(row["referenced_symbol"] or "")
        src_f = str(row["source_file"] or "")
        rsym_low = rsym.lower()
        is_php_caller = src_f.lower().endswith(".php") or "\\" in rsym
        direct_hit = (
            rsym in bare_symbols
            or rsym in qualified_full_names
            or (
                (is_php_caller or rsym_low in php_bare_lower)
                and (rsym_low in bare_symbols_lower or rsym_low in qualified_full_lower)
            )
        )
        if not direct_hit:
            use_ci = is_php_caller or rsym_low in php_qual_leaf_lower
            qual_entries = qual_by_leaf_ci.get(rsym_low, ()) if use_ci else qual_by_leaf.get(rsym, ())
            if not qual_entries:
                continue
            parents = [p for _, p in qual_entries]
            coupled_set = qual_coupled_entities_ci.get(rsym_low, ()) if use_ci else qual_coupled_entities.get(rsym, ())
            p_map = parent_ref_files_ci if use_ci else parent_ref_files
            if not (
                eid in coupled_set
                or any(
                    src_f in p_map.get(pk.lower() if use_ci else pk, ())
                    for p in parents
                    for pk in _php_namespace_suffixes(p)
                    if pk
                )
            ):
                continue
        etype = str(row["type"] or "")
        if etype == "tech/component":
            claimed_component_files.add(src_f)
            c_data = parse_json_dict(row["data_json"])
            parent_cnt = str(c_data.get("container") or "").strip()
            if parent_cnt:
                matched_component_containers.add(parent_cnt)
        elif src_f in claimed_component_files or eid in matched_component_containers:
            continue
        grouped.setdefault(eid, []).append(row)

    for eid, rows in grouped.items():
        existing = best_by_node.get(eid)
        if existing is not None and existing["depth"] == 1 and existing["confidence"] == "observed":
            continue
        first = rows[0]
        src_file = str(first["source_file"] or "")
        line_num = int(first["line_num"] or 0)
        caller_sym = str(first["caller_symbol"] or "").strip()
        ref_sym = str(first["referenced_symbol"] or "")
        ref_kind = str(first["ref_kind"] or "call")
        caller_part = f" {caller_sym}" if caller_sym else ""
        ev = f"{src_file}:{line_num}{caller_part} -> {ref_sym} ({ref_kind})"
        if len(rows) > 1:
            ev = f"{ev} (+{len(rows) - 1} more)"
        data = parse_json_dict(first["data_json"])
        comp_domain = str(data.get("domain") or "").strip()
        best_by_node[eid] = {
            "id": eid,
            "depth": 1,
            "type": first["type"],
            "title": first["title"],
            "domain": comp_domain or first["domain"],
            "file_path": first["file_path"],
            "provenance": "ast_reference",
            "confidence": provenance_to_confidence("ast_reference"),
            "via_rel_type": "references_symbol",
            "evidence": ev,
            "data": data,
        }


def execute_k_hop_traversal(
    conn: sqlite3.Connection,
    entity_id: str | Sequence[str],
    max_depth: int = 2,
    min_confidence: str = "inferred",
) -> list[dict[str, Any]]:
    """Traverse graph up to k hops in both directions using recursive CTE while filtering edges below min_confidence."""
    allowed_provs = allowed_provenances_for_confidence(min_confidence)
    raw_queries = [entity_id] if isinstance(entity_id, str) else [str(item) for item in entity_id]
    if isinstance(entity_id, str):
        seed_ids = resolve_blast_radius_targets(conn, entity_id)
    else:
        seed_ids = []
        for item in raw_queries:
            for r_id in resolve_blast_radius_targets(conn, item):
                if r_id not in seed_ids:
                    seed_ids.append(r_id)
    if not seed_ids or not allowed_provs:
        return []

    seed_json = json_dumps(list(seed_ids))
    prov_ph = ",".join("?" for _ in allowed_provs)

    stop_expand_types = frozenset(
        (
            "product/domain",
            "design/system",
            "product/persona",
            "delta/mutation",
            "tech/architecture",
            "product/system",
            "product/exploration",
            "agent/memory",
        )
    )
    cursor = conn.cursor()
    seed_rows = cursor.execute(
        """
        SELECT ent.id, ent.type
        FROM entities ent
        JOIN json_each(?) s ON ent.id = s.value;
        """,
        (seed_json,),
    ).fetchall()
    if not seed_rows:
        return []

    best_meta: dict[str, tuple[int, str, str, str]] = {}
    node_types: dict[str, str] = {}
    frontier: dict[str, tuple[str, str]] = {}
    for srow in seed_rows:
        sid = str(srow["id"])
        stype = str(srow["type"] or "")
        best_meta[sid] = (0, "declared_spec", "", "")
        node_types[sid] = stype
        frontier[sid] = ("declared_spec", "")

    expanded_non_cochange: set[str] = set()
    hop_sql = f"""
        SELECT f.value AS cur_id,
               e.target_id AS next_id,
               e.provenance AS e_prov,
               e.rel_type AS e_rel,
               e.evidence AS e_ev,
               next_ent.type AS next_type
        FROM json_each(?) f
        JOIN edges e ON e.source_id = f.value
        JOIN entities next_ent ON next_ent.id = e.target_id
        WHERE e.provenance IN ({prov_ph})
          AND (e.provenance != 'git_cochange' OR ? = 1)
          AND e.target_id NOT LIKE 'DLT-%'
          AND (
              next_ent.type != 'agent/memory'
              OR (
                  ? = 1
                  AND next_ent.status = 'active'
                  AND ('/' || REPLACE(next_ent.file_path, '\\', '/')) NOT LIKE '%/memory/archive/%'
              )
          )
        UNION ALL
        SELECT f.value AS cur_id,
               e.source_id AS next_id,
               e.provenance AS e_prov,
               e.rel_type AS e_rel,
               e.evidence AS e_ev,
               next_ent.type AS next_type
        FROM json_each(?) f
        JOIN edges e ON e.target_id = f.value
        JOIN entities next_ent ON next_ent.id = e.source_id
        WHERE e.provenance IN ({prov_ph})
          AND (e.provenance != 'git_cochange' OR ? = 1)
          AND e.source_id NOT LIKE 'DLT-%'
          AND (
              next_ent.type != 'agent/memory'
              OR (
                  ? = 1
                  AND next_ent.status = 'active'
                  AND ('/' || REPLACE(next_ent.file_path, '\\', '/')) NOT LIKE '%/memory/archive/%'
              )
          );
    """

    for hop in range(1, max_depth + 1):
        expand_ids = [
            nid
            for nid, (w_prov, _w_ev) in frontier.items()
            if w_prov != "git_cochange" and (hop == 1 or node_types.get(nid, "") not in stop_expand_types)
        ]
        if not expand_ids:
            break
        expanded_non_cochange.update(expand_ids)
        frontier_json = json_dumps(expand_ids)
        params = (frontier_json, *allowed_provs, hop, hop, frontier_json, *allowed_provs, hop, hop)
        next_frontier: dict[str, tuple[str, str]] = {}
        for erow in cursor.execute(hop_sql, params).fetchall():
            cur_id = str(erow["cur_id"])
            nid = str(erow["next_id"])
            if nid in expanded_non_cochange:
                continue
            cur_prov, cur_ev = frontier[cur_id]
            e_prov = str(erow["e_prov"] or "declared_spec")
            e_rel = str(erow["e_rel"] or "")
            e_ev = str(erow["e_ev"] or "")
            ntype = str(erow["next_type"] or "")
            node_types[nid] = ntype
            if hop == 1:
                next_prov = e_prov
            else:
                next_prov = (
                    e_prov if _WALK_CERTAINTY_RANK.get(e_prov, 6) < _WALK_CERTAINTY_RANK.get(cur_prov, 6) else cur_prov
                )
            next_ev = e_ev if e_ev else cur_ev
            next_rank = _WALK_CERTAINTY_RANK.get(next_prov, 6)
            existing_m = best_meta.get(nid)
            if existing_m is None or (existing_m[0] == hop and next_rank > _WALK_CERTAINTY_RANK.get(existing_m[1], 0)):
                best_meta[nid] = (hop, next_prov, e_rel, next_ev)
            if next_prov != "git_cochange":
                prev_nf = next_frontier.get(nid)
                if prev_nf is None or next_rank > _WALK_CERTAINTY_RANK.get(prev_nf[0], 0):
                    next_frontier[nid] = (next_prov, next_ev)
        frontier = next_frontier

    best_by_node: dict[str, dict[str, Any]] = {}
    all_ids_json = json_dumps(sorted(best_meta.keys()))
    for row in cursor.execute(
        """
        SELECT ent.id, ent.type, ent.title, ent.domain, ent.file_path, ent.data_json
        FROM entities ent
        JOIN json_each(?) ids ON ent.id = ids.value;
        """,
        (all_ids_json,),
    ).fetchall():
        nid = str(row["id"])
        depth, prov, via_rel, ev = best_meta[nid]
        data = parse_json_dict(row["data_json"])
        comp_domain = str(data.get("domain") or "").strip()
        best_by_node[nid] = {
            "id": nid,
            "depth": depth,
            "type": row["type"],
            "title": row["title"],
            "domain": comp_domain or row["domain"],
            "file_path": row["file_path"],
            "provenance": prov,
            "confidence": provenance_to_confidence(prov),
            "via_rel_type": via_rel,
            "evidence": ev,
            "data": data,
        }
    if max_depth >= 1 and "ast_reference" in allowed_provs:
        _project_symbol_reference_callers(conn, raw_queries, seed_ids, best_by_node)
    return sorted(best_by_node.values(), key=lambda item: (item["depth"], item["id"]))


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


def query_spec_catalog_in_db(
    conn: sqlite3.Connection,
    eidos_dir: Path,
    repo_root: Path | None = None,
) -> tuple[dict[str, tuple[Path, str, dict[str, Any]]], dict[str, tuple[Path, dict[str, Any]]]]:
    """Query the specification catalog (specs_by_id, invariant_map) from indexed entities."""
    from eidos.core.spec.models import FrontmatterModel

    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]] = {}
    invariant_map: dict[str, tuple[Path, dict[str, Any]]] = {}

    rows = conn.execute(
        """
        SELECT id, type, file_path, data_json
        FROM entities
        WHERE type NOT IN ('invariant', 'delta/mutation', 'agent/memory')
        ORDER BY file_path, id;
        """
    ).fetchall()

    for row in rows:
        doc_id = str(row["id"] or "").strip()
        doc_type = str(row["type"] or "").strip()
        rel_fp = normalize_rel_path(str(row["file_path"] or ""))
        if not doc_id or not rel_fp:
            continue
        raw_dj = row["data_json"]
        fm = parse_json_dict(raw_dj)
        if not fm and not (
            isinstance(raw_dj, dict)
            or (
                isinstance(raw_dj, (str, bytes, bytearray))
                and bool(
                    re.fullmatch(
                        r"\{\s*\}",
                        raw_dj.decode("utf-8", errors="ignore").strip()
                        if not isinstance(raw_dj, str)
                        else raw_dj.strip(),
                    )
                )
            )
        ):
            continue

        spec_dir_prefix = f"{eidos_dir.name}/"
        if repo_root is not None and (repo_root / rel_fp).exists():
            p = repo_root / rel_fp
        elif eidos_dir.name and rel_fp.startswith(spec_dir_prefix):
            p = eidos_dir / rel_fp[len(spec_dir_prefix) :]
        else:
            p = eidos_dir / rel_fp

        specs_by_id[doc_id] = (p, doc_type, fm)
        model = FrontmatterModel.model_validate(fm)
        for inv in model.all_invariants():
            if inv.id:
                invariant_map[inv.id] = (p, inv.model_dump(exclude_none=True))

    return specs_by_id, invariant_map


def compute_delta_impact_in_db(
    conn: sqlite3.Connection,
    mutations: list[dict[str, Any]],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Compute SpecDelta (affects, blast_radius) from persisted entities and edges in the knowledge graph."""
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

    def _add_unique(lst: list[str], item: str) -> None:
        if item and item not in lst:
            lst.append(item)

    _resolve_ref_id = build_spec_path_resolver(conn)

    comp_to_container = load_component_to_container_map(conn)
    contract_to_container: dict[str, str] = {}
    cnt_dependents: dict[str, list[str]] = {}
    comp_dependents: dict[str, list[str]] = {}
    entity_to_caps: dict[str, list[str]] = {}
    cap_to_domain: dict[str, str] = {}
    cap_containers: dict[str, list[str]] = {}
    cap_components: dict[str, list[str]] = {}
    cap_personas: dict[str, list[str]] = {}
    cap_screens: dict[str, list[str]] = {}
    raw_asserts: dict[str, list[str]] = {}

    cap_ids = {
        str(r[0]) for r in conn.execute("SELECT id FROM entities WHERE type = 'product/capability';").fetchall() if r[0]
    }
    pol_ids = [
        str(r[0])
        for r in conn.execute("SELECT id FROM entities WHERE type = 'product/policy' ORDER BY id;").fetchall()
        if r[0]
    ]
    ds_rows = [
        str(r[0])
        for r in conn.execute("SELECT id FROM entities WHERE type = 'design/system' ORDER BY id;").fetchall()
        if r[0]
    ]
    default_ds_id = ds_rows[0] if ds_rows else "DS-001"
    clt_ids = [
        str(r[0])
        for r in conn.execute("SELECT id FROM entities WHERE type = 'design/client' ORDER BY id;").fetchall()
        if r[0]
    ]

    clt_container: dict[str, str] = {}
    clt_ds: dict[str, str] = {}
    clt_screens: dict[str, list[str]] = {}

    for src_id, dst_id, rel_type in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall():
        src = str(src_id or "")
        dst = str(dst_id or "")
        if not src or not dst:
            continue
        if rel_type == "part_of":
            comp_to_container[src] = dst
        elif rel_type == "contains_component":
            comp_to_container.setdefault(dst, src)
        elif rel_type == "owned_by" and dst.startswith("CNT-"):
            contract_to_container[src] = dst
        elif rel_type == "depends_on" and src.startswith("CNT-") and dst.startswith("CNT-") and src != dst:
            _add_unique(cnt_dependents.setdefault(dst, []), src)
        elif rel_type == "consumes_api" and src != dst:
            _add_unique(comp_dependents.setdefault(dst, []), src)
        elif rel_type == "implements" and src in cap_ids:
            _add_unique(entity_to_caps.setdefault(dst, []), src)
            if dst.startswith("CNT-"):
                _add_unique(cap_containers.setdefault(src, []), dst)
            elif dst.startswith("CMP-"):
                _add_unique(cap_components.setdefault(src, []), dst)
        elif rel_type == "realizes" and src in cap_ids:
            cap_to_domain[src] = dst
        elif rel_type == "serves_persona" and src in cap_ids:
            _add_unique(cap_personas.setdefault(src, []), dst)
        elif rel_type == "delivered_by" and src in cap_ids and dst.startswith("SCR-"):
            _add_unique(cap_screens.setdefault(src, []), dst)
        elif rel_type == "implemented_by" and src in clt_ids:
            clt_container[src] = dst
        elif rel_type == "styled_by" and src in clt_ids:
            clt_ds[src] = dst
        elif rel_type == "has_screen" and src in clt_ids:
            _add_unique(clt_screens.setdefault(src, []), dst)
        elif rel_type == "asserts" and "::" not in src:
            _add_unique(raw_asserts.setdefault(src, []), dst)

    # Filter out component-scoped invariants that were also rolled up onto parent containers in edges
    entity_invariants: dict[str, list[str]] = {}
    for owner_id, inv_list in raw_asserts.items():
        if owner_id.startswith("CNT-"):
            comp_invs = {
                inv_id
                for cmp_id, cnt_id in comp_to_container.items()
                if cnt_id == owner_id
                for inv_id in raw_asserts.get(cmp_id, [])
            }
            filtered = [inv_id for inv_id in inv_list if inv_id not in comp_invs]
            if filtered:
                entity_invariants[owner_id] = filtered
        else:
            entity_invariants[owner_id] = list(inv_list)

    for pid in pol_ids:
        if pid not in entity_invariants or not entity_invariants[pid]:
            entity_invariants[pid] = [pid]

    inv_to_owners: dict[str, list[str]] = {}
    for owner_id, inv_ids in entity_invariants.items():
        for inv_id in inv_ids:
            if inv_id != owner_id:
                _add_unique(inv_to_owners.setdefault(inv_id, []), owner_id)

    client_by_id: dict[str, dict[str, Any]] = {}
    container_to_clients: dict[str, list[dict[str, Any]]] = {}
    for cl_id in clt_ids:
        cnt_ref = clt_container.get(cl_id, "N/A")
        ds_ref = clt_ds.get(cl_id) or default_ds_id
        cl_obj = {
            "id": cl_id,
            "container": cnt_ref,
            "design_system": ds_ref,
            "screens": clt_screens.get(cl_id, []),
        }
        client_by_id[cl_id] = cl_obj
        if cnt_ref and cnt_ref != "N/A":
            container_to_clients.setdefault(cnt_ref, []).append(cl_obj)

    muts = [normalize_delta_mutation(m) if isinstance(m, dict) else m for m in (mutations or [])]

    aff_lists: dict[str, list[str]] = {
        "containers": [],
        "components": [],
        "contracts": [],
        "capabilities": [],
        "domains": [],
        "policies": [],
        "personas": [],
        "design_systems": [],
        "screens": [],
        "ui_components": [],
        "clients": [],
        "flows": [],
    }
    br_lists: dict[str, list[str]] = {
        "impacted_containers": [],
        "impacted_components": [],
        "impacted_design_systems": [],
        "impacted_screens": [],
        "impacted_personas": [],
        "invariants_to_enforce": [],
    }

    kind_to_cat = {
        "container": "containers",
        "component": "components",
        "contract": "contracts",
        "capability": "capabilities",
        "domain": "domains",
        "policy": "policies",
        "persona": "personas",
        "design_system": "design_systems",
        "screen": "screens",
        "ui_component": "ui_components",
        "client": "clients",
        "flow": "flows",
    }
    seed_entities: list[str] = []
    for m in muts:
        if not isinstance(m, dict):
            continue
        raw_t = m.get("target")
        if not raw_t or not isinstance(raw_t, str) or not raw_t.strip():
            continue
        resolved_id = _resolve_ref_id(raw_t.strip())
        p_meta = resolve_entity_prefix_meta(resolved_id)
        if p_meta is None:
            continue
        entity_kind = p_meta[1]
        if entity_kind == "invariant":
            _add_unique(br_lists["invariants_to_enforce"], resolved_id)
            for owner_id in inv_to_owners.get(resolved_id, []):
                o_meta = resolve_entity_prefix_meta(owner_id)
                o_cat = kind_to_cat.get(o_meta[1]) if o_meta else None
                if o_cat:
                    _add_unique(aff_lists[o_cat], owner_id)
                    _add_unique(seed_entities, owner_id)
                    if o_cat == "components" and owner_id in comp_to_container:
                        _add_unique(aff_lists["containers"], comp_to_container[owner_id])
                    elif o_cat == "capabilities" and owner_id in cap_to_domain:
                        _add_unique(aff_lists["domains"], cap_to_domain[owner_id])
            continue
        cat = kind_to_cat.get(entity_kind)
        if not cat:
            continue
        _add_unique(aff_lists[cat], resolved_id)
        _add_unique(seed_entities, resolved_id)
        if cat == "components" and resolved_id in comp_to_container:
            _add_unique(aff_lists["containers"], comp_to_container[resolved_id])
        elif cat == "contracts" and resolved_id in contract_to_container:
            _add_unique(aff_lists["containers"], contract_to_container[resolved_id])
        elif cat == "capabilities" and resolved_id in cap_to_domain:
            _add_unique(aff_lists["domains"], cap_to_domain[resolved_id])

    for cnt_id in aff_lists["containers"]:
        _add_unique(br_lists["impacted_containers"], cnt_id)
        for dep_cnt in cnt_dependents.get(cnt_id, []):
            _add_unique(br_lists["impacted_containers"], dep_cnt)
        for cl in container_to_clients.get(cnt_id, []):
            if cl.get("design_system"):
                _add_unique(br_lists["impacted_design_systems"], str(cl["design_system"]))
            for scr_id in cl.get("screens", []) or []:
                _add_unique(br_lists["impacted_screens"], _resolve_ref_id(scr_id))

    for cmp_id in aff_lists["components"]:
        _add_unique(br_lists["impacted_components"], cmp_id)
        for dep_cmp in comp_dependents.get(cmp_id, []):
            _add_unique(br_lists["impacted_components"], dep_cmp)
            if dep_cmp in comp_to_container:
                _add_unique(br_lists["impacted_containers"], comp_to_container[dep_cmp])
        if cmp_id in comp_to_container:
            _add_unique(br_lists["impacted_containers"], comp_to_container[cmp_id])

    for ds_id in aff_lists["design_systems"]:
        _add_unique(br_lists["impacted_design_systems"], ds_id)
    for scr_id in aff_lists["screens"]:
        _add_unique(br_lists["impacted_screens"], scr_id)
    for per_id in aff_lists["personas"]:
        _add_unique(br_lists["impacted_personas"], per_id)
    for cl_id in aff_lists["clients"]:
        cl_obj = client_by_id.get(cl_id)
        if cl_obj:
            if cl_obj.get("container") and cl_obj["container"] != "N/A":
                _add_unique(br_lists["impacted_containers"], str(cl_obj["container"]))
            if cl_obj.get("design_system"):
                _add_unique(br_lists["impacted_design_systems"], str(cl_obj["design_system"]))
            for scr_id in cl_obj.get("screens", []) or []:
                _add_unique(br_lists["impacted_screens"], _resolve_ref_id(scr_id))

    related_caps = list(aff_lists["capabilities"])
    for ent_id in seed_entities + aff_lists["containers"] + aff_lists["components"]:
        for cid in entity_to_caps.get(ent_id, []):
            _add_unique(related_caps, cid)

    for cap_id in related_caps:
        if cap_id not in cap_ids:
            continue
        if cap_id in aff_lists["capabilities"]:
            for cnt_id in cap_containers.get(cap_id, []):
                _add_unique(br_lists["impacted_containers"], cnt_id)
            for cmp_id in cap_components.get(cap_id, []):
                _add_unique(br_lists["impacted_components"], cmp_id)
        for per_id in cap_personas.get(cap_id, []):
            _add_unique(br_lists["impacted_personas"], per_id)
        for scr_id in cap_screens.get(cap_id, []):
            _add_unique(br_lists["impacted_screens"], scr_id)

    for seed_id in seed_entities + aff_lists["containers"] + br_lists["impacted_components"]:
        for inv_id in entity_invariants.get(seed_id, []):
            _add_unique(br_lists["invariants_to_enforce"], inv_id)

    derived_affects = {k: v for k, v in aff_lists.items() if v}
    derived_blast_radius = {k: v for k, v in br_lists.items() if v}
    return derived_affects, derived_blast_radius


_PUBLIC_SURFACE_HEADING_RE = re.compile(r"^##+\s+Public\s+Surface\b", re.MULTILINE | re.IGNORECASE)


def _pct(numerator: int, denominator: int) -> float:
    return round(100.0 * numerator / denominator, 1) if denominator > 0 else 100.0


def _gitignored_paths(repo_root: Path, rel_paths: list[str]) -> set[str]:
    """Return subset of ``rel_paths`` ignored by Git (``.gitignore`` / exclude rules)."""
    from eidos.core.workspace.project import find_git_root

    if not rel_paths or find_git_root(repo_root) is None:
        return set()
    import subprocess

    ignored: set[str] = set()
    try:
        res = subprocess.run(
            ["git", "check-ignore", "--stdin", "-z"],
            cwd=repo_root,
            input="\0".join(p.replace("\\", "/") for p in rel_paths),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode in (0, 1) and res.stdout:
            for item in res.stdout.split("\0"):
                if item:
                    ignored.add(item.replace("\\", "/"))
    except OSError:
        pass
    return ignored


def compute_governance_health(
    conn: sqlite3.Connection,
    repo_root: Path,
    eidos_dir: Path,
    *,
    validation_report: Any = None,
    hotspots_limit: int = DEFAULT_HOTSPOTS_LIMIT,
) -> dict[str, Any]:
    """Compute a deterministic architecture governance health scorecard from the synced knowledge graph."""
    from eidos.core.workspace.project import is_generated_or_vendored

    root_res = repo_root.resolve()
    eidos_res = eidos_dir.resolve()
    repo_cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_res, repo_root=root_res)
    nested_prefixes = discover_nested_subproject_prefixes(root_res, repo_config=repo_cfg)

    def _in_nested_subproject(rel_path: str) -> bool:
        return bool(
            rel_path
            and nested_prefixes
            and any(
                rel_path == (np := pref.rstrip("/")) or rel_path.startswith(f"{np}/")
                for pref in nested_prefixes
                if pref.rstrip("/")
            )
        )

    if validation_report is None:
        from eidos.core.spec.validator import SpecValidator

        validation_report = SpecValidator().validate_directory(eidos_res)

    # 1. Active entities by type
    ent_rows = conn.execute(
        "SELECT id, type, status, file_path, data_json FROM entities WHERE type != 'invariant';"
    ).fetchall()

    owned_patterns: list[str] = []
    comp_total = 0
    comp_documented = 0
    cnt_total = 0
    cnt_documented = 0
    contracts_total = 0
    contracts_verified = 0
    caps_total = 0
    caps_with_bound = 0
    cap_invs_total = 0
    cap_invs_bound = 0
    ratchet_entries = 0
    ratchet_max_imports = 0

    for r in ent_rows:
        etype = str(r["type"] or "")
        if not is_active_entity_status(r["status"]):
            continue
        data = parse_json_dict(r["data_json"])

        if etype in ("tech/container", "tech/component"):
            for raw_pat in extract_entity_paths(data):
                owned_patterns.extend(expand_brace_globs(raw_pat))
            is_component = etype == "tech/component"
            if is_component:
                comp_total += 1
            else:
                cnt_total += 1
            raw_fp = str(r["file_path"] or "").strip()
            spec_p = Path(raw_fp)
            if not spec_p.is_absolute():
                cand = root_res / spec_p
                spec_p = cand if cand.is_file() else (eidos_res / spec_p)
            if spec_p.is_file():
                doc, _, _ = get_cached_spec_document(spec_p)
                body_txt = (doc.body if doc is not None else "") or ""
                if _PUBLIC_SURFACE_HEADING_RE.search(body_txt):
                    if is_component:
                        comp_documented += 1
                    else:
                        cnt_documented += 1

        elif etype == "tech/contract":
            contracts_total += 1
            if extract_entity_paths({"specification_file": data.get("specification_file")}):
                contracts_verified += 1

        elif etype == "product/capability":
            caps_total += 1
            raw_tech = data.get("technical")
            tech = raw_tech if isinstance(raw_tech, dict) else {}
            raw_invs = tech.get("invariants")
            invs = raw_invs if isinstance(raw_invs, list) else []
            has_bound = False
            for inv in invs:
                if not isinstance(inv, dict):
                    continue
                cap_invs_total += 1
                tb = str(inv.get("test_binding") or "").strip()
                parsed_tb = (
                    parse_test_binding(tb, allow_bare_file=True)
                    if tb and tb.upper() not in _PLACEHOLDER_PATHS
                    else None
                )
                if parsed_tb is not None:
                    tb_ok, tb_abs = is_test_binding_path_allowed(
                        parsed_tb[0],
                        root_res,
                        eidos_dir=eidos_res,
                        repo_config=repo_cfg,
                    )
                    if tb_ok and tb_abs is not None:
                        tb_rel = tb_abs.relative_to(root_res).as_posix()
                        tb_in = normalize_rel_path(parsed_tb[0])
                        if not _in_nested_subproject(tb_rel) and not _in_nested_subproject(tb_in):
                            cap_invs_bound += 1
                            has_bound = True
            if has_bound:
                caps_with_bound += 1

        elif etype == "tech/architecture":
            raw_ib = data.get("import_boundaries")
            ib = raw_ib if isinstance(raw_ib, dict) else {}
            raw_ratchet = ib.get("ratchet_baseline")
            ratchet = raw_ratchet if isinstance(raw_ratchet, list) else []
            for entry in ratchet:
                if isinstance(entry, dict):
                    ratchet_entries += 1
                    with contextlib.suppress(TypeError, ValueError):
                        ratchet_max_imports += int(entry.get("max_imports") or 0)

    # 2. Source file ownership across indexed production code files (excluding gitignored & linguist-generated/vendored)
    code_rows = conn.execute(
        "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' ORDER BY rel_path ASC;"
    ).fetchall()
    candidate_code_paths = [
        str(cr["rel_path"] or "").strip().replace("\\", "/")
        for cr in code_rows
        if str(cr["rel_path"] or "").strip()
        and Path(str(cr["rel_path"]).strip()).suffix.lower() in _POLYGLOT_TEST_CODE_EXTS
    ]
    excluded_code_paths = _gitignored_paths(root_res, candidate_code_paths) | is_generated_or_vendored(
        root_res, candidate_code_paths
    )
    total_code_files = 0
    owned_code_files = 0
    unowned_files: list[str] = []
    for rel_p in candidate_code_paths:
        if rel_p in excluded_code_paths:
            continue
        total_code_files += 1
        if any(match_path_pattern(rel_p, pat) > 0 for pat in owned_patterns):
            owned_code_files += 1
        else:
            unowned_files.append(rel_p)

    surface_total = comp_total + cnt_total
    surface_documented = comp_documented + cnt_documented
    surface_pct = _pct(comp_documented, comp_total) if comp_total > 0 else _pct(surface_documented, surface_total)

    schema_errs = getattr(validation_report, "schema_errors", None) or {}
    broken_refs = getattr(validation_report, "broken_references", None) or []
    warnings = getattr(validation_report, "warnings", None) or []
    error_count = sum(len(v) for v in schema_errs.values()) + len(broken_refs)

    # 3. Non-blocking team operational memory audit summary (strictly isolated from validation)
    from eidos.core.index.context.memories import resolve_memory_freshness_batch

    mem_rows = conn.execute(
        "SELECT id, status, file_path, data_json FROM entities WHERE type = 'agent/memory' ORDER BY id ASC;"
    ).fetchall()
    mem_total = len(mem_rows)
    mem_active_batch: list[tuple[str, dict[str, Any]]] = []
    mem_draft = 0
    mem_promoted = 0
    mem_archived = 0
    for mr in mem_rows:
        m_status = str(mr["status"] or "active").strip().lower()
        m_fp = str(mr["file_path"] or "").replace("\\", "/")
        is_arch = "/memory/archive/" in f"/{m_fp.lstrip('/')}"
        if m_status == "promoted":
            mem_promoted += 1
        elif m_status == "draft":
            mem_draft += 1
        elif m_status == "archived" or is_arch:
            mem_archived += 1
        else:
            mem_active_batch.append((str(mr["id"]), parse_json_dict(mr["data_json"])))

    mem_fresh = 0
    mem_stale = 0
    mem_expired = 0
    mem_unverifiable = 0
    if mem_active_batch:
        catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
        freshness_map = resolve_memory_freshness_batch(
            root_res,
            mem_active_batch,
            catalog_ids,
            conn=conn,
            eidos_dir=eidos_res,
            persist_cache=not is_conn_read_only(conn),
        )
        for mid, _ in mem_active_batch:
            verdict = freshness_map.get(mid, ("fresh", ""))[0]
            if verdict == "stale":
                mem_stale += 1
            elif verdict == "expired":
                mem_expired += 1
            elif verdict == "unverifiable":
                mem_unverifiable += 1
            else:
                mem_fresh += 1

    hotspots = compute_architectural_hotspots(conn, root_res, eidos_res, limit=hotspots_limit)
    shadow_boundary_violations = detect_shadow_boundary_violations(conn, repo_root=root_res)

    return {
        "source_ownership": {
            "total_code_files": total_code_files,
            "owned_code_files": owned_code_files,
            "coverage_pct": _pct(owned_code_files, total_code_files),
            "unowned_files": unowned_files,
        },
        "public_surface": {
            "total_components": comp_total,
            "documented_components": comp_documented,
            "total_containers": cnt_total,
            "documented_containers": cnt_documented,
            "total_entities": surface_total,
            "documented_entities": surface_documented,
            "coverage_pct": surface_pct,
        },
        "contracts": {
            "total_active": contracts_total,
            "verified_with_spec_file": contracts_verified,
            "coverage_pct": _pct(contracts_verified, contracts_total),
        },
        "capabilities": {
            "total_active": caps_total,
            "with_bound_invariants": caps_with_bound,
            "total_invariants": cap_invs_total,
            "bound_invariants": cap_invs_bound,
            "coverage_pct": _pct(caps_with_bound, caps_total),
        },
        "validation": {
            "is_clean": bool(getattr(validation_report, "is_clean", False)),
            "error_count": error_count,
            "warning_count": len(warnings),
        },
        "ratchet_debt": {
            "entry_count": ratchet_entries,
            "total_max_imports": ratchet_max_imports,
        },
        "memory_audit": {
            "total": mem_total,
            "active": len(mem_active_batch),
            "draft": mem_draft,
            "promoted": mem_promoted,
            "archived": mem_archived,
            "fresh": mem_fresh,
            "stale": mem_stale,
            "expired": mem_expired,
            "unverifiable": mem_unverifiable,
        },
        "hotspots": hotspots,
        "shadow_boundary_violations": shadow_boundary_violations,
    }
