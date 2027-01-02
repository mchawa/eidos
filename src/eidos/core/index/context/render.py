"""Markdown rendering, top-level JSON projection, query/reason compaction, and token-budget enforcement for context slices (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

from typing import Any

# Enforced maximum token budgets per context slice tier (DLT-2026-047).
TIER_TOKEN_BUDGETS: dict[str, int] = {
    "anchor": 300,
    "guardrails": 1000,
    "deep": 2500,
}

COCHANGE_TIER_CAPS: dict[str, int] = {
    "anchor": 0,
    "guardrails": 3,
    "deep": 5,
}

# Tier caps for echoed caller query metadata: (max_files, max_files_chars, max_task_chars, max_comp_chars)
_QUERY_ECHO_LIMITS: dict[str, tuple[int, int, int, int]] = {
    "anchor": (3, 180, 120, 80),
    "guardrails": (5, 320, 200, 120),
    "deep": (10, 640, 400, 160),
}
_QUERY_ECHO_COMPACT_LIMITS: dict[str, tuple[int, int, int, int]] = {
    "anchor": (1, 60, 60, 48),
    "guardrails": (2, 120, 100, 80),
    "deep": (4, 240, 160, 120),
}
_SOURCE_PATH_COMPACT_LIMITS: dict[str, tuple[int, int]] = {
    "anchor": (2, 120),
    "guardrails": (4, 240),
    "deep": (8, 480),
}
_SOURCE_PATH_MINIMAL_LIMITS: dict[str, tuple[int, int]] = {
    "anchor": (1, 72),
    "guardrails": (2, 120),
    "deep": (3, 180),
}

_STRUCTURAL_STRIP_TABLE = str.maketrans("", "", "{}[]:,\"'`|")
_EXPANDED_REASON_PREFIXES = ("DOM-", "DS-", "PER-", "CLT-", "UIC-", "SCR-", "FLOW-")


def project_source_path(raw_sp: Any, *, tier: str = "guardrails", compact_level: int = 0) -> Any:
    """Bound long component ``source_path`` lists/strings under token budget pressure (unchanged at level 0)."""
    if compact_level <= 0 or not raw_sp:
        return raw_sp
    limits_map = _SOURCE_PATH_MINIMAL_LIMITS if compact_level >= 2 else _SOURCE_PATH_COMPACT_LIMITS
    max_items, max_chars = limits_map.get(tier, limits_map["guardrails"])
    if isinstance(raw_sp, list):
        entries = [str(x) for x in raw_sp if str(x)]
        if not entries:
            return []
        kept: list[str] = []
        used_chars = 0
        for item in entries:
            if len(kept) >= max_items:
                break
            if kept and used_chars + len(item) + 2 > max_chars:
                break
            if not kept and len(item) > max_chars:
                kept.append(_clip_text(item, max_chars))
                break
            kept.append(item)
            used_chars += len(item) + (2 if len(kept) > 1 else 0)
        remaining = len(entries) - len(kept)
        if remaining > 0:
            kept.append(f"... (+{remaining} more)")
        return kept
    sp_str = str(raw_sp)
    return _clip_text(sp_str, max_chars) if len(sp_str) > max_chars else raw_sp


def collect_component_decisions(comp: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect embedded architectural decisions from a container or component."""
    decisions: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for d in comp.get("decisions", []) or []:
        if isinstance(d, dict):
            did = str(d.get("id", "")).strip()
            if not did or did not in seen_ids:
                if did:
                    seen_ids.add(did)
                decisions.append(d)
    return decisions


def _clip_text(text: str, limit: int) -> str:
    return f"{text[: limit - 3].rstrip()}..." if len(text) > limit else text


def _resolve_decision_render_policy(
    tier: str,
    idx_comp: int,
    decision_count: int,
    *,
    compact_decisions: bool,
    compact_primary_decisions: bool,
    compact_prose: bool,
) -> tuple[bool, bool, int | None]:
    """Compute ``(compact_decs, compact_tail, max_dec_items)`` for rendering component decisions."""
    heavy_primary_guardrails = (
        tier == "guardrails" and compact_primary_decisions and idx_comp == 0 and decision_count > 3
    )
    compact_decs = (tier == "guardrails" and idx_comp > 0) or (compact_prose and idx_comp > 0) or compact_decisions
    compact_tail = (
        compact_primary_decisions and idx_comp == 0 and not compact_decs and (tier != "deep" or decision_count > 3)
    )
    if tier == "anchor" and compact_decisions:
        max_dec_items: int | None = 1
    elif tier == "guardrails" and compact_prose and idx_comp > 0:
        max_dec_items = 1
    elif (tier == "guardrails" and compact_decisions and idx_comp == 0) or heavy_primary_guardrails:
        max_dec_items = 2
    elif tier == "guardrails" and compact_primary_decisions and idx_comp == 0:
        max_dec_items = 3
    elif tier == "deep" and compact_primary_decisions and idx_comp == 0 and decision_count > 7:
        max_dec_items = 7
    else:
        max_dec_items = None
    return compact_decs, compact_tail, max_dec_items


