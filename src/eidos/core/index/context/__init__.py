"""Tiered Context Compressor graph assembly and public facade (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

import posixpath
import re
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _has_wildcard_glob,
)
from eidos.core.index.context.globs import (
    _has_glob_magic as _has_glob_magic,
)
from eidos.core.index.context.globs import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.index.context.globs import (
    split_brace_aware_csv as split_brace_aware_csv,
)
from eidos.core.index.context.memories import (
    DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD as DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD,
)
from eidos.core.index.context.memories import (
    attach_context_memories as attach_context_memories,
)
from eidos.core.index.context.memories import (
    evaluate_memory_freshness as evaluate_memory_freshness,
)
from eidos.core.index.context.memories import (
    extract_memory_sections as extract_memory_sections,
)
from eidos.core.index.context.memories import (
    resolve_memory_freshness_batch as resolve_memory_freshness_batch,
)
from eidos.core.index.context.models import (
    COCHANGE_TIER_CAPS as COCHANGE_TIER_CAPS,
)
from eidos.core.index.context.models import (
    STOP_WORDS as STOP_WORDS,
)
from eidos.core.index.context.models import (
    TIER_TOKEN_BUDGETS as TIER_TOKEN_BUDGETS,
)
from eidos.core.index.context.models import (
    ArchitecturalContextSlice as ArchitecturalContextSlice,
)
from eidos.core.index.context.models import (
    TieredContextSlice as TieredContextSlice,
)
from eidos.core.index.context.models import (
    _tokenize_text,
)
from eidos.core.index.context.models import (
    collect_component_decisions as collect_component_decisions,
)
from eidos.core.index.context.models import (
    format_decisions_markdown as format_decisions_markdown,
)
from eidos.core.index.graph.fts_query import (
    _ENTITY_ID_TOKEN_RE,
    PRIMARY_TASK_SLICE_ENTITY_TYPES,
    SECONDARY_TASK_SLICE_ENTITY_TYPES,
    TASK_SLICE_ENTITY_TYPES,
    execute_fts_query,
)
from eidos.core.index.graph.storage import (
    CONFIDENCE_RANK,
    EDGE_PROVENANCE_PRECEDENCE,
    build_spec_path_resolver,
    escape_sql_like,
    is_active_entity_status,
    is_conn_read_only,
    provenance_to_confidence,
)
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.index.sync.cochange import query_cochanged_files
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS,
    _normalize_rel_path,
    build_reverse_test_import_map,
)
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
)

_TASK_COMPOUND_IDENT_RE = re.compile(
    r"\b(?:"
    r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+"  # snake_case / CONST_CASE / Mixed_Case / X_API_KEY
    r"|_+[A-Za-z][A-Za-z0-9_]*"  # _private / __internal / _UPPER_CONST
    r"|[a-z][a-z0-9]*[A-Z][A-Za-z0-9]*"  # camelCase
    r"|[A-Z][a-z0-9]+[A-Z][A-Za-z0-9]*"  # PascalCase
    r"|[A-Z]{2,}[a-z][A-Za-z0-9]*"  # AcronymPascalCase (HTTPServer, ASTIndexer)
    r")\b"
)
_TASK_PHP_FQCN_RE = re.compile(r"(?<![A-Za-z0-9_\\:])\\?[A-Za-z_][A-Za-z0-9_]*(?:\\[A-Za-z_][A-Za-z0-9_]*)+")
_TASK_PATH_EXTS = sorted(
    {ext.lstrip(".").lower() for ext in _CODE_EXTS if ext.startswith(".")}
    | {"yaml", "yml", "json", "toml", "adoc", "md", "css", "html", "sql"}
)
_TASK_PATH_TOKEN_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9_.-])[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]*[A-Za-z0-9_-])+|\b[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.(?:{'|'.join(re.escape(e) for e in _TASK_PATH_EXTS)})\b)",
    re.IGNORECASE,
)


_escape_sql_like = escape_sql_like


def _matches_path_segment_boundary(fp_low: str, pt_low: str) -> bool:
    """Return True iff normalized ``pt_low`` matches ``fp_low`` on strict path-segment boundaries."""
    return (
        fp_low == pt_low or fp_low.endswith(f"/{pt_low}") or fp_low.startswith(f"{pt_low}/") or f"/{pt_low}/" in fp_low
    )


def _resolve_task_symbol_path_and_ref_hits(
    cursor: sqlite3.Cursor,
    task: str,
    *,
    max_ambiguity: int = 2,
    max_ref_fanout: int = 4,
) -> list[tuple[str, str, str]]:
    """Resolve exact defined compound symbols, segment-anchored paths, and ICF-gated AST reference callers in ``task``."""
    fqcn_spans: list[tuple[int, int]] = []
    compound_toks: list[str] = []
    seen_ctoks: set[str] = set()
    seen_fqcn_lower: set[str] = set()
    for m_fqcn in _TASK_PHP_FQCN_RE.finditer(task):
        raw_fqcn = m_fqcn.group(0).lstrip("\\")
        end_pos = m_fqcn.end()
        if end_pos + 1 < len(task) and task[end_pos] == "." and task[end_pos + 1].isalnum():
            continue
        fqcn_low = raw_fqcn.lower()
        if len(raw_fqcn) >= 5 and fqcn_low not in seen_fqcn_lower:
            seen_fqcn_lower.add(fqcn_low)
            seen_ctoks.add(raw_fqcn)
            compound_toks.append(raw_fqcn)
            fqcn_spans.append((m_fqcn.start(), m_fqcn.end()))
            if len(compound_toks) >= 24:
                break
    for m_tok in _TASK_COMPOUND_IDENT_RE.finditer(task):
        if len(compound_toks) >= 24:
            break
        tok = m_tok.group(0)
        if len(tok) < 5 or tok in seen_ctoks:
            continue
        if any(s <= m_tok.start() and m_tok.end() <= e for s, e in fqcn_spans):
            continue
        seen_ctoks.add(tok)
        compound_toks.append(tok)
    path_toks: list[str] = []
    seen_ptoks: set[str] = set()
    for raw in _TASK_PATH_TOKEN_RE.findall(task):
        norm_p = _normalize_rel_path(raw).strip("/").rstrip(".").lower()
        if len(norm_p) >= 5 and norm_p not in seen_ptoks:
            seen_ptoks.add(norm_p)
            path_toks.append(norm_p)
            if len(path_toks) >= 12:
                break

    if not compound_toks and not path_toks:
        return []

    scores: dict[str, int] = defaultdict(int)
    # entity_id -> (tier_priority, provenance, reason_tag); definitions/paths (tier 3) strictly outrank pure callers (tier 2)
    best_meta: dict[str, tuple[int, str, str]] = {}
    unambiguous_def_symbols: dict[str, set[str]] = {}
    php_def_toks: set[str] = set()
    php_canon_by_suffix: dict[str, set[str]] = defaultdict(set)

    if compound_toks:
        sym_owners_exact: dict[str, set[str]] = defaultdict(set)
        sym_owners_ci: dict[str, set[str]] = defaultdict(set)
        ph_c = ",".join("?" for _ in compound_toks)
        suffix_clauses = " OR ".join("substr(symbol, -(length(?) + 1)) = ? COLLATE NOCASE" for _ in compound_toks)
        suffix_params = [val for tok in compound_toks for val in (tok, f"\\{tok}")]
        try:
            sym_rows = cursor.execute(
                f"""
                SELECT symbol, entity_id FROM code_symbols
                WHERE is_test = 0 AND kind != 'import'
                  AND (entity_id LIKE 'CMP-%' OR entity_id LIKE 'CNT-%')
                  AND (symbol COLLATE NOCASE IN ({ph_c}) OR {suffix_clauses});
                """,
                (*compound_toks, *suffix_params),
            ).fetchall()
        except sqlite3.Error:
            sym_rows = []
        for sym, eid in sym_rows:
            s_str = str(sym or "").strip()
            e_str = str(eid or "").strip()
            if s_str and e_str:
                sym_owners_exact[s_str].add(e_str)
                if "\\" in s_str:
                    parts = [p.strip() for p in s_str.split("\\") if p.strip()]
                    for idx_p in range(len(parts)):
                        suf = "\\".join(parts[idx_p:])
                        if suf:
                            suf_low = suf.lower()
                            sym_owners_ci[suf_low].add(e_str)
                            php_canon_by_suffix[suf_low].add(s_str)
        for tok in compound_toks:
            exact_owners = sym_owners_exact.get(tok, set())
            ci_owners = sym_owners_ci.get(tok.lower(), set())
            owners = exact_owners | ci_owners
            cmp_only = {c for c in owners if c.startswith("CMP-")}
            chosen = cmp_only or owners
            if 1 <= len(chosen) <= max_ambiguity:
                unambiguous_def_symbols[tok] = set(chosen)
                if ci_owners or "\\" in tok:
                    php_def_toks.add(tok)
                for cid in sorted(chosen):
                    scores[cid] += 3
                    prev = best_meta.get(cid)
                    if prev is None or prev[0] < 3:
                        best_meta[cid] = (3, "ast_symbol", f"Defines symbol '{tok}' mentioned in task")

    if unambiguous_def_symbols and max_ref_fanout > 0:
        ref_lookup_map: dict[str, set[str]] = defaultdict(set)
        ref_lookup_ci: dict[str, set[str]] = defaultdict(set)
        for tok in unambiguous_def_symbols:
            is_php_tok = tok in php_def_toks or "\\" in tok
            ref_lookup_map[tok].add(tok)
            if is_php_tok:
                ref_lookup_ci[tok.lower()].add(tok)
            sym_cands = (tok, *sorted(php_canon_by_suffix.get(tok.lower(), ()))) if is_php_tok else (tok,)
            for sym_cand in sym_cands:
                if sym_cand != tok:
                    ref_lookup_map[sym_cand].add(tok)
                    ref_lookup_ci[sym_cand.lower()].add(tok)
                if "\\" in sym_cand:
                    parts = [p.strip() for p in sym_cand.split("\\") if p.strip()]
                    for idx_p in range(1, len(parts)):
                        suf = "\\".join(parts[idx_p:])
                        if suf:
                            ref_lookup_map[suf].add(tok)
                            ref_lookup_ci[suf.lower()].add(tok)
        ref_syms = sorted(ref_lookup_map)
        ph_r = ",".join("?" for _ in ref_syms)
        try:
            ref_rows = cursor.execute(
                f"""
                SELECT DISTINCT sr.referenced_symbol, sr.entity_id, e.status, sr.source_file
                FROM symbol_references sr
                JOIN entities e ON e.id = sr.entity_id
                WHERE sr.is_test = 0
                  AND sr.referenced_symbol COLLATE NOCASE IN ({ph_r})
                  AND e.type = 'tech/component';
                """,
                ref_syms,
            ).fetchall()
        except sqlite3.Error:
            ref_rows = []
        ref_callers: dict[str, set[str]] = defaultdict(set)
        for rsym, eid, estatus, src_file in ref_rows:
            if not is_active_entity_status(estatus):
                continue
            r_str = str(rsym or "").strip()
            e_str = str(eid or "").strip()
            if r_str and e_str:
                matched_toks = set(ref_lookup_map.get(r_str, ()))
                if str(src_file or "").lower().endswith(".php") or r_str.lower() in ref_lookup_ci:
                    matched_toks |= ref_lookup_ci.get(r_str.lower(), set())
                for orig_tok in matched_toks:
                    ref_callers[orig_tok].add(e_str)
        for tok, def_eids in unambiguous_def_symbols.items():
            caller_cmps = ref_callers.get(tok, set()) - def_eids
            if 1 <= len(caller_cmps) <= max_ref_fanout:
                for cid in sorted(caller_cmps):
                    scores[cid] += 2
                    if cid not in best_meta:
                        best_meta[cid] = (2, "ast_reference", f"References symbol '{tok}' mentioned in task")

    if path_toks:
        sm_clauses = " OR ".join("LOWER(symbol) LIKE ? ESCAPE '\\'" for _ in path_toks)
        like_p_params = [f"%{_escape_sql_like(pt)}%" for pt in path_toks]
        try:
            path_rows = cursor.execute(
                f"""
                SELECT DISTINCT symbol, entity_id FROM symbol_mappings
                WHERE kind IN ('source_path', 'owned_path', 'inferred_path')
                  AND (entity_id LIKE 'CMP-%' OR entity_id LIKE 'CNT-%')
                  AND ({sm_clauses});
                """,
                tuple(like_p_params),
            ).fetchall()
        except sqlite3.Error:
            path_rows = []
        norm_pairs = [
            (_normalize_rel_path(str(fp or "")).lower(), str(eid or "").strip()) for fp, eid in path_rows if fp and eid
        ]
        for pt in path_toks:
            matched = {eid for fp_low, eid in norm_pairs if fp_low and _matches_path_segment_boundary(fp_low, pt)}
            cmp_only = {c for c in matched if c.startswith("CMP-")}
            chosen = cmp_only or matched
            if 1 <= len(chosen) <= max_ambiguity:
                for cid in sorted(chosen):
                    scores[cid] += 3
                    prev = best_meta.get(cid)
                    if prev is None or prev[0] < 3 or prev[1] != "declared_spec":
                        best_meta[cid] = (3, "declared_spec", f"Owns path '{pt}' mentioned in task")

    ordered = sorted(
        scores.items(),
        key=lambda item: (-best_meta[item[0]][0], -item[1], item[0]),
    )[:3]
    return [(cid, best_meta[cid][1], best_meta[cid][2]) for cid, _ in ordered]


def _resolve_task_symbol_and_path_components(
    cursor: sqlite3.Cursor,
    task: str,
    *,
    max_ambiguity: int = 2,
    max_ref_fanout: int = 4,
) -> list[str]:
    """Resolve exact defined compound symbols, segment-anchored paths, and ICF-gated callers mentioned in ``task``."""
    return [
        eid
        for eid, _, _ in _resolve_task_symbol_path_and_ref_hits(
            cursor,
            task,
            max_ambiguity=max_ambiguity,
            max_ref_fanout=max_ref_fanout,
        )
    ]


def _fetch_task_entity_hit(
    cursor: sqlite3.Cursor,
    eid: str,
    *,
    provenance: str,
    reason_tag: str,
) -> dict[str, Any] | None:
    """Fetch an entity row formatted as a task-match entry for ``build_tiered_context_slice``."""
    row = cursor.execute(
        "SELECT id, type, title, file_path, data_json FROM entities WHERE id = ?;",
        (eid,),
    ).fetchone()
    if not row:
        return None
    return {
        "id": row["id"],
        "type": row["type"],
        "title": row["title"],
        "file_path": row["file_path"],
        "provenance": provenance,
        "data": orjson.loads(row["data_json"]),
        "_custom_reason": reason_tag,
    }


def get_context_slice(
    files: list[str] | str | None = None,
    component: str | None = None,
    task: str | None = None,
    eidos_dir: Path | None = None,
    repo_root: Path | None = None,
    tier: str | None = None,
    include_cochange: bool | None = None,
) -> ArchitecturalContextSlice:
    """Extract an architectural subgraph context slice tailored for an AI agent's current task."""
    from eidos.core.index.graph.graph_index import get_architectural_index

    root = (repo_root or Path.cwd()).resolve()
    target_eidos = (eidos_dir or (root / "eidos")).resolve()

    repo_cfg, _ = load_repo_config_with_errors(eidos_dir=target_eidos, repo_root=root)
    effective_tier = tier if tier is not None else repo_cfg.context.default_tier
    index = get_architectural_index(eidos_dir=target_eidos, repo_root=root)
    return index.get_tiered_context_slice(
        files=files,
        component=component,
        task=task,
        tier=effective_tier,
        use_semantic=repo_cfg.context.semantic.enabled,
        include_cochange=include_cochange,
    )


