"""Architectural catalog reconstruction, SpecDelta impact analysis, and k-hop blast-radius traversal (CMP-GRAPH-TRAVERSAL-ENGINE)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.graph.fts_query import _active_entities_join_and_clause
from eidos.core.index.graph.storage import (
    allowed_provenances_for_confidence,
    build_spec_path_resolver,
    is_active_entity_status,
    json_dumps,
    parse_json_dict,
    provenance_to_confidence,
)
from eidos.core.index.graph.traversal_resolve import (
    _FILE_QUERY_EXTS,
    _code_symbols_has_file_path,
    _php_namespace_suffixes,
    _resolve_php_fqcn_query,
    resolve_blast_radius_targets,
)
from eidos.core.index.sync.code_graph import load_component_to_container_map
from eidos.core.spec.models import resolve_entity_prefix_meta
from eidos.core.workspace.project import normalize_rel_path

_WALK_CERTAINTY_RANK: dict[str, int] = {
    "git_cochange": 0,
    "inferred_ownership": 1,
    "ast_http": 2,
    "ast_reference": 3,
    "ast_import": 4,
    "ast_symbol": 5,
    "declared_spec": 6,
}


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
    *,
    active_only: bool = True,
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
        if not eid or eid in seed_set or (active_only and not is_active_entity_status(row["status"])):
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
    *,
    active_only: bool = True,
) -> list[dict[str, Any]]:
    """Traverse graph up to k hops in both directions using bounded BFS while filtering edges below min_confidence."""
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
            "tech/security",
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

    if active_only:
        next_ent_table, next_ent_clause = _active_entities_join_and_clause(conn, alias="next_ent")
        active_hop_filter = f"\n          AND {next_ent_clause}"
    else:
        next_ent_table = "entities"
        active_hop_filter = ""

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
        JOIN {next_ent_table} next_ent ON next_ent.id = e.target_id
        WHERE e.provenance IN ({prov_ph})
          AND (e.provenance != 'git_cochange' OR ? = 1)
          AND e.target_id NOT LIKE 'DLT-%'{active_hop_filter}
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
        JOIN {next_ent_table} next_ent ON next_ent.id = e.source_id
        WHERE e.provenance IN ({prov_ph})
          AND (e.provenance != 'git_cochange' OR ? = 1)
          AND e.source_id NOT LIKE 'DLT-%'{active_hop_filter}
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
        _project_symbol_reference_callers(conn, raw_queries, seed_ids, best_by_node, active_only=active_only)
    return sorted(best_by_node.values(), key=lambda item: (item["depth"], item["id"]))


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
    """Compute SpecDelta (affects, blast_radius) from persisted active entities and edges in the knowledge graph."""
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

    def _add_unique(lst: list[str], item: str) -> None:
        if item and item not in lst:
            lst.append(item)

    _resolve_ref_id = build_spec_path_resolver(conn)
    ent_table, active_clause = _active_entities_join_and_clause(conn, alias="e")
    active_ids_sql = (
        "SELECT id FROM active_entities WHERE type != 'invariant' UNION ALL SELECT id FROM active_invariants"
        if ent_table == "active_entities"
        else f"SELECT e.id FROM entities e WHERE {active_clause}"
    )
    inactive_entity_ids = {
        str(r[0])
        for r in conn.execute(f"SELECT id FROM entities WHERE id NOT IN ({active_ids_sql});").fetchall()
        if r[0]
    }
    ent_src = (
        "active_entities" if ent_table == "active_entities" else f"(SELECT * FROM entities e WHERE {active_clause})"
    )

    comp_to_container = {
        k: v
        for k, v in load_component_to_container_map(conn).items()
        if k not in inactive_entity_ids and v not in inactive_entity_ids
    }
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
        str(r[0])
        for r in conn.execute(f"SELECT id FROM {ent_src} WHERE type = 'product/capability';").fetchall()
        if r[0]
    }
    pol_ids = [
        str(r[0])
        for r in conn.execute(f"SELECT id FROM {ent_src} WHERE type = 'product/policy' ORDER BY id;").fetchall()
        if r[0]
    ]
    ds_rows = [
        str(r[0])
        for r in conn.execute(f"SELECT id FROM {ent_src} WHERE type = 'design/system' ORDER BY id;").fetchall()
        if r[0]
    ]
    default_ds_id = ds_rows[0] if ds_rows else "DS-001"
    clt_ids = [
        str(r[0])
        for r in conn.execute(f"SELECT id FROM {ent_src} WHERE type = 'design/client' ORDER BY id;").fetchall()
        if r[0]
    ]

    clt_container: dict[str, str] = {}
    clt_ds: dict[str, str] = {}
    clt_screens: dict[str, list[str]] = {}

    for src_id, dst_id, rel_type in conn.execute("SELECT source_id, target_id, rel_type FROM edges;").fetchall():
        src = str(src_id or "")
        dst = str(dst_id or "")
        if not src or not dst or src in inactive_entity_ids or dst in inactive_entity_ids:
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
