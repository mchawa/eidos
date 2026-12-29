"""Graph neighborhood, contract, capability, invariant, policy, and design expansion stages for context slicing."""

from __future__ import annotations

from typing import Any

import orjson

from eidos.core.index.context.models import collect_component_decisions
from eidos.core.index.context.resolve import (
    _ACTIVE_E_SQL,
    _ACTIVE_ENTITY_SQL,
    _ACTIVE_INV_SQL,
    _SliceBuildState,
)
from eidos.core.index.graph.storage import EDGE_PROVENANCE_PRECEDENCE
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db


def _expand_direct_contract_bindings(state: _SliceBuildState) -> tuple[list[tuple[str, str, dict[str, Any]]], bool]:
    """Expand directly matched contracts to owning/providing containers & components; return consumer rows for post-1hop attachment."""
    if not state.matched_contracts:
        return [], False
    cursor = state.cursor
    contract_seeded_only = not state.direct_cnt_ids
    consumer_rows: list[tuple[str, str, dict[str, Any]]] = []
    for ctr_id, ctr_data in list(state.matched_contracts.items()):
        bound_rows = cursor.execute(
            f"""
            SELECT e.id, e.title, e.type, e.domain, e.file_path, e.data_json, ed.rel_type,
                   CASE
                       WHEN ed.rel_type = 'owned_by' THEN 0
                       WHEN ed.rel_type = 'provides' THEN 1
                       ELSE 2
                   END AS rel_pri
            FROM edges ed
            JOIN entities e ON e.id = CASE
                WHEN ed.source_id = ? THEN ed.target_id
                ELSE ed.source_id
            END
            WHERE e.type IN ('tech/container', 'tech/component') AND {_ACTIVE_E_SQL}
              AND (
                  (ed.source_id = ? AND ed.rel_type IN ('owned_by', 'provides'))
                  OR (ed.target_id = ? AND ed.rel_type IN ('provides', 'consumes'))
              )
            ORDER BY rel_pri ASC, CASE WHEN e.type = 'tech/container' THEN 0 ELSE 1 END, e.id ASC;
            """,
            (ctr_id, ctr_id, ctr_id),
        ).fetchall()
        seen_bound: set[str] = set()
        for row in bound_rows:
            cid = str(row["id"])
            if cid in seen_bound:
                continue
            seen_bound.add(cid)
            c_data = orjson.loads(row["data_json"])
            c_data["id"] = cid
            c_data["title"] = row["title"]
            c_data.setdefault("file_path", row["file_path"])
            if row["rel_type"] == "consumes":
                if contract_seeded_only and cid not in state.matched_components:
                    consumer_rows.append((ctr_id, cid, c_data))
                continue
            if cid not in state.matched_components:
                state.matched_components[cid] = c_data
                if cid not in state.direct_cnt_ids and cid not in state.expanded_cnt_ids:
                    state.expanded_cnt_ids.append(cid)
                state.add_reason(cid, f"Provides contract {ctr_id}")
                state.record_prov(cid, "declared_spec", f"{ctr_id}:{row['rel_type']}")

        owner_ref = state.resolve_entity_ref(ctr_data.get("container"), ctr_data.get("file_path"))
        if owner_ref and owner_ref not in state.matched_components:
            row = cursor.execute(
                f"SELECT id, title, type, domain, file_path, data_json FROM entities WHERE id = ? AND type IN ('tech/container', 'tech/component') AND {_ACTIVE_ENTITY_SQL};",
                (owner_ref,),
            ).fetchone()
            if row:
                c_data = orjson.loads(row["data_json"])
                c_data["id"] = row["id"]
                c_data["title"] = row["title"]
                c_data.setdefault("file_path", row["file_path"])
                state.matched_components[row["id"]] = c_data
                if row["id"] not in state.direct_cnt_ids and row["id"] not in state.expanded_cnt_ids:
                    state.expanded_cnt_ids.append(row["id"])
                state.add_reason(row["id"], f"Owns contract {ctr_id}")
                state.record_prov(row["id"], "declared_spec", f"{ctr_id}:container")

        spec_fp = str(ctr_data.get("specification_file") or "").strip()
        if spec_fp and contract_seeded_only:
            for m in resolve_symbol_or_path_in_db(state.conn, spec_fp):
                mid = str(m.get("entity_id") or "")
                if (
                    m.get("type") == "tech/component"
                    and mid
                    and mid not in state.matched_components
                    and state.is_entity_active(mid)
                ):
                    c_data = dict(m.get("data") or {})
                    c_data["id"] = mid
                    c_data["title"] = m.get("title") or mid
                    if m.get("file_path"):
                        c_data.setdefault("file_path", m["file_path"])
                    state.matched_components[mid] = c_data
                    if mid not in state.direct_cnt_ids and mid not in state.expanded_cnt_ids:
                        state.expanded_cnt_ids.append(mid)
                    state.add_reason(mid, f"Implements specification_file for contract {ctr_id}")
                    state.record_prov(mid, "declared_spec", f"{ctr_id}:specification_file")
    return consumer_rows, contract_seeded_only


