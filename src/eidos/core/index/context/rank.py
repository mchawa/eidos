"""Deterministic entity/invariant ranking, memory/co-change attachment, and token-budget assembly."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import _has_wildcard_glob
from eidos.core.index.context.memories import attach_context_memories
from eidos.core.index.context.models import COCHANGE_TIER_CAPS, TieredContextSlice, _tokenize_text
from eidos.core.index.context.resolve import _SliceBuildState
from eidos.core.index.context.security import attach_security_context
from eidos.core.index.sync.cochange import query_cochanged_files
from eidos.core.index.sync.code_graph import _normalize_rel_path, build_reverse_test_import_map


def _sort_primary_entities(
    state: _SliceBuildState,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], set[str], set[str]]:
    """Rank-order matched components, contracts, capabilities, and policies deterministically."""
    primary_set = set(state.primary_cids)
    direct_cnt_set = set(state.direct_cnt_ids)
    direct_cnt_rank = {cid: idx for idx, cid in enumerate(state.direct_cnt_ids)}
    expanded_cnt_rank = {cid: idx for idx, cid in enumerate(state.expanded_cnt_ids)}
    primary_rank = {cid: idx for idx, cid in enumerate(state.primary_cids)}
    direct_ctr_rank = {cid: idx for idx, cid in enumerate(state.direct_ctr_ids)}
    direct_cap_rank = {cid: idx for idx, cid in enumerate(state.direct_cap_ids)}
    expanded_cap_rank = {cid: idx for idx, cid in enumerate(state.expanded_cap_ids)}
    direct_pol_rank = {pid: idx for idx, pid in enumerate(state.direct_pol_ids)}

    file_tokens: set[str] = set()
    for f in state.clean_files:
        file_tokens.update(_tokenize_text(Path(f).stem.replace("_", " ").replace("-", " ")))
    for cid in state.primary_cids:
        if cid.startswith("CMP-"):
            file_tokens.update(_tokenize_text(cid.removeprefix("CMP-").replace("_", " ").replace("-", " ")))

    slice_tech_ids = set(state.matched_components.keys()) | set(state.matched_contracts.keys())

    def _cap_binds_matched_comp(cap_entry: dict[str, Any]) -> bool:
        if not primary_set:
            return False
        raw_tech = cap_entry.get("technical")
        tech = raw_tech if isinstance(raw_tech, dict) else {}
        cap_fp = cap_entry.get("file_path")
        comp_refs = {state.resolve_entity_ref(t, cap_fp) for t in (tech.get("components") or []) if isinstance(t, str)}
        return bool(comp_refs & primary_set)

    def _cap_relevance_tuple(cap_entry: dict[str, Any]) -> tuple[int, int, int, int, int, int, str]:
        raw_tech = cap_entry.get("technical")
        tech = raw_tech if isinstance(raw_tech, dict) else {}
        cap_fp = cap_entry.get("file_path")
        cnt_refs = [
            state.resolve_entity_ref(t, cap_fp)
            for t in (tech.get("containers") or [])
            if isinstance(t, str) and str(t).strip()
        ]
        primary_cnt_match = bool(cnt_refs and cnt_refs[0] in primary_set)
        binds_primary_cnt = bool(set(cnt_refs) & primary_set)
        binds_comp = _cap_binds_matched_comp(cap_entry)
        cap_dom_id = state.resolve_entity_ref(cap_entry.get("domain"), cap_fp)
        in_domain = cap_dom_id in state.domains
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
                    state.resolve_entity_ref(t, cap_fp) for t in raw_refs if isinstance(t, str) and str(t).strip()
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
        state.matched_components.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_cnt_set else (1 if x.get("id", "") in primary_set else 2),
            direct_cnt_rank.get(
                x.get("id", ""),
                100 + expanded_cnt_rank.get(x.get("id", ""), primary_rank.get(x.get("id", ""), 999)),
            ),
            -len(state.matched_reasons.get(x.get("id", ""), ())),
            0 if x.get("type") == "tech/container" else 1,
            x.get("id", ""),
        ),
    )
    sorted_ctrs = sorted(
        state.matched_contracts.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_ctr_rank else 1,
            direct_ctr_rank.get(x.get("id", ""), 999),
            x.get("id", ""),
        ),
    )
    sorted_caps = sorted(
        state.matched_capabilities.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_cap_rank else (1 if x.get("id", "") in expanded_cap_rank else 2),
            direct_cap_rank.get(x.get("id", ""), 100 + expanded_cap_rank.get(x.get("id", ""), 999)),
            *_cap_relevance_tuple(x),
        ),
    )
    pol_severity_rank = {"blocking": 0, "warning": 1, "advisory": 2}
    top_cap_id = str(sorted_caps[0].get("id", "")) if sorted_caps else ""
    sorted_pols = sorted(
        state.matched_policies.values(),
        key=lambda x: (
            0 if x.get("id", "") in direct_pol_rank else 1,
            direct_pol_rank.get(x.get("id", ""), 999),
            pol_severity_rank.get(str(x.get("severity") or "").strip().lower(), 3),
            0 if (top_cap_id and top_cap_id in state.pol_cap_refs.get(x.get("id", ""), ())) else 1,
            -len(state.pol_cap_refs.get(x.get("id", ""), ())),
            x.get("id", ""),
        ),
    )
    return sorted_comps, sorted_ctrs, sorted_caps, sorted_pols, primary_set, direct_cnt_set


def _rank_and_order_invariants(
    state: _SliceBuildState,
    sorted_comps: list[dict[str, Any]],
    sorted_caps: list[dict[str, Any]],
    sorted_pols: list[dict[str, Any]],
    *,
    component: str | None,
) -> list[dict[str, Any]]:
    """Order matched invariants using AST test-to-source coupling, ID specificity, and round-robin tier retention."""
    ordered_invs: list[dict[str, Any]] = []
    if state.tier == "anchor":
        return ordered_invs

    max_invs = max(len(state.direct_inv_ids) + 12, 16) if state.tier == "guardrails" else 1000
    seen_inv_ids: set[str] = set()
    for iid in state.direct_inv_ids:
        if iid in state.matched_invariants and iid not in seen_inv_ids:
            ordered_invs.append(state.matched_invariants[iid])
            seen_inv_ids.add(iid)
    for iid in sorted(state.primary_comp_inv_ids):
        if len(ordered_invs) >= max_invs:
            break
        if iid in state.matched_invariants and iid not in seen_inv_ids:
            ordered_invs.append(state.matched_invariants[iid])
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
            m_inv = state.matched_invariants.get(str(inv_obj.get("id", "")))
            if isinstance(m_inv, dict):
                for mt in m_inv.get("matching_tests") or ():
                    norm_mt = _normalize_rel_path(str(mt).split("::", 1)[0])
                    if norm_mt and norm_mt not in files_out:
                        files_out.append(norm_mt)
        return files_out

    if state.clean_files or component:
        cursor = state.cursor
        for f in state.clean_files:
            inv_focus_tokens.update(
                _tokenize_text(f.replace("/", " ").replace("_", " ").replace("-", " ").replace(".", " "))
            )
            leaf_stem = f.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            inv_leaf_tokens.update(_tokenize_text(leaf_stem.replace("_", " ").replace("-", " ")))
        for cid in state.primary_cids:
            inv_focus_tokens.update(
                _tokenize_text(cid.removeprefix("CNT-").removeprefix("CMP-").replace("_", " ").replace("-", " "))
            )
        _focus_noise = {"eidos", "src", "py", "md", "adoc", "json", "ts", "js", "go", "rs", "main", "init", "index"}
        inv_focus_tokens -= _focus_noise
        inv_leaf_tokens -= _focus_noise

        edited_file_set = {_normalize_rel_path(f) for f in state.clean_files if f and f.strip()}
        primary_cmp_ids = [cid for cid in state.primary_cids if cid.startswith("CMP-")]
        coupling_owner_ids = primary_cmp_ids or list(state.primary_cids)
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
                state.conn,
                repo_root=getattr(state.index, "root", None),
                repo_config=state.repo_cfg,
                fallback_parent=True,
                include_same_pkg_go_tests=True,
                known_files=all_known_files,
                test_files=candidate_tb_files,
            )
            for resolved_src, importers in rev_test_map.items():
                tier_val = 2 if resolved_src in edited_file_set else (1 if resolved_src in primary_comp_file_set else 0)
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
        if is_cap_group and inv_lists:
            for iid in inv_lists[0][:2]:
                if len(ordered_invs) >= max_invs:
                    break
                if iid in state.matched_invariants and iid not in seen_inv_ids:
                    ordered_invs.append(state.matched_invariants[iid])
                    seen_inv_ids.add(iid)
        max_len = max((len(lst) for lst in inv_lists), default=0)
        for idx in range(max_len):
            if len(ordered_invs) >= max_invs:
                break
            for lst in inv_lists:
                if idx < len(lst):
                    iid = lst[idx]
                    if iid in state.matched_invariants and iid not in seen_inv_ids:
                        ordered_invs.append(state.matched_invariants[iid])
                        seen_inv_ids.add(iid)
                        if len(ordered_invs) >= max_invs:
                            break

    if len(ordered_invs) < max_invs:
        for iid in sorted(state.matched_invariants.keys()):
            if iid not in seen_inv_ids:
                ordered_invs.append(state.matched_invariants[iid])
                seen_inv_ids.add(iid)
                if len(ordered_invs) >= max_invs:
                    break
    return ordered_invs


def _assemble_and_rank_context_slice(
    state: _SliceBuildState,
    *,
    component: str | None,
    task: str | None,
    include_cochange: bool | None,
    freshness_cache: dict[str, tuple[str, str]] | None,
    t0: float,
) -> TieredContextSlice:
    """Rank entities and invariants, attach memories and co-change hints, and enforce tier token budgets."""
    sorted_comps, sorted_ctrs, sorted_caps, sorted_pols, primary_set, direct_cnt_set = _sort_primary_entities(state)
    ordered_invs = _rank_and_order_invariants(state, sorted_comps, sorted_caps, sorted_pols, component=component)

    for cid, comp_entry in state.matched_components.items():
        if cid not in state.provenance_tags:
            state.record_prov(cid, "declared_spec", str(comp_entry.get("file_path") or cid))

    all_matched_entity_ids = (
        set(state.matched_components.keys())
        | set(state.matched_contracts.keys())
        | set(state.matched_capabilities.keys())
        | set(state.matched_invariants.keys())
        | set(state.matched_policies.keys())
        | {str(d) for d in state.domains if d}
        | state.comp_domain_ids
    )
    has_arch_matches = bool(sorted_comps or sorted_ctrs or sorted_caps or ordered_invs or sorted_pols)
    attached_memories = attach_context_memories(
        state.conn,
        state.index.root,
        tier=state.tier,
        clean_files=state.clean_files,
        requested_files=state.requested_files,
        direct_entity_ids=state.direct_anchor_ids,
        expanded_entity_ids=all_matched_entity_ids - state.direct_anchor_ids,
        task=task,
        has_explicit_query=state.has_explicit_query,
        has_architectural_matches=has_arch_matches,
        use_semantic=state.use_semantic,
        eidos_dir=getattr(state.index, "eidos_dir", None),
        db_path=getattr(state.index, "db_path", None) if state.allow_cache_writes else None,
        persist_cache=state.allow_cache_writes,
        allow_refresh=state.allow_cache_writes,
        tier_caps=state.repo_cfg.memory.tier_caps.as_dict(),
        commit_drift_threshold=state.repo_cfg.memory.commit_drift_threshold,
        query_embedding=state.query_embedding,
        freshness_cache=freshness_cache,
    )

    explicit_security = bool(state.explicit_security_id)
    security_seed_ids = (
        set(state.primary_cids)
        | set(state.direct_ctr_ids)
        | set(state.direct_cap_ids)
        | {str(d) for d in state.domains if d}
        | {eid for eid in state.direct_anchor_ids if not eid.upper().startswith("SEC-")}
    )
    attached_security = attach_security_context(
        state.conn,
        tier=state.tier,
        seed_entity_ids=security_seed_ids,
        has_architectural_matches=has_arch_matches,
        explicit=explicit_security,
    )

    eff_include_cochange = (
        state.repo_cfg.context.cochange.enabled if include_cochange is None else bool(include_cochange)
    )
    cochange_cap = COCHANGE_TIER_CAPS.get(state.tier, 0)
    cochanged_candidates: list[dict[str, Any]] = []
    if eff_include_cochange and cochange_cap > 0 and state.clean_files and has_arch_matches:
        cochanged_candidates = query_cochanged_files(
            state.conn,
            state.clean_files,
            repo_root=state.index.root,
            limit=cochange_cap,
            ws_exclude=state.repo_cfg.workspace.exclude,
        )

    slice_obj = TieredContextSlice(
        tier=state.tier,
        query={"files": state.requested_files, "component": component, "task": task},
        components=sorted_comps,
        contracts=sorted_ctrs,
        capabilities=sorted_caps,
        invariants=ordered_invs,
        policies=sorted_pols,
        memories=attached_memories,
        security=attached_security,
        matched_reasons=state.matched_reasons,
        provenance_tags=state.provenance_tags,
        query_latency_ms=0.0,
        token_estimate=0,
    )
    slice_obj._enforce_token_budget(
        direct_cnt_set if direct_cnt_set else primary_set,
        direct_cap_ids=set(state.direct_cap_ids),
        direct_inv_ids=set(state.direct_inv_ids),
        direct_pol_ids=set(state.direct_pol_ids),
        tier_budgets=state.repo_cfg.context.budgets.as_dict(),
        cochanged_candidates=cochanged_candidates,
        direct_task_comp_ids=state.direct_cnt_origin if state.is_task_only_query else None,
        direct_rank_map=state.fts_hit_ranks if state.is_task_only_query else None,
    )
    slice_obj.query_latency_ms = (time.perf_counter() - t0) * 1000
    return slice_obj
