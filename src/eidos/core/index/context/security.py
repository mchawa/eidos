"""Security scope target expansion, boundary matching, context attachment, and auditor envelope slicing (CMP-TIERED-CONTEXT-COMPRESSOR).

Strictly acyclic leaf module under ``eidos.core.index.context``: never imports
``context/__init__.py``, ``context/resolve.py``, ``context/expand.py``,
``context/rank.py``, ``context/models.py``, or ``context/render.py``.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import (
    _expand_context_file_pattern,
    _has_glob_magic,
    _has_wildcard_glob,
    _resolve_token_manifest_design_systems,
    split_brace_aware_csv,
)
from eidos.core.index.graph.fts_query import TASK_SLICE_ENTITY_TYPES, execute_fts_query
from eidos.core.index.graph.storage import (
    INACTIVE_ENTITY_STATUSES,
    build_spec_path_resolver,
    escape_sql_like,
    has_active_entity_views,
    parse_json_dict,
)
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.workspace.project import _safe_resolve_or_none, normalize_repo_rel_path

_INACTIVE_STATUS_SQL = ", ".join(f"'{s}'" for s in INACTIVE_ENTITY_STATUSES)
_ACTIVE_ENTITY_SQL = f"LOWER(TRIM(COALESCE(status, 'active'))) NOT IN ({_INACTIVE_STATUS_SQL})"

_SECURITY_TARGET_ENTITY_TYPES: frozenset[str] = frozenset(
    {
        "product/system",
        "tech/architecture",
        "product/domain",
        "product/capability",
        "tech/container",
        "tech/component",
        "tech/contract",
        "design/system",
        "design/ui-component",
        "design/screen",
        "design/client",
        "design/flow",
    }
)
_ENVELOPE_FILE_ENTITY_TYPES_SQL = ", ".join(f"'{t}'" for t in sorted(_SECURITY_TARGET_ENTITY_TYPES | {"tech/security"}))
_ENVELOPE_COMP_ENTITY_TYPES_SQL = ", ".join(
    f"'{t}'" for t in sorted(_SECURITY_TARGET_ENTITY_TYPES | {"tech/security", "invariant"})
)


def _active_tables(conn: sqlite3.Connection) -> tuple[str, str]:
    """Return SQL table/subquery expressions for active entities and active invariants."""
    if has_active_entity_views(conn):
        return "active_entities", "active_invariants"
    ent_tbl = f"(SELECT * FROM entities WHERE {_ACTIVE_ENTITY_SQL})"
    inv_tbl = (
        f"(SELECT * FROM entities e WHERE e.type = 'invariant' "
        f"AND LOWER(TRIM(COALESCE(e.status, 'active'))) NOT IN ({_INACTIVE_STATUS_SQL}) "
        "AND NOT EXISTS (SELECT 1 FROM entities _p WHERE _p.type != 'invariant' AND ("
        "(json_valid(e.data_json) AND _p.id = json_extract(e.data_json, '$.source_id')) "
        "OR (e.file_path != '' AND _p.file_path = e.file_path)"
        f") AND LOWER(TRIM(COALESCE(_p.status, 'active'))) IN ({_INACTIVE_STATUS_SQL})))"
    )
    return ent_tbl, inv_tbl


def _as_dict_list(raw: Any) -> list[dict[str, Any]]:
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _as_str_list(raw: Any) -> list[str]:
    return (
        [str(item).strip() for item in raw if isinstance(item, str) and item.strip()] if isinstance(raw, list) else []
    )


def _normalize_operating_envelope(raw: Any) -> dict[str, Any]:
    """Normalize operating_envelope frontmatter into the canonical JSON/Markdown dict shape."""
    if not isinstance(raw, dict):
        return {"deployment_model": [], "privilege_model": ""}
    out: dict[str, Any] = {
        "deployment_model": _as_str_list(raw.get("deployment_model")),
        "privilege_model": str(raw.get("privilege_model") or "").strip(),
    }
    if isinstance(raw.get("multi_tenant"), bool):
        out["multi_tenant"] = raw["multi_tenant"]
    net = str(raw.get("network_exposure") or "").strip()
    if net:
        out["network_exposure"] = net
    return out


def _resolve_target_ref(
    raw_ref: str,
    sec_fp: str | None,
    resolve_ref: Callable[[Any, str | None], str] | None,
) -> str:
    val = str(raw_ref or "").strip()
    if not val:
        return ""
    if resolve_ref is not None:
        resolved = str(resolve_ref(val, sec_fp) or "").strip()
        if resolved:
            return resolved
    return val


def _load_security_spec(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Fetch the active singleton ``tech/security`` specification from SQLite, or ``None`` if absent."""
    ent_tbl, _ = _active_tables(conn)
    row = conn.execute(
        f"SELECT id, type, title, status, file_path, data_json FROM {ent_tbl} "
        "WHERE type = 'tech/security' ORDER BY id ASC LIMIT 1;"
    ).fetchone()
    if row is None:
        return None
    data = parse_json_dict(row["data_json"])
    data["id"] = str(row["id"] or data.get("id") or "")
    data["type"] = str(row["type"] or "tech/security")
    data["title"] = str(row["title"] or data.get("title") or data["id"])
    data["status"] = str(data.get("status") or row["status"] or "active").strip()
    data["file_path"] = str(row["file_path"] or data.get("file_path") or "")
    return data


def _project_boundary(
    tb: dict[str, Any],
    *,
    sec_fp: str | None,
    resolve_ref: Callable[[Any, str | None], str] | None,
    matched_targets: list[str],
) -> dict[str, Any]:
    raw_targets = _as_str_list(tb.get("targets"))
    resolved_targets = list(dict.fromkeys(t for r in raw_targets if (t := _resolve_target_ref(r, sec_fp, resolve_ref))))
    raw_policies = _as_str_list(tb.get("policies"))
    resolved_policies = list(
        dict.fromkeys(p for r in raw_policies if (p := _resolve_target_ref(r, sec_fp, resolve_ref)))
    )
    raw_invs = list(dict.fromkeys(_as_str_list(tb.get("invariants"))))
    return {
        "id": str(tb.get("id") or "").strip(),
        "title": str(tb.get("title") or "").strip(),
        "untrusted_inputs": _as_str_list(tb.get("untrusted_inputs")),
        "targets": resolved_targets,
        "matched_targets": matched_targets,
        "controls": str(tb.get("controls") or "").strip(),
        "policies": resolved_policies,
        "invariants": raw_invs,
    }