def format_decisions_markdown(
    decisions: list[dict[str, Any]],
    tier: str = "guardrails",
    *,
    compact: bool = False,
    compact_tail: bool = False,
    compact_prose: bool = False,
    max_items: int | None = None,
) -> list[str]:
    """Render embedded architectural decisions (DEC-*) and rejected_alternatives according to the requested tier."""
    if not decisions:
        return []
    limit_n = max_items if max_items is not None else (2 if (tier == "anchor" and compact_prose) else len(decisions))
    lines = ["- **Architectural Decisions (`DEC-*`):**"]
    for dec_idx, dec in enumerate(decisions[:limit_n]):
        if not isinstance(dec, dict):
            continue
        did = dec.get("id", "")
        dtitle = dec.get("title", "")
        dtext = str(dec.get("decision", "") or "")
        alts = [
            str(a.get("option", "")).strip()
            for a in (dec.get("rejected_alternatives") or [])
            if isinstance(a, dict) and a.get("option")
        ]
        if tier == "anchor" or compact or (compact_tail and dec_idx > 0):
            short_dtext = _clip_text(dtext, 55 if compact_prose else 120)
            max_anchor_alts = (
                0 if (tier == "guardrails" and compact_prose and dec_idx > 0) else (1 if compact_prose else 2)
            )
            short_alts = [_clip_text(a, 45 if compact_prose else 55) for a in alts[:max_anchor_alts]]
            rej_suffix = f" *(Rejected: {', '.join(short_alts)})*" if short_alts else ""
            lines.append(f"  - `{did}` (**{dtitle}**): {short_dtext}{rej_suffix}")
        elif tier == "guardrails":
            grad = (
                f" [Graduated from `{dec['graduated_from']}`]"
                if dec.get("graduated_from") and not (compact_prose and dec_idx > 0)
                else ""
            )
            d_lim = 100 if compact_prose else 180
            r_lim = 100 if compact_prose else 180
            alt_lim = 80 if compact_prose else 140
            max_alts = 1 if compact_prose else 2
            lines.append(f"  - `{did}` (**{dtitle}**){grad}: {_clip_text(dtext, d_lim)}")
            if not (compact_prose and dec_idx > 0):
                if dec.get("rationale"):
                    lines.append(f"    - *Rationale:* {_clip_text(str(dec['rationale']), r_lim)}")
                for alt in (dec.get("rejected_alternatives") or [])[:max_alts]:
                    if isinstance(alt, dict) and alt.get("option"):
                        raw_r = str(alt.get("reason_rejected") or "")
                        reason = _clip_text(raw_r, alt_lim)
                        lines.append(f"    - *Rejected Alternative:* **{alt['option']}** — {reason}")
        else:
            grad = f" [Graduated from `{dec['graduated_from']}`]" if dec.get("graduated_from") else ""
            d_out = _clip_text(dtext, 160) if compact_prose else dtext
            lines.append(f"  - `{did}` (**{dtitle}**){grad}: {d_out}")
            if dec.get("rationale"):
                r_out = _clip_text(str(dec["rationale"]), 140) if compact_prose else str(dec["rationale"])
                lines.append(f"    - *Rationale:* {r_out}")
            for alt in dec.get("rejected_alternatives") or []:
                if isinstance(alt, dict) and alt.get("option"):
                    raw_reason = str(alt.get("reason_rejected") or "")
                    reason = _clip_text(raw_reason, 100) if compact_prose else raw_reason
                    lines.append(f"    - *Rejected Alternative:* **{alt['option']}** — {reason}")
    return lines


def estimate_text_tokens(text: str, *, strip_table: dict[int, int | None] | None = None) -> int:
    """Estimate BPE token count weighting structural syntax/punctuation at ~3.0 chars/token and prose at ~4.0 chars/token."""
    if not text:
        return 1
    table = _STRUCTURAL_STRIP_TABLE if strip_table is None else strip_table
    prose_chars = len(text.translate(table))
    structural_chars = len(text) - prose_chars
    return max(1, int(prose_chars / 4.0 + structural_chars / 3.0))


def project_query(slice_obj: Any) -> dict[str, Any]:
    """Bound echoed query.files and query.task so caller inputs never overflow tier token budgets."""
    if not isinstance(slice_obj.query, dict):
        return {}
    limits_map = _QUERY_ECHO_COMPACT_LIMITS if slice_obj._compact_query else _QUERY_ECHO_LIMITS
    max_files, max_files_chars, max_task_chars, max_comp_chars = limits_map.get(
        slice_obj.tier,
        limits_map["guardrails"],
    )
    out: dict[str, Any] = {k: v for k, v in slice_obj.query.items() if k not in ("files", "component", "task")}

    if "files" in slice_obj.query:
        raw_files = slice_obj.query.get("files")
        if isinstance(raw_files, list):
            total_files = len(raw_files)
            kept_files: list[str] = []
            used_chars = 0
            clipped_single = False
            for raw_f in raw_files:
                f_str = str(raw_f)
                if len(kept_files) >= max_files:
                    break
                if kept_files and used_chars + len(f_str) + 2 > max_files_chars:
                    break
                if not kept_files and len(f_str) > max_files_chars:
                    kept_files.append(_clip_text(f_str, max_files_chars))
                    clipped_single = True
                    break
                kept_files.append(f_str)
                used_chars += len(f_str) + (2 if len(kept_files) > 1 else 0)
            out["files"] = kept_files
            truncated_count = total_files - len(kept_files)
            if truncated_count > 0:
                out["files_total"] = total_files
                out["files_truncated"] = truncated_count
            elif clipped_single:
                out["files_total"] = total_files
        else:
            out["files"] = raw_files

    if "component" in slice_obj.query:
        raw_comp = slice_obj.query.get("component")
        if isinstance(raw_comp, str) and len(raw_comp) > max_comp_chars:
            out["component"] = _clip_text(" ".join(raw_comp.split()), max_comp_chars)
        else:
            out["component"] = raw_comp

    if "task" in slice_obj.query:
        raw_task = slice_obj.query.get("task")
        if isinstance(raw_task, str) and len(raw_task) > max_task_chars:
            out["task"] = _clip_text(" ".join(raw_task.split()), max_task_chars)
            out["task_truncated"] = True
        else:
            out["task"] = raw_task

    return out


def prune_matched_reasons(slice_obj: Any) -> None:
    """Prune matched_reasons and provenance_tags to retained slice entities and compact reason strings when needed."""
    retained_ids = {
        e.get("id", "")
        for group in (
            slice_obj.components,
            slice_obj.contracts,
            slice_obj.capabilities,
            slice_obj.invariants,
            slice_obj.policies,
        )
        for e in group
        if e.get("id")
    }
    sec_obj = getattr(slice_obj, "security", None)
    if isinstance(sec_obj, dict) and sec_obj.get("id"):
        retained_ids.add(str(sec_obj["id"]))
    max_r = 1 if (slice_obj._compact_reasons or (slice_obj.tier == "anchor" and slice_obj._compact_decisions)) else None
    keep_expanded = not slice_obj._compact_reasons
    expanded_prefixes = getattr(slice_obj, "_EXPANDED_REASON_PREFIXES", _EXPANDED_REASON_PREFIXES)
    slice_obj.matched_reasons = {
        k: (
            [_clip_text(str(r), 100) for r in v[:max_r]]
            if slice_obj._compact_reasons
            else (v[:max_r] if max_r is not None else v)
        )
        for k, v in slice_obj.matched_reasons.items()
        if k in retained_ids or (keep_expanded and k.startswith(expanded_prefixes))
    }
    slice_obj.provenance_tags = {k: v for k, v in slice_obj.provenance_tags.items() if k in retained_ids}


