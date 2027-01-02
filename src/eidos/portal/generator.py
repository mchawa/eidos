"""Unified data generator synthesizing living specifications into the Web Portal data model."""

import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import (
    extract_markdown_section_summary,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import _safe_resolve_or_none, load_project
from eidos.portal.design_payload import _extract_design_systems as _extract_design_systems
from eidos.portal.explorations import (
    _ANY_MD_HEADING_RE as _ANY_MD_HEADING_RE,
)
from eidos.portal.explorations import (
    _add_unique as _add_unique,
)
from eidos.portal.explorations import (
    _coerce_portal_str,
    _coerce_portal_str_list,
)
from eidos.portal.explorations import (
    _extract_exploration_fields as _extract_exploration_fields,
)
from eidos.portal.explorations import (
    _extract_exploration_summary as _extract_exploration_summary,
)
from eidos.portal.explorations import (
    _extract_subsection_summary as _extract_subsection_summary,
)
from eidos.portal.explorations import (
    _first_subsection_paragraph as _first_subsection_paragraph,
)
from eidos.portal.explorations import (
    _parse_exit_criteria_section as _parse_exit_criteria_section,
)
from eidos.portal.explorations import (
    _resolve_portal_roots as _resolve_portal_roots,
)
from eidos.portal.explorations import (
    _scan_any_heading_sections as _scan_any_heading_sections,
)
from eidos.portal.explorations import (
    _strip_fenced_blocks as _strip_fenced_blocks,
)
from eidos.portal.mermaid import (
    GENERIC_TIERS as GENERIC_TIERS,
)
from eidos.portal.mermaid import (
    _classify_container_tier,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
    _humanize_token,
)
from eidos.portal.mermaid import (
    _extract_or_generate_flow_mermaid as _extract_or_generate_flow_mermaid,
)
from eidos.portal.mermaid import (
    _generate_screen_state_mermaid as _generate_screen_state_mermaid,
)

_INVARIANT_DOC_DEFAULTS: dict[str, tuple[str, str, str]] = {
    "product/policy": ("policy", "governance", "Policy invariant rule."),
    "product/capability": ("capability", "capability", ""),
    "design/ui-component": ("ui_component", "design", "UI component invariant."),
    "tech/component": ("component", "architecture", "Component technical invariant."),
}
_DEFAULT_INVARIANT_META: tuple[str, str, str] = (
    "container",
    "architecture",
    "Container operational invariant.",
)


def _coerce_invariant_entries(raw_invs: Any) -> list[dict[str, Any]]:
    """Normalize a frontmatter invariants list, coercing scalar text fields to strings."""
    if not isinstance(raw_invs, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_invs:
        if not isinstance(item, dict):
            continue
        inv_copy = dict(item)
        inv_copy["id"] = _coerce_portal_str(inv_copy.get("id"))
        inv_copy["rule"] = _coerce_portal_str(inv_copy.get("rule"))
        if "test_binding" in inv_copy:
            inv_copy["test_binding"] = _coerce_portal_str(inv_copy.get("test_binding"))
        out.append(inv_copy)
    return out


def _coerce_decision_entry(dec: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single frontmatter decision dict so text fields are strings."""
    d_entry = dict(dec)
    for field in ("id", "title", "decision", "rationale"):
        if field in d_entry:
            d_entry[field] = _coerce_portal_str(d_entry.get(field))
    if "graduated_from" in d_entry:
        d_entry["graduated_from"] = _coerce_portal_str(d_entry.get("graduated_from"))
    if "rejected_alternatives" in d_entry:
        raw_alts = d_entry.get("rejected_alternatives")
        norm_alts: list[Any] = []
        if isinstance(raw_alts, list):
            for ra in raw_alts:
                if isinstance(ra, dict):
                    ra_copy = dict(ra)
                    if "option" in ra_copy:
                        ra_copy["option"] = _coerce_portal_str(ra_copy.get("option"))
                    if "reason_rejected" in ra_copy:
                        ra_copy["reason_rejected"] = _coerce_portal_str(ra_copy.get("reason_rejected"))
                    norm_alts.append(ra_copy)
                else:
                    coerced_alt = _coerce_portal_str(ra).strip()
                    if coerced_alt:
                        norm_alts.append(coerced_alt)
        d_entry["rejected_alternatives"] = norm_alts
    return d_entry


def _coerce_decision_entries(raw_decs: Any) -> list[dict[str, Any]]:
    """Normalize a frontmatter decisions list, coercing scalar text fields to strings."""
    if not isinstance(raw_decs, list):
        return []
    return [_coerce_decision_entry(x) for x in raw_decs if isinstance(x, dict)]


def _coerce_optional_portal_str(value: Any) -> str | None:
    """Coerce a non-None YAML scalar to a non-empty string, or return None for None/blank/containers."""
    coerced = _coerce_portal_str(value)
    return coerced if coerced else None


def _coerce_resolved_ref_list(raw_val: Any, resolve_ref_id: Any, source_file_path: str | None) -> list[str]:
    """Coerce a frontmatter reference field (list or single scalar) into a resolved list of strings."""
    if isinstance(raw_val, list):
        return [
            resolve_ref_id(ref_str, source_file_path=source_file_path) or ref_str
            for item in raw_val
            if (ref_str := _coerce_portal_str(item).strip())
        ]
    single = _coerce_portal_str(raw_val).strip()
    return [resolve_ref_id(single, source_file_path=source_file_path) or single] if single else []


def _coerce_mutation_entries(raw_muts: Any) -> list[dict[str, Any]]:
    """Normalize a frontmatter mutations list so every SpecMutation scalar field is strictly a string."""
    if not isinstance(raw_muts, list):
        return []
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

    out: list[dict[str, Any]] = []
    for item in raw_muts:
        if not isinstance(item, dict):
            continue
        nm = normalize_delta_mutation(item)
        for m_field in ("operation", "target", "title", "details", "entity_type"):
            if m_field in nm:
                nm[m_field] = _coerce_portal_str(nm.get(m_field))
        if "expect" in nm and not isinstance(nm["expect"], dict):
            nm.pop("expect", None)
        out.append(nm)
    return out


def build_validation_summary(report: ValidationReport, repo_root_resolved: Path) -> dict[str, Any]:
    """Serialize a ``ValidationReport`` into a repository-relative JSON validation summary."""
    normalized_schema_errors: dict[str, list[str]] = {}
    for raw_err_path, err_list in (report.schema_errors or {}).items():
        norm_err_path = _to_repo_rel_posix(raw_err_path, repo_root_resolved)
        normalized_schema_errors.setdefault(norm_err_path, []).extend(err_list)
    return {
        "is_clean": report.is_clean,
        "total_docs": report.total_docs,
        "valid_docs": report.valid_docs,
        "schema_errors": normalized_schema_errors,
        "broken_references": report.broken_references,
        "warnings": list(report.warnings),
        "warning_count": len(report.warnings),
    }


def _to_repo_rel_posix(raw_path: str | Path, repo_root_resolved: Path) -> str:
    """Normalize a path to a repository-relative POSIX string when inside repo_root."""
    p = Path(raw_path)
    if p.is_absolute():
        resolved = _safe_resolve_or_none(p)
        if resolved is not None and resolved.is_relative_to(repo_root_resolved):
            return resolved.relative_to(repo_root_resolved).as_posix()
        if p.is_relative_to(repo_root_resolved):
            return p.relative_to(repo_root_resolved).as_posix()
        return p.as_posix()
    posix_str = p.as_posix()
    while posix_str.startswith("./"):
        posix_str = posix_str[2:]
    return posix_str


def _build_portal_architecture_payload(
    specs_by_type: dict[str, list[dict[str, Any]]],
    conn: Any,
    resolve_ref_id: Any,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, list[str]]]:
    """Assemble portal contracts, C4 containers/internal components, and domain-to-capability edges."""
    ast_consumes_by_comp: dict[str, list[str]] = {}
    ast_depends_by_cnt: dict[str, list[str]] = {}
    comp_to_cnt: dict[str, str] = {}
    dom_to_caps: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type IN ('consumes_api', 'depends_on', 'part_of', 'realizes');"
    ).fetchall():
        src = str(r["source_id"] or "")
        dst = str(r["target_id"] or "")
        rel = r["rel_type"]
        if rel == "consumes_api":
            _add_unique(ast_consumes_by_comp.setdefault(src, []), dst)
        elif rel == "depends_on" and src.startswith("CNT-") and dst.startswith("CNT-") and src != dst:
            _add_unique(ast_depends_by_cnt.setdefault(src, []), dst)
        elif rel == "part_of":
            comp_to_cnt[src] = dst
        elif rel == "realizes" and src.startswith("CAP-"):
            _add_unique(dom_to_caps.setdefault(dst, []), src)

    contracts: list[dict[str, Any]] = []
    for ct in specs_by_type.get("tech/contract", []):
        fm = ct["frontmatter"]
        ct_id = _coerce_portal_str(ct.get("id"))
        ct_path = _coerce_portal_str(ct.get("path")) or None
        custom_proto = _coerce_portal_str(fm.get("custom_protocol")).strip()
        contracts.append(
            {
                "id": ct_id,
                "title": _coerce_portal_str(ct.get("title"), ct_id),
                "protocol": _coerce_portal_str(fm.get("protocol"), "cli_args"),
                "custom_protocol": custom_proto or None,
                "container": resolve_ref_id(_coerce_portal_str(fm.get("container"), "N/A"), source_file_path=ct_path)
                or "N/A",
                "specification_file": _coerce_portal_str(fm.get("specification_file"), "N/A"),
                "description": ct["body"],
            }
        )

    components_by_container: dict[str, list[dict[str, Any]]] = {}
    for pc in specs_by_type.get("tech/component", []):
        p_fm = pc.get("frontmatter", {})
        pc_id = _coerce_portal_str(pc.get("id"))
        pc_path = _coerce_portal_str(pc.get("path")) or None
        target_cnt = comp_to_cnt.get(pc_id) or resolve_ref_id(
            _coerce_portal_str(p_fm.get("container")), source_file_path=pc_path
        )
        comp_resp = extract_markdown_section_summary(pc.get("body", ""), r"^Responsibility$")
        raw_p_src = p_fm.get("source_path", "")
        coerced_p_src: str | list[str] = (
            _coerce_portal_str_list(raw_p_src) if isinstance(raw_p_src, list) else _coerce_portal_str(raw_p_src)
        )
        raw_p_domain = _coerce_portal_str(p_fm.get("domain"))
        comp_item_dict = {
            "id": pc_id,
            "title": _coerce_portal_str(p_fm.get("title"), pc_id),
            "responsibility": comp_resp,
            "source_path": coerced_p_src,
            "file_path": pc.get("path", ""),
            "spec_path": pc.get("path", ""),
            "domain": resolve_ref_id(raw_p_domain, source_file_path=pc_path) if raw_p_domain else "",
            "dependencies": list(ast_consumes_by_comp.get(pc_id, [])),
            "consumes_components": list(ast_consumes_by_comp.get(pc_id, [])),
            "invariants": _coerce_invariant_entries(p_fm.get("invariants")),
            "decisions": _coerce_decision_entries(p_fm.get("decisions")),
            "status": _coerce_portal_str(p_fm.get("status"), "active"),
            "description": pc.get("body", ""),
        }
        if target_cnt:
            components_by_container.setdefault(target_cnt, []).append(comp_item_dict)

    def _coerce_contract_refs(raw_val: Any, source_file_path: str | None) -> list[str]:
        if isinstance(raw_val, list):
            refs: list[str] = []
            for item in raw_val:
                if isinstance(item, dict):
                    s = _coerce_portal_str(item.get("id")).strip()
                else:
                    s = _coerce_portal_str(item).strip()
                if s:
                    refs.append(resolve_ref_id(s, source_file_path=source_file_path))
            return refs
        val = _coerce_portal_str(raw_val).strip()
        return [resolve_ref_id(val, source_file_path=source_file_path)] if val else []

    components: list[dict[str, Any]] = []
    for c in specs_by_type.get("tech/container", []):
        fm = c["frontmatter"]
        doc_id = _coerce_portal_str(c.get("id"))
        c_path = _coerce_portal_str(c.get("path")) or None
        raw_src = fm.get("source_path", "N/A")
        src_path_str = (
            ", ".join(_coerce_portal_str_list(raw_src))
            if isinstance(raw_src, list)
            else _coerce_portal_str(raw_src, "N/A")
        )
        resp = (
            extract_markdown_section_summary(c.get("body", ""), r"^Architectural Boundary$")
            or f"Core architectural container for {doc_id}."
        )
        internal_components = [dict(pc_dict) for pc_dict in components_by_container.get(doc_id, [])]

        raw_ctrs = fm.get("contracts")
        norm_ctrs: dict[str, Any] = {}
        if isinstance(raw_ctrs, dict):
            for ck, cv in raw_ctrs.items():
                if ck in ("provides", "consumes"):
                    norm_ctrs[ck] = _coerce_contract_refs(cv, c_path)
                else:
                    norm_ctrs[ck] = cv

        comp_dict = {
            "id": doc_id,
            "title": _coerce_portal_str(fm.get("title"), doc_id),
            "container_type": _coerce_portal_str(fm.get("container_type"), "library"),
            "runtime": _coerce_portal_str(fm.get("runtime"), "N/A"),
            "source_path": src_path_str,
            "domain": resolve_ref_id(_coerce_portal_str(fm.get("domain"), "N/A"), source_file_path=c_path) or "N/A",
            "responsibility": resp,
            "summary": resp,
            "internal_components": internal_components,
            "dependencies": {
                "internal_containers": list(ast_depends_by_cnt.get(doc_id, [])),
                "external_services": [],
            },
            "contracts": norm_ctrs,
            "invariants": _coerce_invariant_entries(fm.get("invariants")),
            "decisions": _coerce_decision_entries(fm.get("decisions")),
            "tier": _coerce_portal_str(fm.get("tier")) or None,
            "description": c["body"],
        }
        tier_id, tier_name = _classify_container_tier(comp_dict)
        comp_dict["tier"] = tier_id
        comp_dict["tier_name"] = tier_name
        components.append(comp_dict)

    return contracts, components, dom_to_caps


def _build_portal_business_payload(
    specs_by_type: dict[str, list[dict[str, Any]]],
    dom_to_caps: dict[str, list[str]],
    resolve_ref_id: Any,
    arch_idx: Any,
    specs: list[dict[str, Any]],
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Assemble portal domains, capabilities, personas, policies, and indexed invariants."""
    domains: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/domain", []):
        d = dict(s["frontmatter"])
        d["id"] = _coerce_portal_str(d.get("id")) or _coerce_portal_str(s.get("id"))
        d["title"] = _coerce_portal_str(d.get("title")) or _coerce_portal_str(s.get("title")) or d["id"]
        d["type"] = _coerce_portal_str(d.get("type"), "product/domain")
        if "classification" in d:
            d["classification"] = _coerce_portal_str(d.get("classification"))
        if "status" in d:
            d["status"] = _coerce_portal_str(d.get("status"))
        if "boundaries" in d:
            raw_bnd = d.get("boundaries")
            bnd = dict(raw_bnd) if isinstance(raw_bnd, dict) else {}
            if "responsibilities" in bnd:
                bnd["responsibilities"] = _coerce_portal_str_list(bnd.get("responsibilities"))
            if "out_of_scope" in bnd:
                bnd["out_of_scope"] = _coerce_portal_str_list(bnd.get("out_of_scope"))
            d["boundaries"] = bnd
        if "decisions" in d:
            d["decisions"] = _coerce_decision_entries(d.get("decisions"))
        d["body"] = s.get("body", "")
        d["path"] = s.get("path", "")
        d["mission"] = (
            extract_markdown_section_summary(s.get("body", ""), r"^Domain Vision$")
            or f"Bounded strategic context {d.get('title', d['id'])}."
        )
        d["capabilities"] = list(dom_to_caps.get(d["id"], []))
        domains.append(d)

    capabilities: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/capability", []):
        c = dict(s["frontmatter"])
        c["id"] = _coerce_portal_str(c.get("id")) or _coerce_portal_str(s.get("id"))
        c["type"] = _coerce_portal_str(c.get("type"), "product/capability")
        s_path = _coerce_portal_str(s.get("path")) or None
        raw_cap_domain = _coerce_portal_str(c.get("domain")).strip()
        if raw_cap_domain:
            c["domain"] = resolve_ref_id(raw_cap_domain, source_file_path=s_path) or raw_cap_domain
        elif "domain" in c:
            c["domain"] = ""
        if "status" in c:
            c["status"] = _coerce_portal_str(c.get("status"))
        if "version" in c:
            c["version"] = _coerce_portal_str(c.get("version"))
        if "business" in c:
            raw_biz = c.get("business")
            biz = dict(raw_biz) if isinstance(raw_biz, dict) else {}
            if "jtbd" in biz:
                biz["jtbd"] = _coerce_portal_str(biz.get("jtbd"))
            if "policies" in biz:
                biz["policies"] = _coerce_resolved_ref_list(biz.get("policies"), resolve_ref_id, s_path)
            if "personas" in biz:
                biz["personas"] = _coerce_resolved_ref_list(biz.get("personas"), resolve_ref_id, s_path)
            c["business"] = biz
        c["body"] = s.get("body", "")
        c["path"] = s.get("path", "")
        c["title"] = _coerce_portal_str(c.get("title")) or _coerce_portal_str(s.get("title")) or c["id"] or "Capability"
        c["summary"] = extract_markdown_section_summary(s.get("body", ""), r"^Job To Be Done\b")
        raw_tech = c.get("technical")
        tech_dict = dict(raw_tech) if isinstance(raw_tech, dict) else {}
        if "technical" in c or tech_dict:
            for list_key in ("containers", "components", "contracts"):
                if list_key in tech_dict:
                    tech_dict[list_key] = _coerce_portal_str_list(tech_dict.get(list_key))
            if "invariants" in tech_dict:
                tech_dict["invariants"] = _coerce_invariant_entries(tech_dict.get("invariants"))
            c["technical"] = tech_dict
        c["invariants"] = _coerce_invariant_entries(tech_dict.get("invariants"))
        if "decisions" in c:
            c["decisions"] = _coerce_decision_entries(c.get("decisions"))
        capabilities.append(c)

    personas: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/persona", []):
        p = dict(s["frontmatter"])
        p["id"] = _coerce_portal_str(p.get("id")) or _coerce_portal_str(s.get("id"))
        p["title"] = _coerce_portal_str(p.get("title")) or _coerce_portal_str(s.get("title")) or p["id"] or "Persona"
        p["type"] = _coerce_portal_str(p.get("type"), "product/persona")
        if "status" in p:
            p["status"] = _coerce_portal_str(p.get("status"))
        p["body"] = s.get("body", "")
        p["path"] = s.get("path", "")
        raw_role = _coerce_portal_str(p.get("role_type")).strip()
        if "role_type" in p:
            p["role_type"] = raw_role
        p["role"] = raw_role.replace("_", " ").title() if raw_role else "Actor Persona"
        p["archetype"] = raw_role if raw_role else "persona"
        for list_key in ("goals", "pain_points", "interaction_modes"):
            if list_key in p:
                p[list_key] = _coerce_portal_str_list(p.get(list_key))
        if "decisions" in p:
            p["decisions"] = _coerce_decision_entries(p.get("decisions"))
        personas.append(p)

    policies: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/policy", []):
        pol = dict(s["frontmatter"])
        pol["id"] = _coerce_portal_str(pol.get("id")) or _coerce_portal_str(s.get("id"))
        pol["title"] = _coerce_portal_str(pol.get("title")) or _coerce_portal_str(s.get("title")) or pol["id"]
        pol["type"] = _coerce_portal_str(pol.get("type"), "product/policy")
        pol["category"] = _coerce_portal_str(pol.get("category"), "governance")
        if "severity" in pol:
            pol["severity"] = _coerce_portal_str(pol.get("severity"))
        if "status" in pol:
            pol["status"] = _coerce_portal_str(pol.get("status"))
        pol["invariants"] = _coerce_invariant_entries(pol.get("invariants"))
        if "decisions" in pol:
            pol["decisions"] = _coerce_decision_entries(pol.get("decisions"))
        pol["body"] = s.get("body", "")
        pol["path"] = s.get("path", "")
        policies.append(pol)

    spec_title_by_id: dict[str, str] = {
        _coerce_portal_str(s.get("id")): _coerce_portal_str(s.get("title"))
        for s in specs
        if s.get("id") and s.get("title")
    }
    invariants: list[dict[str, Any]] = []
    for inv_ent in arch_idx.get_entities(entity_type="invariant"):
        iid = _coerce_portal_str(inv_ent.get("id")).strip()
        if not iid:
            continue
        src_doc_type = _coerce_portal_str(inv_ent.get("source_doc_type"))
        src_id = _coerce_portal_str(inv_ent.get("source_id"))
        rule = inv_ent.get("rule")
        tb = _coerce_portal_str(inv_ent.get("test_binding"), "N/A")
        inv_title = _humanize_token(iid) or iid
        src_title = spec_title_by_id.get(src_id) or _humanize_token(src_id)
        src_label, default_cat, default_rule = _INVARIANT_DOC_DEFAULTS.get(src_doc_type, _DEFAULT_INVARIANT_META)
        inv_entry: dict[str, Any] = {
            "id": iid,
            "title": inv_title,
            "rule": _coerce_portal_str(rule, default_rule),
            "category": _coerce_portal_str(inv_ent.get("category"), default_cat)
            if src_doc_type == "product/policy"
            else default_cat,
            "source_type": f"{src_label} ({src_id})",
            "source_title": src_title,
            "test_binding": tb,
        }
        if src_doc_type == "product/policy":
            inv_entry["severity"] = _coerce_portal_str(inv_ent.get("severity"), "blocking")
        invariants.append(inv_entry)

    return domains, capabilities, personas, policies, invariants


def _collect_portal_decisions(
    sys_doc: dict[str, Any] | None,
    arch_doc: dict[str, Any] | None,
    components: list[dict[str, Any]],
    domains: list[dict[str, Any]],
    capabilities: list[dict[str, Any]],
    policies: list[dict[str, Any]],
    personas: list[dict[str, Any]],
    specs_by_type: dict[str, list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Collect deduplicated embedded architectural decisions (DEC-*) across all living specs."""
    all_decisions: list[dict[str, Any]] = []
    seen_dec_ids: set[str] = set()

    def _append_decisions(dec_list: Any, source_entity: str, source_type: str) -> None:
        if not isinstance(dec_list, list):
            return
        for dec in dec_list:
            if not isinstance(dec, dict):
                continue
            d_entry = _coerce_decision_entry(dec)
            did = _coerce_portal_str(d_entry.get("id"))
            if did and did in seen_dec_ids:
                continue
            if did:
                seen_dec_ids.add(did)
                d_entry["id"] = did
            d_entry["source_entity"] = source_entity
            d_entry["source_id"] = source_entity
            d_entry["source_type"] = source_type
            all_decisions.append(d_entry)

    if sys_doc:
        _append_decisions(sys_doc.get("frontmatter", {}).get("decisions", []), sys_doc["id"], "system")
    if arch_doc:
        _append_decisions(arch_doc.get("frontmatter", {}).get("decisions", []), arch_doc["id"], "architecture")
    for comp in components:
        _append_decisions(comp.get("decisions", []), comp["id"], "container")
        for ic in comp.get("internal_components", []):
            _append_decisions(ic.get("decisions", []), ic.get("id", comp["id"]), "component")
    for dom in domains:
        _append_decisions(dom.get("decisions", []), dom.get("id", "DOM"), "domain")
    for cap in capabilities:
        _append_decisions(cap.get("decisions", []), cap.get("id", "CAP"), "capability")
    for pol in policies:
        _append_decisions(pol.get("decisions", []), pol.get("id", "POL"), "policy")
    for per in personas:
        _append_decisions(per.get("decisions", []), per.get("id", "PER"), "persona")
    for spec_type, src_label in (
        ("tech/security", "security"),
        ("tech/contract", "contract"),
        ("design/system", "design_system"),
        ("design/client", "client"),
        ("design/screen", "screen"),
        ("design/ui-component", "ui_component"),
        ("design/flow", "flow"),
        ("delta/mutation", "delta"),
    ):
        for s in specs_by_type.get(spec_type, []):
            fm = s.get("frontmatter") or {}
            _append_decisions(fm.get("decisions", []), str(s.get("id") or ""), src_label)
    return all_decisions


def _build_portal_deltas_and_explorations(
    specs_by_type: dict[str, list[dict[str, Any]]],
    arch_idx: Any,
    resolve_ref_id: Any,
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Assemble Kanban-grouped SpecDeltas with blast radius and product explorations."""
    deltas_by_status: dict[str, list[dict[str, Any]]] = {
        "proposed": [],
        "in_review": [],
        "approved": [],
        "applied": [],
        "rejected": [],
    }
    raw_deltas = specs_by_type.get("delta/mutation", [])
    for d in raw_deltas:
        fm = d["frontmatter"]
        status = _coerce_portal_str(fm.get("status"), "proposed").strip().lower()
        muts = _coerce_mutation_entries(fm.get("mutations"))
        d_path_norm = str(d.get("path", "")).replace("\\", "/")
        derived_affects, derived_blast_radius = arch_idx.compute_delta_impact(mutations=muts, sync=False)
        raw_d_intent = fm.get("intent")
        d_intent = raw_d_intent if isinstance(raw_d_intent, dict) else {}
        raw_vcs = fm.get("vcs")
        vcs_dict: dict[str, Any] | None = None
        if isinstance(raw_vcs, dict):
            vcs_dict = dict(raw_vcs)
            for vcs_key in ("branch", "base_commit"):
                if vcs_key in vcs_dict:
                    vcs_dict[vcs_key] = _coerce_portal_str(vcs_dict.get(vcs_key))
        d_id = _coerce_portal_str(d.get("id"))
        delta_item = {
            "id": d_id,
            "title": _coerce_portal_str(d.get("title"), d_id),
            "status": status,
            "kind": _coerce_portal_str(d_intent.get("kind"), "feature"),
            "motivation": _coerce_portal_str(d_intent.get("motivation")),
            "mutations": muts,
            "affects": derived_affects,
            "blast_radius": derived_blast_radius,
            "vcs": vcs_dict,
            "is_archived": "deltas/archive/" in d_path_norm,
            "body": d["body"],
            "path": d.get("path", ""),
        }
        deltas_by_status.setdefault(status, []).append(delta_item)

    explorations: list[dict[str, Any]] = []
    for exp in specs_by_type.get("product/exploration", []):
        fm = exp["frontmatter"]
        raw_dec = fm.get("decision")
        decision_dict: dict[str, Any] = dict(raw_dec) if isinstance(raw_dec, dict) else {}
        for dec_str_key in ("outcome", "learnings", "findings", "recommendation"):
            if dec_str_key in decision_dict:
                decision_dict[dec_str_key] = _coerce_portal_str(decision_dict.get(dec_str_key))
        exp_body = exp.get("body", "")
        hypothesis = _extract_exploration_summary(
            exp_body,
            r"^(?:\d+\.\s*)?(?:Core\s+)?Hypothesis$",
            r"\bHypothesis\b",
            "Hypothesis",
        )
        findings = _extract_exploration_summary(
            exp_body,
            r"^(?:\d+\.\s*)?Findings(?:\s*(?:&|and)\s*Learnings)?$",
            r"\bFindings\b",
            "Findings",
        )
        exp_status = _coerce_portal_str(fm.get("status"), "proposed").strip()
        outcome = _coerce_portal_str(decision_dict.get("outcome")).strip() or (
            exp_status if exp_status in ("adopted", "discarded", "pivoted") else ""
        )
        exp_rel_path = str(exp.get("path") or "")
        raw_res_deltas = decision_dict.get("resulting_deltas") or []
        if isinstance(raw_res_deltas, list):
            raw_delta_refs = _coerce_portal_str_list(raw_res_deltas)
        else:
            single_delta_ref = _coerce_portal_str(raw_res_deltas).strip()
            raw_delta_refs = [single_delta_ref] if single_delta_ref else []
        resulting_deltas: list[str] = []
        for raw_d in raw_delta_refs:
            resolved_d = resolve_ref_id(raw_d, source_file_path=exp_rel_path) or raw_d
            _add_unique(resulting_deltas, resolved_d)
        exit_criteria, findings, recommendation = _extract_exploration_fields(
            fm=fm,
            body=exp_body,
            decision_dict=decision_dict,
            outcome=outcome,
            resulting_deltas=resulting_deltas,
            findings=findings,
        )
        if outcome:
            decision_dict["outcome"] = outcome
        if findings:
            decision_dict["learnings"] = findings
            decision_dict["findings"] = findings
        if recommendation:
            decision_dict["recommendation"] = recommendation
        if resulting_deltas or "resulting_deltas" in decision_dict:
            decision_dict["resulting_deltas"] = resulting_deltas
        exp_path_norm = str(exp.get("path", "")).replace("\\", "/")
        exp_id = _coerce_portal_str(exp.get("id"))
        explorations.append(
            {
                "id": exp_id,
                "title": _coerce_portal_str(exp.get("title"), exp_id),
                "status": exp_status,
                "is_archived": "explorations/archive/" in exp_path_norm,
                "hypothesis": hypothesis,
                "exit_criteria": exit_criteria,
                "findings": findings,
                "recommendation": recommendation,
                "resulting_deltas": resulting_deltas,
                "decision": decision_dict,
                "body": exp["body"],
                "path": exp.get("path", ""),
            }
        )
    return deltas_by_status, raw_deltas, explorations


def _build_portal_memory_payload(
    eidos_path: Path,
    repo_root_resolved: Path,
    specs_by_type: dict[str, list[dict[str, Any]]],
    arch_idx: Any,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Assemble team operational memory entries and non-blocking memory freshness/overlap audit."""
    raw_memories = specs_by_type.get("agent/memory", [])
    memories: list[dict[str, Any]] = []
    memory_audit: dict[str, Any] = {
        "total": 0,
        "active": 0,
        "draft": 0,
        "promoted": 0,
        "archived": 0,
        "fresh": 0,
        "stale": 0,
        "expired": 0,
        "unverifiable": 0,
        "untargeted": 0,
        "stale_memories": [],
        "expired_memories": [],
        "unverifiable_memories": [],
        "untargeted_memories": [],
        "duplicate_pairs": [],
        "spec_overlaps": [],
    }
    if not raw_memories:
        return memories, memory_audit

    import logging

    from eidos.core.lifecycle.memory import audit_memories, list_memories

    try:
        mem_body_by_id = {str(m.get("id") or ""): str(m.get("body") or "") for m in raw_memories if m.get("id")}
        listed_memories = list_memories(eidos_path, include_archived=True, include_freshness=True)
        for entry in listed_memories:
            mid = _coerce_portal_str(entry.get("id"))
            rel_p = _to_repo_rel_posix(entry.get("relative_path") or entry.get("path") or "", repo_root_resolved)
            raw_targets = entry.get("targets")
            targets = raw_targets if isinstance(raw_targets, dict) else {}
            raw_ent = targets.get("entities")
            raw_pth = targets.get("paths")
            memories.append(
                {
                    "id": mid,
                    "title": _coerce_portal_str(entry.get("title"), mid),
                    "category": _coerce_portal_str(entry.get("category"), "feedback"),
                    "status": _coerce_portal_str(entry.get("status"), "active"),
                    "summary": _coerce_portal_str(entry.get("summary")),
                    "targets": {
                        "entities": [str(e) for e in raw_ent if isinstance(e, str)]
                        if isinstance(raw_ent, list)
                        else [],
                        "paths": [str(p) for p in raw_pth if isinstance(p, str)] if isinstance(raw_pth, list) else [],
                    },
                    "verified_at": _coerce_portal_str(entry.get("verified_at")),
                    "verified_commit": _coerce_optional_portal_str(entry.get("verified_commit")),
                    "expires_at": _coerce_optional_portal_str(entry.get("expires_at")),
                    "promoted_to": _coerce_optional_portal_str(entry.get("promoted_to")),
                    "freshness": _coerce_portal_str(entry.get("freshness"), "fresh"),
                    "freshness_reason": _coerce_portal_str(entry.get("freshness_reason")),
                    "is_archived": bool(entry.get("is_archived")),
                    "path": rel_p,
                    "relative_path": rel_p,
                    "body": mem_body_by_id.get(mid, ""),
                }
            )
        raw_audit = audit_memories(
            eidos_path,
            check_overlaps=True,
            use_semantic=False,
            entries=listed_memories,
            conn=arch_idx._get_connection(),
        )
        for list_key in ("stale_memories", "expired_memories", "unverifiable_memories", "untargeted_memories"):
            norm_items: list[dict[str, Any]] = []
            for item in raw_audit.get(list_key) or []:
                if not isinstance(item, dict):
                    continue
                item_copy = dict(item)
                if item_copy.get("relative_path"):
                    item_copy["relative_path"] = _to_repo_rel_posix(item_copy["relative_path"], repo_root_resolved)
                norm_items.append(item_copy)
            raw_audit[list_key] = norm_items
        memory_audit = raw_audit
    except Exception as exc:  # pragma: no cover - defensive portal isolation
        logging.getLogger("eidos.portal").warning("Skipping malformed team memory audit in portal payload: %s", exc)
    return memories, memory_audit


def _enrich_governance_health_titles(governance_health: dict[str, Any], components: list[dict[str, Any]]) -> None:
    """Resolve human-readable entity/container titles onto governance_health hotspots and shadow boundary violations."""
    entity_title_map: dict[str, str] = {}
    for comp in components:
        cid = str(comp.get("id") or "")
        if cid:
            entity_title_map[cid] = str(comp.get("title") or cid)
        for ic in comp.get("internal_components", []):
            icid = str(ic.get("id") or "")
            if icid:
                entity_title_map[icid] = str(ic.get("title") or icid)

    for hs in governance_health.get("hotspots") or []:
        if isinstance(hs, dict):
            eid = str(hs.get("entity_id") or "")
            cnt_id = str(hs.get("container_id") or "")
            if eid and (not hs.get("title") or hs.get("title") == eid):
                hs["title"] = entity_title_map.get(eid, eid)
            if cnt_id and (not hs.get("container_title") or hs.get("container_title") == cnt_id):
                hs["container_title"] = entity_title_map.get(cnt_id, cnt_id)

    for sv in governance_health.get("shadow_boundary_violations") or []:
        if isinstance(sv, dict):
            ca = str(sv.get("container_a") or "")
            cb = str(sv.get("container_b") or "")
            if ca and (not sv.get("container_a_title") or sv.get("container_a_title") == ca):
                sv["container_a_title"] = entity_title_map.get(ca, ca)
            if cb and (not sv.get("container_b_title") or sv.get("container_b_title") == cb):
                sv["container_b_title"] = entity_title_map.get(cb, cb)


def assemble_portal_spec_items(
    documents: Sequence[Any],
    repo_root_resolved: Path,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Convert SpecDocument objects into portal spec items grouped by doc_type purely in memory."""
    specs: list[dict[str, Any]] = []
    specs_by_type: dict[str, list[dict[str, Any]]] = {}

    for doc in documents:
        rel_path = _to_repo_rel_posix(doc.file_path, repo_root_resolved)
        doc_fm = dict(doc.frontmatter) if isinstance(doc.frontmatter, dict) else {}
        doc_id = _coerce_portal_str(doc.doc_id)
        doc_title = _coerce_portal_str(doc.title, doc_id)
        doc_body = doc.body
        if doc.doc_type == "delta/mutation":
            doc_status = _coerce_portal_str(doc_fm.get("status"), "proposed").strip().lower()
            if doc_status in ("applied", "rejected"):
                raw_intent = doc_fm.get("intent")
                intent_dict = raw_intent if isinstance(raw_intent, dict) else {}
                mot = _coerce_portal_str(intent_dict.get("motivation")).strip()
                doc_body = f"# SpecDelta: {doc_title}\n\n{mot}\n" if mot else f"# SpecDelta: {doc_title}\n"
        item: dict[str, Any] = {
            "id": doc_id,
            "title": doc_title,
            "type": doc.doc_type,
            "schema": doc.schema_ref,
            "path": rel_path,
            "filename": Path(doc.file_path).name,
            "frontmatter": doc_fm,
            "body": doc_body,
            "is_valid": doc.is_valid,
            "errors": doc.errors,
        }
        specs.append(item)
        specs_by_type.setdefault(doc.doc_type, []).append(item)

    return specs, specs_by_type


def get_portal_data(eidos_dir: Path) -> dict[str, Any]:
    """Inspect and extract all living specifications into a structured portal payload."""
    eidos_path, repo_root_resolved = _resolve_portal_roots(eidos_dir)
    project = load_project(repo_root_resolved)
    validator = SpecValidator()
    report = validator.validate_directory(eidos_path)

    specs, specs_by_type = assemble_portal_spec_items(report.documents, repo_root_resolved)

    arch_doc = next((s for s in specs if s["type"] == "tech/architecture"), None)
    sys_doc = next((s for s in specs if s["type"] == "product/system"), None)
    system_title = (
        _coerce_portal_str(sys_doc["frontmatter"].get("title") if sys_doc else None)
        or _coerce_portal_str(arch_doc["frontmatter"].get("title") if arch_doc else None)
        or _coerce_portal_str(getattr(project, "system_title", None))
        or "Living Architecture System"
    )
    system_id = (
        _coerce_portal_str(sys_doc["id"] if sys_doc else None)
        or _coerce_portal_str(getattr(project, "system_id", None))
        or "SYS-001"
    )

    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.graph.traversal import compute_governance_health
    from eidos.core.index.sync import build_spec_path_resolver

    arch_idx = get_architectural_index(eidos_dir=eidos_path, repo_root=repo_root_resolved)
    now_mono = time.monotonic()
    if arch_idx._last_synced_check <= 0.0 or (now_mono - arch_idx._last_synced_check) >= 0.05:
        pre_dv_row = arch_idx._get_connection().execute("PRAGMA data_version;").fetchone()
        pre_dv = int(pre_dv_row[0]) if pre_dv_row else 0
        dirty_state = arch_idx.is_dirty()
        if dirty_state[0]:
            arch_idx.sync(dirty_state=dirty_state, _pre_data_version=pre_dv)
        arch_idx._last_synced_check = time.monotonic()
    conn = arch_idx._get_connection()
    resolve_ref_id = build_spec_path_resolver(conn)

    contracts, components, dom_to_caps = _build_portal_architecture_payload(specs_by_type, conn, resolve_ref_id)
    domains, capabilities, personas, policies, invariants = _build_portal_business_payload(
        specs_by_type, dom_to_caps, resolve_ref_id, arch_idx, specs
    )
    all_decisions = _collect_portal_decisions(
        sys_doc, arch_doc, components, domains, capabilities, policies, personas, specs_by_type
    )
    design_data = _extract_design_systems(
        eidos_path,
        specs_by_type,
        resolve_ref_id,
        conn=arch_idx._get_connection(),
        repo_root=repo_root_resolved,
    )
    design_systems = design_data.get("systems", [])
    screens = design_data.get("screens", [])
    ui_components = design_data.get("ui_components", [])
    clients = design_data.get("clients", [])
    flows = design_data.get("flows", [])

    deltas_by_status, raw_deltas, explorations = _build_portal_deltas_and_explorations(
        specs_by_type, arch_idx, resolve_ref_id
    )
    memories, memory_audit = _build_portal_memory_payload(eidos_path, repo_root_resolved, specs_by_type, arch_idx)

    raw_arch_fm = arch_doc.get("frontmatter") if arch_doc else None
    arch_fm = raw_arch_fm if isinstance(raw_arch_fm, dict) else {}
    c4_ctx_raw = arch_fm.get("c4_context")
    c4_ctx_dict = c4_ctx_raw if isinstance(c4_ctx_raw, dict) else {}
    ext_raw = c4_ctx_dict.get("external_systems")
    ext_systems = ext_raw if isinstance(ext_raw, list) else []
    c4_context_mermaid = _generate_c4_context_mermaid(personas, system_id, system_title, external_systems=ext_systems)
    c4_containers_mermaid = _generate_c4_containers_mermaid(
        components,
        system_id=system_id,
        system_title=system_title,
        contracts=contracts,
        personas=personas,
    )
    c4_components_mermaid = {
        comp["id"]: _generate_c4_component_mermaid(comp, components, contracts=contracts) for comp in components
    }

    overview = {
        "system_id": system_id,
        "system_title": system_title,
        "total_specs": report.total_docs,
        "valid_specs": report.valid_docs,
        "is_clean": report.is_clean,
        "domains_count": len(domains),
        "capabilities_count": len(capabilities),
        "policies_count": len(policies),
        "personas_count": len(personas),
        "components_count": len(components),
        "contracts_count": len(contracts),
        "deltas_count": len(raw_deltas),
        "invariants_count": len(invariants),
        "design_systems_count": len(design_systems),
        "ui_components_count": len(ui_components),
        "screens_count": len(screens),
        "clients_count": len(clients),
        "flows_count": len(flows),
        "explorations_count": len(explorations),
        "memories_count": len(memories),
        "active_memories_count": int(memory_audit.get("active", 0)),
        "decisions_count": len(all_decisions),
    }

    final_conn = arch_idx._get_connection()
    edges_list = [
        {
            "source": str(r["source_id"] or ""),
            "target": str(r["target_id"] or ""),
            "type": str(r["rel_type"] or ""),
        }
        for r in final_conn.execute(
            "SELECT source_id, target_id, rel_type FROM edges WHERE provenance != 'git_cochange' ORDER BY source_id, target_id, rel_type;"
        ).fetchall()
    ]
    validation_summary = build_validation_summary(report, repo_root_resolved)
    governance_health = compute_governance_health(
        final_conn,
        repo_root=repo_root_resolved,
        eidos_dir=eidos_path,
        validation_report=report,
        hotspots_limit=0,
    )
    _enrich_governance_health_titles(governance_health, components)

    return {
        "overview": overview,
        "validation": validation_summary,
        "governance_health": governance_health,
        "edges": edges_list,
        "system_architecture": arch_doc,
        "specs": specs,
        "components": components,
        "contracts": contracts,
        "domains": domains,
        "capabilities": capabilities,
        "personas": personas,
        "policies": policies,
        "invariants": invariants,
        "decisions": all_decisions,
        "deltas": deltas_by_status,
        "design_systems": design_systems,
        "ui_components": ui_components,
        "screens": screens,
        "clients": clients,
        "flows": flows,
        "explorations": explorations,
        "memories": memories,
        "memory_audit": memory_audit,
        "diagrams": {
            "c4_context": c4_context_mermaid,
            "c4_containers": c4_containers_mermaid,
            "c4_components": c4_components_mermaid,
        },
    }