def _expand_1hop_dependencies(state: _SliceBuildState) -> None:
    """Stage 5: Expand contract owners/providers and 1-hop internal dependencies via depends_on and consumes_api edges."""
    consumer_rows, contract_seeded_only = _expand_direct_contract_bindings(state)
    state.primary_cids = list(
        dict.fromkeys(
            [*state.direct_cnt_ids, *[cid for cid in state.matched_components if cid not in state.direct_cnt_ids]]
        )
    )
    state.primary_cids_json = orjson.dumps(state.primary_cids).decode("utf-8") if state.primary_cids else ""
    if state.primary_cids:
        cursor = state.cursor
        dep_rows = cursor.execute(
            """
            SELECT target_id, provenance, evidence FROM edges
            WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('depends_on', 'consumes_api')
            """,
            (state.primary_cids_json,),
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
        missing_dep_ids = [tid for tid in dep_prov_by_target if tid not in state.matched_components]
        if missing_dep_ids:
            missing_dep_json = orjson.dumps(missing_dep_ids).decode("utf-8")
            cursor.execute(
                f"SELECT id, title, type, domain, file_path, data_json FROM entities "
                f"WHERE id IN (SELECT value FROM json_each(?)) AND {_ACTIVE_ENTITY_SQL} "
                "ORDER BY CASE WHEN type = 'tech/container' THEN 0 ELSE 1 END, id;",
                (missing_dep_json,),
            )
            for row in cursor.fetchall():
                c_data = orjson.loads(row["data_json"])
                c_data["id"] = row["id"]
                c_data["title"] = row["title"]
                c_data.setdefault("file_path", row["file_path"])
                state.matched_components[row["id"]] = c_data
                state.add_reason(row["id"], "Internal dependency")
                d_prov, d_ev = dep_prov_by_target.get(row["id"], ("declared_spec", ""))
                state.record_prov(row["id"], d_prov, d_ev)

    if contract_seeded_only and consumer_rows:
        for ctr_id, cid, c_data in consumer_rows:
            if cid not in state.matched_components:
                state.matched_components[cid] = c_data
                if cid not in state.direct_cnt_ids and cid not in state.expanded_cnt_ids:
                    state.expanded_cnt_ids.append(cid)
                state.add_reason(cid, f"Consumes contract {ctr_id}")
                state.record_prov(cid, "declared_spec", f"{ctr_id}:consumes")


def _expand_contracts_and_capabilities(state: _SliceBuildState) -> None:
    """Stages 6 & 7: Include active contracts and capabilities bound to primary components, domains, or capabilities."""
    cursor = state.cursor
    state.direct_ctr_ids = list(state.matched_contracts.keys())
    state.direct_pol_ids = list(state.matched_policies.keys())
    if state.primary_cids:
        cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'tech/contract' AND {_ACTIVE_ENTITY_SQL} AND (
                id IN (SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('provides', 'consumes'))
                OR id IN (SELECT source_id FROM edges WHERE target_id IN (SELECT value FROM json_each(?)) AND rel_type = 'provides')
            );
            """,
            (state.primary_cids_json, state.primary_cids_json),
        )
        for row in cursor.fetchall():
            ctr_data = orjson.loads(row["data_json"])
            ctr_data["id"] = row["id"]
            ctr_data["title"] = row["title"]
            ctr_data.setdefault("file_path", row["file_path"])
            state.matched_contracts.setdefault(row["id"], ctr_data)

    direct_edge_cap_ids: set[str] = set()
    if state.primary_cids:
        cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/capability' AND {_ACTIVE_ENTITY_SQL} AND (
                id IN (SELECT source_id FROM edges WHERE target_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implemented_by', 'implements'))
                OR id IN (SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implements', 'implemented_by'))
            );
            """,
            (state.primary_cids_json, state.primary_cids_json),
        )
        for row in cursor.fetchall():
            cap_data = orjson.loads(row["data_json"])
            cap_data["id"] = row["id"]
            cap_data["title"] = row["title"]
            cap_data.setdefault("file_path", row["file_path"])
            state.matched_capabilities.setdefault(row["id"], cap_data)
            direct_edge_cap_ids.add(row["id"])

    if state.direct_ctr_ids:
        direct_ctrs_json = orjson.dumps(state.direct_ctr_ids).decode("utf-8")
        cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/capability' AND {_ACTIVE_ENTITY_SQL} AND (
                id IN (SELECT source_id FROM edges WHERE target_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implemented_by', 'implements'))
                OR id IN (SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type IN ('implements', 'implemented_by'))
            );
            """,
            (direct_ctrs_json, direct_ctrs_json),
        )
        for row in cursor.fetchall():
            cap_data = orjson.loads(row["data_json"])
            cap_data["id"] = row["id"]
            cap_data["title"] = row["title"]
            cap_data.setdefault("file_path", row["file_path"])
            state.matched_capabilities.setdefault(row["id"], cap_data)
            direct_edge_cap_ids.add(row["id"])

    for cid in state.primary_cids:
        c_entry = state.matched_components[cid]
        dom_val = state.resolve_entity_ref(c_entry.get("domain"), c_entry.get("file_path"))
        if dom_val:
            if c_entry.get("domain") != dom_val:
                c_entry["domain"] = dom_val
            state.domains.add(dom_val)

    if state.domains:
        domains_json = orjson.dumps(sorted(state.domains)).decode("utf-8")
        cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/capability' AND {_ACTIVE_ENTITY_SQL}
              AND (
                  domain IN (SELECT value FROM json_each(?))
                  OR id IN (SELECT source_id FROM edges WHERE rel_type = 'realizes' AND target_id IN (SELECT value FROM json_each(?)))
              );
            """,
            (domains_json, domains_json),
        )
        all_matched_comp_ids = set(state.matched_components.keys())
        for row in cursor.fetchall():
            cap_data = orjson.loads(row["data_json"])
            cap_data["id"] = row["id"]
            cap_data["title"] = row["title"]
            cap_data.setdefault("file_path", row["file_path"])
            cap_dom = state.resolve_entity_ref(cap_data.get("domain") or row["domain"], cap_data.get("file_path"))
            if cap_dom and cap_data.get("domain") != cap_dom:
                cap_data["domain"] = cap_dom
            if direct_edge_cap_ids and row["id"] not in direct_edge_cap_ids:
                tech_block = cap_data.get("technical") if isinstance(cap_data.get("technical"), dict) else {}
                bound_targets = {
                    state.resolve_entity_ref(t, cap_data.get("file_path"))
                    for t in (tech_block.get("containers") or []) + (tech_block.get("components") or [])
                    if isinstance(t, str) and t.strip()
                }
                if bound_targets and not (bound_targets & all_matched_comp_ids):
                    continue
            state.matched_capabilities.setdefault(row["id"], cap_data)

    if state.matched_capabilities:
        cap_ids_json = orjson.dumps(list(state.matched_capabilities.keys())).decode("utf-8")
        cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'tech/contract' AND {_ACTIVE_ENTITY_SQL}
              AND id IN (
                  SELECT target_id FROM edges
                  WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'implements'
              );
            """,
            (cap_ids_json,),
        )
        for row in cursor.fetchall():
            ctr_data = orjson.loads(row["data_json"])
            ctr_data["id"] = row["id"]
            ctr_data["title"] = row["title"]
            ctr_data.setdefault("file_path", row["file_path"])
            if state.is_task_only_query and state.matched_components:
                ctr_owner = state.resolve_entity_ref(ctr_data.get("container"), ctr_data.get("file_path"))
                if ctr_owner and ctr_owner not in state.matched_components:
                    continue
            state.matched_contracts.setdefault(row["id"], ctr_data)


def _expand_invariants_and_policies(state: _SliceBuildState) -> None:
    """Stages 7b, 8, 9, and 10: Expand active component, capability, and policy invariants plus governing policies."""
    cursor = state.cursor
    if state.primary_cids:
        cursor.execute(
            f"""
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND {_ACTIVE_INV_SQL} AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (state.primary_cids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            state.matched_invariants.setdefault(row["id"], inv_data)
            state.primary_comp_inv_ids.add(row["id"])

    if state.matched_capabilities:
        cap_ids = list(state.matched_capabilities.keys())
        cap_ids_json = orjson.dumps(cap_ids).decode("utf-8")
        cursor.execute(
            f"""
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND {_ACTIVE_INV_SQL} AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (cap_ids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            state.matched_invariants.setdefault(row["id"], inv_data)

        cursor.execute(
            f"""
            SELECT ed.source_id, e.id, e.title, e.file_path, e.data_json
            FROM edges ed
            JOIN entities e ON e.id = ed.target_id
            WHERE e.type = 'product/policy' AND {_ACTIVE_E_SQL}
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
            state.matched_policies.setdefault(row["id"], pol_data)
            state.pol_cap_refs.setdefault(row["id"], set()).add(row["source_id"])

    if not state.matched_policies and (state.any_matched or not state.has_explicit_query):
        for row in cursor.execute(
            f"""
            SELECT id, title, type, domain, file_path, data_json FROM entities
            WHERE type = 'product/policy' AND {_ACTIVE_ENTITY_SQL}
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
            state.matched_policies[row["id"]] = p_data

    if state.matched_policies and state.tier != "anchor":
        pol_ids = list(state.matched_policies.keys())
        pol_ids_json = orjson.dumps(pol_ids).decode("utf-8")
        cursor.execute(
            f"""
            SELECT id, title, data_json FROM entities
            WHERE type = 'invariant' AND {_ACTIVE_INV_SQL} AND id IN (
                SELECT target_id FROM edges WHERE source_id IN (SELECT value FROM json_each(?)) AND rel_type = 'asserts'
            );
            """,
            (pol_ids_json,),
        )
        for row in cursor.fetchall():
            inv_data = orjson.loads(row["data_json"])
            inv_data["id"] = row["id"]
            state.matched_invariants.setdefault(row["id"], inv_data)


def _attach_component_decisions_and_design(state: _SliceBuildState) -> None:
    """Attach embedded decisions, resolved domain paths, and bound design pointers onto matched components."""
    for comp_entry in state.matched_components.values():
        collected_decs = collect_component_decisions(comp_entry)
        if collected_decs:
            comp_entry["decisions"] = collected_decs
        comp_fp = comp_entry.get("file_path")
        parent_cnt = state.resolve_entity_ref(comp_entry.get("container"), comp_fp)
        if parent_cnt and comp_entry.get("container") != parent_cnt:
            comp_entry["container"] = parent_cnt
        dom_id = state.resolve_entity_ref(comp_entry.get("domain"), comp_fp)
        if dom_id and comp_entry.get("domain") != dom_id:
            comp_entry["domain"] = dom_id
        if not dom_id and parent_cnt and parent_cnt in state.matched_components:
            parent_entry = state.matched_components[parent_cnt]
            dom_id = state.resolve_entity_ref(parent_entry.get("domain"), parent_entry.get("file_path"))
            if dom_id:
                comp_entry["domain"] = dom_id
        if dom_id:
            state.comp_domain_ids.add(dom_id)

    if state.tier == "anchor" or not state.matched_components:
        return

    cursor = state.cursor
    domain_path_by_id: dict[str, str] = {}
    if state.comp_domain_ids:
        comp_dom_json = orjson.dumps(sorted(state.comp_domain_ids)).decode("utf-8")
        for row in cursor.execute(
            f"SELECT id, file_path FROM entities WHERE type = 'product/domain' AND {_ACTIVE_ENTITY_SQL} AND id IN (SELECT value FROM json_each(?));",
            (comp_dom_json,),
        ).fetchall():
            if row["file_path"]:
                domain_path_by_id[row["id"]] = row["file_path"]

    all_scope_ids = sorted(
        {
            sid
            for cid, comp_entry in state.matched_components.items()
            for sid in (cid, state.resolve_entity_ref(comp_entry.get("container"), comp_entry.get("file_path")))
            if sid
        }
    )
    design_by_scope: dict[str, dict[str, dict[str, str]]] = {}
    if all_scope_ids:
        scope_json = orjson.dumps(all_scope_ids).decode("utf-8")
        for r in cursor.execute(
            f"""
            SELECT ed.target_id AS scope_id, e.id, e.type, e.file_path
            FROM edges ed
            JOIN entities e ON e.id = ed.source_id
            WHERE ed.target_id IN (SELECT value FROM json_each(?))
              AND ed.rel_type IN ('implemented_by', 'styled_by', 'styles_container', 'delivered_by')
              AND e.type IN ('design/client', 'design/system') AND {_ACTIVE_E_SQL}
            UNION
            SELECT ed.source_id AS scope_id, e.id, e.type, e.file_path
            FROM edges ed
            JOIN entities e ON e.id = ed.target_id
            WHERE ed.source_id IN (SELECT value FROM json_each(?))
              AND ed.rel_type IN ('implemented_by', 'styled_by', 'styles_container', 'delivered_by')
              AND e.type IN ('design/client', 'design/system') AND {_ACTIVE_E_SQL}
            UNION
            SELECT ed1.target_id AS scope_id, e.id, e.type, e.file_path
            FROM edges ed1
            JOIN edges ed2 ON ed2.source_id = ed1.source_id
            JOIN entities e ON e.id = ed2.target_id
            WHERE ed1.target_id IN (SELECT value FROM json_each(?))
              AND ed1.rel_type = 'implemented_by'
              AND ed2.rel_type = 'styled_by'
              AND e.type IN ('design/client', 'design/system') AND {_ACTIVE_E_SQL}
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

    for cid, comp_entry in state.matched_components.items():
        comp_fp = comp_entry.get("file_path")
        dom_id = state.resolve_entity_ref(comp_entry.get("domain"), comp_fp)
        if dom_id and dom_id in domain_path_by_id:
            comp_entry.setdefault("domain_path", domain_path_by_id[dom_id])
        parent_cnt = state.resolve_entity_ref(comp_entry.get("container"), comp_fp)
        merged_design: dict[str, dict[str, str]] = {}
        for sid in (cid, parent_cnt):
            if sid and sid in design_by_scope:
                merged_design.update(design_by_scope[sid])
        if merged_design:
            comp_entry.setdefault("design", [merged_design[k] for k in sorted(merged_design)])
