"""Seed resolution stages and typed build state for tiered context slicing."""

from __future__ import annotations

import posixpath
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _has_glob_magic,
    _has_wildcard_glob,
    split_brace_aware_csv,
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
    escape_sql_like,
    has_active_entity_views,
    provenance_to_confidence,
)
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.index.sync.code_graph import _CODE_EXTS, _normalize_rel_path
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
    normalize_repo_rel_path,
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


_INACTIVE_STATUS_SQL = "('deprecated', 'retired', 'archived', 'superseded', 'rejected')"
_ACTIVE_ENTITY_SQL = f"LOWER(TRIM(COALESCE(status, 'active'))) NOT IN {_INACTIVE_STATUS_SQL}"
_ACTIVE_E_SQL = f"LOWER(TRIM(COALESCE(e.status, 'active'))) NOT IN {_INACTIVE_STATUS_SQL}"
_ACTIVE_E_INV_SQL = (
    f"{_ACTIVE_E_SQL} AND (e.type != 'invariant' OR NOT EXISTS ("
    "SELECT 1 FROM entities _p WHERE _p.type != 'invariant' AND ("
    "(json_valid(e.data_json) AND _p.id = json_extract(e.data_json, '$.source_id')) "
    "OR (e.file_path != '' AND _p.file_path = e.file_path)"
    f") AND LOWER(TRIM(COALESCE(_p.status, 'active'))) IN {_INACTIVE_STATUS_SQL}))"
)


def _has_active_entity_views(conn: sqlite3.Connection | None) -> bool:
    """Return True when SQLite views ``active_entities`` and ``active_invariants`` exist on ``conn``."""
    return conn is not None and has_active_entity_views(conn)


def _active_entities_table(conn: sqlite3.Connection | None, *, _has_views: bool | None = None) -> str:
    """Return ``active_entities`` view when present, else an equivalent inline subquery over ``entities``."""
    has_views = _has_active_entity_views(conn) if _has_views is None else _has_views
    return "active_entities" if has_views else f"(SELECT * FROM entities WHERE {_ACTIVE_ENTITY_SQL})"


def _active_invariants_table(conn: sqlite3.Connection | None, *, _has_views: bool | None = None) -> str:
    """Return ``active_invariants`` view when present, else an equivalent inline subquery over ``entities``."""
    has_views = _has_active_entity_views(conn) if _has_views is None else _has_views
    return (
        "active_invariants"
        if has_views
        else f"(SELECT * FROM entities e WHERE e.type = 'invariant' AND {_ACTIVE_E_INV_SQL})"
    )


def _active_all_entities_table(conn: sqlite3.Connection | None, *, _has_views: bool | None = None) -> str:
    """Return active entities table source where invariant rows also require an active parent spec."""
    has_views = _has_active_entity_views(conn) if _has_views is None else _has_views
    if has_views:
        return "(SELECT * FROM active_entities WHERE type != 'invariant' UNION ALL SELECT * FROM active_invariants)"
    return f"(SELECT * FROM entities e WHERE {_ACTIVE_E_INV_SQL})"