def _project_trusted(
    tr: dict[str, Any],
    *,
    sec_fp: str | None,
    resolve_ref: Callable[[Any, str | None], str] | None,
) -> dict[str, Any]:
    raw_scope = _as_str_list(tr.get("scope"))
    resolved_scope = list(dict.fromkeys(s for r in raw_scope if (s := _resolve_target_ref(r, sec_fp, resolve_ref))))
    return {
        "id": str(tr.get("id") or "").strip(),
        "subject": str(tr.get("subject") or "").strip(),
        "precondition": str(tr.get("precondition") or "").strip(),
        "scope": resolved_scope,
    }


def _project_out_of_scope_full(raw_oos: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw_oos:
        entry: dict[str, Any] = {
            "id": str(item.get("id") or "").strip(),
            "threat": str(item.get("threat") or "").strip(),
            "reason": str(item.get("reason") or "").strip(),
        }
        deleg = str(item.get("delegated_to") or "").strip()
        if deleg:
            entry["delegated_to"] = deleg
        out.append(entry)
    return out


def _project_out_of_scope_for_tier(raw_oos: list[dict[str, Any]], *, tier: str) -> list[dict[str, Any]]:
    if tier == "deep":
        return _project_out_of_scope_full(raw_oos)
    return [
        {
            "id": str(item.get("id") or "").strip(),
            "threat": str(item.get("threat") or "").strip(),
        }
        for item in raw_oos
    ]


def _query_edge_neighbors(
    conn: sqlite3.Connection,
    ent_tbl: str,
    ids: set[str],
    *,
    rel_types: tuple[str, ...],
    direction: str,
    target_types: tuple[str, ...],
) -> set[str]:
    """Query active neighbor entity IDs across ``edges`` via ``json_each`` without SQLite variable limits."""
    if not ids:
        return set()
    ids_json = orjson.dumps(sorted(ids)).decode("utf-8")
    rel_sql = ", ".join(f"'{r}'" for r in rel_types)
    type_sql = ", ".join(f"'{t}'" for t in target_types)
    if direction == "out":
        sql = (
            f"SELECT DISTINCT e.id FROM edges ed JOIN {ent_tbl} e ON e.id = ed.target_id "
            f"WHERE ed.source_id IN (SELECT value FROM json_each(?)) "
            f"AND ed.rel_type IN ({rel_sql}) AND e.type IN ({type_sql});"
        )
    else:
        sql = (
            f"SELECT DISTINCT e.id FROM edges ed JOIN {ent_tbl} e ON e.id = ed.source_id "
            f"WHERE ed.target_id IN (SELECT value FROM json_each(?)) "
            f"AND ed.rel_type IN ({rel_sql}) AND e.type IN ({type_sql});"
        )
    return {str(row[0]) for row in conn.execute(sql, (ids_json,)).fetchall() if row[0]}


def _expand_ds_extends_ancestors(conn: sqlite3.Connection, ent_tbl: str, initial_ds: set[str]) -> set[str]:
    """Iteratively follow ``(DS, parent_DS, 'extends')`` chains without cycles."""
    visited = set(initial_ds)
    frontier = set(initial_ds)
    while frontier:
        parents = _query_edge_neighbors(
            conn,
            ent_tbl,
            frontier,
            rel_types=("extends",),
            direction="out",
            target_types=("design/system",),
        )
        new_nodes = parents - visited
        visited |= new_nodes
        frontier = new_nodes
    return visited


def expand_security_scope_targets(
    conn: sqlite3.Connection,
    seed_entity_ids: Iterable[str],
) -> set[str]:
    """Expand seed entity IDs upward across all 12 ``security_target_ref`` prefixes without downward fan-out.

    Expansion rules:
    - ``UIC-*`` / ``SCR-*`` / ``FLOW-*`` / ``CLT-*`` / ``DS-*`` -> owning ``DS-*`` / ``CLT-*`` / ``CNT-*`` (and ``CAP-*``)
    - ``CMP-*`` -> owning ``CNT-*``, ``DOM-*``, implementing ``CAP-*``, and parent ``CNT-*``'s provided/consumed ``CTR-*``
    - Directly seeded ``CTR-*`` -> owning/providing ``CNT-*`` and referencing ``CAP-*``
    - ``CNT-*`` -> ``DOM-*``, provided/consumed ``CTR-*``, and referencing ``CAP-*``
    - ``CAP-*`` -> owning ``DOM-*``
    - Active root ``SYS-*`` and ``ARCH-*`` are added whenever ``seed_entity_ids`` is non-empty.
    """
    raw_seeds = [str(s).strip() for s in seed_entity_ids if s is not None and str(s).strip()]
    if not raw_seeds:
        return set()

    ent_tbl, _ = _active_tables(conn)
    resolve_ref = build_spec_path_resolver(conn)
    seeds: set[str] = set()
    for raw in raw_seeds:
        resolved = str(resolve_ref(raw, None) or raw).strip()
        if resolved:
            seeds.add(resolved)
    if not seeds:
        return set()

    expanded: set[str] = set(seeds)

    def _classify_active(ids: set[str]) -> dict[str, tuple[str, str, str, dict[str, Any]]]:
        if not ids:
            return {}
        ids_json = orjson.dumps(sorted(ids)).decode("utf-8")
        out: dict[str, tuple[str, str, str, dict[str, Any]]] = {}
        for row in conn.execute(
            f"SELECT id, type, domain, file_path, data_json FROM {ent_tbl} "
            "WHERE id IN (SELECT value FROM json_each(?));",
            (ids_json,),
        ).fetchall():
            out[str(row["id"])] = (
                str(row["type"] or ""),
                str(row["domain"] or ""),
                str(row["file_path"] or ""),
                parse_json_dict(row["data_json"]),
            )
        return out

    seed_meta = _classify_active(seeds)
    scr_ids = {eid for eid, (et, *_) in seed_meta.items() if et == "design/screen"}
    flow_ids = {eid for eid, (et, *_) in seed_meta.items() if et == "design/flow"}
    uic_ids = {eid for eid, (et, *_) in seed_meta.items() if et == "design/ui-component"}
    clt_ids = {eid for eid, (et, *_) in seed_meta.items() if et == "design/client"}
    ds_full_ids = {eid for eid, (et, *_) in seed_meta.items() if et == "design/system"}
    ds_ancestor_only: set[str] = set()

    # 1. Design layer upward expansion (avoiding sideways CLT -> DS -> unrelated CLT fan-out).
    if scr_ids:
        scr_clts = _query_edge_neighbors(
            conn, ent_tbl, scr_ids, rel_types=("has_screen",), direction="in", target_types=("design/client",)
        )
        scr_flows = _query_edge_neighbors(
            conn, ent_tbl, scr_ids, rel_types=("uses_screen",), direction="in", target_types=("design/flow",)
        )
        scr_caps = _query_edge_neighbors(
            conn, ent_tbl, scr_ids, rel_types=("delivered_by",), direction="in", target_types=("product/capability",)
        )
        clt_ids |= scr_clts
        flow_ids |= scr_flows
        expanded |= scr_clts | scr_flows | scr_caps

    if flow_ids:
        flow_clts = _query_edge_neighbors(
            conn, ent_tbl, flow_ids, rel_types=("has_flow",), direction="in", target_types=("design/client",)
        )
        flow_caps = _query_edge_neighbors(
            conn, ent_tbl, flow_ids, rel_types=("delivered_by",), direction="in", target_types=("product/capability",)
        )
        clt_ids |= flow_clts
        expanded |= flow_clts | flow_caps

    if uic_ids:
        uic_ds = _query_edge_neighbors(
            conn, ent_tbl, uic_ids, rel_types=("styled_by",), direction="out", target_types=("design/system",)
        )
        uic_caps = _query_edge_neighbors(
            conn, ent_tbl, uic_ids, rel_types=("delivered_by",), direction="in", target_types=("product/capability",)
        )
        ds_full_ids |= uic_ds
        expanded |= uic_ds | uic_caps

    if ds_full_ids:
        ds_full_ids = _expand_ds_extends_ancestors(conn, ent_tbl, ds_full_ids)
        expanded |= ds_full_ids
        ds_cnts = _query_edge_neighbors(
            conn,
            ent_tbl,
            ds_full_ids,
            rel_types=("styles_container",),
            direction="out",
            target_types=("tech/container",),
        ) | _query_edge_neighbors(
            conn, ent_tbl, ds_full_ids, rel_types=("styled_by",), direction="in", target_types=("tech/container",)
        )
        ds_clts = _query_edge_neighbors(
            conn, ent_tbl, ds_full_ids, rel_types=("styled_by",), direction="in", target_types=("design/client",)
        )
        ds_caps = _query_edge_neighbors(
            conn,
            ent_tbl,
            ds_full_ids,
            rel_types=("delivered_by",),
            direction="in",
            target_types=("product/capability",),
        )
        clt_ids |= ds_clts
        expanded |= ds_cnts | ds_clts | ds_caps

    if clt_ids:
        clt_cnts = _query_edge_neighbors(
            conn, ent_tbl, clt_ids, rel_types=("implemented_by",), direction="out", target_types=("tech/container",)
        )
        clt_ds = _query_edge_neighbors(
            conn, ent_tbl, clt_ids, rel_types=("styled_by",), direction="out", target_types=("design/system",)
        )
        clt_caps = _query_edge_neighbors(
            conn, ent_tbl, clt_ids, rel_types=("delivered_by",), direction="in", target_types=("product/capability",)
        )
        ds_ancestor_only |= clt_ds
        expanded |= clt_cnts | clt_ds | clt_caps

    if ds_ancestor_only:
        expanded |= _expand_ds_extends_ancestors(conn, ent_tbl, ds_ancestor_only)

    # 2. Architecture & product upward expansion.
    active_meta = _classify_active(expanded)
    cmp_ids = {eid for eid, (et, *_) in active_meta.items() if et == "tech/component"}
    seeded_ctr_ids = {eid for eid in seeds if active_meta.get(eid, ("",))[0] == "tech/contract"}
    cnt_ids = {eid for eid, (et, *_) in active_meta.items() if et == "tech/container"}
    cap_ids = {eid for eid, (et, *_) in active_meta.items() if et == "product/capability"}

    def _add_active_ref(raw_val: Any, src_fp: str, expected_type: str, bucket: set[str]) -> None:
        ref = _resolve_target_ref(str(raw_val or ""), src_fp or None, resolve_ref)
        if not ref or ref in expanded:
            if ref and ref in active_meta and active_meta[ref][0] == expected_type:
                bucket.add(ref)
            return
        row = conn.execute(
            f"SELECT id FROM {ent_tbl} WHERE id = ? AND type = ? LIMIT 1;",
            (ref, expected_type),
        ).fetchone()
        if row and row[0]:
            rid = str(row[0])
            expanded.add(rid)
            bucket.add(rid)

    if cmp_ids:
        cmp_cnts = _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("part_of",), direction="out", target_types=("tech/container",)
        ) | _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("contains_component",), direction="in", target_types=("tech/container",)
        )
        cmp_doms = _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("realizes",), direction="out", target_types=("product/domain",)
        )
        cmp_caps = _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("implements",), direction="in", target_types=("product/capability",)
        ) | _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("implemented_by",), direction="out", target_types=("product/capability",)
        )
        cmp_ctrs = _query_edge_neighbors(
            conn, ent_tbl, cmp_ids, rel_types=("provides", "consumes"), direction="out", target_types=("tech/contract",)
        )
        cnt_ids |= cmp_cnts
        cap_ids |= cmp_caps
        expanded |= cmp_cnts | cmp_doms | cmp_caps | cmp_ctrs
        for cid in cmp_ids:
            _, dom_col, fp, fm = active_meta[cid]
            if fm.get("container"):
                _add_active_ref(fm.get("container"), fp, "tech/container", cnt_ids)
            if dom_col or fm.get("domain"):
                _add_active_ref(dom_col or fm.get("domain"), fp, "product/domain", set())

    if seeded_ctr_ids:
        ctr_cnts = _query_edge_neighbors(
            conn, ent_tbl, seeded_ctr_ids, rel_types=("owned_by",), direction="out", target_types=("tech/container",)
        ) | _query_edge_neighbors(
            conn, ent_tbl, seeded_ctr_ids, rel_types=("provides",), direction="in", target_types=("tech/container",)
        )
        ctr_caps = _query_edge_neighbors(
            conn,
            ent_tbl,
            seeded_ctr_ids,
            rel_types=("implements",),
            direction="in",
            target_types=("product/capability",),
        )
        cnt_ids |= ctr_cnts
        cap_ids |= ctr_caps
        expanded |= ctr_cnts | ctr_caps
        for ctr_id in seeded_ctr_ids:
            _, _, fp, fm = active_meta[ctr_id]
            if fm.get("container"):
                _add_active_ref(fm.get("container"), fp, "tech/container", cnt_ids)

    if cnt_ids:
        cnt_meta = _classify_active(cnt_ids)
        cnt_doms = _query_edge_neighbors(
            conn, ent_tbl, cnt_ids, rel_types=("realizes",), direction="out", target_types=("product/domain",)
        )
        cnt_ctrs = _query_edge_neighbors(
            conn, ent_tbl, cnt_ids, rel_types=("provides", "consumes"), direction="out", target_types=("tech/contract",)
        ) | _query_edge_neighbors(
            conn, ent_tbl, cnt_ids, rel_types=("owned_by",), direction="in", target_types=("tech/contract",)
        )
        cnt_caps = _query_edge_neighbors(
            conn, ent_tbl, cnt_ids, rel_types=("implements",), direction="in", target_types=("product/capability",)
        ) | _query_edge_neighbors(
            conn, ent_tbl, cnt_ids, rel_types=("implemented_by",), direction="out", target_types=("product/capability",)
        )
        cap_ids |= cnt_caps
        expanded |= cnt_doms | cnt_ctrs | cnt_caps
        for cnt_id, (_, dom_col, fp, fm) in cnt_meta.items():
            _ = cnt_id
            if dom_col or fm.get("domain"):
                _add_active_ref(dom_col or fm.get("domain"), fp, "product/domain", set())

    if cap_ids:
        cap_meta = _classify_active(cap_ids)
        cap_doms = _query_edge_neighbors(
            conn, ent_tbl, cap_ids, rel_types=("realizes",), direction="out", target_types=("product/domain",)
        )
        expanded |= cap_doms
        for _, (_, dom_col, fp, fm) in cap_meta.items():
            if dom_col or fm.get("domain"):
                _add_active_ref(dom_col or fm.get("domain"), fp, "product/domain", set())

    # 3. Active root SYS-* / ARCH-* whenever seed_entity_ids is non-empty.
    for (root_id,) in conn.execute(
        f"SELECT id FROM {ent_tbl} WHERE type IN ('product/system', 'tech/architecture');"
    ).fetchall():
        if root_id:
            expanded.add(str(root_id))

    return expanded