def render_slice_markdown(slice_obj: Any) -> str:
    """Render a clean, token-efficient Markdown representation formatted for the requested tier."""
    compact_prose = bool(getattr(slice_obj, "_compact_prose", False))
    compact_decisions = bool(getattr(slice_obj, "_compact_decisions", False))
    compact_primary_decisions = bool(getattr(slice_obj, "_compact_primary_decisions", False))
    compact_metadata = bool(getattr(slice_obj, "_compact_metadata", False))
    drop_anchor_decisions = bool(getattr(slice_obj, "_drop_anchor_decisions", False))
    compact_memories = bool(getattr(slice_obj, "_compact_memories", False))
    compact_source_paths = int(getattr(slice_obj, "_compact_source_paths", 0))
    lines = [
        f"# 🧭 Eidos Architectural Context Slice ({slice_obj.tier.upper()} Tier)",
        "",
    ]

    proj_query = slice_obj._project_query()
    query_parts = []
    proj_files = proj_query.get("files")
    if proj_files:
        files_str = ", ".join(str(f) for f in proj_files)
        files_trunc = int(proj_query.get("files_truncated") or 0)
        if files_trunc > 0:
            files_total = int(proj_query.get("files_total") or (len(proj_files) + files_trunc))
            query_parts.append(f"**Files ({files_total}):** `{files_str}` (+{files_trunc} more)")
        else:
            query_parts.append(f"**Files:** `{files_str}`")
    if proj_query.get("component"):
        query_parts.append(f"**Component:** `{proj_query['component']}`")
    if proj_query.get("task"):
        query_parts.append(f'**Task:** *"{proj_query["task"]}"*')
    if query_parts:
        lines.append(" | ".join(query_parts))
        lines.append("")

    # 1. Containers & Components
    lines.append(f"## 🧱 C4 Level 2 Containers & Level 3 Components ({len(slice_obj.components)})")
    if not slice_obj.components:
        lines.append("*No components or containers directly matched.*")
    for idx_comp, comp in enumerate(slice_obj.components):
        cid = comp.get("id", "")
        title = comp.get("title", cid)
        ctype = comp.get("container_type", "service")
        runtime = comp.get("runtime", "N/A")
        raw_sp = project_source_path(
            comp.get("source_path", ""),
            tier=slice_obj.tier,
            compact_level=compact_source_paths,
        )
        pkg = ", ".join(str(x) for x in raw_sp) if isinstance(raw_sp, list) else str(raw_sp or "")
        is_comp = comp.get("type") == "tech/component" or cid.startswith("CMP-")
        is_secondary = slice_obj._is_secondary_dependency(cid)

        def _fmt_design_item(d: Any) -> str:
            if isinstance(d, dict):
                did = d.get("id", "")
                dfp = d.get("file_path", "")
                return f"`{did}` (`{dfp}`)" if dfp else f"`{did}`"
            return f"`{d}`"

        if is_comp:
            parent_cnt = comp.get("container", "N/A")
            lines.append(f"### `{cid}` ({title}) [C4 Level 3 Component]")
            lines.append(f"- **Owning Container:** `{parent_cnt}` | **Source Path:** `{pkg}`")
            if comp.get("file_path"):
                lines.append(f"- **Specification:** `{comp['file_path']}`")
            if (
                slice_obj.tier in ("guardrails", "deep")
                and not compact_metadata
                and (not is_secondary or not compact_prose)
            ):
                ptag = slice_obj.provenance_tags.get(cid)
                if ptag:
                    lines.append(f"- **Provenance:** `{ptag.get('provenance')}` (`{ptag.get('confidence')}`)")
            if slice_obj.tier in ("guardrails", "deep") and not compact_metadata and not is_secondary:
                if comp.get("domain_path"):
                    lines.append(f"- **Domain Spec:** `{comp['domain_path']}`")
                if comp.get("design"):
                    lines.append(f"- **Bound Design:** {', '.join(_fmt_design_item(d) for d in comp['design'])}")
            if slice_obj.tier == "deep" and comp.get("status"):
                lines.append(f"- **Lifecycle Status:** `{comp['status']}`")
            if slice_obj.tier in ("guardrails", "deep"):
                invs = comp.get("invariants", [])
                if invs and not compact_prose:
                    lines.append("- **Component Invariants (`INV-*`):**")
                    for inv in invs:
                        lines.append(f"  - `{inv.get('id')}`: {inv.get('rule', '')!s}")
        else:
            lines.append(f"### `{cid}` ({title})")
            lines.append(f"- **Container:** `{ctype}` | **Runtime:** `{runtime}` | **Source Path:** `{pkg}`")
            if (
                slice_obj.tier in ("guardrails", "deep")
                and not compact_metadata
                and (not is_secondary or not compact_prose)
            ):
                ptag = slice_obj.provenance_tags.get(cid)
                if ptag:
                    lines.append(f"- **Provenance:** `{ptag.get('provenance')}` (`{ptag.get('confidence')}`)")
            if comp.get("domain"):
                dom_path_str = (
                    f" (`{comp['domain_path']}`)"
                    if (slice_obj.tier in ("guardrails", "deep") and not compact_metadata and comp.get("domain_path"))
                    else ""
                )
                lines.append(f"- **Domain:** `{comp['domain']}`{dom_path_str}")
            if (
                slice_obj.tier in ("guardrails", "deep")
                and not compact_metadata
                and not is_secondary
                and comp.get("design")
            ):
                lines.append(f"- **Bound Design:** {', '.join(_fmt_design_item(d) for d in comp['design'])}")

            if slice_obj.tier in ("guardrails", "deep") and not (is_secondary and len(slice_obj.components) > 3):
                contracts = comp.get("contracts") or {}
                prov = contracts.get("provides", []) if isinstance(contracts, dict) else []
                if prov:
                    lines.append(f"- **Provides Contracts:** {', '.join(f'`{p}`' for p in prov)}")
                req = contracts.get("consumes", []) if isinstance(contracts, dict) else []
                if req:
                    lines.append(f"- **Consumes Contracts:** {', '.join(f'`{r}`' for r in req)}")

                cinvs = comp.get("invariants", [])
                if cinvs and not compact_prose:
                    lines.append("- **Container Invariants (`INV-*`):**")
                    for inv in cinvs:
                        lines.append(f"  - `{inv.get('id')}`: {inv.get('rule', '')!s}")

        if (
            not is_secondary
            and (not compact_decisions or idx_comp == 0)
            and not (slice_obj.tier != "deep" and len(slice_obj.components) > 4)
        ):
            decisions = collect_component_decisions(comp)
            if decisions and not (slice_obj.tier == "anchor" and drop_anchor_decisions):
                compact_decs, compact_tail, max_dec_items = _resolve_decision_render_policy(
                    slice_obj.tier,
                    idx_comp,
                    len(decisions),
                    compact_decisions=compact_decisions,
                    compact_primary_decisions=compact_primary_decisions,
                    compact_prose=compact_prose,
                )
                lines.extend(
                    format_decisions_markdown(
                        decisions,
                        tier=slice_obj.tier,
                        compact=compact_decs,
                        compact_tail=compact_tail,
                        compact_prose=compact_prose,
                        max_items=max_dec_items,
                    )
                )

        lines.append("")

    # 2. Contracts
    lines.append(f"## 📜 Bound Interface Contracts ({len(slice_obj.contracts)})")
    if not slice_obj.contracts:
        lines.append("*No bound contracts in slice.*")
    for ctr in slice_obj.contracts:
        cid = ctr.get("id", "")
        title = ctr.get("title", cid)
        protocol = ctr.get("protocol", "standard")
        owner = ctr.get("container", "N/A")
        path = ctr.get("file_path") or ctr.get("specification_file") or ""
        lines.append(f"### `{cid}`: {title}")
        lines.append(f"- **Protocol:** `{protocol}` | **Owner:** `{owner}` | **Path:** `{path}`")
        lines.append("")

    # 3. Domain Capabilities (Guardrails & Deep)
    if slice_obj.tier in ("guardrails", "deep"):
        lines.append(f"## 🎯 Domain Capabilities ({len(slice_obj.capabilities)})")
        if not slice_obj.capabilities:
            lines.append("*No capabilities directly matched.*")
        for cap in slice_obj.capabilities:
            cid = cap.get("id", "")
            title = cap.get("title", cid)
            domain = cap.get("domain", "")
            lines.append(f"### `{cid}`: {title}")
            lines.append(f"- **Domain:** `{domain}`")
            if slice_obj.tier == "deep" and not compact_metadata:
                if cap.get("file_path"):
                    lines.append(f"- **Specification:** `{cap['file_path']}`")
                raw_biz = cap.get("business")
                biz = raw_biz if isinstance(raw_biz, dict) else {}
                personas = [str(p) for p in (biz.get("personas") or []) if p]
                if personas:
                    lines.append(f"- **Personas:** {', '.join(f'`{p}`' for p in personas)}")
                raw_exp = cap.get("experience")
                exp = raw_exp if isinstance(raw_exp, dict) else {}
                exp_items = [
                    str(x)
                    for k in ("clients", "design_systems", "screens", "flows", "ui_components")
                    for x in (exp.get(k) or [])
                    if x
                ]
                if exp_items:
                    lines.append(f"- **Experience (`design/*`):** {', '.join(f'`{x}`' for x in exp_items)}")
            invs = (cap.get("technical") or {}).get("invariants") or []
            if invs and not compact_prose:
                lines.append("- **Capability Invariants (`INV-*`):**")
                for inv in invs:
                    lines.append(f"  - `{inv.get('id')}`: {inv.get('rule')}")
            lines.append("")

    # 4. Invariants (Guardrails & Deep)
    if slice_obj.tier in ("guardrails", "deep"):
        lines.append(f"## 🛡️ Active Invariants ({len(slice_obj.invariants)})")
        if not slice_obj.invariants:
            lines.append("*No active invariants linked to this slice.*")
        for inv in slice_obj.invariants:
            iid = inv.get("id", "")
            rule = str(inv.get("rule", ""))
            if compact_prose:
                rule = _clip_text(rule, 120)
            tb = inv.get("test_binding", "None")
            cov = "✓ Covered" if inv.get("has_test_coverage") else "⚠️ Uncovered"
            lines.append(f"- **`{iid}`** [{cov}]: {rule}")
            if tb and tb != "None":
                lines.append(f"  - *Binding:* `{tb}`")
        lines.append("")

    # 5. Policies (Guardrails & Deep)
    if slice_obj.tier in ("guardrails", "deep"):
        lines.append(f"## 📋 Governing Policies ({len(slice_obj.policies)})")
        if not slice_obj.policies:
            lines.append("*No specific governing policies in slice.*")
        for pol in slice_obj.policies:
            pid = pol.get("id", "")
            title = pol.get("title", pid)
            sev = pol.get("severity", "")
            sev_suffix = f" [`{sev}`]" if sev else ""
            lines.append(f"- **`{pid}`** ({title}){sev_suffix}")
        lines.append("")

    # 6. Team Operational Memories (secondary budgeted attachment, omitted when empty)
    if slice_obj.memories:
        lines.append(f"## 🧠 Team Operational Memories ({len(slice_obj.memories)})")
        for mem in slice_obj.memories:
            mid = mem.get("id", "")
            mcat = mem.get("category", "feedback")
            mfresh = mem.get("freshness", "fresh")
            msum = str(mem.get("summary", "") or "")
            if compact_memories:
                msum = _clip_text(msum, 120)
            lines.append(f"- **`{mid}`** ({mcat}, `{mfresh}`): {msum}")
            if slice_obj.tier in ("guardrails", "deep") and not compact_memories:
                mreason = str(mem.get("freshness_reason") or "").strip()
                if mfresh != "fresh" and mreason:
                    lines.append(f"  - *Freshness:* {mreason}")
                mguid = str(mem.get("guidance") or "").strip()
                if mguid:
                    if slice_obj.tier == "guardrails":
                        lines.append(f"  - *Guidance:* {_clip_text(mguid, 220)}")
                    else:
                        lines.append(f"  - *Guidance:* {_clip_text(mguid, 300) if compact_prose else mguid}")
                if slice_obj.tier == "deep":
                    mwhy = str(mem.get("why") or "").strip()
                    if mwhy:
                        lines.append(f"  - *Why:* {_clip_text(mwhy, 200) if compact_prose else mwhy}")
        lines.append("")

    # 7. Security Scope (Stage-0 budgeted attachment, omitted when None)
    if getattr(slice_obj, "security", None) is not None:
        proj_sec = slice_obj._project_security() if hasattr(slice_obj, "_project_security") else slice_obj.security
        if isinstance(proj_sec, dict):
            sec_id = str(proj_sec.get("id") or "")
            sec_status = str(proj_sec.get("status") or "")
            sec_fp = str(proj_sec.get("file_path") or "")
            lines.append(f"## Security Scope ({sec_id})")
            meta_parts: list[str] = []
            if sec_status:
                meta_parts.append(f"**Status:** `{sec_status}`")
            if sec_fp:
                meta_parts.append(f"**Spec:** `{sec_fp}`")
            if meta_parts:
                lines.append(f"- {' | '.join(meta_parts)}")
            env = proj_sec.get("operating_envelope")
            if isinstance(env, dict):
                dep = ", ".join(str(d) for d in (env.get("deployment_model") or []) if d)
                env_parts: list[str] = []
                if dep:
                    env_parts.append(f"deployment=`{dep}`")
                if env.get("network_exposure"):
                    env_parts.append(f"network=`{env['network_exposure']}`")
                if env.get("multi_tenant") is not None:
                    env_parts.append(f"multi_tenant=`{str(bool(env['multi_tenant'])).lower()}`")
                if env_parts:
                    lines.append(f"- **Envelope:** {', '.join(env_parts)}")
                priv = str(env.get("privilege_model") or "").strip()
                if priv:
                    lines.append(f"- **Privilege:** {priv}")
            crossed = proj_sec.get("crossed_boundaries") or []
            if crossed:
                lines.append("- **Crossed Boundaries:**")
                for b in crossed:
                    if not isinstance(b, dict):
                        continue
                    bid = b.get("id", "")
                    btitle = b.get("title", "")
                    mtargets = ", ".join(f"`{t}`" for t in (b.get("matched_targets") or []))
                    m_part = f" [{mtargets}]" if mtargets else ""
                    ctrl = str(b.get("controls") or "").strip()
                    c_part = f" — {ctrl}" if ctrl else ""
                    lines.append(f"  - `{bid}` ({btitle}){m_part}{c_part}")
            oos_list = proj_sec.get("out_of_scope")
            oos_ids = proj_sec.get("out_of_scope_ids")
            if isinstance(oos_list, list) and oos_list:
                lines.append("- **Out of Scope:**")
                for o in oos_list:
                    if not isinstance(o, dict):
                        continue
                    oid = o.get("id", "")
                    threat = str(o.get("threat") or "")
                    reason = str(o.get("reason") or "").strip()
                    deleg = str(o.get("delegated_to") or "").strip()
                    extra = f" — {reason}" if reason else ""
                    if deleg:
                        extra += f" (delegated: {deleg})"
                    lines.append(f"  - `{oid}`: {threat}{extra}")
            elif isinstance(oos_ids, list) and oos_ids:
                lines.append(f"- **Out of Scope:** {', '.join(f'`{oid}`' for oid in oos_ids)}")
            trusted_list = proj_sec.get("trusted")
            if isinstance(trusted_list, list) and trusted_list:
                lines.append("- **Trusted Assumptions:**")
                for tr in trusted_list:
                    if not isinstance(tr, dict):
                        continue
                    tid = tr.get("id", "")
                    subj = str(tr.get("subject") or "")
                    pre = str(tr.get("precondition") or "")
                    lines.append(f"  - `{tid}` ({subj}): {pre}")
            lines.append("")

    # 8. Historically Co-Changed Files (Stage-0 headroom-only inferred hints, omitted when empty)
    if slice_obj.co_changed_files:
        lines.append(f"## 🔁 Historically Co-Changed Files ({len(slice_obj.co_changed_files)}, inferred)")
        for item in slice_obj.co_changed_files:
            cf = item.get("file", "")
            cnt = item.get("count", 0)
            conf = item.get("confidence", 0.0)
            lift = item.get("lift", 0.0)
            src = item.get("source_file", "")
            src_part = f" with `{src}`" if src else ""
            lines.append(f"- **`{cf}`**{src_part} ({cnt}x, conf={conf}, lift={lift})")
        lines.append("")

    lines.append(
        f"> Context Slice generated in {slice_obj.query_latency_ms:.2f}ms | Estimated Tokens: ~{slice_obj.token_estimate}"
    )
    return "\n".join(lines)