def _entity_data_from_row(row: Any, *, skip_empty_path: bool = False) -> dict[str, Any]:
    """Hydrate an entity JSON payload with canonical ``id``, ``title``, and ``file_path`` fields."""
    data = orjson.loads(row["data_json"])
    data["id"] = row["id"]
    data["title"] = row["title"]
    if not skip_empty_path or row["file_path"]:
        data.setdefault("file_path", row["file_path"])
    return data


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
    best_meta: dict[str, tuple[int, str, str]] = {}
    unambiguous_def_symbols: dict[str, set[str]] = {}
    php_def_toks: set[str] = set()
    php_canon_by_suffix: dict[str, set[str]] = defaultdict(set)
    ent_tbl = _active_entities_table(getattr(cursor, "connection", None))

    if compound_toks:
        sym_owners_exact: dict[str, set[str]] = defaultdict(set)
        sym_owners_ci: dict[str, set[str]] = defaultdict(set)
        ph_c = ",".join("?" for _ in compound_toks)
        suffix_clauses = " OR ".join("substr(cs.symbol, -(length(?) + 1)) = ? COLLATE NOCASE" for _ in compound_toks)
        suffix_params = [val for tok in compound_toks for val in (tok, f"\\{tok}")]
        try:
            sym_rows = cursor.execute(
                f"""
                SELECT cs.symbol, cs.entity_id FROM code_symbols cs
                WHERE cs.is_test = 0 AND cs.kind != 'import'
                  AND (cs.entity_id IN (SELECT id FROM {ent_tbl}) OR cs.entity_id NOT IN (SELECT id FROM entities))
                  AND (cs.entity_id LIKE 'CMP-%' OR cs.entity_id LIKE 'CNT-%')
                  AND (cs.symbol COLLATE NOCASE IN ({ph_c}) OR {suffix_clauses});
                """,
                (*compound_toks, *suffix_params),
            ).fetchall()
        except sqlite3.OperationalError:
            try:
                sym_rows = cursor.execute(
                    f"""
                    SELECT cs.symbol, cs.entity_id FROM code_symbols cs
                    WHERE cs.is_test = 0 AND cs.kind != 'import'
                      AND (cs.entity_id LIKE 'CMP-%' OR cs.entity_id LIKE 'CNT-%')
                      AND (cs.symbol COLLATE NOCASE IN ({ph_c}) OR {suffix_clauses});
                    """,
                    (*compound_toks, *suffix_params),
                ).fetchall()
            except sqlite3.Error:
                sym_rows = []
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
                SELECT DISTINCT sr.referenced_symbol, sr.entity_id, sr.source_file
                FROM symbol_references sr
                JOIN {ent_tbl} e ON e.id = sr.entity_id
                WHERE sr.is_test = 0
                  AND sr.referenced_symbol COLLATE NOCASE IN ({ph_r})
                  AND e.type = 'tech/component';
                """,
                ref_syms,
            ).fetchall()
        except sqlite3.Error:
            ref_rows = []
        ref_callers: dict[str, set[str]] = defaultdict(set)
        for rsym, eid, src_file in ref_rows:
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
        sm_clauses = " OR ".join("LOWER(sm.symbol) LIKE ? ESCAPE '\\'" for _ in path_toks)
        like_p_params = [f"%{escape_sql_like(pt)}%" for pt in path_toks]
        try:
            path_rows = cursor.execute(
                f"""
                SELECT DISTINCT sm.symbol, sm.entity_id FROM symbol_mappings sm
                WHERE sm.kind IN ('source_path', 'owned_path', 'inferred_path')
                  AND (sm.entity_id IN (SELECT id FROM {ent_tbl}) OR sm.entity_id NOT IN (SELECT id FROM entities))
                  AND (sm.entity_id LIKE 'CMP-%' OR sm.entity_id LIKE 'CNT-%')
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
    all_tbl = _active_all_entities_table(getattr(cursor, "connection", None))
    row = cursor.execute(
        f"SELECT id, type, title, file_path, data_json FROM {all_tbl} e WHERE e.id = ?;",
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


@dataclass
class _SliceBuildState:
    """Explicit mutable pipeline state shared across context resolution, expansion, and ranking stages."""

    index: Any
    conn: sqlite3.Connection
    cursor: sqlite3.Cursor
    repo_cfg: Any
    tier: str
    use_semantic: bool
    allow_cache_writes: bool
    query_embedding: Any | None
    resolve_spec_ref: Any

    matched_components: dict[str, dict[str, Any]] = field(default_factory=dict)
    matched_contracts: dict[str, dict[str, Any]] = field(default_factory=dict)
    matched_capabilities: dict[str, dict[str, Any]] = field(default_factory=dict)
    matched_invariants: dict[str, dict[str, Any]] = field(default_factory=dict)
    matched_policies: dict[str, dict[str, Any]] = field(default_factory=dict)
    matched_reasons: dict[str, list[str]] = field(default_factory=dict)
    provenance_tags: dict[str, dict[str, str]] = field(default_factory=dict)
    direct_inv_ids: list[str] = field(default_factory=list)
    direct_cnt_ids: list[str] = field(default_factory=list)
    expanded_cnt_ids: list[str] = field(default_factory=list)
    direct_cap_ids: list[str] = field(default_factory=list)
    expanded_cap_ids: list[str] = field(default_factory=list)
    direct_anchor_ids: set[str] = field(default_factory=set)

    requested_files: list[str] = field(default_factory=list)
    clean_files: list[str] = field(default_factory=list)
    fts_hit_ranks: dict[str, int] = field(default_factory=dict)
    has_explicit_query: bool = False
    any_matched: bool = False
    is_task_only_query: bool = False
    direct_cnt_origin: set[str] = field(default_factory=set)

    primary_cids: list[str] = field(default_factory=list)
    primary_cids_json: str = ""
    direct_ctr_ids: list[str] = field(default_factory=list)
    direct_pol_ids: list[str] = field(default_factory=list)
    domains: set[str] = field(default_factory=set)
    primary_comp_inv_ids: set[str] = field(default_factory=set)
    pol_cap_refs: dict[str, set[str]] = field(default_factory=dict)
    comp_domain_ids: set[str] = field(default_factory=set)
    entities_src: str = ""
    invariants_src: str = ""
    all_entities_src: str = ""

    def __post_init__(self) -> None:
        has_views = _has_active_entity_views(self.conn)
        self.entities_src = _active_entities_table(self.conn, _has_views=has_views)
        self.invariants_src = _active_invariants_table(self.conn, _has_views=has_views)
        self.all_entities_src = _active_all_entities_table(self.conn, _has_views=has_views)

    def fetch_active_entity(self, eid: str) -> tuple[Any, dict[str, Any]] | None:
        """Fetch one active entity row and hydrated JSON dict by exact ID."""
        row = self.cursor.execute(
            f"SELECT id, title, type, domain, file_path, data_json FROM {self.entities_src} WHERE id = ?;",
            (eid,),
        ).fetchone()
        return (row, _entity_data_from_row(row)) if row else None

    def add_reason(self, eid: str, reason: str) -> None:
        bucket = self.matched_reasons.setdefault(eid, [])
        if reason not in bucket and len(bucket) < 3:
            bucket.append(reason)

    def record_prov(self, eid: str, provenance: str, evidence: str = "") -> None:
        if not eid:
            return
        conf = provenance_to_confidence(provenance)
        new_score = (CONFIDENCE_RANK.get(conf, 0), EDGE_PROVENANCE_PRECEDENCE.get(provenance, 0))
        cur = self.provenance_tags.get(eid)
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
        self.provenance_tags[eid] = entry

    def resolve_entity_ref(self, raw_val: Any, source_fp: Any = None) -> str:
        val = str(raw_val or "").strip()
        if not val:
            return ""
        src_str = str(source_fp or "").strip() or None
        return str(self.resolve_spec_ref(val, src_str) or "").strip()

    def is_entity_active(self, eid: str) -> bool:
        """Return True iff ``eid`` is an active entity (and if an invariant, its parent spec is also active)."""
        return (
            self.cursor.execute(
                f"SELECT 1 FROM {self.all_entities_src} e WHERE e.id = ? LIMIT 1;",
                (eid,),
            ).fetchone()
            is not None
        )

    def expand_cap_to_components(
        self,
        cap_ids: list[str],
        member_reason: str,
        member_ids: list[str] | None = None,
    ) -> None:
        if not cap_ids:
            return
        cap_ids_json = orjson.dumps(cap_ids).decode("utf-8")
        cap_comp_rows = self.cursor.execute(
            f"""
            SELECT DISTINCT e.id, e.title, e.type, e.file_path, e.data_json
            FROM edges ed
            JOIN {self.entities_src} e ON e.id = ed.target_id
            WHERE ed.source_id IN (SELECT value FROM json_each(?)) AND ed.rel_type = 'implements'
              AND e.type IN ('tech/container', 'tech/component')
            ORDER BY CASE WHEN e.type = 'tech/container' THEN 0 ELSE 1 END, e.id
            LIMIT 4;
            """,
            (cap_ids_json,),
        ).fetchall()
        for row in cap_comp_rows:
            self.matched_components.setdefault(row["id"], _entity_data_from_row(row))
            if row["id"] not in self.direct_cnt_ids and row["id"] not in self.expanded_cnt_ids:
                self.expanded_cnt_ids.append(row["id"])
            if member_ids is not None and row["id"] not in member_ids:
                member_ids.append(row["id"])
            self.add_reason(row["id"], member_reason)
            self.record_prov(row["id"], "declared_spec", row["file_path"] or "")

    def ingest_entity(
        self,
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
            self.direct_anchor_ids.add(eid)
        if etype in ("tech/container", "tech/component"):
            self.matched_components[eid] = data
            if eid not in self.direct_cnt_ids:
                self.direct_cnt_ids.append(eid)
            self.add_reason(eid, reason)
        elif etype == "tech/contract":
            self.matched_contracts[eid] = data
            self.add_reason(eid, reason)
        elif etype == "product/capability":
            self.matched_capabilities[eid] = data
            if eid not in self.direct_cap_ids:
                self.direct_cap_ids.append(eid)
            self.add_reason(eid, reason)
            if expand_cap_components:
                self.expand_cap_to_components([eid], f"Implemented by matched capability {eid}")
        elif etype == "product/policy":
            self.matched_policies[eid] = data
            self.add_reason(eid, reason)
        elif etype == "invariant":
            self.matched_invariants[eid] = data
            if eid not in self.direct_inv_ids:
                self.direct_inv_ids.append(eid)
            self.add_reason(eid, reason)
        elif etype in ("product/domain", "design/system"):
            if etype == "product/domain":
                self.domains.add(eid)
            member_reason = (
                f"Member of matched domain {eid}"
                if etype == "product/domain"
                else f"Styled by matched design system {eid}"
            )
            if etype == "product/domain":
                member_raw = self.cursor.execute(
                    f"""
                    SELECT DISTINCT e.id, e.title, e.type, e.file_path, e.data_json
                    FROM {self.entities_src} e
                    WHERE e.id IN (SELECT source_id FROM edges WHERE target_id = ? AND rel_type = 'realizes')
                       OR (e.domain = ? AND e.type IN ('tech/container', 'tech/component', 'product/capability'))
                    ORDER BY e.id;
                    """,
                    (eid, eid),
                ).fetchall()
            else:
                member_raw = self.cursor.execute(
                    f"""
                    SELECT e.id, e.title, e.type, e.file_path, e.data_json FROM edges ed
                    JOIN {self.entities_src} e ON e.id = ed.target_id
                    WHERE ed.source_id = ? AND ed.rel_type = 'styles_container'
                    ORDER BY e.id;
                    """,
                    (eid,),
                ).fetchall()
            member_rows = sorted(
                member_raw,
                key=lambda r: (0 if r["id"] in ranks else 1, ranks.get(r["id"], 999), r["id"]),
            )
            member_ids: list[str] = []
            dom_cap_ids: list[str] = []
            for row in member_rows:
                m_data = _entity_data_from_row(row)
                if row["type"] in ("tech/container", "tech/component"):
                    self.matched_components.setdefault(row["id"], m_data)
                    if row["id"] not in self.direct_cnt_ids and row["id"] not in self.expanded_cnt_ids:
                        self.expanded_cnt_ids.append(row["id"])
                elif row["type"] == "product/capability":
                    self.matched_capabilities.setdefault(row["id"], m_data)
                    if row["id"] not in self.direct_cap_ids and row["id"] not in self.expanded_cap_ids:
                        self.expanded_cap_ids.append(row["id"])
                    dom_cap_ids.append(row["id"])
                else:
                    continue
                member_ids.append(row["id"])
                self.add_reason(row["id"], member_reason)
            if etype == "product/domain" and dom_cap_ids:
                self.expand_cap_to_components(dom_cap_ids, member_reason, member_ids)
            expanded = f"; expanded to {', '.join(member_ids)}" if member_ids else ""
            self.add_reason(eid, f"{reason}{expanded}")
        elif etype in SECONDARY_TASK_SLICE_ENTITY_TYPES:
            member_reason = (
                f"Serves FTS-matched persona {eid}"
                if etype == "product/persona"
                else f"Delivers FTS-matched design entity {eid}"
            )
            sec_rows = sorted(
                self.cursor.execute(
                    f"""
                    SELECT DISTINCT e.id, e.title, e.type, e.file_path, e.data_json
                    FROM {self.all_entities_src} e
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
                m_data = _entity_data_from_row(row, skip_empty_path=True)
                if row["type"] in ("tech/container", "tech/component"):
                    self.matched_components.setdefault(row["id"], m_data)
                    if row["id"] not in self.direct_cnt_ids and row["id"] not in self.expanded_cnt_ids:
                        self.expanded_cnt_ids.append(row["id"])
                elif row["type"] == "product/capability":
                    self.matched_capabilities.setdefault(row["id"], m_data)
                    if row["id"] not in self.direct_cap_ids and row["id"] not in self.expanded_cap_ids:
                        self.expanded_cap_ids.append(row["id"])
                    sec_cap_ids.append(row["id"])
                elif row["type"] == "invariant":
                    self.matched_invariants.setdefault(row["id"], m_data)
                else:
                    continue
                member_ids.append(row["id"])
                self.add_reason(row["id"], member_reason)

            if sec_cap_ids and not any(r["type"] in ("tech/container", "tech/component") for r in sec_rows):
                self.expand_cap_to_components(sec_cap_ids, member_reason, member_ids)
            expanded = f"; expanded to {', '.join(member_ids)}" if member_ids else ""
            self.add_reason(eid, f"{reason}{expanded}")


def _resolve_component_seeds(state: _SliceBuildState, component: str | None) -> None:
    """Stage 1: Resolve explicit component, container, or entity query parameter."""
    c_clean = (component or "").strip().upper()
    if not c_clean:
        return
    cursor = state.cursor
    escaped_c = escape_sql_like(c_clean)
    ph_types = ",".join("?" for _ in TASK_SLICE_ENTITY_TYPES)
    comp_rows = cursor.execute(
        f"""
        SELECT id, title, type, domain, file_path, data_json
        FROM {state.entities_src}
        WHERE type IN ('tech/container', 'tech/component') AND UPPER(id) = ?
        ORDER BY id ASC;
        """,
        (c_clean,),
    ).fetchall()
    if not comp_rows:
        comp_rows = cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json
            FROM {state.all_entities_src} e
            WHERE e.type IN ({ph_types}) AND UPPER(e.id) = ?
            ORDER BY e.id ASC;
            """,
            (*TASK_SLICE_ENTITY_TYPES, c_clean),
        ).fetchall()
    if not comp_rows:
        comp_rows = cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json
            FROM {state.entities_src}
            WHERE type IN ('tech/container', 'tech/component')
              AND UPPER(id) LIKE '%' || ? || '%' ESCAPE '\\'
            ORDER BY length(id) ASC, id ASC;
            """,
            (escaped_c,),
        ).fetchall()
    if not comp_rows:
        comp_rows = cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json
            FROM {state.all_entities_src} e
            WHERE e.type IN ({ph_types})
              AND UPPER(e.id) LIKE '%' || ? || '%' ESCAPE '\\'
            ORDER BY length(e.id) ASC, e.id ASC;
            """,
            (*TASK_SLICE_ENTITY_TYPES, escaped_c),
        ).fetchall()
    for row in comp_rows:
        cid = row["id"]
        state.ingest_entity(
            cid,
            row["type"],
            _entity_data_from_row(row),
            f"Explicit component parameter '{component}'",
            expand_cap_components=True,
        )
        state.record_prov(cid, "declared_spec", str(row["file_path"] or cid))


def _resolve_file_seeds(state: _SliceBuildState, files: list[str] | str | None) -> None:
    """Stage 2: Expand file/glob inputs and match owning code, test, contract, spec, or token-manifest entities."""
    raw_files = [files] if isinstance(files, str) else (files or [])
    seen_clean_files: set[str] = set()
    resolved_root = state.index.root.resolve()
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
                norm_pat, escaped_pat = normalize_repo_rel_path(sub_clean)
                if escaped_pat or not norm_pat:
                    norm_pat = re.sub(r"/+", "/", sub_clean.replace("\\", "/"))
                    while norm_pat.startswith("./"):
                        norm_pat = norm_pat[2:]
                if norm_pat not in state.requested_files:
                    state.requested_files.append(norm_pat)
                for expanded in _expand_context_file_pattern(state.index.root, state.conn, norm_pat):
                    if expanded not in seen_clean_files:
                        seen_clean_files.add(expanded)
                        state.clean_files.append(expanded)
                continue
            norm_f, escaped_root = normalize_repo_rel_path(
                sub_clean,
                repo_root=resolved_root,
                reject_escaping_symlinks=True,
                preserve_contained_symlinks=True,
            )
            if norm_f not in state.requested_files:
                state.requested_files.append(norm_f)
            if not escaped_root and norm_f not in seen_clean_files:
                seen_clean_files.add(norm_f)
                state.clean_files.append(norm_f)

    cursor = state.cursor
    for fpath in state.clean_files:
        matches = resolve_symbol_or_path_in_db(state.conn, fpath)
        primary_file_matches = [
            m
            for m in matches
            if m["type"] in ("tech/container", "tech/component", "invariant", "tech/contract")
            and state.is_entity_active(str(m["entity_id"]))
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
                state.ingest_entity(eid, etype, data, file_reason)
                mk = str(m.get("kind") or "")
                m_prov = (
                    "inferred_ownership"
                    if mk == "inferred_path"
                    else ("ast_symbol" if mk == "test_binding" else "declared_spec")
                )
                state.record_prov(eid, m_prov, fpath)
            continue

        if not matches:
            spec_rows = list(
                cursor.execute(
                    f"SELECT id, title, type, file_path, data_json FROM {state.entities_src} WHERE file_path = ? AND type != 'invariant';",
                    (fpath,),
                ).fetchall()
            )
            if not spec_rows and fpath.endswith(".json"):
                norm_fpath = _normalize_rel_path(fpath).lstrip("/")
                try:
                    eidos_rel_prefix = state.index.eidos_dir.resolve().relative_to(resolved_root).as_posix().strip("/")
                except ValueError:
                    eidos_rel_prefix = "eidos"
                for ds_row in cursor.execute(
                    f"SELECT id, title, type, file_path, data_json FROM {state.entities_src} WHERE type = 'design/system';"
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
            if not state.is_entity_active(str(eid)):
                continue
            etype = m["type"]
            data = m["data"]
            data["id"] = eid
            data["title"] = m["title"]
            if m.get("file_path"):
                data.setdefault("file_path", m["file_path"])
            state.ingest_entity(eid, etype, data, f"Specification file match on '{fpath}'", expand_cap_components=True)
            state.record_prov(eid, "declared_spec", fpath)


def _resolve_task_seeds(state: _SliceBuildState, component: str | None, task: str | None) -> None:
    """Stage 3: Resolve task prompt via hybrid FTS5/semantic retrieval and AST symbol/path/reference hits."""
    if not (task and task.strip()):
        return
    fts_eidos_dir = getattr(state.index, "eidos_dir", None)
    raw_matches = execute_fts_query(
        state.conn,
        text=task,
        limit=12,
        include_types=TASK_SLICE_ENTITY_TYPES,
        use_semantic=state.use_semantic,
        eidos_dir=fts_eidos_dir,
        query_embedding=state.query_embedding,
        allow_refresh=state.allow_cache_writes,
        active_only=True,
    )
    raw_primary_hits = [m for m in raw_matches if m["type"] in PRIMARY_TASK_SLICE_ENTITY_TYPES][:8]
    if len(raw_primary_hits) < 8 and len(raw_matches) >= 12:
        seen_primary = {m["id"] for m in raw_primary_hits}
        for m in execute_fts_query(
            state.conn,
            text=task,
            limit=8,
            include_types=PRIMARY_TASK_SLICE_ENTITY_TYPES,
            use_semantic=state.use_semantic,
            eidos_dir=fts_eidos_dir,
            query_embedding=state.query_embedding,
            allow_refresh=state.allow_cache_writes,
            active_only=True,
        ):
            if m["id"] not in seen_primary:
                raw_primary_hits.append(m)
                seen_primary.add(m["id"])
                if len(raw_primary_hits) >= 8:
                    break

    explicit_task_ids = {m.upper() for m in _ENTITY_ID_TOKEN_RE.findall(task.upper())}
    explicit_id_hits = [m for m in raw_primary_hits if str(m["id"]).upper() in explicit_task_ids]
    non_explicit_hits = [m for m in raw_primary_hits if str(m["id"]).upper() not in explicit_task_ids]
    anchor_fts_hits = non_explicit_hits[:1]
    tail_fts_hits = non_explicit_hits[1:]
    protected_ids = {m["id"] for m in explicit_id_hits} | {m["id"] for m in anchor_fts_hits}

    is_task_only_for_refs = (
        not state.requested_files and not state.clean_files and not (component and component.strip())
    )
    sym_resolved_hits = _resolve_task_symbol_path_and_ref_hits(
        state.cursor,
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
            state.add_reason(sym_cid, sym_reason)
            state.record_prov(sym_cid, sym_prov, f"task:{task.strip()[:40]}")
            seen_ordered_ids.add(sym_cid)
        else:
            sym_hit = _fetch_task_entity_hit(
                state.cursor,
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
    state.fts_hit_ranks = {m["id"]: idx for idx, m in enumerate(fts_matches)}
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

        state.ingest_entity(eid, etype, data, reason, state.fts_hit_ranks)
        state.record_prov(eid, str(m.get("provenance") or "fts_bm25"), f"task:{task.strip()[:40]}")


def _expand_direct_invariant_owners_and_parents(
    state: _SliceBuildState,
    component: str | None,
    task: str | None,
) -> None:
    """Stages 3b, 4, and 4b: Pull owners of direct invariants, seed unfiltered overview, and interleave parent containers."""
    cursor = state.cursor
    direct_inv_caps: list[tuple[str, str]] = []
    for iid in state.direct_inv_ids:
        inv_data = state.matched_invariants[iid]
        parent_cap = inv_data.get("capability_id")
        if parent_cap:
            if parent_cap not in state.matched_capabilities and (fetched := state.fetch_active_entity(parent_cap)):
                state.matched_capabilities[fetched[0]["id"]] = fetched[1]
            if parent_cap in state.matched_capabilities:
                if parent_cap not in state.direct_cap_ids:
                    state.direct_cap_ids.append(parent_cap)
                state.add_reason(parent_cap, f"Owning capability of matched invariant {iid}")
                direct_inv_caps.append((parent_cap, iid))
        parent_pol = inv_data.get("policy_id")
        if (
            parent_pol
            and parent_pol not in state.matched_policies
            and (fetched := state.fetch_active_entity(parent_pol))
        ):
            state.matched_policies[fetched[0]["id"]] = fetched[1]
            state.add_reason(fetched[0]["id"], f"Owning policy of matched invariant {iid}")
        inv_fp = inv_data.get("file_path")
        for parent_comp_key in ("component_id", "container_id"):
            parent_comp = state.resolve_entity_ref(inv_data.get(parent_comp_key), inv_fp)
            if (
                parent_comp
                and parent_comp not in state.matched_components
                and (fetched := state.fetch_active_entity(parent_comp))
            ):
                rid = fetched[0]["id"]
                state.matched_components[rid] = fetched[1]
                if rid not in state.direct_cnt_ids:
                    state.direct_cnt_ids.append(rid)
                state.add_reason(rid, f"Owning component/container of matched invariant {iid}")
        parent_uic = inv_data.get("design_component_id") or (
            inv_data.get("source_id") if inv_data.get("source_doc_type") == "design/ui-component" else None
        )
        if parent_uic and (fetched := state.fetch_active_entity(parent_uic)):
            row, u_data = fetched
            state.ingest_entity(row["id"], row["type"], u_data, f"Owning UI component of matched invariant {iid}")

    if direct_inv_caps and not state.matched_components:
        seen_inv_caps: set[str] = set()
        for parent_cap, iid in direct_inv_caps:
            if parent_cap in seen_inv_caps:
                continue
            seen_inv_caps.add(parent_cap)
            state.expand_cap_to_components(
                [parent_cap],
                f"Implements owning capability {parent_cap} of matched invariant {iid}",
            )

    state.has_explicit_query = bool(
        state.requested_files or state.clean_files or component is not None or task is not None
    )
    state.any_matched = bool(
        state.matched_components
        or state.matched_capabilities
        or state.matched_contracts
        or state.matched_invariants
        or state.matched_policies
    )

    if not state.any_matched and not state.has_explicit_query:
        cursor.execute(
            f"SELECT id, title, type, domain, file_path, data_json FROM {state.entities_src} WHERE type IN ('tech/container', 'tech/component');"
        )
        for row in cursor.fetchall():
            state.matched_components[row["id"]] = _entity_data_from_row(row)

    state.is_task_only_query = (
        bool(task and task.strip())
        and not state.requested_files
        and not state.clean_files
        and not (component and component.strip())
    )
    prioritized_direct_cnt_ids: list[str] = []
    inferred_parent_cnt_ids: list[str] = []
    state.direct_cnt_origin = set(state.direct_cnt_ids)
    for cid in list(state.direct_cnt_ids):
        if cid not in prioritized_direct_cnt_ids:
            prioritized_direct_cnt_ids.append(cid)
        c_data = state.matched_components.get(cid) or {}
        parent_cnt = state.resolve_entity_ref(c_data.get("container"), c_data.get("file_path"))
        if parent_cnt:
            if c_data.get("container") != parent_cnt:
                c_data["container"] = parent_cnt
            if parent_cnt not in state.matched_components and (fetched := state.fetch_active_entity(parent_cnt)):
                state.matched_components[fetched[0]["id"]] = fetched[1]
            if parent_cnt in state.matched_components:
                state.add_reason(parent_cnt, f"Owning container of {cid}")
                state.record_prov(parent_cnt, "declared_spec", f"{cid}:container")
                if state.is_task_only_query and parent_cnt not in state.direct_cnt_origin:
                    if parent_cnt not in inferred_parent_cnt_ids:
                        inferred_parent_cnt_ids.append(parent_cnt)
                elif parent_cnt not in prioritized_direct_cnt_ids:
                    prioritized_direct_cnt_ids.append(parent_cnt)
    if state.is_task_only_query and inferred_parent_cnt_ids:
        state.direct_cnt_ids = prioritized_direct_cnt_ids + [
            pid for pid in inferred_parent_cnt_ids if pid not in prioritized_direct_cnt_ids
        ]
    else:
        state.direct_cnt_ids = prioritized_direct_cnt_ids

    for cid, c_data in list(state.matched_components.items()):
        parent_cnt = state.resolve_entity_ref(c_data.get("container"), c_data.get("file_path"))
        if parent_cnt:
            if c_data.get("container") != parent_cnt:
                c_data["container"] = parent_cnt
            if parent_cnt not in state.matched_components and (fetched := state.fetch_active_entity(parent_cnt)):
                rid = fetched[0]["id"]
                state.matched_components[rid] = fetched[1]
                if rid not in state.direct_cnt_ids and rid not in state.expanded_cnt_ids:
                    state.expanded_cnt_ids.append(rid)
                state.add_reason(rid, f"Owning container of {cid}")
                state.record_prov(rid, "declared_spec", f"{cid}:container")