_is_conn_read_only = is_conn_read_only


def build_tiered_context_slice(
    index: Any,
    files: list[str] | str | None = None,
    component: str | None = None,
    task: str | None = None,
    tier: str | None = None,
    use_semantic: bool | None = None,
    include_cochange: bool | None = None,
    *,
    query_embedding: Any | None = None,
    persist_memory_freshness: bool = True,
    conn: sqlite3.Connection | None = None,
    freshness_cache: dict[str, tuple[str, str]] | None = None,
) -> TieredContextSlice:
    """Extract a token-budgeted architectural context slice using hybrid indexed retrieval."""
    t0 = time.perf_counter()
    if conn is None:
        index._ensure_synced()

    repo_cfg, _ = load_repo_config_with_errors(
        eidos_dir=getattr(index, "eidos_dir", None),
        repo_root=getattr(index, "root", None),
    )
    tier = tier if tier is not None else repo_cfg.context.default_tier
    use_semantic = use_semantic if use_semantic is not None else repo_cfg.context.semantic.enabled

    matched_components: dict[str, dict[str, Any]] = {}
    matched_contracts: dict[str, dict[str, Any]] = {}
    matched_capabilities: dict[str, dict[str, Any]] = {}
    matched_invariants: dict[str, dict[str, Any]] = {}
    matched_policies: dict[str, dict[str, Any]] = {}
    matched_reasons: dict[str, list[str]] = {}
    provenance_tags: dict[str, dict[str, str]] = {}
    direct_inv_ids: list[str] = []
    direct_cnt_ids: list[str] = []
    expanded_cnt_ids: list[str] = []
    direct_cap_ids: list[str] = []
    expanded_cap_ids: list[str] = []
    direct_anchor_ids: set[str] = set()

    def _add_reason(eid: str, reason: str) -> None:
        bucket = matched_reasons.setdefault(eid, [])
        if reason not in bucket and len(bucket) < 3:
            bucket.append(reason)

    def _record_prov(eid: str, provenance: str, evidence: str = "") -> None:
        if not eid:
            return
        conf = provenance_to_confidence(provenance)
        new_score = (CONFIDENCE_RANK.get(conf, 0), EDGE_PROVENANCE_PRECEDENCE.get(provenance, 0))
        cur = provenance_tags.get(eid)
        if cur is not None:
            cur_score = (
                CONFIDENCE_RANK.get(cur.get("confidence", ""), 0),
                EDGE_PROVENANCE_PRECEDENCE.get(cur.get("provenance", ""), 0),
            )
            if new_score < cur_score:
                return
            if new_score == cur_score and cur.get("evidence"):
                return
        entry = {"provenance": provenance, "confidence": conf}
        if evidence:
            entry["evidence"] = evidence
        provenance_tags[eid] = entry

    if conn is None:
        conn = index._get_connection()
    allow_cache_writes = bool(persist_memory_freshness) and not _is_conn_read_only(conn)
    cursor = conn.cursor()
    resolve_spec_ref = build_spec_path_resolver(conn)

    def _resolve_entity_ref(raw_val: Any, source_fp: Any = None) -> str:
        val = str(raw_val or "").strip()
        if not val:
            return ""
        src_str = str(source_fp or "").strip() or None
        return str(resolve_spec_ref(val, src_str) or "").strip()

    def _expand_cap_to_components(cap_ids: list[str], member_reason: str, member_ids: list[str] | None = None) -> None:
        if not cap_ids:
            return
        cap_ids_json = orjson.dumps(cap_ids).decode("utf-8")
        cap_comp_rows = cursor.execute(
            """
            SELECT DISTINCT e.id, e.title, e.type, e.file_path, e.data_json
            FROM edges ed
            JOIN entities e ON e.id = ed.target_id
            WHERE ed.source_id IN (SELECT value FROM json_each(?)) AND ed.rel_type = 'implements'
              AND e.type IN ('tech/container', 'tech/component')
            ORDER BY CASE WHEN e.type = 'tech/container' THEN 0 ELSE 1 END, e.id
            LIMIT 4;
            """,
            (cap_ids_json,),
        ).fetchall()
        for row in cap_comp_rows:
            m_data = orjson.loads(row["data_json"])
            m_data["id"] = row["id"]
            m_data["title"] = row["title"]
            m_data.setdefault("file_path", row["file_path"])
            matched_components.setdefault(row["id"], m_data)
            if row["id"] not in direct_cnt_ids and row["id"] not in expanded_cnt_ids:
                expanded_cnt_ids.append(row["id"])
            if member_ids is not None and row["id"] not in member_ids:
                member_ids.append(row["id"])
            _add_reason(row["id"], member_reason)
            _record_prov(row["id"], "declared_spec", row["file_path"] or "")

    def _ingest_entity(
        eid: str,
        etype: str,
        data: dict[str, Any],
        reason: str,
        hit_ranks: dict[str, int] | None = None,
        *,
        expand_cap_components: bool = False,
    ) -> None:
        ranks = hit_ranks or {}
        if eid:
            direct_anchor_ids.add(eid)
        if etype in ("tech/container", "tech/component"):
            matched_components[eid] = data
            if eid not in direct_cnt_ids:
                direct_cnt_ids.append(eid)
            _add_reason(eid, reason)
        elif etype == "tech/contract":
            matched_contracts[eid] = data
            _add_reason(eid, reason)
        elif etype == "product/capability":
            matched_capabilities[eid] = data
            if eid not in direct_cap_ids:
                direct_cap_ids.append(eid)
            _add_reason(eid, reason)
            if expand_cap_components:
                _expand_cap_to_components([eid], f"Implemented by matched capability {eid}")
        elif etype == "product/policy":
            matched_policies[eid] = data
            _add_reason(eid, reason)
        elif etype == "invariant":
            matched_invariants[eid] = data
            if eid not in direct_inv_ids:
                direct_inv_ids.append(eid)
            _add_reason(eid, reason)
        elif etype in ("product/domain", "design/system"):
            member_reason = (
                f"Member of FTS-matched domain {eid}"
                if etype == "product/domain"
                else f"Styled by FTS-matched design system {eid}"
            )
            member_sql = (
                """
                SELECT e.id, e.title, e.type, e.file_path, e.data_json FROM edges ed
                JOIN entities e ON e.id = ed.source_id
                WHERE ed.target_id = ? AND ed.rel_type = 'realizes'
                ORDER BY e.id;
                """
                if etype == "product/domain"
                else """
                SELECT e.id, e.title, e.type, e.file_path, e.data_json FROM edges ed
                JOIN entities e ON e.id = ed.target_id
                WHERE ed.source_id = ? AND ed.rel_type = 'styles_container'
                ORDER BY e.id;
                """
            )
            member_rows = sorted(
                cursor.execute(member_sql, (eid,)).fetchall(),
                key=lambda r: (0 if r["id"] in ranks else 1, ranks.get(r["id"], 999), r["id"]),
            )
            member_ids: list[str] = []
            for row in member_rows:
                m_data = orjson.loads(row["data_json"])
                m_data["id"] = row["id"]
                m_data["title"] = row["title"]
                m_data.setdefault("file_path", row["file_path"])
                if row["type"] in ("tech/container", "tech/component"):
                    matched_components.setdefault(row["id"], m_data)
                    if row["id"] not in direct_cnt_ids and row["id"] not in expanded_cnt_ids:
                        expanded_cnt_ids.append(row["id"])
                elif row["type"] == "product/capability":
                    matched_capabilities.setdefault(row["id"], m_data)
                    if row["id"] not in direct_cap_ids and row["id"] not in expanded_cap_ids:
                        expanded_cap_ids.append(row["id"])
                else:
                    continue
                member_ids.append(row["id"])
                _add_reason(row["id"], member_reason)
            expanded = f"; expanded to {', '.join(member_ids)}" if member_ids else ""
            _add_reason(eid, f"{reason}{expanded}")
        elif etype in SECONDARY_TASK_SLICE_ENTITY_TYPES:
            member_reason = (
                f"Serves FTS-matched persona {eid}"
                if etype == "product/persona"
                else f"Delivers FTS-matched design entity {eid}"
            )
            sec_rows = sorted(
                cursor.execute(
                    """
                    SELECT DISTINCT e.id, e.title, e.type, e.file_path, e.data_json
                    FROM entities e
                    WHERE e.type IN ('product/capability', 'tech/container', 'tech/component', 'invariant')
                      AND (
                          e.id IN (
                              SELECT source_id FROM edges
                              WHERE target_id = ? AND rel_type IN ('serves_persona', 'delivered_by', 'styled_by')
                          )
                          OR e.id IN (
                              SELECT target_id FROM edges
                              WHERE source_id = ? AND rel_type IN ('implemented_by', 'styles_container', 'asserts')
                          )
                          OR e.id IN (
                              SELECT ed2.target_id FROM edges ed1
                              JOIN edges ed2 ON ed2.source_id = ed1.source_id
                              WHERE ed1.target_id = ? AND ed1.rel_type IN ('has_screen', 'has_flow')
                                AND ed2.rel_type = 'implemented_by'
                          )
                          OR e.id IN (
                              SELECT ed2.source_id FROM edges ed1
                              JOIN edges ed2 ON ed2.target_id = ed1.source_id
                              WHERE ed1.target_id = ? AND ed1.rel_type IN ('has_screen', 'has_flow')
                                AND ed2.rel_type = 'delivered_by'
                          )
                          OR e.id IN (
                              SELECT ed2.source_id FROM edges ed1
                              JOIN edges ed2 ON ed2.target_id = ed1.target_id
                              WHERE ed1.source_id = ? AND ed1.rel_type IN ('uses_screen', 'styled_by')
                                AND ed2.rel_type = 'delivered_by'
                          )
                          OR e.id IN (
                              SELECT ed2.target_id FROM edges ed1
                              JOIN edges ed2 ON ed2.source_id = ed1.target_id
                              WHERE ed1.source_id = ? AND ed1.rel_type = 'styled_by'
                                AND ed2.rel_type = 'styles_container'
                          )
                      )
                    ORDER BY e.id;
                    """,
                    (eid, eid, eid, eid, eid, eid),
                ).fetchall(),
                key=lambda r: (0 if r["id"] in ranks else 1, ranks.get(r["id"], 999), r["id"]),
            )
            sec_cap_ids: list[str] = []
            member_ids = []
            for row in sec_rows:
                m_data = orjson.loads(row["data_json"])
                m_data["id"] = row["id"]
                m_data["title"] = row["title"]
                if row["file_path"]:
                    m_data.setdefault("file_path", row["file_path"])
                if row["type"] in ("tech/container", "tech/component"):
                    matched_components.setdefault(row["id"], m_data)
                    if row["id"] not in direct_cnt_ids and row["id"] not in expanded_cnt_ids:
                        expanded_cnt_ids.append(row["id"])
                elif row["type"] == "product/capability":
                    matched_capabilities.setdefault(row["id"], m_data)
                    if row["id"] not in direct_cap_ids and row["id"] not in expanded_cap_ids:
                        expanded_cap_ids.append(row["id"])
                    sec_cap_ids.append(row["id"])
                elif row["type"] == "invariant":
                    matched_invariants.setdefault(row["id"], m_data)
                else:
                    continue
                member_ids.append(row["id"])
                _add_reason(row["id"], member_reason)

            if sec_cap_ids and not any(r["type"] in ("tech/container", "tech/component") for r in sec_rows):
                _expand_cap_to_components(sec_cap_ids, member_reason, member_ids)
            expanded = f"; expanded to {', '.join(member_ids)}" if member_ids else ""
            _add_reason(eid, f"{reason}{expanded}")

    # 1. Resolve by Component / Container / Entity parameter
    c_clean = (component or "").strip().upper()
    if c_clean:
        escaped_c = _escape_sql_like(c_clean)
        comp_rows = cursor.execute(
            """
            SELECT id, title, type, domain, file_path, data_json
            FROM entities
            WHERE type IN ('tech/container', 'tech/component') AND UPPER(id) = ?
            ORDER BY id ASC;
            """,
            (c_clean,),
        ).fetchall()
        if not comp_rows:
            ph_types = ",".join("?" for _ in TASK_SLICE_ENTITY_TYPES)
            comp_rows = cursor.execute(
                f"""
                SELECT id, title, type, domain, file_path, data_json
                FROM entities
                WHERE type IN ({ph_types}) AND UPPER(id) = ?
                ORDER BY id ASC;
                """,
                (*TASK_SLICE_ENTITY_TYPES, c_clean),
            ).fetchall()
        if not comp_rows:
            comp_rows = cursor.execute(
                """
                SELECT id, title, type, domain, file_path, data_json
                FROM entities
                WHERE type IN ('tech/container', 'tech/component')
                  AND UPPER(id) LIKE '%' || ? || '%' ESCAPE '\\'
                ORDER BY length(id) ASC, id ASC;
                """,
                (escaped_c,),
            ).fetchall()
        if not comp_rows:
            ph_types = ",".join("?" for _ in TASK_SLICE_ENTITY_TYPES)
            comp_rows = cursor.execute(
                f"""
                SELECT id, title, type, domain, file_path, data_json
                FROM entities
                WHERE type IN ({ph_types})
                  AND UPPER(id) LIKE '%' || ? || '%' ESCAPE '\\'
                ORDER BY length(id) ASC, id ASC;
                """,
                (*TASK_SLICE_ENTITY_TYPES, escaped_c),
            ).fetchall()
        for row in comp_rows:
            cid = row["id"]
            data = orjson.loads(row["data_json"])
            data["id"] = cid
            data["title"] = row["title"]
            data.setdefault("file_path", row["file_path"])
            _ingest_entity(
                cid,
                row["type"],
                data,
                f"Explicit component parameter '{component}'",
                expand_cap_components=True,
            )
            _record_prov(cid, "declared_spec", str(row["file_path"] or cid))

    # 2. Resolve by File paths
    raw_files = [files] if isinstance(files, str) else (files or [])
    requested_files: list[str] = []
    clean_files: list[str] = []
    seen_clean_files: set[str] = set()
    resolved_root = index.root.resolve()
    for f in raw_files:
        if not f:
            continue
        for sub in split_brace_aware_csv(str(f)):
            sub_clean = sub.strip()
            if not sub_clean:
                continue
            is_existing_literal = False
            if _has_glob_magic(sub_clean) and not _has_wildcard_glob(sub_clean):
                p_probe = Path(sub_clean)
                cand_probe = p_probe if p_probe.is_absolute() else (resolved_root / sub_clean.replace("\\", "/"))
                res_probe = _safe_resolve_or_none(cand_probe)
                is_existing_literal = res_probe is not None and res_probe.exists()
            if _has_glob_magic(sub_clean) and not is_existing_literal:
                norm_pat = sub_clean.replace("\\", "/")
                while norm_pat.startswith("./"):
                    norm_pat = norm_pat[2:]
                if norm_pat not in requested_files:
                    requested_files.append(norm_pat)
                for expanded in _expand_context_file_pattern(index.root, conn, norm_pat):
                    if expanded not in seen_clean_files:
                        seen_clean_files.add(expanded)
                        clean_files.append(expanded)
                continue
            p = Path(sub_clean)
            escaped_root = False
            if p.is_absolute():
                try:
                    norm_f = str(p.resolve().relative_to(index.root.resolve())).replace("\\", "/")
                except ValueError:
                    norm_f = sub_clean.replace("\\", "/")
                    escaped_root = True
            else:
                norm_f = sub_clean.replace("\\", "/")
                while norm_f.startswith("./"):
                    norm_f = norm_f[2:]
                if ".." in norm_f.split("/"):
                    try:
                        norm_f = str((index.root / norm_f).resolve().relative_to(index.root.resolve())).replace(
                            "\\", "/"
                        )
                    except ValueError:
                        escaped_root = True
            if norm_f not in requested_files:
                requested_files.append(norm_f)
            if not escaped_root and norm_f not in seen_clean_files:
                seen_clean_files.add(norm_f)
                clean_files.append(norm_f)

    for fpath in clean_files:
        matches = resolve_symbol_or_path_in_db(conn, fpath)
        primary_file_matches = [
            m for m in matches if m["type"] in ("tech/container", "tech/component", "invariant", "tech/contract")
        ]
        if primary_file_matches:
            for m in primary_file_matches:
                eid = m["entity_id"]
                etype = m["type"]
                data = m["data"]
                data["id"] = eid
                data["title"] = m["title"]
                if m.get("file_path"):
                    data.setdefault("file_path", m["file_path"])
                if etype in ("tech/container", "tech/component"):
                    file_reason = f"Source file match on '{fpath}'"
                elif etype == "invariant":
                    file_reason = f"Test binding match on '{fpath}'"
                else:
                    file_reason = f"Contract file match on '{fpath}'"
                _ingest_entity(eid, etype, data, file_reason)
                mk = str(m.get("kind") or "")
                m_prov = (
                    "inferred_ownership"
                    if mk == "inferred_path"
                    else ("ast_symbol" if mk == "test_binding" else "declared_spec")
                )
                _record_prov(eid, m_prov, fpath)
            continue

        if not matches:
            spec_rows = list(
                cursor.execute(
                    "SELECT id, title, type, file_path, data_json FROM entities WHERE file_path = ? AND type != 'invariant';",
                    (fpath,),
                ).fetchall()
            )
            if not spec_rows and fpath.endswith(".json"):
                norm_fpath = _normalize_rel_path(fpath).lstrip("/")
                try:
                    eidos_rel_prefix = index.eidos_dir.resolve().relative_to(resolved_root).as_posix().strip("/")
                except ValueError:
                    eidos_rel_prefix = "eidos"
                for ds_row in cursor.execute(
                    "SELECT id, title, type, file_path, data_json FROM entities WHERE type = 'design/system';"
                ).fetchall():
                    ds_data = orjson.loads(ds_row["data_json"])
                    tokens = ds_data.get("tokens") if isinstance(ds_data.get("tokens"), dict) else {}
                    tok = tokens.get("manifest")
                    if not isinstance(tok, str) or not tok.strip():
                        continue
                    raw_tok = tok.strip().replace("\\", "/")
                    if (
                        raw_tok.upper() in ("N/A", "TBD", "NONE")
                        or "\x00" in raw_tok
                        or raw_tok.startswith("/")
                        or Path(raw_tok).is_absolute()
                        or bool(Path(raw_tok).anchor)
                        or (len(raw_tok) >= 2 and raw_tok[0].isalpha() and raw_tok[1] == ":")
                        or ".." in raw_tok.split("/")
                    ):
                        continue
                    norm_tok = _normalize_rel_path(raw_tok).lstrip("/")
                    if not norm_tok:
                        continue
                    ds_fp = _normalize_rel_path(str(ds_row["file_path"] or "")).lstrip("/")
                    ds_dir = posixpath.dirname(ds_fp)
                    cand_bases: list[str] = []
                    if ds_dir:
                        cand_bases.append(ds_dir)
                        if eidos_rel_prefix and not ds_fp.startswith(f"{eidos_rel_prefix}/"):
                            cand_bases.append(f"{eidos_rel_prefix}/{ds_dir}")
                    if eidos_rel_prefix:
                        cand_bases.append(eidos_rel_prefix)
                    cand_bases.append("")
                    existing_resolved: str | None = None
                    lexical_cands: list[str] = []
                    for base in dict.fromkeys(cand_bases):
                        cand_rel = (
                            posixpath.normpath(posixpath.join(base, norm_tok)) if base else posixpath.normpath(norm_tok)
                        )
                        if cand_rel.startswith("..") or cand_rel == ".":
                            continue
                        cand_parts = [seg for seg in cand_rel.split("/") if seg and seg != "."]
                        if not cand_parts or ".." in cand_parts:
                            continue
                        cur = resolved_root
                        contained = True
                        for idx_seg, seg in enumerate(cand_parts):
                            cur = cur / seg
                            step_res = _safe_resolve_or_none(cur)
                            if step_res is None or not step_res.is_relative_to(resolved_root):
                                contained = False
                                break
                            if idx_seg < len(cand_parts) - 1 and cur.is_symlink() and not _safe_is_dir(step_res):
                                contained = False
                                break
                            cur = step_res
                        if not contained or cur == resolved_root:
                            continue
                        cand_path = resolved_root / cand_rel
                        if _has_symlink_loop(cand_path):
                            continue
                        if _safe_is_file(cur):
                            existing_resolved = cur.relative_to(resolved_root).as_posix()
                            break
                        if not cand_path.is_symlink():
                            try:
                                cand_exists = cand_path.exists() or cur.exists()
                            except OSError:
                                cand_exists = True
                            if not cand_exists:
                                lexical_cands.append(cand_rel)
                    if (
                        (existing_resolved == norm_fpath)
                        if existing_resolved is not None
                        else (norm_fpath in lexical_cands)
                    ):
                        spec_rows.append(ds_row)
            matches = [
                {
                    "entity_id": r["id"],
                    "title": r["title"],
                    "type": r["type"],
                    "file_path": r["file_path"],
                    "data": orjson.loads(r["data_json"]),
                }
                for r in spec_rows
            ]
        for m in matches:
            eid = m["entity_id"]
            etype = m["type"]
            data = m["data"]
            data["id"] = eid
            data["title"] = m["title"]
            if m.get("file_path"):
                data.setdefault("file_path", m["file_path"])
            _ingest_entity(eid, etype, data, f"Specification file match on '{fpath}'", expand_cap_components=True)
            _record_prov(eid, "declared_spec", fpath)

    # 3. Resolve by Task prompt (FTS5 lexical + optional Harrier Hybrid RRF search restricted to sliceable entity types,
    #    retaining up to 8 primary structural matches and up to 4 secondary persona/design matches so secondary entities
    #    never displace primary C4/capability/invariant candidates)
    fts_hit_ranks: dict[str, int] = {}
    if task and task.strip():
        fts_eidos_dir = getattr(index, "eidos_dir", None) if allow_cache_writes else None
        raw_matches = execute_fts_query(
            conn,
            text=task,
            limit=12,
            include_types=TASK_SLICE_ENTITY_TYPES,
            use_semantic=use_semantic,
            eidos_dir=fts_eidos_dir,
            query_embedding=query_embedding,
        )
        raw_primary_hits = [m for m in raw_matches if m["type"] in PRIMARY_TASK_SLICE_ENTITY_TYPES][:8]
        if len(raw_primary_hits) < 8 and len(raw_matches) >= 12:
            seen_primary = {m["id"] for m in raw_primary_hits}
            for m in execute_fts_query(
                conn,
                text=task,
                limit=8,
                include_types=PRIMARY_TASK_SLICE_ENTITY_TYPES,
                use_semantic=use_semantic,
                eidos_dir=fts_eidos_dir,
                query_embedding=query_embedding,
            ):
                if m["id"] not in seen_primary:
                    raw_primary_hits.append(m)
                    seen_primary.add(m["id"])
                    if len(raw_primary_hits) >= 8:
                        break

        # Augment task matches with exact defined-symbol and segment-anchored path hits, placed
        # strictly after explicit entity ID mentions and FTS rank #1 so anchor/top-1 hits are never displaced.
        explicit_task_ids = {m.upper() for m in _ENTITY_ID_TOKEN_RE.findall(task.upper())}
        explicit_id_hits = [m for m in raw_primary_hits if str(m["id"]).upper() in explicit_task_ids]
        non_explicit_hits = [m for m in raw_primary_hits if str(m["id"]).upper() not in explicit_task_ids]
        anchor_fts_hits = non_explicit_hits[:1]
        tail_fts_hits = non_explicit_hits[1:]
        protected_ids = {m["id"] for m in explicit_id_hits} | {m["id"] for m in anchor_fts_hits}

        is_task_only_for_refs = not requested_files and not clean_files and not (component and component.strip())
        sym_resolved_hits = _resolve_task_symbol_path_and_ref_hits(
            cursor,
            task,
            max_ambiguity=2,
            max_ref_fanout=4 if is_task_only_for_refs else 0,
        )
        promoted_from_tail: dict[str, dict[str, Any]] = {}
        if sym_resolved_hits:
            sym_set = {eid for eid, _, _ in sym_resolved_hits}
            kept_tail: list[dict[str, Any]] = []
            for m in tail_fts_hits:
                if m["id"] in sym_set:
                    promoted_from_tail[m["id"]] = m
                else:
                    kept_tail.append(m)
            tail_fts_hits = kept_tail

        primary_hits: list[dict[str, Any]] = [*explicit_id_hits, *anchor_fts_hits]
        seen_ordered_ids = set(protected_ids)
        for sym_cid, sym_prov, sym_reason in sym_resolved_hits:
            if sym_cid in seen_ordered_ids:
                continue
            if sym_cid in promoted_from_tail:
                promoted = promoted_from_tail[sym_cid]
                primary_hits.append(promoted)
                _add_reason(sym_cid, sym_reason)
                _record_prov(sym_cid, sym_prov, f"task:{task.strip()[:40]}")
                seen_ordered_ids.add(sym_cid)
            else:
                sym_hit = _fetch_task_entity_hit(
                    cursor,
                    sym_cid,
                    provenance=sym_prov,
                    reason_tag=sym_reason,
                )
                if sym_hit is not None:
                    primary_hits.append(sym_hit)
                    seen_ordered_ids.add(sym_cid)
        for m in tail_fts_hits:
            if m["id"] not in seen_ordered_ids:
                primary_hits.append(m)
                seen_ordered_ids.add(m["id"])

        secondary_hits = [
            m
            for idx, m in enumerate(raw_matches)
            if (idx < 8 or len(primary_hits) < 8) and m["type"] in SECONDARY_TASK_SLICE_ENTITY_TYPES
        ][:4]
        fts_matches = primary_hits + secondary_hits
        fts_hit_ranks = {m["id"]: idx for idx, m in enumerate(fts_matches)}
        for m in fts_matches:
            eid = m["id"]
            etype = m["type"]
            data = m["data"]
            data["id"] = eid
            data["title"] = m["title"]
            if m.get("file_path"):
                data.setdefault("file_path", m["file_path"])

            custom_reason = m.get("_custom_reason")
            match_source = m.get("match_source")
            if custom_reason:
                reason = str(custom_reason)
            elif match_source == "hybrid":
                lex_rank = int(m.get("bm25_rank") or m.get("lexical_rank") or 0)
                reason = (
                    f"Hybrid task match (RRF: {float(m.get('rrf_score') or 0.0):.3f}, "
                    f"BM25 #{lex_rank}, cos: {float(m.get('semantic_score') or 0.0):.2f})"
                )
            elif match_source == "semantic":
                reason = (
                    f"Semantic task match (RRF: {float(m.get('rrf_score') or 0.0):.3f}, "
                    f"cos: {float(m.get('semantic_score') or 0.0):.2f})"
                )
            else:
                reason = f"FTS lexical match on task (BM25 score: {m['rank']:.2f})"

            _ingest_entity(eid, etype, data, reason, fts_hit_ranks)
            _record_prov(eid, str(m.get("provenance") or "fts_bm25"), f"task:{task.strip()[:40]}")

    for iid in direct_inv_ids:
        inv_data = matched_invariants[iid]
        parent_cap = inv_data.get("capability_id")
        if parent_cap:
            if parent_cap not in matched_capabilities:
                row = cursor.execute(
                    "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                    (parent_cap,),
                ).fetchone()
                if row:
                    c_data = orjson.loads(row["data_json"])
                    c_data["id"] = row["id"]
                    c_data["title"] = row["title"]
                    c_data.setdefault("file_path", row["file_path"])
                    matched_capabilities[row["id"]] = c_data
            if parent_cap in matched_capabilities:
                if parent_cap not in direct_cap_ids:
                    direct_cap_ids.append(parent_cap)
                _add_reason(parent_cap, f"Owning capability of matched invariant {iid}")
        parent_pol = inv_data.get("policy_id")
        if parent_pol and parent_pol not in matched_policies:
            row = cursor.execute(
                "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                (parent_pol,),
            ).fetchone()
            if row:
                p_data = orjson.loads(row["data_json"])
                p_data["id"] = row["id"]
                p_data["title"] = row["title"]
                p_data.setdefault("file_path", row["file_path"])
                matched_policies[row["id"]] = p_data
                _add_reason(row["id"], f"Owning policy of matched invariant {iid}")
        inv_fp = inv_data.get("file_path")
        for parent_comp_key in ("component_id", "container_id"):
            parent_comp = _resolve_entity_ref(inv_data.get(parent_comp_key), inv_fp)
            if parent_comp and parent_comp not in matched_components:
                row = cursor.execute(
                    "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                    (parent_comp,),
                ).fetchone()
                if row:
                    comp_data = orjson.loads(row["data_json"])
                    comp_data["id"] = row["id"]
                    comp_data["title"] = row["title"]
                    comp_data.setdefault("file_path", row["file_path"])
                    matched_components[row["id"]] = comp_data
                    if row["id"] not in direct_cnt_ids:
                        direct_cnt_ids.append(row["id"])
                    _add_reason(row["id"], f"Owning component/container of matched invariant {iid}")
        parent_uic = inv_data.get("design_component_id") or (
            inv_data.get("source_id") if inv_data.get("source_doc_type") == "design/ui-component" else None
        )
        if parent_uic:
            row = cursor.execute(
                "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                (parent_uic,),
            ).fetchone()
            if row:
                u_data = orjson.loads(row["data_json"])
                u_data["id"] = row["id"]
                u_data["title"] = row["title"]
                u_data.setdefault("file_path", row["file_path"])
                _ingest_entity(row["id"], row["type"], u_data, f"Owning UI component of matched invariant {iid}")

    has_explicit_query = bool(requested_files or clean_files or component is not None or task is not None)
    any_matched = bool(
        matched_components or matched_capabilities or matched_contracts or matched_invariants or matched_policies
    )

    # 4. Full catalog overview ONLY when no query filters were provided at all.
    if not any_matched and not has_explicit_query:
        cursor.execute(
            "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE type IN ('tech/container', 'tech/component');"
        )
        for row in cursor.fetchall():
            c_data = orjson.loads(row["data_json"])
            c_data["id"] = row["id"]
            c_data["title"] = row["title"]
            c_data.setdefault("file_path", row["file_path"])
            matched_components[row["id"]] = c_data

    # 4b. Ensure every matched standalone tech/component includes its owning parent tech/container.
    #     For explicit --file / --component queries, interleave the owning container immediately after
    #     each component so tail eviction never drops the #1 component's parent container. For --task-only
    #     queries, place direct task-matched components ahead of inferred parent containers so
    #     inferred parents do not displace direct FTS/AST hits under guardrails budgets.
    is_task_only_query = (
        bool(task and task.strip())
        and not requested_files
        and not clean_files
        and not (component and component.strip())
    )
    prioritized_direct_cnt_ids: list[str] = []
    inferred_parent_cnt_ids: list[str] = []
    direct_cnt_origin = set(direct_cnt_ids)
    for cid in list(direct_cnt_ids):
        if cid not in prioritized_direct_cnt_ids:
            prioritized_direct_cnt_ids.append(cid)
        c_data = matched_components.get(cid) or {}
        parent_cnt = _resolve_entity_ref(c_data.get("container"), c_data.get("file_path"))
        if parent_cnt:
            if c_data.get("container") != parent_cnt:
                c_data["container"] = parent_cnt
            if parent_cnt not in matched_components:
                row = cursor.execute(
                    "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                    (parent_cnt,),
                ).fetchone()
                if row:
                    cnt_data = orjson.loads(row["data_json"])
                    cnt_data["id"] = row["id"]
                    cnt_data["title"] = row["title"]
                    cnt_data.setdefault("file_path", row["file_path"])
                    matched_components[row["id"]] = cnt_data
            if parent_cnt in matched_components:
                _add_reason(parent_cnt, f"Owning container of {cid}")
                _record_prov(parent_cnt, "declared_spec", f"{cid}:container")
                if is_task_only_query and parent_cnt not in direct_cnt_origin:
                    if parent_cnt not in inferred_parent_cnt_ids:
                        inferred_parent_cnt_ids.append(parent_cnt)
                elif parent_cnt not in prioritized_direct_cnt_ids:
                    prioritized_direct_cnt_ids.append(parent_cnt)
    if is_task_only_query and inferred_parent_cnt_ids:
        direct_cnt_ids = prioritized_direct_cnt_ids + [
            pid for pid in inferred_parent_cnt_ids if pid not in prioritized_direct_cnt_ids
        ]
    else:
        direct_cnt_ids = prioritized_direct_cnt_ids

    for cid, c_data in list(matched_components.items()):
        parent_cnt = _resolve_entity_ref(c_data.get("container"), c_data.get("file_path"))
        if parent_cnt:
            if c_data.get("container") != parent_cnt:
                c_data["container"] = parent_cnt
            if parent_cnt not in matched_components:
                row = cursor.execute(
                    "SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ?;",
                    (parent_cnt,),
                ).fetchone()
                if row:
                    cnt_data = orjson.loads(row["data_json"])
                    cnt_data["id"] = row["id"]
                    cnt_data["title"] = row["title"]
                    cnt_data.setdefault("file_path", row["file_path"])
                    matched_components[row["id"]] = cnt_data
                    if row["id"] not in direct_cnt_ids and row["id"] not in expanded_cnt_ids:
                        expanded_cnt_ids.append(row["id"])
                    _add_reason(row["id"], f"Owning container of {cid}")
                    _record_prov(row["id"], "declared_spec", f"{cid}:container")

    # 5. Expand 1-hop internal dependencies via graph edges (depends_on, consumes_api)
    primary_cids = list(
        dict.fromkeys([*direct_cnt_ids, *[cid for cid in matched_components if cid not in direct_cnt_ids]])
    )
    primary_cids_json = orjson.dumps(primary_cids).decode("utf-8") if primary_cids else ""
    if primary_cids:
        dep_rows = cursor.execute(
            """
            SELECT target_id, provenance, evidence FROM edges
            WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('depends_on', 'consumes_api')
            """,
            (primary_cids_json,),
        ).fetchall()
        dep_prov_by_target: dict[str, tuple[str, str]] = {}
        for d_tid, d_prov, d_ev in dep_rows:
            if not d_tid:
                continue
            p_str = str(d_prov or "declared_spec")
            e_str = str(d_ev or "")
            prev = dep_prov_by_target.get(d_tid)
            if prev is None or EDGE_PROVENANCE_PRECEDENCE.get(p_str, 0) > EDGE_PROVENANCE_PRECEDENCE.get(prev[0], 0):
                dep_prov_by_target[d_tid] = (p_str, e_str)
        missing_dep_ids = [tid for tid in dep_prov_by_target if tid not in matched_components]
        if missing_dep_ids:
            missing_dep_json = orjson.dumps(missing_dep_ids).decode("utf-8")
            cursor.execute(
                "SELECT id, title, type, domain, file_path, data_json FROM entities "
                "WHERE id IN (SELECT value FROM json_each(?)) "
                "ORDER BY CASE WHEN type = 'tech/container' THEN 0 ELSE 1 END, id;",
                (missing_dep_json,),
            )
            for row in cursor.fetchall():
                c_data = orjson.loads(row["data_json"])
                c_data["id"] = row["id"]
                c_data["title"] = row["title"]
                c_data.setdefault("file_path", row["file_path"])
                matched_components[row["id"]] = c_data
                _add_reason(row["id"], "Internal dependency")
                d_prov, d_ev = dep_prov_by_target.get(row["id"], ("declared_spec", ""))
                _record_prov(row["id"], d_prov, d_ev)

    # 6. Include contracts owned by or provided/consumed by primary components
    direct_ctr_ids = list(matched_contracts.keys())
    direct_pol_ids = list(matched_policies.keys())
    if primary_cids:
        cursor.execute(
            """
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'tech/contract' AND (
                id IN (SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('provides', 'consumes'))
                OR id IN (SELECT source_id FROM edges WHERE target_id IN (SELECT value FROM json_each(?)) AND rel_type = 'provides')
            );
            """,
            (primary_cids_json, primary_cids_json),
        )
        for row in cursor.fetchall():
            ctr_data = orjson.loads(row["data_json"])
            ctr_data["id"] = row["id"]
            ctr_data["title"] = row["title"]
            ctr_data.setdefault("file_path", row["file_path"])
            matched_contracts.setdefault(row["id"], ctr_data)

    # 7. Include capabilities directly implementing/implemented by primary components,
    # then fall back to domain capabilities when no direct capability edges exist or when domain capabilities match.
    direct_edge_cap_ids: set[str] = set()
    if primary_cids:
        cursor.execute(
            """
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/capability' AND (
                id IN (SELECT source_id FROM edges WHERE target_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implemented_by', 'implements'))
                OR id IN (SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implements', 'implemented_by'))
            );
            """,
            (primary_cids_json, primary_cids_json),
        )
        for row in cursor.fetchall():
            cap_data = orjson.loads(row["data_json"])
            cap_data["id"] = row["id"]
            cap_data["title"] = row["title"]
            cap_data.setdefault("file_path", row["file_path"])
            matched_capabilities.setdefault(row["id"], cap_data)
            direct_edge_cap_ids.add(row["id"])

    domains: set[str] = set()
    for cid in primary_cids:
        c_entry = matched_components[cid]
        dom_val = _resolve_entity_ref(c_entry.get("domain"), c_entry.get("file_path"))
        if dom_val:
            if c_entry.get("domain") != dom_val:
                c_entry["domain"] = dom_val
            domains.add(dom_val)
    if domains:
        domains_json = orjson.dumps(sorted(domains)).decode("utf-8")
        cursor.execute(
            """
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/capability'
              AND (
                  domain IN (SELECT value FROM json_each(?))
                  OR id IN (SELECT source_id FROM edges WHERE rel_type = 'realizes' AND target_id IN (SELECT value FROM json_each(?)))
              );
            """,
            (domains_json, domains_json),
        )
        all_matched_comp_ids = set(matched_components.keys())
        for row in cursor.fetchall():
            cap_data = orjson.loads(row["data_json"])
            cap_data["id"] = row["id"]
            cap_data["title"] = row["title"]
            cap_data.setdefault("file_path", row["file_path"])
            cap_dom = _resolve_entity_ref(cap_data.get("domain") or row["domain"], cap_data.get("file_path"))
            if cap_dom and cap_data.get("domain") != cap_dom:
                cap_data["domain"] = cap_dom
            if direct_edge_cap_ids and row["id"] not in direct_edge_cap_ids:
                tech_block = cap_data.get("technical") if isinstance(cap_data.get("technical"), dict) else {}
                bound_targets = {
                    _resolve_entity_ref(t, cap_data.get("file_path"))
                    for t in (tech_block.get("containers") or []) + (tech_block.get("components") or [])
                    if isinstance(t, str) and t.strip()
                }
                if bound_targets and not (bound_targets & all_matched_comp_ids):
                    continue
            matched_capabilities.setdefault(row["id"], cap_data)

    # 7b. Include invariants declared directly on primary components
    primary_comp_inv_ids: set[str] = set()
    if primary_cids:
        cursor.execute(
            """
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (primary_cids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            matched_invariants.setdefault(row["id"], inv_data)
            primary_comp_inv_ids.add(row["id"])

    # 8. Invariants & Policies expansion from capabilities
    if matched_capabilities:
        cap_ids = list(matched_capabilities.keys())
        cap_ids_json = orjson.dumps(cap_ids).decode("utf-8")
        cursor.execute(
            """
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (cap_ids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            matched_invariants.setdefault(row["id"], inv_data)

        pol_cap_refs: dict[str, set[str]] = {}
        cursor.execute(
            """
            SELECT ed.source_id, e.id, e.title, e.file_path, e.data_json
            FROM edges ed
            JOIN entities e ON e.id = ed.target_id
            WHERE e.type = 'product/policy'
              AND ed.source_id IN (SELECT value FROM json_each(?))
              AND ed.rel_type = 'governed_by';
            """,
            (cap_ids_json,),
        )
        for row in cursor.fetchall():
            pol_data = orjson.loads(row["data_json"])
            pol_data["id"] = row["id"]
            pol_data["title"] = row["title"]
            pol_data.setdefault("file_path", row["file_path"])
            matched_policies.setdefault(row["id"], pol_data)
            pol_cap_refs.setdefault(row["id"], set()).add(row["source_id"])
    else:
        pol_cap_refs = {}

    # 9. Fallback governing policies if none matched
    if not matched_policies and (any_matched or not has_explicit_query):
        for row in cursor.execute(
            """
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/policy'
            ORDER BY CASE lower(coalesce(json_extract(data_json, '$.severity'), ''))
                WHEN 'blocking' THEN 0
                WHEN 'warning' THEN 1
                WHEN 'advisory' THEN 2
                ELSE 3
            END, id
            LIMIT 2;
            """
        ).fetchall():
            p_data = orjson.loads(row["data_json"])
            p_data["id"] = row["id"]
            p_data["title"] = row["title"]
            p_data.setdefault("file_path", row["file_path"])
            matched_policies[row["id"]] = p_data

    # 10. Invariants from governing policies
    if matched_policies and tier != "anchor":
        pol_ids = list(matched_policies.keys())
        pol_ids_json = orjson.dumps(pol_ids).decode("utf-8")
        cursor.execute(
            """
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (pol_ids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            matched_invariants.setdefault(row["id"], inv_data)

    # Ensure embedded decisions, domain_path, and bound design pointers are surfaced on each matched component
    comp_domain_ids: set[str] = set()
    for comp_entry in matched_components.values():
        collected_decs = collect_component_decisions(comp_entry)
        if collected_decs:
            comp_entry["decisions"] = collected_decs
        comp_fp = comp_entry.get("file_path")
        parent_cnt = _resolve_entity_ref(comp_entry.get("container"), comp_fp)
        if parent_cnt and comp_entry.get("container") != parent_cnt:
            comp_entry["container"] = parent_cnt
        dom_id = _resolve_entity_ref(comp_entry.get("domain"), comp_fp)
        if dom_id and comp_entry.get("domain") != dom_id:
            comp_entry["domain"] = dom_id
        if not dom_id and parent_cnt and parent_cnt in matched_components:
            parent_entry = matched_components[parent_cnt]
            dom_id = _resolve_entity_ref(parent_entry.get("domain"), parent_entry.get("file_path"))
            if dom_id:
                comp_entry["domain"] = dom_id
        if dom_id:
            comp_domain_ids.add(dom_id)

    if tier != "anchor" and matched_components:
        domain_path_by_id: dict[str, str] = {}
        if comp_domain_ids:
            comp_dom_json = orjson.dumps(sorted(comp_domain_ids)).decode("utf-8")
            for row in cursor.execute(
                "SELECT id, file_path FROM entities WHERE type = 'product/domain' AND id IN (SELECT value FROM json_each(?));",
                (comp_dom_json,),
            ).fetchall():
                if row["file_path"]:
                    domain_path_by_id[row["id"]] = row["file_path"]

        all_scope_ids = sorted(
            {
                sid
                for cid, comp_entry in matched_components.items()
                for sid in (cid, _resolve_entity_ref(comp_entry.get("container"), comp_entry.get("file_path")))
                if sid
            }
        )
        design_by_scope: dict[str, dict[str, dict[str, str]]] = {}
        if all_scope_ids:
            scope_json = orjson.dumps(all_scope_ids).decode("utf-8")
            for r in cursor.execute(
                """
                SELECT ed.target_id AS scope_id, e.id, e.type, e.file_path
                FROM edges ed
                JOIN entities e ON e.id = ed.source_id
                WHERE ed.target_id IN (SELECT value FROM json_each(?))
                  AND ed.rel_type IN ('implemented_by', 'styled_by', 'styles_container', 'delivered_by')
                  AND e.type IN ('design/client', 'design/system')
                UNION
                SELECT ed.source_id AS scope_id, e.id, e.type, e.file_path
                FROM edges ed
                JOIN entities e ON e.id = ed.target_id
                WHERE ed.source_id IN (SELECT value FROM json_each(?))
                  AND ed.rel_type IN ('implemented_by', 'styled_by', 'styles_container', 'delivered_by')
                  AND e.type IN ('design/client', 'design/system')
                UNION
                SELECT ed1.target_id AS scope_id, e.id, e.type, e.file_path
                FROM edges ed1
                JOIN edges ed2 ON ed2.source_id = ed1.source_id
                JOIN entities e ON e.id = ed2.target_id
                WHERE ed1.target_id IN (SELECT value FROM json_each(?))
                  AND ed1.rel_type = 'implemented_by'
                  AND ed2.rel_type = 'styled_by'
                  AND e.type IN ('design/client', 'design/system')
                ORDER BY e.id;
                """,
                (scope_json, scope_json, scope_json),
            ).fetchall():
                if r["id"]:
                    design_by_scope.setdefault(r["scope_id"], {})[r["id"]] = {
                        "id": r["id"],
                        "type": r["type"],
                        "file_path": r["file_path"] or "",
                    }

        for cid, comp_entry in matched_components.items():
            comp_fp = comp_entry.get("file_path")
            dom_id = _resolve_entity_ref(comp_entry.get("domain"), comp_fp)
            if dom_id and dom_id in domain_path_by_id:
                comp_entry.setdefault("domain_path", domain_path_by_id[dom_id])
            parent_cnt = _resolve_entity_ref(comp_entry.get("container"), comp_fp)
            merged_design: dict[str, dict[str, str]] = {}
            for sid in (cid, parent_cnt):
                if sid and sid in design_by_scope:
                    merged_design.update(design_by_scope[sid])
            if merged_design:
                comp_entry.setdefault("design", [merged_design[k] for k in sorted(merged_design)])

    # Assemble and rank-order lists so token-budget truncation retains highest-priority entities first
    primary_set = set(primary_cids)
    direct_cnt_set = set(direct_cnt_ids)
    direct_cnt_rank = {cid: idx for idx, cid in enumerate(direct_cnt_ids)}
    expanded_cnt_rank = {cid: idx for idx, cid in enumerate(expanded_cnt_ids)}
    primary_rank = {cid: idx for idx, cid in enumerate(primary_cids)}
    direct_ctr_rank = {cid: idx for idx, cid in enumerate(direct_ctr_ids)}
    direct_cap_rank = {cid: idx for idx, cid in enumerate(direct_cap_ids)}
    expanded_cap_rank = {cid: idx for idx, cid in enumerate(expanded_cap_ids)}
    direct_pol_rank = {pid: idx for idx, pid in enumerate(direct_pol_ids)}

    file_tokens: set[str] = set()
    for f in clean_files:
        file_tokens.update(_tokenize_text(Path(f).stem.replace("_", " ").replace("-", " ")))
    for cid in primary_cids:
        if cid.startswith("CMP-"):
            file_tokens.update(_tokenize_text(cid.removeprefix("CMP-").replace("_", " ").replace("-", " ")))

    def _cap_binds_matched_comp(cap_entry: dict[str, Any]) -> bool:
        if not primary_set:
            return False
        raw_tech = cap_entry.get("technical")
        tech = raw_tech if isinstance(raw_tech, dict) else {}
        cap_fp = cap_entry.get("file_path")
        comp_refs = {_resolve_entity_ref(t, cap_fp) for t in (tech.get("components") or []) if isinstance(t, str)}
        return bool(comp_refs & primary_set)

    slice_tech_ids = set(matched_components.keys()) | set(matched_contracts.keys())

    def _cap_relevance_tuple(cap_entry: dict[str, Any]) -> tuple[int, int, int, int, int, int, str]:
        raw_tech = cap_entry.get("technical")
        tech = raw_tech if isinstance(raw_tech, dict) else {}
        cap_fp = cap_entry.get("file_path")
        cnt_refs = [
            _resolve_entity_ref(t, cap_fp)
            for t in (tech.get("containers") or [])
            if isinstance(t, str) and str(t).strip()
        ]
        primary_cnt_match = bool(cnt_refs and cnt_refs[0] in primary_set)
        binds_primary_cnt = bool(set(cnt_refs) & primary_set)
        binds_comp = _cap_binds_matched_comp(cap_entry)
        cap_dom_id = _resolve_entity_ref(cap_entry.get("domain"), cap_fp)
        in_domain = cap_dom_id in domains
        overlap = 0
        if file_tokens:
            cap_tokens = set(_tokenize_text(str(cap_entry.get("title", "")).replace("_", " ").replace("-", " ")))
            overlap = len(file_tokens & cap_tokens)
        if (primary_cnt_match and overlap > 0) or (binds_comp and in_domain):
            tier_score = 0
        elif in_domain or binds_comp:
            tier_score = 1
        else:
            tier_score = 2
        bound_tech_refs: set[str] = set()
        for key in ("containers", "components", "contracts"):
            raw_refs = tech.get(key)
            if isinstance(raw_refs, list):
                bound_tech_refs.update(
                    _resolve_entity_ref(t, cap_fp) for t in raw_refs if isinstance(t, str) and str(t).strip()
                )
        shared_links = len(bound_tech_refs & slice_tech_ids)
        raw_invs = tech.get("invariants")
        inv_count = len(raw_invs) if isinstance(raw_invs, list) else 0
        return (
            tier_score,
            -overlap,
            0 if in_domain else 1,
            -shared_links,
            0 if (binds_comp or binds_primary_cnt) else 1,
            -inv_count,
            str(cap_entry.get("id", "")),
        )

    sorted_comps = sorted(
        matched_components.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_cnt_set else (1 if x.get("id", "") in primary_set else 2),
            direct_cnt_rank.get(
                x.get("id", ""),
                100 + expanded_cnt_rank.get(x.get("id", ""), primary_rank.get(x.get("id", ""), 999)),
            ),
            -len(matched_reasons.get(x.get("id", ""), ())),
            0 if x.get("type") == "tech/container" else 1,
            x.get("id", ""),
        ),
    )
    sorted_ctrs = sorted(
        matched_contracts.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_ctr_rank else 1,
            direct_ctr_rank.get(x.get("id", ""), 999),
            x.get("id", ""),
        ),
    )
    sorted_caps = sorted(
        matched_capabilities.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_cap_rank else (1 if x.get("id", "") in expanded_cap_rank else 2),
            direct_cap_rank.get(x.get("id", ""), 100 + expanded_cap_rank.get(x.get("id", ""), 999)),
            *_cap_relevance_tuple(x),
        ),
    )
    pol_severity_rank = {"blocking": 0, "warning": 1, "advisory": 2}
    top_cap_id = str(sorted_caps[0].get("id", "")) if sorted_caps else ""
    sorted_pols = sorted(
        matched_policies.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_pol_rank else 1,
            direct_pol_rank.get(x.get("id", ""), 999),
            pol_severity_rank.get(str(x.get("severity") or "").strip().lower(), 3),
            0 if (top_cap_id and top_cap_id in pol_cap_refs.get(x.get("id", ""), ())) else 1,
            -len(pol_cap_refs.get(x.get("id", ""), ())),
            x.get("id", ""),
        ),
    )

    ordered_invs: list[dict[str, Any]] = []
    if tier != "anchor":
        max_invs = max(len(direct_inv_ids) + 12, 16) if tier == "guardrails" else 1000
        seen_inv_ids: set[str] = set()
        for iid in direct_inv_ids:
            if iid in matched_invariants and iid not in seen_inv_ids:
                ordered_invs.append(matched_invariants[iid])
                seen_inv_ids.add(iid)
        for iid in sorted(primary_comp_inv_ids):
            if len(ordered_invs) >= max_invs:
                break
            if iid in matched_invariants and iid not in seen_inv_ids:
                ordered_invs.append(matched_invariants[iid])
                seen_inv_ids.add(iid)

        inv_focus_tokens: set[str] = set()
        inv_leaf_tokens: set[str] = set()
        tb_coupling_tier: dict[str, int] = {}

        def _inv_test_files(inv_obj: dict[str, Any]) -> list[str]:
            files_out: list[str] = []
            tb_raw_val = str(inv_obj.get("test_binding", "") or "").strip()
            if tb_raw_val and tb_raw_val.upper() != "TBD":
                norm_tb = _normalize_rel_path(tb_raw_val.split("::", 1)[0])
                if norm_tb:
                    files_out.append(norm_tb)
            if not files_out:
                m_inv = matched_invariants.get(str(inv_obj.get("id", "")))
                if isinstance(m_inv, dict):
                    for mt in m_inv.get("matching_tests") or ():
                        norm_mt = _normalize_rel_path(str(mt).split("::", 1)[0])
                        if norm_mt and norm_mt not in files_out:
                            files_out.append(norm_mt)
            return files_out

        if clean_files or component:
            for f in clean_files:
                inv_focus_tokens.update(
                    _tokenize_text(f.replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " "))
                )
                leaf_stem = f.rsplit("/", 1)[-1].rsplit(".", 1)[0]
                inv_leaf_tokens.update(_tokenize_text(leaf_stem.replace("_", " ").replace("-", " ")))
            for cid in primary_cids:
                inv_focus_tokens.update(
                    _tokenize_text(cid.removeprefix("CNT-").removeprefix("CMP-").replace("_", " ").replace("-", " "))
                )
            _focus_noise = {"eidos", "src", "py", "md", "adoc", "json", "ts", "js", "go", "rs", "main", "init", "index"}
            inv_focus_tokens -= _focus_noise
            inv_leaf_tokens -= _focus_noise

            edited_file_set = {_normalize_rel_path(f) for f in clean_files if f and f.strip()}
            primary_cmp_ids = [cid for cid in primary_cids if cid.startswith("CMP-")]
            coupling_owner_ids = primary_cmp_ids or list(primary_cids)
            primary_comp_file_set: set[str] = set()
            if coupling_owner_ids:
                own_json = orjson.dumps(coupling_owner_ids).decode("utf-8")
                for (sym_fp,) in cursor.execute(
                    """
                    SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 0 AND entity_id IN (SELECT value FROM json_each(?))
                    UNION
                    SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'source_path' AND entity_id IN (SELECT value FROM json_each(?));
                    """,
                    (own_json, own_json),
                ).fetchall():
                    if sym_fp and not _has_wildcard_glob(str(sym_fp)):
                        norm_sf = _normalize_rel_path(str(sym_fp))
                        if norm_sf:
                            primary_comp_file_set.add(norm_sf)

            candidate_tb_files: set[str] = set()
            for cap_src in sorted_caps:
                raw_cap_invs = (cap_src.get("technical") or {}).get("invariants") or cap_src.get("invariants") or []
                for inv_d in raw_cap_invs:
                    if isinstance(inv_d, dict):
                        candidate_tb_files.update(_inv_test_files(inv_d))

            target_source_files = edited_file_set | primary_comp_file_set
            if candidate_tb_files and target_source_files:
                all_known_files: set[str] = set(target_source_files)
                for (kf_row,) in cursor.execute(
                    "SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 0 "
                    "UNION SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';"
                ).fetchall():
                    if kf_row:
                        all_known_files.add(_normalize_rel_path(str(kf_row)))
                rev_test_map = build_reverse_test_import_map(
                    conn,
                    repo_root=getattr(index, "root", None),
                    repo_config=repo_cfg,
                    fallback_parent=True,
                    include_same_pkg_go_tests=True,
                    known_files=all_known_files,
                    test_files=candidate_tb_files,
                )
                for resolved_src, importers in rev_test_map.items():
                    tier_val = (
                        2 if resolved_src in edited_file_set else (1 if resolved_src in primary_comp_file_set else 0)
                    )
                    if tier_val <= 0:
                        continue
                    for norm_tb in importers:
                        if tier_val > tb_coupling_tier.get(norm_tb, 0):
                            tb_coupling_tier[norm_tb] = tier_val

        def _cap_inv_rank_key(
            item: tuple[int, dict[str, Any]],
        ) -> tuple[int, int, int, float, int, int, int, int]:
            inv_obj = item[1]
            id_toks = _tokenize_text(str(inv_obj.get("id", "")).replace("_", " ").replace("-", " "))
            id_core_toks = id_toks - {"inv"}
            tb_raw = str(inv_obj.get("test_binding", "") or "")
            tb_files = _inv_test_files(inv_obj)
            tb_file_path = tb_files[0] if tb_files else _normalize_rel_path(tb_raw.split("::", 1)[0])
            ast_coupling = max((tb_coupling_tier.get(fp, 0) for fp in tb_files), default=0)
            tb_toks = _tokenize_text(
                tb_raw.replace("/", " ").replace("_", " ").replace("-", " ").replace(":", " ").replace(".", " ")
            )
            tb_file_stem = tb_file_path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            tb_file_toks = _tokenize_text(tb_file_stem.replace("_", " ").replace("-", " "))
            tb_file_core = tb_file_toks - {"test", "tests"}
            leaf_id_hits = len(inv_leaf_tokens & id_toks)
            focus_id_hits = len(inv_focus_tokens & id_toks)
            id_specificity = round(focus_id_hits / max(len(id_core_toks), 1), 6)
            exact_tb_file = 1 if (inv_leaf_tokens and tb_file_core == inv_leaf_tokens) else 0
            leaf_tb_hits = len(inv_leaf_tokens & tb_file_toks)
            tb_tiebreak = len(inv_focus_tokens & tb_toks) if (leaf_id_hits or focus_id_hits or leaf_tb_hits) else 0
            return (
                -ast_coupling,
                -leaf_id_hits,
                -focus_id_hits,
                -id_specificity,
                -exact_tb_file,
                -leaf_tb_hits,
                -tb_tiebreak,
                item[0],
            )

        for source_list in (sorted_comps, sorted_caps, sorted_pols):
            if len(ordered_invs) >= max_invs:
                break
            inv_lists: list[list[str]] = []
            is_cap_group = source_list is sorted_caps
            for src in source_list:
                raw_invs = list((src.get("technical") or {}).get("invariants") or src.get("invariants") or [])
                valid_invs = [inv for inv in raw_invs if isinstance(inv, dict) and inv.get("id")]
                if is_cap_group and (inv_focus_tokens or tb_coupling_tier):
                    valid_invs = [inv_d for _, inv_d in sorted(enumerate(valid_invs), key=_cap_inv_rank_key)]
                inv_lists.append([inv["id"] for inv in valid_invs])
            # Give the top-ranked capability up to 2 leading invariants before round-robining across lower-ranked capabilities
            if is_cap_group and inv_lists:
                for iid in inv_lists[0][:2]:
                    if len(ordered_invs) >= max_invs:
                        break
                    if iid in matched_invariants and iid not in seen_inv_ids:
                        ordered_invs.append(matched_invariants[iid])
                        seen_inv_ids.add(iid)
            max_len = max((len(lst) for lst in inv_lists), default=0)
            for idx in range(max_len):
                if len(ordered_invs) >= max_invs:
                    break
                for lst in inv_lists:
                    if idx < len(lst):
                        iid = lst[idx]
                        if iid in matched_invariants and iid not in seen_inv_ids:
                            ordered_invs.append(matched_invariants[iid])
                            seen_inv_ids.add(iid)
                            if len(ordered_invs) >= max_invs:
                                break

        if len(ordered_invs) < max_invs:
            for iid in sorted(matched_invariants.keys()):
                if iid not in seen_inv_ids:
                    ordered_invs.append(matched_invariants[iid])
                    seen_inv_ids.add(iid)
                    if len(ordered_invs) >= max_invs:
                        break

    for cid, comp_entry in matched_components.items():
        if cid not in provenance_tags:
            _record_prov(cid, "declared_spec", str(comp_entry.get("file_path") or cid))

    all_matched_entity_ids = (
        set(matched_components.keys())
        | set(matched_contracts.keys())
        | set(matched_capabilities.keys())
        | set(matched_invariants.keys())
        | set(matched_policies.keys())
        | {str(d) for d in domains if d}
        | comp_domain_ids
    )
    has_arch_matches = bool(sorted_comps or sorted_ctrs or sorted_caps or ordered_invs or sorted_pols)
    attached_memories = attach_context_memories(
        conn,
        index.root,
        tier=tier,
        clean_files=clean_files,
        requested_files=requested_files,
        direct_entity_ids=direct_anchor_ids,
        expanded_entity_ids=all_matched_entity_ids - direct_anchor_ids,
        task=task,
        has_explicit_query=has_explicit_query,
        has_architectural_matches=has_arch_matches,
        use_semantic=use_semantic,
        eidos_dir=getattr(index, "eidos_dir", None) if allow_cache_writes else None,
        db_path=getattr(index, "db_path", None) if allow_cache_writes else None,
        tier_caps=repo_cfg.memory.tier_caps.as_dict(),
        commit_drift_threshold=repo_cfg.memory.commit_drift_threshold,
        query_embedding=query_embedding,
        freshness_cache=freshness_cache,
    )

    eff_include_cochange = repo_cfg.context.cochange.enabled if include_cochange is None else bool(include_cochange)
    cochange_cap = COCHANGE_TIER_CAPS.get(tier, 0)
    cochanged_candidates: list[dict[str, Any]] = []
    if eff_include_cochange and cochange_cap > 0 and clean_files and has_arch_matches:
        cochanged_candidates = query_cochanged_files(
            conn,
            clean_files,
            repo_root=index.root,
            limit=cochange_cap,
            ws_exclude=repo_cfg.workspace.exclude,
        )

    slice_obj = TieredContextSlice(
        tier=tier,
        query={"files": requested_files, "component": component, "task": task},
        components=sorted_comps,
        contracts=sorted_ctrs,
        capabilities=sorted_caps,
        invariants=ordered_invs,
        policies=sorted_pols,
        memories=attached_memories,
        matched_reasons=matched_reasons,
        provenance_tags=provenance_tags,
        query_latency_ms=0.0,
        token_estimate=0,
    )
    slice_obj._enforce_token_budget(
        direct_cnt_set if direct_cnt_set else primary_set,
        direct_cap_ids=set(direct_cap_ids),
        direct_inv_ids=set(direct_inv_ids),
        direct_pol_ids=set(direct_pol_ids),
        tier_budgets=repo_cfg.context.budgets.as_dict(),
        cochanged_candidates=cochanged_candidates,
        direct_task_comp_ids=direct_cnt_origin if is_task_only_query else None,
        direct_rank_map=fts_hit_ranks if is_task_only_query else None,
    )
    slice_obj.query_latency_ms = (time.perf_counter() - t0) * 1000
    return slice_obj