def project_tiered_slice_dict(slice_obj: Any) -> dict[str, Any]:
    """Project tier-scoped view of matched architectural entities rather than raw frontmatter (DLT-2026-047)."""
    payload: dict[str, Any] = {
        "query": slice_obj._project_query(),
        "tier": slice_obj.tier,
        "components": [slice_obj._project_component(c, idx) for idx, c in enumerate(slice_obj.components)],
        "contracts": [slice_obj._project_contract(c) for c in slice_obj.contracts],
        "capabilities": [slice_obj._project_capability(c, idx) for idx, c in enumerate(slice_obj.capabilities)],
        "invariants": [slice_obj._project_invariant(i) for i in slice_obj.invariants],
        "policies": [slice_obj._project_policy(p) for p in slice_obj.policies],
        "matched_reasons": (
            {
                k: v[:1]
                for k, v in slice_obj.matched_reasons.items()
                if not (slice_obj.tier == "guardrails" and slice_obj._is_secondary_dependency(k))
            }
            if slice_obj._compact_decisions
            else dict(slice_obj.matched_reasons)
        ),
    }
    if slice_obj.tier in ("guardrails", "deep"):
        payload["provenance_tags"] = slice_obj._project_provenance_tags()
    if slice_obj.memories:
        payload["memories"] = [slice_obj._project_memory(m) for m in slice_obj.memories]
    if getattr(slice_obj, "security", None) is not None:
        proj_sec = slice_obj._project_security()
        if proj_sec is not None:
            payload["security"] = proj_sec
    if slice_obj.co_changed_files:
        payload["co_changed_files"] = [slice_obj._project_cochange_entry(c) for c in slice_obj.co_changed_files]
    payload["query_latency_ms"] = slice_obj.query_latency_ms
    payload["token_estimate"] = slice_obj.token_estimate
    return payload