def match_security_boundaries(
    sec_doc: dict[str, Any],
    expanded_targets: Iterable[str],
    *,
    resolve_ref: Callable[[Any, str | None], str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Match crossed ``TB-*`` boundaries and applicable ``TRUST-*`` assumptions against ``expanded_targets``.

    A ``TB-*`` boundary matches when ``set(tb.targets) & target_set`` is non-empty (recording sorted
    ``matched_targets``). A ``TRUST-*`` entry matches when ``scope`` is omitted/empty (system-wide global
    assumption) OR ``set(trust.scope) & target_set`` is non-empty.
    """
    target_set = {str(t).strip() for t in expanded_targets if t is not None and str(t).strip()}
    sec_fp = str(sec_doc.get("file_path") or "").strip() or None

    crossed: list[dict[str, Any]] = []
    for tb in _as_dict_list(sec_doc.get("trust_boundaries")):
        proj = _project_boundary(tb, sec_fp=sec_fp, resolve_ref=resolve_ref, matched_targets=[])
        matched = sorted(set(proj["targets"]) & target_set)
        if matched:
            proj["matched_targets"] = matched
            crossed.append(proj)

    matched_trusted: list[dict[str, Any]] = []
    for tr in _as_dict_list(sec_doc.get("trusted")):
        proj_tr = _project_trusted(tr, sec_fp=sec_fp, resolve_ref=resolve_ref)
        if not proj_tr["scope"] or (set(proj_tr["scope"]) & target_set):
            matched_trusted.append(proj_tr)

    return crossed, matched_trusted


def attach_security_context(
    conn: sqlite3.Connection,
    *,
    tier: str,
    seed_entity_ids: Iterable[str],
    has_architectural_matches: bool,
    explicit: bool = False,
) -> dict[str, Any] | None:
    """Attach a tier-scoped ``security`` payload to a ``TieredContextSlice``, honoring Honest Empty and empty-draft skip rules."""
    if not explicit and (tier == "anchor" or not has_architectural_matches):
        return None

    sec_doc = _load_security_spec(conn)
    if sec_doc is None:
        return None

    sec_status = str(sec_doc.get("status") or "active").strip()
    raw_trusted = _as_dict_list(sec_doc.get("trusted"))
    raw_boundaries = _as_dict_list(sec_doc.get("trust_boundaries"))
    raw_oos = _as_dict_list(sec_doc.get("out_of_scope"))

    # Implicit empty-draft skip rule: fresh `eidos init` draft stubs with empty arrays
    # must never pollute implicit `eidos context` slices.
    if not explicit and sec_status.lower() != "active" and not raw_trusted and not raw_boundaries and not raw_oos:
        return None

    resolve_ref = build_spec_path_resolver(conn)
    sec_fp = str(sec_doc.get("file_path") or "").strip() or None
    scoped_seeds = [
        str(s).strip()
        for s in seed_entity_ids
        if s is not None and str(s).strip() and not str(s).strip().upper().startswith("SEC-")
    ]

    if explicit and not scoped_seeds:
        crossed_full = [
            _project_boundary(tb, sec_fp=sec_fp, resolve_ref=resolve_ref, matched_targets=[]) for tb in raw_boundaries
        ]
        trusted_full = [_project_trusted(tr, sec_fp=sec_fp, resolve_ref=resolve_ref) for tr in raw_trusted]
    else:
        expanded = expand_security_scope_targets(conn, scoped_seeds)
        crossed_full, trusted_full = match_security_boundaries(sec_doc, expanded, resolve_ref=resolve_ref)

    payload: dict[str, Any] = {
        "id": str(sec_doc.get("id") or ""),
        "status": sec_status,
        "file_path": str(sec_doc.get("file_path") or ""),
        "operating_envelope": _normalize_operating_envelope(sec_doc.get("operating_envelope")),
        "crossed_boundaries": [
            {
                "id": b["id"],
                "title": b["title"],
                "matched_targets": list(b["matched_targets"]),
                "controls": b["controls"],
            }
            for b in crossed_full
        ],
        "out_of_scope": _project_out_of_scope_for_tier(raw_oos, tier=tier),
    }
    if tier == "deep" or explicit:
        payload["trusted"] = [
            {
                "id": tr["id"],
                "subject": tr["subject"],
                "precondition": tr["precondition"],
            }
            for tr in trusted_full
        ]
    return payload


@dataclass
class SecurityEnvelopeSlice:
    """Design-free security operating envelope slice for independent adversarial diff/code auditors."""

    query: dict[str, Any] = field(default_factory=dict)
    security_spec: dict[str, Any] | None = None
    security_spec_path: str | None = None
    operating_envelope: dict[str, Any] | None = None
    touched_entities: list[dict[str, Any]] = field(default_factory=list)
    crossed_boundaries: list[dict[str, Any]] = field(default_factory=list)
    trusted: list[dict[str, Any]] = field(default_factory=list)
    out_of_scope: list[dict[str, Any]] = field(default_factory=list)
    policies: list[dict[str, Any]] = field(default_factory=list)
    invariants: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the envelope slice into the exact auditor JSON contract."""
        return {
            "query": dict(self.query) if isinstance(self.query, dict) else {},
            "security_spec": dict(self.security_spec) if isinstance(self.security_spec, dict) else None,
            "security_spec_path": self.security_spec_path,
            "operating_envelope": dict(self.operating_envelope) if isinstance(self.operating_envelope, dict) else None,
            "touched_entities": [dict(e) for e in self.touched_entities],
            "crossed_boundaries": [dict(b) for b in self.crossed_boundaries],
            "trusted": [dict(t) for t in self.trusted],
            "out_of_scope": [dict(o) for o in self.out_of_scope],
            "policies": [dict(p) for p in self.policies],
            "invariants": [dict(i) for i in self.invariants],
        }

    def to_json(self, indent: int = 2) -> str:
        """Serialize the envelope slice to JSON."""
        option = orjson.OPT_INDENT_2 if indent else 0
        return orjson.dumps(self.to_dict(), option=option).decode("utf-8")

    def to_markdown(self) -> str:
        """Render the envelope slice into the pinned auditor Markdown contract."""
        return render_security_envelope_markdown(self)


def render_security_envelope_markdown(envelope: SecurityEnvelopeSlice) -> str:
    """Render a ``SecurityEnvelopeSlice`` into the exact Markdown contract for independent auditors."""
    if not isinstance(envelope.security_spec, dict):
        return "No security specification (eidos/security.md) found."

    sec_id = str(envelope.security_spec.get("id") or "")
    sec_status = str(envelope.security_spec.get("status") or "")
    lines: list[str] = [f"# Security Envelope: {sec_id} ({sec_status})", ""]

    q = envelope.query if isinstance(envelope.query, dict) else {}
    q_parts: list[str] = []
    if q.get("diff"):
        q_parts.append(f"**Diff:** `{q['diff']}`")
    if q.get("files"):
        q_parts.append(f"**Files:** `{', '.join(str(f) for f in q['files'])}`")
    if q.get("component"):
        q_parts.append(f"**Component:** `{q['component']}`")
    if q.get("task"):
        q_parts.append(f'**Task:** *"{q["task"]}"*')
    if q_parts:
        lines.append(" | ".join(q_parts))
        lines.append("")

    lines.append("## Operating Envelope")
    env = envelope.operating_envelope if isinstance(envelope.operating_envelope, dict) else {}
    dep = ", ".join(f"`{d}`" for d in (env.get("deployment_model") or []) if d)
    if dep:
        lines.append(f"- **Deployment Model:** {dep}")
    if env.get("privilege_model"):
        lines.append(f"- **Privilege Model:** {env['privilege_model']}")
    if env.get("multi_tenant") is not None:
        lines.append(f"- **Multi-Tenant:** `{str(bool(env['multi_tenant'])).lower()}`")
    if env.get("network_exposure"):
        lines.append(f"- **Network Exposure:** `{env['network_exposure']}`")
    lines.append("")

    lines.append("## Touched Entities")
    if not envelope.touched_entities:
        lines.append("*No directly touched architectural entities.*")
    else:
        for ent in envelope.touched_entities:
            eid = ent.get("id", "")
            etitle = ent.get("title", eid)
            etype = ent.get("type", "")
            cnt = ent.get("container")
            cnt_part = f" | container: `{cnt}`" if cnt else ""
            lines.append(f"- **`{eid}`** ({etitle}) — `{etype}`{cnt_part}")
    lines.append("")

    lines.append("## Crossed Trust Boundaries (TB-*)")
    if not envelope.crossed_boundaries:
        lines.append("*No trust boundaries crossed.*")
    else:
        for b in envelope.crossed_boundaries:
            lines.append(f"### `{b.get('id', '')}`: {b.get('title', '')}")
            inputs = ", ".join(f"`{x}`" for x in (b.get("untrusted_inputs") or []))
            targets = ", ".join(f"`{x}`" for x in (b.get("targets") or []))
            matched = ", ".join(f"`{x}`" for x in (b.get("matched_targets") or []))
            if inputs:
                lines.append(f"- **Untrusted Inputs:** {inputs}")
            if targets:
                lines.append(f"- **Targets:** {targets}")
            if matched:
                lines.append(f"- **Matched Targets:** {matched}")
            if b.get("controls"):
                lines.append(f"- **Controls:** {b['controls']}")
            if b.get("policies"):
                lines.append(f"- **Policies:** {', '.join(f'`{p}`' for p in b['policies'])}")
            if b.get("invariants"):
                lines.append(f"- **Invariants:** {', '.join(f'`{i}`' for i in b['invariants'])}")
            lines.append("")
    if not envelope.crossed_boundaries:
        lines.append("")

    lines.append("## Explicit Trust Assumptions (TRUST-*)")
    if not envelope.trusted:
        lines.append("*None declared.*")
    else:
        for tr in envelope.trusted:
            scope_list = tr.get("scope") or []
            scope_part = f" [scope: {', '.join(f'`{s}`' for s in scope_list)}]" if scope_list else " [scope: global]"
            lines.append(
                f"- **`{tr.get('id', '')}`** ({tr.get('subject', '')}): {tr.get('precondition', '')}{scope_part}"
            )
    lines.append("")

    lines.append("## Out-of-Scope Threats (OOS-*)")
    if not envelope.out_of_scope:
        lines.append("*None declared.*")
    else:
        for oos in envelope.out_of_scope:
            deleg = str(oos.get("delegated_to") or "").strip()
            deleg_part = f" *(Delegated to: {deleg})*" if deleg else ""
            lines.append(f"- **`{oos.get('id', '')}`** ({oos.get('threat', '')}): {oos.get('reason', '')}{deleg_part}")
    lines.append("")

    lines.append("## Bound Security Policies & Invariants")
    if not envelope.policies and not envelope.invariants:
        lines.append("*No bound policies or invariants for crossed boundaries.*")
    else:
        for pol in envelope.policies:
            sev = pol.get("severity", "")
            sev_part = f" [`{sev}`]" if sev else ""
            fp = pol.get("file_path", "")
            fp_part = f" — `{fp}`" if fp else ""
            lines.append(f"- **`{pol.get('id', '')}`** ({pol.get('title', '')}){sev_part}{fp_part}")
        for inv in envelope.invariants:
            owner = inv.get("owner_id", "")
            tb = inv.get("test_binding")
            owner_part = f" (owner: `{owner}`)" if owner else ""
            tb_part = f" — binding: `{tb}`" if tb else ""
            lines.append(f"- **`{inv.get('id', '')}`**{owner_part}: {inv.get('rule', '')}{tb_part}")
    lines.append("")

    if envelope.security_spec_path:
        lines.append(f"> Source: {envelope.security_spec_path}")
    return "\n".join(lines)


def _normalize_envelope_files(
    conn: sqlite3.Connection,
    repo_root: Path | None,
    files: list[str] | str | None,
) -> tuple[list[str] | None, list[str]]:
    """Expand and normalize file/glob seeds for ``build_security_envelope_slice``."""
    if files is None:
        return None, []
    raw_files = [files] if isinstance(files, str) else list(files)
    requested: list[str] = []
    clean: list[str] = []
    seen_clean: set[str] = set()
    resolved_root = repo_root.resolve() if repo_root is not None else None

    for raw in raw_files:
        if not raw:
            continue
        for sub in split_brace_aware_csv(str(raw)):
            sub_clean = sub.strip()
            if not sub_clean:
                continue
            is_existing_literal = False
            if _has_glob_magic(sub_clean) and not _has_wildcard_glob(sub_clean) and resolved_root is not None:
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
                if norm_pat not in requested:
                    requested.append(norm_pat)
                if repo_root is not None:
                    for expanded in _expand_context_file_pattern(repo_root, conn, norm_pat):
                        if expanded not in seen_clean:
                            seen_clean.add(expanded)
                            clean.append(expanded)
                continue
            norm_f, escaped_root = normalize_repo_rel_path(
                sub_clean,
                repo_root=resolved_root,
                reject_escaping_symlinks=True,
                preserve_contained_symlinks=True,
            )
            if norm_f not in requested:
                requested.append(norm_f)
            if not escaped_root and norm_f not in seen_clean:
                seen_clean.add(norm_f)
                clean.append(norm_f)
    return requested, clean


def _format_touched_entity(
    row: sqlite3.Row | dict[str, Any],
    data: dict[str, Any],
    resolve_ref: Callable[[Any, str | None], str],
) -> dict[str, Any]:
    eid = str(row["id"])
    etype = str(row["type"] or data.get("type") or "")
    etitle = str(row["title"] or data.get("title") or eid)
    entry: dict[str, Any] = {"id": eid, "type": etype, "title": etitle}
    raw_cnt = data.get("container")
    if isinstance(raw_cnt, str) and raw_cnt.strip():
        fp = str(row["file_path"] or data.get("file_path") or "").strip() or None
        cnt_id = str(resolve_ref(raw_cnt, fp) or raw_cnt).strip()
        if cnt_id:
            entry["container"] = cnt_id
    return entry


def _resolve_envelope_touched_entities(
    conn: sqlite3.Connection,
    *,
    clean_files: list[str],
    component: str | None,
    task: str | None,
    ent_tbl: str,
    inv_tbl: str,
    resolve_ref: Callable[[Any, str | None], str],
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Resolve directly touched security-target entities for ``--envelope`` mode without pulling design prose or 1-hop deps."""
    touched: dict[str, dict[str, Any]] = {}
    explicit_sec_only = False
    resolved_root = repo_root.resolve() if repo_root is not None else None

    def _add_entity_by_id(eid: str) -> None:
        nonlocal explicit_sec_only
        if not eid or eid in touched:
            return
        row = conn.execute(
            f"SELECT id, type, title, file_path, data_json FROM {ent_tbl} WHERE id = ? LIMIT 1;",
            (eid,),
        ).fetchone()
        if row is None:
            return
        rtype = str(row["type"] or "")
        if rtype == "tech/security":
            explicit_sec_only = True
            return
        if rtype == "invariant":
            _add_invariant_owner(parse_json_dict(row["data_json"]), str(row["file_path"] or ""))
            return
        if rtype not in _SECURITY_TARGET_ENTITY_TYPES:
            return
        touched[str(row["id"])] = _format_touched_entity(row, parse_json_dict(row["data_json"]), resolve_ref)

    def _add_invariant_owner(inv_data: dict[str, Any], inv_fp: str) -> None:
        for key in ("component_id", "container_id", "capability_id", "design_component_id", "source_id"):
            raw_owner = inv_data.get(key)
            if isinstance(raw_owner, str) and raw_owner.strip():
                owner_id = str(resolve_ref(raw_owner, inv_fp or None) or raw_owner).strip()
                if owner_id:
                    _add_entity_by_id(owner_id)
                    return

    # 1. File seeds
    for fpath in clean_files:
        matches = resolve_symbol_or_path_in_db(conn, fpath)
        if matches:
            for m in matches:
                mid = str(m.get("entity_id") or "")
                mtype = str(m.get("type") or "")
                if mtype == "invariant":
                    inv_row = conn.execute(
                        f"SELECT file_path, data_json FROM {inv_tbl} WHERE id = ? LIMIT 1;", (mid,)
                    ).fetchone()
                    if inv_row is not None:
                        _add_invariant_owner(parse_json_dict(inv_row["data_json"]), str(inv_row["file_path"] or ""))
                else:
                    _add_entity_by_id(mid)
            if fpath.endswith(".json") and resolved_root is not None:
                for ds_row in _resolve_token_manifest_design_systems(
                    conn, ent_tbl, fpath, resolved_root=resolved_root, eidos_dir=eidos_dir
                ):
                    touched[str(ds_row["id"])] = _format_touched_entity(
                        ds_row, parse_json_dict(ds_row["data_json"]), resolve_ref
                    )
            continue
        spec_rows = list(
            conn.execute(
                f"SELECT id, type, title, file_path, data_json FROM {ent_tbl} "
                f"WHERE file_path = ? AND type IN ({_ENVELOPE_FILE_ENTITY_TYPES_SQL});",
                (fpath,),
            ).fetchall()
        )
        if not spec_rows and fpath.endswith(".json") and resolved_root is not None:
            spec_rows = _resolve_token_manifest_design_systems(
                conn, ent_tbl, fpath, resolved_root=resolved_root, eidos_dir=eidos_dir
            )
        for row in spec_rows:
            if row["type"] == "tech/security":
                explicit_sec_only = True
            else:
                touched[str(row["id"])] = _format_touched_entity(row, parse_json_dict(row["data_json"]), resolve_ref)

    # 2. Component seed
    c_clean = (component or "").strip().upper()
    if c_clean:
        escaped_c = escape_sql_like(c_clean)
        comp_rows = conn.execute(
            f"SELECT id, type, title, file_path, data_json FROM {ent_tbl} "
            f"WHERE UPPER(id) = ? AND type IN ({_ENVELOPE_COMP_ENTITY_TYPES_SQL}) "
            "ORDER BY CASE WHEN type IN ('tech/container', 'tech/component') THEN 0 ELSE 1 END, id ASC;",
            (c_clean,),
        ).fetchall()
        if not comp_rows:
            comp_rows = conn.execute(
                f"SELECT id, type, title, file_path, data_json FROM {ent_tbl} "
                f"WHERE UPPER(id) LIKE '%' || ? || '%' ESCAPE '\\' AND type IN ({_ENVELOPE_COMP_ENTITY_TYPES_SQL}) "
                "ORDER BY CASE WHEN type IN ('tech/container', 'tech/component') THEN 0 ELSE 1 END, length(id) ASC, id ASC;",
                (escaped_c,),
            ).fetchall()
        for row in comp_rows:
            if row["type"] == "tech/security":
                explicit_sec_only = True
            elif row["type"] == "invariant":
                inv_active = conn.execute(f"SELECT 1 FROM {inv_tbl} WHERE id = ? LIMIT 1;", (row["id"],)).fetchone()
                if inv_active is not None:
                    _add_invariant_owner(parse_json_dict(row["data_json"]), str(row["file_path"] or ""))
            else:
                touched[str(row["id"])] = _format_touched_entity(row, parse_json_dict(row["data_json"]), resolve_ref)

    # 3. Task seed (deterministic lexical FTS, zero semantic cache writes)
    if task and task.strip():
        hits = execute_fts_query(
            conn,
            text=task,
            limit=8,
            include_types=TASK_SLICE_ENTITY_TYPES,
            use_semantic=False,
            active_only=True,
        )
        for hit in hits:
            _add_entity_by_id(str(hit.get("id") or ""))

    return touched, explicit_sec_only


def _resolve_bound_policies_and_invariants(
    conn: sqlite3.Connection,
    crossed_boundaries: list[dict[str, Any]],
    *,
    ent_tbl: str,
    inv_tbl: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve bound ``POL-*`` and ``INV-*`` definitions referenced by ``crossed_boundaries``."""
    pol_ids = sorted({pid for b in crossed_boundaries for pid in (b.get("policies") or []) if pid})
    inv_ids = sorted({iid for b in crossed_boundaries for iid in (b.get("invariants") or []) if iid})

    policies: list[dict[str, Any]] = []
    if pol_ids:
        pol_json = orjson.dumps(pol_ids).decode("utf-8")
        for row in conn.execute(
            f"SELECT id, title, file_path, data_json FROM {ent_tbl} "
            "WHERE type = 'product/policy' AND id IN (SELECT value FROM json_each(?)) ORDER BY id ASC;",
            (pol_json,),
        ).fetchall():
            data = parse_json_dict(row["data_json"])
            policies.append(
                {
                    "id": str(row["id"]),
                    "title": str(row["title"] or row["id"]),
                    "severity": str(data.get("severity") or ""),
                    "file_path": str(row["file_path"] or ""),
                }
            )

    invariants: list[dict[str, Any]] = []
    if inv_ids:
        inv_json = orjson.dumps(inv_ids).decode("utf-8")
        for row in conn.execute(
            f"SELECT id, data_json FROM {inv_tbl} WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id ASC;",
            (inv_json,),
        ).fetchall():
            data = parse_json_dict(row["data_json"])
            raw_tb = str(data.get("test_binding") or "").strip()
            test_binding = raw_tb if raw_tb and raw_tb != "None" else None
            owner_id = str(
                data.get("source_id")
                or data.get("capability_id")
                or data.get("policy_id")
                or data.get("component_id")
                or data.get("container_id")
                or ""
            )
            invariants.append(
                {
                    "id": str(row["id"]),
                    "rule": str(data.get("rule") or ""),
                    "test_binding": test_binding,
                    "owner_id": owner_id,
                }
            )

    return policies, invariants


def build_security_envelope_slice(
    index: Any,
    files: list[str] | str | None = None,
    component: str | None = None,
    task: str | None = None,
    *,
    diff_label: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> SecurityEnvelopeSlice:
    """Build a design-free ``SecurityEnvelopeSlice`` for independent diff/code auditors (``eidos context --envelope``)."""
    if conn is None and index is not None:
        index._ensure_synced()
        conn = index._get_connection()

    repo_root: Path | None = getattr(index, "root", None) if index is not None else None
    eidos_dir: Path | None = getattr(index, "eidos_dir", None) if index is not None else None
    if conn is None:
        req_files = [files] if isinstance(files, str) else (list(files) if files is not None else None)
        query: dict[str, Any] = {"files": req_files, "component": component, "task": task}
        if diff_label:
            query["diff"] = diff_label
        return SecurityEnvelopeSlice(query=query)

    requested_files, clean_files = _normalize_envelope_files(conn, repo_root, files)
    query = {"files": requested_files, "component": component, "task": task}
    if diff_label:
        query["diff"] = diff_label

    sec_doc = _load_security_spec(conn)
    if sec_doc is None:
        return SecurityEnvelopeSlice(query=query)

    ent_tbl, inv_tbl = _active_tables(conn)
    resolve_ref = build_spec_path_resolver(conn)
    sec_fp = str(sec_doc.get("file_path") or "").strip()
    sec_spec_meta = {
        "id": str(sec_doc.get("id") or ""),
        "title": str(sec_doc.get("title") or sec_doc.get("id") or ""),
        "status": str(sec_doc.get("status") or "active"),
        "file_path": sec_fp,
    }
    operating_envelope = _normalize_operating_envelope(sec_doc.get("operating_envelope"))
    out_of_scope = _project_out_of_scope_full(_as_dict_list(sec_doc.get("out_of_scope")))

    is_bare_envelope = files is None and component is None and task is None and diff_label is None
    if is_bare_envelope:
        touched_entities: list[dict[str, Any]] = []
        crossed_boundaries = [
            _project_boundary(tb, sec_fp=sec_fp or None, resolve_ref=resolve_ref, matched_targets=[])
            for tb in _as_dict_list(sec_doc.get("trust_boundaries"))
        ]
        trusted = [
            _project_trusted(tr, sec_fp=sec_fp or None, resolve_ref=resolve_ref)
            for tr in _as_dict_list(sec_doc.get("trusted"))
        ]
    else:
        touched_by_id, explicit_sec_only = _resolve_envelope_touched_entities(
            conn,
            clean_files=clean_files,
            component=component,
            task=task,
            ent_tbl=ent_tbl,
            inv_tbl=inv_tbl,
            resolve_ref=resolve_ref,
            repo_root=repo_root,
            eidos_dir=eidos_dir,
        )
        touched_entities = [touched_by_id[k] for k in sorted(touched_by_id)]
        if explicit_sec_only and not touched_by_id:
            crossed_boundaries = [
                _project_boundary(tb, sec_fp=sec_fp or None, resolve_ref=resolve_ref, matched_targets=[])
                for tb in _as_dict_list(sec_doc.get("trust_boundaries"))
            ]
            trusted = [
                _project_trusted(tr, sec_fp=sec_fp or None, resolve_ref=resolve_ref)
                for tr in _as_dict_list(sec_doc.get("trusted"))
            ]
        else:
            expanded_targets = expand_security_scope_targets(conn, touched_by_id.keys())
            crossed_boundaries, trusted = match_security_boundaries(
                sec_doc,
                expanded_targets,
                resolve_ref=resolve_ref,
            )

    policies, invariants = _resolve_bound_policies_and_invariants(
        conn,
        crossed_boundaries,
        ent_tbl=ent_tbl,
        inv_tbl=inv_tbl,
    )

    return SecurityEnvelopeSlice(
        query=query,
        security_spec=sec_spec_meta,
        security_spec_path=sec_fp or None,
        operating_envelope=operating_envelope,
        touched_entities=touched_entities,
        crossed_boundaries=crossed_boundaries,
        trusted=trusted,
        out_of_scope=out_of_scope,
        policies=policies,
        invariants=invariants,
    )