def enforce_token_budget(
    slice_obj: Any,
    primary_cids: set[str],
    direct_cap_ids: set[str] | None = None,
    direct_inv_ids: set[str] | None = None,
    direct_pol_ids: set[str] | None = None,
    *,
    tier_budgets: dict[str, int] | None = None,
    cochanged_candidates: list[dict[str, Any]] | None = None,
    direct_task_comp_ids: set[str] | None = None,
    direct_rank_map: dict[str, int] | None = None,
) -> None:
    """Enforce rank-ordered token budget truncation for the requested tier across Markdown and JSON (DLT-2026-047)."""
    effective_budgets = tier_budgets if tier_budgets is not None else TIER_TOKEN_BUDGETS
    budget = effective_budgets.get(slice_obj.tier, TIER_TOKEN_BUDGETS.get(slice_obj.tier, 1000))
    slice_obj._prune_matched_reasons()
    slice_obj._invalidate_budget_cache()

    if slice_obj._exceeds_budget(budget) and not slice_obj._compact_query and isinstance(slice_obj.query, dict):
        q_files = slice_obj.query.get("files")
        q_task = slice_obj.query.get("task")
        q_comp = slice_obj.query.get("component")
        has_compactable_query = (
            (isinstance(q_files, list) and (len(q_files) > 1 or (len(q_files) == 1 and len(str(q_files[0])) > 60)))
            or (isinstance(q_task, str) and len(q_task) > 60)
            or (isinstance(q_comp, str) and len(q_comp) > 48)
        )
        if has_compactable_query:
            slice_obj._compact_query = True
            slice_obj._invalidate_budget_cache()

    expanded_prefixes = getattr(slice_obj, "_EXPANDED_REASON_PREFIXES", _EXPANDED_REASON_PREFIXES)
    if slice_obj._exceeds_budget(budget) and not slice_obj._compact_reasons and slice_obj.matched_reasons:
        has_expanded_reasons = any(k.startswith(expanded_prefixes) for k in slice_obj.matched_reasons)
        reason_chars = sum(len(str(r)) for rs in slice_obj.matched_reasons.values() for r in rs)
        if has_expanded_reasons or len(slice_obj.matched_reasons) > 4 or reason_chars > 250:
            slice_obj._compact_reasons = True
            slice_obj._prune_matched_reasons()
            slice_obj._invalidate_budget_cache()

    original_memories = list(slice_obj.memories)
    original_security = getattr(slice_obj, "security", None)
    orig_sec_id = str(original_security.get("id") or "") if isinstance(original_security, dict) else ""
    saved_sec_reason = (
        list(slice_obj.matched_reasons[orig_sec_id])
        if orig_sec_id and orig_sec_id in slice_obj.matched_reasons
        else None
    )
    saved_sec_prov = (
        dict(slice_obj.provenance_tags[orig_sec_id])
        if orig_sec_id and orig_sec_id in slice_obj.provenance_tags
        else None
    )

    def _compact_source_paths_step(target_level: int) -> None:
        if slice_obj._exceeds_budget(budget) and slice_obj._compact_source_paths < target_level:
            has_long_sp = any(
                (isinstance(sp := c.get("source_path"), list) and len(sp) > 1) or (isinstance(sp, str) and len(sp) > 72)
                for c in slice_obj.components
            )
            if has_long_sp:
                slice_obj._compact_source_paths = target_level
                slice_obj._invalidate_budget_cache()

    def _is_sole_security_slice() -> bool:
        return (
            getattr(slice_obj, "security", None) is not None
            and not slice_obj.components
            and not slice_obj.contracts
            and not slice_obj.capabilities
            and not slice_obj.invariants
            and not slice_obj.policies
        )

    def _shrink_sole_security_to_budget() -> None:
        """Progressively trim a sole/explicit security payload within budget without ever dropping it to None."""
        sec = getattr(slice_obj, "security", None)
        if not isinstance(sec, dict):
            return
        if not slice_obj._compact_security:
            slice_obj._compact_security = True
            slice_obj._invalidate_budget_cache()
            if not slice_obj._exceeds_budget(budget):
                return
        raw_env = sec.get("operating_envelope")
        env = dict(raw_env) if isinstance(raw_env, dict) else {}
        if isinstance(env.get("privilege_model"), str) and len(env["privilege_model"]) > 80:
            env["privilege_model"] = _clip_text(env["privilege_model"], 80)
        raw_oos = sec.get("out_of_scope")
        if isinstance(raw_oos, list):
            oos_ids = [str(o.get("id") or "") for o in raw_oos if isinstance(o, dict) and o.get("id")]
        else:
            oos_ids = [str(oid) for oid in (sec.get("out_of_scope_ids") or []) if oid]
        trimmed: dict[str, Any] = {
            "id": str(sec.get("id") or ""),
            "file_path": str(sec.get("file_path") or ""),
            "operating_envelope": env,
            "crossed_boundaries": [
                {
                    "id": str(b.get("id") or ""),
                    "title": _clip_text(str(b.get("title") or ""), 48),
                    "matched_targets": list(b.get("matched_targets") or []),
                }
                for b in (sec.get("crossed_boundaries") or [])
                if isinstance(b, dict)
            ],
            "out_of_scope_ids": oos_ids,
        }
        slice_obj.security = trimmed
        slice_obj._invalidate_budget_cache()
        if not slice_obj._exceeds_budget(budget):
            return
        while trimmed["crossed_boundaries"] and slice_obj._exceeds_budget(budget):
            trimmed["crossed_boundaries"].pop()
            slice_obj._invalidate_budget_cache()
        while trimmed["out_of_scope_ids"] and slice_obj._exceeds_budget(budget):
            trimmed["out_of_scope_ids"].pop()
            slice_obj._invalidate_budget_cache()
        if slice_obj._exceeds_budget(budget) and isinstance(env.get("privilege_model"), str) and env["privilege_model"]:
            env["privilege_model"] = _clip_text(env["privilege_model"], 40)
            slice_obj._invalidate_budget_cache()
        if slice_obj._exceeds_budget(budget) and "privilege_model" in env:
            env["privilege_model"] = ""
            slice_obj._invalidate_budget_cache()
        if (
            slice_obj._exceeds_budget(budget)
            and isinstance(env.get("deployment_model"), list)
            and len(env["deployment_model"]) > 2
        ):
            env["deployment_model"] = env["deployment_model"][:2]
            slice_obj._invalidate_budget_cache()

    def _prune_memories_first() -> None:
        # Stage 0: Drop untargeted global memories, then compact/stash security scope, then
        # compact/pop anchored memories — always before touching any architectural entity or invariant.
        if not slice_obj._exceeds_budget(budget):
            return
        if slice_obj.memories:
            for idx in range(len(slice_obj.memories) - 1, -1, -1):
                if slice_obj.memories[idx].get("match_scope") == "global":
                    slice_obj._pop_item(slice_obj.memories, idx)
                    if not slice_obj._exceeds_budget(budget):
                        return
        if _is_sole_security_slice():
            if slice_obj.memories and not slice_obj._compact_memories and slice_obj._exceeds_budget(budget):
                slice_obj._compact_memories = True
                slice_obj._invalidate_budget_cache()
                if not slice_obj._exceeds_budget(budget):
                    return
            while slice_obj.memories and slice_obj._exceeds_budget(budget):
                slice_obj._pop_item(slice_obj.memories)
            if slice_obj._exceeds_budget(budget):
                _shrink_sole_security_to_budget()
            return
        if getattr(slice_obj, "security", None) is not None and slice_obj._exceeds_budget(budget):
            if not slice_obj._compact_security:
                slice_obj._compact_security = True
                slice_obj._invalidate_budget_cache()
                if not slice_obj._exceeds_budget(budget):
                    return
            slice_obj.security = None
            slice_obj._compact_security = False
            slice_obj._invalidate_budget_cache()
            if not slice_obj._exceeds_budget(budget):
                return
        if slice_obj.memories and not slice_obj._compact_memories and slice_obj._exceeds_budget(budget):
            slice_obj._compact_memories = True
            slice_obj._invalidate_budget_cache()
            if not slice_obj._exceeds_budget(budget):
                return
        while slice_obj.memories and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.memories)

    def _backfill_memories_into_headroom() -> None:
        # After architectural pruning settles, backfill highest-ranked anchored memories into unused
        # headroom without ever exceeding budget, restoring shed globals, or evicting architectural entities.
        if (
            not original_memories
            or len(slice_obj.memories) >= len(original_memories)
            or slice_obj._exceeds_budget(budget)
        ):
            return
        present_ids = {str(m.get("id") or "") for m in slice_obj.memories}
        anchored_missing = [
            m
            for m in original_memories
            if m.get("match_scope") != "global" and str(m.get("id") or "") not in present_ids
        ]
        if not anchored_missing:
            return
        if not slice_obj.memories:
            slice_obj._compact_memories = False
            slice_obj._invalidate_budget_cache()
        added_any = False
        for cand in anchored_missing:
            slice_obj.memories.append(cand)
            slice_obj._invalidate_budget_cache()
            if slice_obj._exceeds_budget(budget):
                slice_obj.memories.pop()
                slice_obj._invalidate_budget_cache()
            else:
                added_any = True
        if not added_any and not slice_obj._compact_memories:
            slice_obj._compact_memories = True
            slice_obj._invalidate_budget_cache()
            for cand in anchored_missing:
                slice_obj.memories.append(cand)
                slice_obj._invalidate_budget_cache()
                if slice_obj._exceeds_budget(budget):
                    slice_obj.memories.pop()
                    slice_obj._invalidate_budget_cache()

    def _backfill_security_into_headroom() -> None:
        # After Stage 3 and anchored memories settle, restore full (else compact) security scope
        # strictly into unused headroom ahead of co_changed_files with 0% primary/invariant/memory displacement.
        if original_security is None or slice_obj._exceeds_budget(budget):
            return
        if slice_obj.security is not None and not slice_obj._compact_security:
            return
        prev_security = slice_obj.security
        prev_compact = slice_obj._compact_security
        prev_reason = slice_obj.matched_reasons.get(orig_sec_id) if orig_sec_id else None
        prev_prov = slice_obj.provenance_tags.get(orig_sec_id) if orig_sec_id else None

        def _restore_sec_meta() -> None:
            if orig_sec_id:
                if saved_sec_reason is not None and orig_sec_id not in slice_obj.matched_reasons:
                    slice_obj.matched_reasons[orig_sec_id] = list(saved_sec_reason)
                if saved_sec_prov is not None and orig_sec_id not in slice_obj.provenance_tags:
                    slice_obj.provenance_tags[orig_sec_id] = dict(saved_sec_prov)

        def _revert_sec_meta() -> None:
            if orig_sec_id:
                if prev_reason is None:
                    slice_obj.matched_reasons.pop(orig_sec_id, None)
                else:
                    slice_obj.matched_reasons[orig_sec_id] = prev_reason
                if prev_prov is None:
                    slice_obj.provenance_tags.pop(orig_sec_id, None)
                else:
                    slice_obj.provenance_tags[orig_sec_id] = prev_prov

        slice_obj.security = original_security
        slice_obj._compact_security = False
        _restore_sec_meta()
        slice_obj._invalidate_budget_cache()
        if not slice_obj._exceeds_budget(budget):
            return
        if prev_security is None:
            slice_obj._compact_security = True
            slice_obj._invalidate_budget_cache()
            if not slice_obj._exceeds_budget(budget):
                return
        slice_obj.security = prev_security
        slice_obj._compact_security = prev_compact
        _revert_sec_meta()
        slice_obj._invalidate_budget_cache()

    if slice_obj.tier == "anchor":
        slice_obj.capabilities = []
        slice_obj.invariants = []
        slice_obj.policies = []
        slice_obj._prune_matched_reasons()
        slice_obj._invalidate_budget_cache()
        _prune_memories_first()
        if slice_obj._exceeds_budget(budget) and primary_cids:
            slice_obj.components = [
                c for c in slice_obj.components if c.get("id") in primary_cids
            ] or slice_obj.components[:1]
            slice_obj._prune_matched_reasons()
            slice_obj._invalidate_budget_cache()
        while len(slice_obj.contracts) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.contracts)
        while len(slice_obj.components) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.components)
        if slice_obj._exceeds_budget(budget):
            slice_obj._compress_verbose_fields_in_place(primary_cids)
        if slice_obj._exceeds_budget(budget):
            slice_obj._compress_verbose_fields_in_place(primary_cids)
        while len(slice_obj.contracts) > 0 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.contracts)
        if slice_obj._exceeds_budget(budget) and not slice_obj._compact_decisions:
            slice_obj._compact_decisions = True
            slice_obj._prune_matched_reasons()
            slice_obj._invalidate_budget_cache()
        _compact_source_paths_step(1)
        if slice_obj._exceeds_budget(budget) and not slice_obj._drop_anchor_decisions:
            slice_obj._drop_anchor_decisions = True
            slice_obj._invalidate_budget_cache()
        _compact_source_paths_step(2)
        slice_obj._prune_matched_reasons()
        slice_obj._invalidate_budget_cache()
        _backfill_memories_into_headroom()
        _backfill_security_into_headroom()
        slice_obj._invalidate_budget_cache()
        slice_obj.token_estimate = slice_obj._estimate_tokens()
        return

    direct_caps = direct_cap_ids or set()
    direct_invs = direct_inv_ids or set()
    direct_pols = direct_pol_ids or set()
    has_non_comp_direct = bool(direct_caps or direct_invs or direct_pols)

    def _pop_non_direct(items: list[dict[str, Any]], keep_ids: set[str], min_len: int) -> None:
        if len(items) <= min_len or not slice_obj._exceeds_budget(budget):
            return
        for idx in range(len(items) - 1, -1, -1):
            if len(items) <= min_len:
                break
            if items[idx].get("id", "") not in keep_ids:
                slice_obj._pop_item(items, idx)
                if not slice_obj._exceeds_budget(budget):
                    break

    # Stage 0: Prune secondary team memories and security scope before touching architectural entities.
    _prune_memories_first()

    # Stage 1a: Progressively compress verbose prose fields (invariant rules and primary tail DEC-* narratives)
    # before evicting invariants, policies, or capabilities (for task-only guardrails queries, also compact
    # secondary metadata before dropping direct matched components or invariants).
    if slice_obj._exceeds_budget(budget):
        slice_obj._compress_verbose_fields_in_place(primary_cids)
    if slice_obj._exceeds_budget(budget) and not slice_obj._compact_primary_decisions:
        slice_obj._compress_verbose_fields_in_place(primary_cids)

    if slice_obj.tier == "guardrails" and direct_task_comp_ids:
        if slice_obj._exceeds_budget(budget):
            slice_obj._compress_verbose_fields_in_place(primary_cids)
        _pop_non_direct(slice_obj.invariants, direct_invs, min_len=3)
        _pop_non_direct(slice_obj.components, direct_task_comp_ids, min_len=1)
        _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=1)
        _pop_non_direct(slice_obj.policies, direct_pols, min_len=1)
        if slice_obj._exceeds_budget(budget) and not slice_obj._compact_decisions:
            slice_obj._compact_decisions = True
            slice_obj._prune_matched_reasons()
            slice_obj._invalidate_budget_cache()
        _pop_non_direct(slice_obj.invariants, direct_invs, min_len=1)
        while len(slice_obj.contracts) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.contracts)
        while len(slice_obj.policies) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.policies)
        while len(slice_obj.capabilities) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.capabilities)
        # Universal rank-ordered Stage 2: evict the lowest-ranked tail direct item across
        # (invariants, components) while preserving at least 1 item per matched section.
        rank_lookup = direct_rank_map or {}
        while slice_obj._exceeds_budget(budget):
            candidates: list[tuple[int, int, list[dict[str, Any]]]] = []
            for sec_pri, lst in ((0, slice_obj.invariants), (1, slice_obj.components)):
                if len(lst) > 1:
                    tail_id = str(lst[-1].get("id") or "")
                    rk = rank_lookup.get(tail_id, 500 + len(lst))
                    candidates.append((rk, sec_pri, lst))
            if not candidates:
                break
            candidates.sort(key=lambda item: (-item[0], -item[1]))
            slice_obj._pop_item(candidates[0][2])
    else:
        # Stage 1b: Trim 1-hop expanded (non-direct) entities before touching any direct query matches.
        _pop_non_direct(slice_obj.invariants, direct_invs, min_len=3)
        _pop_non_direct(
            slice_obj.components, primary_cids, min_len=1 if has_non_comp_direct else max(4, len(primary_cids) + 3)
        )
        _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=3)

        if not has_non_comp_direct and any(
            len(collect_component_decisions(c)) > 3 for c in slice_obj.components if c.get("id") in primary_cids
        ):
            _pop_non_direct(slice_obj.components, primary_cids, min_len=max(1, len(primary_cids)))
            _pop_non_direct(slice_obj.policies, direct_pols, min_len=1)
            _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=1)

        _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=2)
        _pop_non_direct(slice_obj.policies, direct_pols, min_len=1)
        if slice_obj.tier == "guardrails" and slice_obj._exceeds_budget(budget):
            _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=1)
            if slice_obj._exceeds_budget(budget) and not slice_obj._compact_decisions:
                slice_obj._compact_decisions = True
                slice_obj._invalidate_budget_cache()
        _pop_non_direct(slice_obj.invariants, direct_invs, min_len=2)
        _pop_non_direct(slice_obj.invariants, direct_invs, min_len=1)
        _pop_non_direct(slice_obj.capabilities, direct_caps, min_len=1)

        # If still over budget and direct invariant/capability/policy matches exist, compact decision prose
        # and trim lower-ranked tail components before evicting direct matches.
        if has_non_comp_direct and slice_obj._exceeds_budget(budget):
            if slice_obj.tier == "guardrails":
                slice_obj._compact_decisions = True
                slice_obj._invalidate_budget_cache()
            while len(slice_obj.components) > 1 and slice_obj._exceeds_budget(budget):
                slice_obj._pop_item(slice_obj.components)

        # Stage 2: If still over budget, trim lowest-ranked tail items while keeping primary components intact.
        while len(slice_obj.invariants) > 3 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.invariants)

        while len(slice_obj.policies) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.policies)

        while len(slice_obj.invariants) > 2 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.invariants)

        while len(slice_obj.capabilities) > 2 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.capabilities)

        while len(slice_obj.invariants) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.invariants)

        while len(slice_obj.capabilities) > 1 and slice_obj._exceeds_budget(budget):
            slice_obj._pop_item(slice_obj.capabilities)

    # Stage 3: If still over budget, trim remaining non-primary 1-hop components, compact secondary metadata, and compact decisions.
    if slice_obj._exceeds_budget(budget):
        _pop_non_direct(slice_obj.components, primary_cids, min_len=1)
    if slice_obj._exceeds_budget(budget):
        slice_obj._compress_verbose_fields_in_place(primary_cids)
    if slice_obj._exceeds_budget(budget) and not slice_obj._compact_decisions:
        slice_obj._compact_decisions = True
        slice_obj._invalidate_budget_cache()
    while len(slice_obj.contracts) > 1 and slice_obj._exceeds_budget(budget):
        slice_obj._pop_item(slice_obj.contracts)
    while len(slice_obj.components) > 1 and slice_obj._exceeds_budget(budget):
        slice_obj._pop_item(slice_obj.components)
    _compact_source_paths_step(1)
    _compact_source_paths_step(2)

    slice_obj._prune_matched_reasons()
    slice_obj._invalidate_budget_cache()
    _backfill_memories_into_headroom()
    slice_obj._invalidate_budget_cache()
    _backfill_security_into_headroom()
    slice_obj._invalidate_budget_cache()
    # Attach inferred co-change file hints strictly into remaining headroom after anchored memories and security,
    # ensuring 0% displacement of primary entities, contracts, capabilities, policies, invariants, memories, or security.
    cochange_cap = COCHANGE_TIER_CAPS.get(slice_obj.tier, 0)
    if cochanged_candidates and cochange_cap > 0 and not slice_obj._exceeds_budget(budget):
        for cand in cochanged_candidates[:cochange_cap]:
            slice_obj.co_changed_files.append(cand)
            slice_obj._invalidate_budget_cache()
            if slice_obj._exceeds_budget(budget):
                slice_obj.co_changed_files.pop()
                slice_obj._invalidate_budget_cache()
                break
    slice_obj._invalidate_budget_cache()
    slice_obj.token_estimate = slice_obj._estimate_tokens()
