"""Unified data generator synthesizing living specifications into the Web Portal data model."""

import re
import time
from pathlib import Path
from typing import Any

import orjson

from eidos.core.spec.models import ValidationReport
from eidos.core.spec.parser import (
    extract_asciidoc_section_summary,
    scan_asciidoc_h2_sections,
    strip_asciidoc_comments,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import _safe_is_file, _safe_resolve_or_none, load_project, resolve_spec_and_repo_roots
from eidos.portal.mermaid import (
    GENERIC_TIERS as GENERIC_TIERS,
)
from eidos.portal.mermaid import (
    _classify_container_tier,
    _extract_or_generate_flow_mermaid,
    _generate_c4_component_mermaid,
    _generate_c4_containers_mermaid,
    _generate_c4_context_mermaid,
    _generate_screen_state_mermaid,
    _humanize_token,
)
from eidos.portal.mermaid import (
    _sanitize_mermaid_block as _sanitize_mermaid_block,
)

_ADOC_DELIM_BLOCK_RE = re.compile(r"^(?:-{4,}|\.{4,}|\+{4,}|={4,}|\*{4,}|_{4,})$")
_MD_CODE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
_ANY_ADOC_HEADING_RE = re.compile(r"^==+[ \t]+(.+?)[ \t]*$")
_ADOC_ATTR_BLOCK_RE = re.compile(r"^\[[^\]]+\]$")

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


def _add_unique(lst: list[str], item: str) -> None:
    """Append ``item`` to ``lst`` when non-empty and not already present."""
    if item and item not in lst:
        lst.append(item)


def _strip_fenced_blocks(text: str) -> str:
    """Remove delimited AsciiDoc code/literal/passthrough blocks and Markdown code fences."""
    if not text:
        return ""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    total = len(raw_lines)
    out: list[str] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    in_adoc_delim: str | None = None
    for idx, line in enumerate(raw_lines):
        stripped = line.strip()
        if in_fence_char is not None:
            if re.fullmatch(rf"{re.escape(in_fence_char)}{{{in_fence_len},}}", stripped):
                in_fence_char = None
            continue
        if in_adoc_delim is not None:
            if stripped == in_adoc_delim:
                in_adoc_delim = None
            continue
        m_fence = _MD_CODE_FENCE_RE.match(stripped)
        if m_fence:
            fence_marker = m_fence.group(1)
            ch = fence_marker[0]
            flen = len(fence_marker)
            if not (ch == "`" and "`" in stripped[flen:]):
                close_re = re.compile(rf"{re.escape(ch)}{{{flen},}}")
                if any(close_re.fullmatch(raw_lines[scan].strip()) for scan in range(idx + 1, total)):
                    in_fence_char = ch
                    in_fence_len = flen
                    continue
        if _ADOC_DELIM_BLOCK_RE.match(stripped) and any(
            raw_lines[scan].strip() == stripped for scan in range(idx + 1, total)
        ):
            in_adoc_delim = stripped
            continue
        out.append(line)
    return "\n".join(out)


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


def _resolve_portal_roots(eidos_dir: Path) -> tuple[Path, Path]:
    """Resolve canonical ``(spec_root, repo_root)`` for standard, subdirectory, or custom ``-p`` spec paths."""
    raw_resolved = eidos_dir.resolve()
    spec_root, repo_root = resolve_spec_and_repo_roots(raw_resolved)
    eidos_path = spec_root.resolve() if spec_root.exists() else raw_resolved
    if eidos_path.name == "eidos":
        return eidos_path, eidos_path.parent.resolve()
    repo_root_resolved = repo_root.resolve()
    if repo_root_resolved == eidos_path.parent and not (
        (repo_root_resolved / ".git").exists() or (repo_root_resolved / "src").is_dir()
    ):
        for anc in eidos_path.parents:
            if (anc / ".git").exists() or (anc / "src").is_dir() or (anc / "pyproject.toml").is_file():
                repo_root_resolved = anc.resolve()
                break
    return eidos_path, repo_root_resolved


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


def _scan_any_heading_sections(prose_body: str) -> list[tuple[str, str]]:
    """Split comment- and fence-stripped AsciiDoc prose at any H2+ (``^==+[ \\t]+``) heading."""
    if not prose_body:
        return []
    sections: list[tuple[str, list[str]]] = []
    for line in prose_body.splitlines():
        m_head = _ANY_ADOC_HEADING_RE.match(line)
        if m_head:
            sections.append((m_head.group(1).strip(), []))
            continue
        if sections:
            sections[-1][1].append(line)
    return [(heading, "\n".join(buf).strip()) for heading, buf in sections]


def _first_subsection_paragraph(section_text: str) -> str:
    """Extract the first prose paragraph or bullet from a comment- and fence-stripped subsection."""
    para: list[str] = []
    in_table = False
    for raw_line in section_text.splitlines():
        stripped = raw_line.strip()
        if stripped == "|===":
            if para:
                break
            in_table = not in_table
            continue
        if in_table:
            continue
        if not stripped:
            if para:
                break
            continue
        if _ADOC_ATTR_BLOCK_RE.match(stripped) or stripped.startswith("//"):
            continue
        if stripped.startswith("="):
            if para:
                break
            continue
        para.append(stripped)
    if not para:
        return ""
    if len(para) == 1:
        para[0] = re.sub(r"^\*+[ \t]+", "", para[0]).strip()
    return " ".join(" ".join(para).split())


def _extract_subsection_summary(prose_body: str, heading_pattern: str) -> str:
    """Extract the first prose paragraph of the first H2+ subsection matching ``heading_pattern``."""
    if not prose_body:
        return ""
    heading_re = re.compile(rf"(?:{heading_pattern})", re.IGNORECASE)
    for heading, content in _scan_any_heading_sections(prose_body):
        if heading and heading_re.search(heading) and content.strip():
            summary = _first_subsection_paragraph(content)
            if summary:
                return summary
    return ""


def _extract_exploration_summary(
    body: str,
    primary_heading_pattern: str,
    fallback_heading_pattern: str,
    bullet_label: str,
) -> str:
    """Extract an Exploration summary from H2 sections/inline bullets with an H3+ subsection fallback."""
    raw = extract_asciidoc_section_summary(
        body,
        primary_heading_pattern,
        bullet_label_pattern=bullet_label,
    ) or extract_asciidoc_section_summary(body, fallback_heading_pattern)
    if not raw:
        prose_body = _strip_fenced_blocks(strip_asciidoc_comments(body or ""))
        raw = _extract_subsection_summary(prose_body, primary_heading_pattern) or _extract_subsection_summary(
            prose_body, fallback_heading_pattern
        )
    return re.sub(
        rf"^\*?[ \t]*\*{{1,2}}{re.escape(bullet_label)}:?\*{{1,2}}:?[ \t]*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()


def _parse_exit_criteria_section(sec_body: str) -> list[str]:
    """Parse bulleted or prose exit criteria items from a fence-stripped section body."""
    if not sec_body or not sec_body.strip():
        return []
    criteria_items: list[str] = []
    in_table = False
    for line in sec_body.splitlines():
        stripped = line.strip()
        if stripped == "|===":
            in_table = not in_table
            continue
        if in_table or not stripped or stripped.startswith(("//", "----", "[", "|", "=")):
            continue
        if re.match(r"^\*?[ \t]*\*{1,2}Hypothesis:?\*{1,2}:?", stripped, re.IGNORECASE):
            continue
        m_bul = re.match(r"^(?:\*+|[-.]|\d+\.)[ \t]+(.+)$", stripped)
        if m_bul:
            val = re.sub(r"^\*{1,2}Exit Criteria:?\*{1,2}:?[ \t]*", "", m_bul.group(1), flags=re.IGNORECASE).strip()
            if val and not re.match(r"^\*{1,2}Hypothesis:?\*{1,2}:?", val, re.IGNORECASE):
                criteria_items.append(" ".join(val.split()))
    if not criteria_items:
        in_table = False
        for line in sec_body.splitlines():
            stripped = line.strip()
            if stripped == "|===":
                in_table = not in_table
                continue
            if (
                not in_table
                and stripped
                and not stripped.startswith(("//", "----", "[", "|", "="))
                and not re.match(r"^\*?[ \t]*\*{1,2}Hypothesis:?\*{1,2}:?", stripped, re.IGNORECASE)
            ):
                criteria_items.append(" ".join(stripped.split()))
    return criteria_items


def _extract_exploration_fields(
    fm: dict[str, Any],
    body: str,
    decision_dict: dict[str, Any],
    outcome: str,
    resulting_deltas: list[str],
    findings: str,
) -> tuple[dict[str, Any] | list[str], str, str]:
    """Extract structured exit_criteria, refined findings, and recommendation from an exploration spec."""
    clean_body = strip_asciidoc_comments(body or "")
    prose_body = _strip_fenced_blocks(clean_body)
    h2_sections, _ = scan_asciidoc_h2_sections(clean_body)
    any_sections: list[tuple[str, str]] | None = None

    def _get_any_sections() -> list[tuple[str, str]]:
        nonlocal any_sections
        if any_sections is None:
            any_sections = _scan_any_heading_sections(prose_body)
        return any_sections

    # 1. Exit criteria: frontmatter takes precedence when populated, else parse body sections/bullets
    exit_criteria: dict[str, Any] | list[str] = []
    raw_ec = fm.get("exit_criteria")
    if isinstance(raw_ec, dict) and raw_ec:
        exit_criteria = {str(k): v for k, v in raw_ec.items() if v is not None and str(v).strip()}
    elif isinstance(raw_ec, list) and raw_ec:
        exit_criteria = [str(item).strip() for item in raw_ec if str(item).strip()]
    elif isinstance(raw_ec, str) and raw_ec.strip():
        exit_criteria = [raw_ec.strip()]

    if not exit_criteria:
        criteria_items: list[str] = []
        # Inline bullet or unbulleted bold header form: `* *Exit Criteria*: ...`, `**Exit Criteria**:`, etc.
        m_inline_ec = re.search(
            r"^[ \t]*((?:\*+|[-])[ \t]+)?\*{1,2}Exit Criteria:?\*{1,2}:?[ \t]*(.*)",
            prose_body,
            re.MULTILINE | re.IGNORECASE,
        )
        if m_inline_ec:
            header_was_bulleted = bool(m_inline_ec.group(1))
            inline_head = " ".join(m_inline_ec.group(2).split()).strip()
            rem = prose_body[m_inline_ec.end() :]
            if rem.startswith("\n"):
                rem = rem[1:]
            for line in rem.splitlines():
                if not line.strip():
                    if not header_was_bulleted and not inline_head and not criteria_items:
                        continue
                    break
                if header_was_bulleted:
                    m_sub = re.match(r"^(?:[ \t]*\*{2,}|[ \t]+[-*])[ \t]+(.+)$", line)
                else:
                    if re.match(r"^[ \t]*[-*][ \t]+\*{1,2}[^*]+(?::\*{1,2}|\*{1,2}[ \t]*:)", line):
                        break
                    m_sub = re.match(r"^[ \t]*(?:\*+|[-])[ \t]+(.+)$", line)
                if not m_sub:
                    break
                cleaned = " ".join(m_sub.group(1).split()).strip()
                if cleaned:
                    criteria_items.append(cleaned)
            if inline_head and not criteria_items:
                criteria_items.append(inline_head)

        if not criteria_items:
            # Section form: H2 `== ... Exit Criteria ...` first, then fence/comment-safe H3+ `=== ...` fallback
            for heading, content in h2_sections:
                if heading and re.search(r"Exit Criteria", heading, re.IGNORECASE):
                    criteria_items = _parse_exit_criteria_section(_strip_fenced_blocks(content))
                    if criteria_items:
                        break
            if not criteria_items:
                for heading, content in _get_any_sections():
                    if heading and re.search(r"Exit Criteria", heading, re.IGNORECASE):
                        criteria_items = _parse_exit_criteria_section(content)
                        if criteria_items:
                            break
        exit_criteria = criteria_items

    # 2. Outcome & Learnings section enrichment (populates findings and recommendation)
    outcome_heading_re = re.compile(
        r"(?:Outcome[ \t]*(?:&|and)[ \t]*Learnings|Outcome|Learnings|Recommendation)",
        re.IGNORECASE,
    )
    outcome_sec_content = next(
        (
            _strip_fenced_blocks(content)
            for heading, content in h2_sections
            if heading and outcome_heading_re.search(heading) and _strip_fenced_blocks(content).strip()
        ),
        "",
    )
    if not outcome_sec_content:
        outcome_sec_content = next(
            (
                content
                for heading, content in _get_any_sections()
                if heading and outcome_heading_re.search(heading) and content.strip()
            ),
            "",
        )
    outcome_prose_lines: list[str] = []
    explicit_rec = str(decision_dict.get("recommendation") or fm.get("recommendation") or "").strip()

    if not explicit_rec:
        m_rec_inline = re.search(
            r"^[ \t]*(?:(?:\*+|[-])[ \t]+)?\*{1,2}(?:Recommendation|Decision):?\*{1,2}:?[ \t]*([^\n]+)",
            prose_body,
            re.MULTILINE | re.IGNORECASE,
        )
        if m_rec_inline:
            explicit_rec = " ".join(m_rec_inline.group(1).split()).strip()

    if outcome_sec_content:
        in_table = False
        for line in outcome_sec_content.splitlines():
            stripped = line.strip()
            if stripped == "|===":
                in_table = not in_table
                continue
            if in_table or not stripped or stripped.startswith(("//", "----", "[", "|", "=")):
                continue
            cleaned = re.sub(r"^(?:\*+|[-.]|\d+\.)[ \t]+", "", stripped).strip()
            if re.match(r"^\*{1,2}(?:Recommendation|Decision):?\*{1,2}:?", cleaned, re.IGNORECASE):
                rec_val = re.sub(
                    r"^\*{1,2}(?:Recommendation|Decision):?\*{1,2}:?[ \t]*", "", cleaned, flags=re.IGNORECASE
                ).strip()
                if rec_val and not explicit_rec:
                    explicit_rec = " ".join(rec_val.split())
                continue
            cleaned = re.sub(
                r"^\*{1,2}(?:Findings|Learnings|Outcome):?\*{1,2}:?[ \t]*", "", cleaned, flags=re.IGNORECASE
            ).strip()
            if cleaned:
                outcome_prose_lines.append(" ".join(cleaned.split()))

    refined_findings = findings
    if not refined_findings and outcome_prose_lines:
        refined_findings = outcome_prose_lines[0]

    recommendation = explicit_rec
    if not recommendation:
        if outcome and resulting_deltas:
            delta_str = ", ".join(resulting_deltas)
            summary_tail = f" ({outcome_prose_lines[0]})" if outcome_prose_lines else ""
            recommendation = f"{outcome.capitalize()} — graduated into {delta_str}{summary_tail}".strip()
        elif outcome and outcome_prose_lines:
            recommendation = f"{outcome.capitalize()}: {outcome_prose_lines[0]}"
        elif outcome_prose_lines:
            recommendation = outcome_prose_lines[0]
        elif resulting_deltas:
            recommendation = f"Graduated into {', '.join(resulting_deltas)}"
        elif outcome:
            recommendation = f"Outcome: {outcome}"

    return exit_criteria, refined_findings, recommendation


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
        ct_path = str(ct.get("path") or "") or None
        contracts.append(
            {
                "id": ct["id"],
                "title": ct["title"],
                "protocol": fm.get("protocol", "cli_args"),
                "custom_protocol": str(fm.get("custom_protocol")).strip() if fm.get("custom_protocol") else None,
                "container": resolve_ref_id(fm.get("container", "N/A"), source_file_path=ct_path) or "N/A",
                "specification_file": fm.get("specification_file", "N/A"),
                "description": ct["body"],
            }
        )

    components_by_container: dict[str, list[dict[str, Any]]] = {}
    for pc in specs_by_type.get("tech/component", []):
        p_fm = pc.get("frontmatter", {})
        pc_path = str(pc.get("path") or "") or None
        target_cnt = comp_to_cnt.get(pc["id"]) or resolve_ref_id(p_fm.get("container", ""), source_file_path=pc_path)
        comp_resp = extract_asciidoc_section_summary(pc.get("body", ""), r"^Responsibility$")
        raw_p_invs = p_fm.get("invariants")
        raw_p_decs = p_fm.get("decisions")
        comp_item_dict = {
            "id": pc["id"],
            "title": p_fm.get("title", pc["id"]),
            "responsibility": comp_resp,
            "source_path": p_fm.get("source_path", ""),
            "file_path": pc.get("path", ""),
            "spec_path": pc.get("path", ""),
            "domain": resolve_ref_id(p_fm.get("domain", ""), source_file_path=pc_path) if p_fm.get("domain") else "",
            "dependencies": list(ast_consumes_by_comp.get(pc["id"], [])),
            "consumes_components": list(ast_consumes_by_comp.get(pc["id"], [])),
            "invariants": [x for x in raw_p_invs if isinstance(x, dict)] if isinstance(raw_p_invs, list) else [],
            "decisions": [x for x in raw_p_decs if isinstance(x, dict)] if isinstance(raw_p_decs, list) else [],
            "status": p_fm.get("status", "active"),
            "description": pc.get("body", ""),
        }
        if target_cnt:
            components_by_container.setdefault(target_cnt, []).append(comp_item_dict)

    def _coerce_contract_refs(raw_val: Any, source_file_path: str | None) -> list[str]:
        if isinstance(raw_val, str):
            val = raw_val.strip()
            return [resolve_ref_id(val, source_file_path=source_file_path)] if val else []
        if not isinstance(raw_val, list):
            return []
        refs: list[str] = []
        for item in raw_val:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    refs.append(resolve_ref_id(s, source_file_path=source_file_path))
            elif isinstance(item, dict):
                raw_id = item.get("id")
                if isinstance(raw_id, str) and raw_id.strip():
                    refs.append(resolve_ref_id(raw_id.strip(), source_file_path=source_file_path))
        return refs

    components: list[dict[str, Any]] = []
    for c in specs_by_type.get("tech/container", []):
        fm = c["frontmatter"]
        c_path = str(c.get("path") or "") or None
        raw_src = fm.get("source_path", "N/A")
        src_path_str = ", ".join(str(p) for p in raw_src) if isinstance(raw_src, list) else str(raw_src)
        resp = (
            extract_asciidoc_section_summary(c.get("body", ""), r"^Architectural Boundary$")
            or f"Core architectural container for {c['id']}."
        )
        doc_id = c["id"]
        internal_components = [dict(pc_dict) for pc_dict in components_by_container.get(doc_id, [])]

        raw_ctrs = fm.get("contracts")
        norm_ctrs: dict[str, Any] = {}
        if isinstance(raw_ctrs, dict):
            for ck, cv in raw_ctrs.items():
                if ck in ("provides", "consumes"):
                    norm_ctrs[ck] = _coerce_contract_refs(cv, c_path)
                else:
                    norm_ctrs[ck] = cv

        raw_c_invs = fm.get("invariants")
        raw_c_decs = fm.get("decisions")
        comp_dict = {
            "id": c["id"],
            "title": fm.get("title", c["id"]),
            "container_type": fm.get("container_type", "library"),
            "runtime": fm.get("runtime", "N/A"),
            "source_path": src_path_str,
            "domain": resolve_ref_id(fm.get("domain", "N/A"), source_file_path=c_path) or "N/A",
            "responsibility": resp,
            "summary": resp,
            "internal_components": internal_components,
            "dependencies": {
                "internal_containers": list(ast_depends_by_cnt.get(doc_id, [])),
                "external_services": [],
            },
            "contracts": norm_ctrs,
            "invariants": [x for x in raw_c_invs if isinstance(x, dict)] if isinstance(raw_c_invs, list) else [],
            "decisions": [
                {
                    **x,
                    **(
                        {
                            "rejected_alternatives": [
                                ra for ra in x["rejected_alternatives"] if isinstance(ra, (dict, str))
                            ]
                            if isinstance(x.get("rejected_alternatives"), list)
                            else []
                        }
                        if "rejected_alternatives" in x
                        else {}
                    ),
                }
                for x in raw_c_decs
                if isinstance(x, dict)
            ]
            if isinstance(raw_c_decs, list)
            else [],
            "tier": fm.get("tier"),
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
        d["id"] = str(d.get("id") or s.get("id") or "")
        d["title"] = d.get("title") or s.get("title") or d["id"]
        d["body"] = s.get("body", "")
        d["path"] = s.get("path", "")
        d["mission"] = (
            extract_asciidoc_section_summary(s.get("body", ""), r"^Domain Vision$")
            or f"Bounded strategic context {d.get('title', d['id'])}."
        )
        d["capabilities"] = list(dom_to_caps.get(d["id"], []))
        domains.append(d)

    capabilities: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/capability", []):
        c = dict(s["frontmatter"])
        c["id"] = str(c.get("id") or s.get("id") or "")
        s_path = str(s.get("path") or "") or None
        if isinstance(c.get("domain"), str) and c["domain"].strip():
            c["domain"] = resolve_ref_id(c["domain"], source_file_path=s_path) or c["domain"]
        if isinstance(c.get("business"), dict):
            biz = dict(c["business"])
            if isinstance(biz.get("policies"), list):
                biz["policies"] = [
                    (resolve_ref_id(str(p_ref), source_file_path=s_path) or str(p_ref))
                    if isinstance(p_ref, str)
                    else p_ref
                    for p_ref in biz["policies"]
                ]
            if isinstance(biz.get("personas"), list):
                biz["personas"] = [
                    (resolve_ref_id(str(per_ref), source_file_path=s_path) or str(per_ref))
                    if isinstance(per_ref, str)
                    else per_ref
                    for per_ref in biz["personas"]
                ]
            c["business"] = biz
        c["body"] = s.get("body", "")
        c["path"] = s.get("path", "")
        c["title"] = c.get("title") or s.get("title") or c["id"] or "Capability"
        c["summary"] = extract_asciidoc_section_summary(s.get("body", ""), r"^Job To Be Done\b")
        raw_tech = c.get("technical")
        tech_dict = raw_tech if isinstance(raw_tech, dict) else {}
        raw_cap_invs = tech_dict.get("invariants")
        c["invariants"] = [x for x in raw_cap_invs if isinstance(x, dict)] if isinstance(raw_cap_invs, list) else []
        capabilities.append(c)

    personas: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/persona", []):
        p = dict(s["frontmatter"])
        p["id"] = str(p.get("id") or s.get("id") or "")
        p["title"] = p.get("title") or s.get("title") or p["id"] or "Persona"
        p["body"] = s.get("body", "")
        p["path"] = s.get("path", "")
        raw_role = p.get("role_type")
        p["role"] = str(raw_role).replace("_", " ").title() if raw_role else "Actor Persona"
        p["archetype"] = str(raw_role) if raw_role else "persona"
        personas.append(p)

    policies: list[dict[str, Any]] = []
    for s in specs_by_type.get("product/policy", []):
        pol = dict(s["frontmatter"])
        pol["id"] = str(pol.get("id") or s.get("id") or "")
        pol["title"] = str(pol.get("title") or s.get("title") or pol["id"])
        pol["category"] = str(pol.get("category") or "governance")
        raw_pol_invs = pol.get("invariants")
        if isinstance(raw_pol_invs, list):
            norm_pol_invs: list[dict[str, Any]] = []
            for inv_item in raw_pol_invs:
                if isinstance(inv_item, dict):
                    inv_copy = dict(inv_item)
                    inv_copy["id"] = str(inv_copy.get("id") or "")
                    inv_copy["rule"] = str(inv_copy.get("rule") or "")
                    norm_pol_invs.append(inv_copy)
            pol["invariants"] = norm_pol_invs
        else:
            pol["invariants"] = []
        pol["body"] = s.get("body", "")
        pol["path"] = s.get("path", "")
        policies.append(pol)

    spec_title_by_id: dict[str, str] = {
        str(s.get("id") or ""): str(s.get("title") or "") for s in specs if s.get("id") and s.get("title")
    }
    invariants: list[dict[str, Any]] = []
    for inv_ent in arch_idx.get_entities(entity_type="invariant"):
        iid = str(inv_ent.get("id") or "").strip()
        if not iid:
            continue
        src_doc_type = str(inv_ent.get("source_doc_type") or "")
        src_id = str(inv_ent.get("source_id") or "")
        rule = inv_ent.get("rule")
        tb = inv_ent.get("test_binding") or "N/A"
        inv_title = _humanize_token(iid) or iid
        src_title = spec_title_by_id.get(src_id) or _humanize_token(src_id)
        src_label, default_cat, default_rule = _INVARIANT_DOC_DEFAULTS.get(src_doc_type, _DEFAULT_INVARIANT_META)
        inv_entry: dict[str, Any] = {
            "id": iid,
            "title": inv_title,
            "rule": str(rule or default_rule),
            "category": (inv_ent.get("category") or default_cat) if src_doc_type == "product/policy" else default_cat,
            "source_type": f"{src_label} ({src_id})",
            "source_title": src_title,
            "test_binding": tb,
        }
        if src_doc_type == "product/policy":
            inv_entry["severity"] = inv_ent.get("severity") or "blocking"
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
            did = dec.get("id")
            if did and did in seen_dec_ids:
                continue
            if did:
                seen_dec_ids.add(did)
            d_entry = dict(dec)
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
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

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
        status = str(fm.get("status", "proposed")).lower()
        raw_muts = fm.get("mutations", [])
        if not isinstance(raw_muts, list):
            raw_muts = []
        muts = [normalize_delta_mutation(m) if isinstance(m, dict) else m for m in raw_muts]
        d_path_norm = str(d.get("path", "")).replace("\\", "/")
        derived_affects, derived_blast_radius = arch_idx.compute_delta_impact(mutations=muts, sync=False)
        raw_d_intent = fm.get("intent")
        d_intent = raw_d_intent if isinstance(raw_d_intent, dict) else {}
        delta_item = {
            "id": d["id"],
            "title": d["title"],
            "status": status,
            "kind": str(d_intent.get("kind") or "feature"),
            "motivation": str(d_intent.get("motivation") or ""),
            "mutations": muts,
            "affects": derived_affects,
            "blast_radius": derived_blast_radius,
            "vcs": fm.get("vcs"),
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
        outcome = decision_dict.get("outcome") or (
            fm.get("status") if fm.get("status") in ("adopted", "discarded", "pivoted") else ""
        )
        exp_rel_path = str(exp.get("path") or "")
        raw_res_deltas = decision_dict.get("resulting_deltas") or []
        if isinstance(raw_res_deltas, str):
            raw_delta_refs = [raw_res_deltas] if raw_res_deltas.strip() else []
        elif isinstance(raw_res_deltas, list):
            raw_delta_refs = [str(d) for d in raw_res_deltas if d]
        else:
            raw_delta_refs = []
        resulting_deltas: list[str] = []
        for raw_d in raw_delta_refs:
            resolved_d = resolve_ref_id(raw_d, source_file_path=exp_rel_path) or str(raw_d).strip()
            _add_unique(resulting_deltas, resolved_d)
        exit_criteria, findings, recommendation = _extract_exploration_fields(
            fm=fm,
            body=exp_body,
            decision_dict=decision_dict,
            outcome=str(outcome or ""),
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
        if resulting_deltas:
            decision_dict["resulting_deltas"] = resulting_deltas
        exp_path_norm = str(exp.get("path", "")).replace("\\", "/")
        explorations.append(
            {
                "id": exp["id"],
                "title": exp["title"],
                "status": fm.get("status", "proposed"),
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
        "stale_memories": [],
        "expired_memories": [],
        "unverifiable_memories": [],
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
            mid = str(entry.get("id") or "")
            rel_p = _to_repo_rel_posix(entry.get("relative_path") or entry.get("path") or "", repo_root_resolved)
            raw_targets = entry.get("targets")
            targets = raw_targets if isinstance(raw_targets, dict) else {}
            raw_ent = targets.get("entities")
            raw_pth = targets.get("paths")
            memories.append(
                {
                    "id": mid,
                    "title": str(entry.get("title") or mid),
                    "category": str(entry.get("category") or "feedback"),
                    "status": str(entry.get("status") or "active"),
                    "summary": str(entry.get("summary") or ""),
                    "targets": {
                        "entities": [str(e) for e in raw_ent if isinstance(e, str)]
                        if isinstance(raw_ent, list)
                        else [],
                        "paths": [str(p) for p in raw_pth if isinstance(p, str)] if isinstance(raw_pth, list) else [],
                    },
                    "verified_at": str(entry.get("verified_at") or ""),
                    "verified_commit": entry.get("verified_commit"),
                    "expires_at": entry.get("expires_at"),
                    "promoted_to": entry.get("promoted_to"),
                    "freshness": str(entry.get("freshness") or "fresh"),
                    "freshness_reason": str(entry.get("freshness_reason") or ""),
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
        for list_key in ("stale_memories", "expired_memories", "unverifiable_memories"):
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


def get_portal_data(eidos_dir: Path) -> dict[str, Any]:
    """Inspect and extract all living specifications into a structured portal payload."""
    eidos_path, repo_root_resolved = _resolve_portal_roots(eidos_dir)
    project = load_project(repo_root_resolved)
    validator = SpecValidator()
    report = validator.validate_directory(eidos_path)

    specs: list[dict[str, Any]] = []
    specs_by_type: dict[str, list[dict[str, Any]]] = {}

    for doc in report.documents:
        rel_path = _to_repo_rel_posix(doc.file_path, repo_root_resolved)
        doc_fm = doc.frontmatter if isinstance(doc.frontmatter, dict) else {}
        doc_body = doc.body
        if doc.doc_type == "delta/mutation":
            doc_status = str(doc_fm.get("status", "proposed")).strip().lower()
            if doc_status in ("applied", "rejected"):
                raw_intent = doc_fm.get("intent")
                intent_dict = raw_intent if isinstance(raw_intent, dict) else {}
                mot = str(intent_dict.get("motivation") or "").strip()
                doc_body = (
                    f"= SpecDelta: {doc.title or doc.doc_id}\n\n{mot}\n"
                    if mot
                    else f"= SpecDelta: {doc.title or doc.doc_id}\n"
                )
        item = {
            "id": doc.doc_id,
            "title": doc.title or doc.doc_id,
            "type": doc.doc_type,
            "schema": doc.schema_ref,
            "path": rel_path,
            "filename": doc.file_path.name,
            "frontmatter": doc_fm,
            "body": doc_body,
            "is_valid": doc.is_valid,
            "errors": doc.errors,
        }
        specs.append(item)
        specs_by_type.setdefault(doc.doc_type, []).append(item)

    arch_doc = next((s for s in specs if s["type"] == "tech/architecture"), None)
    sys_doc = next((s for s in specs if s["type"] == "product/system"), None)
    system_title = (
        (sys_doc["frontmatter"].get("title") if sys_doc else None)
        or (arch_doc["frontmatter"].get("title") if arch_doc else None)
        or getattr(project, "system_title", None)
        or "Living Architecture System"
    )
    system_id = (sys_doc["id"] if sys_doc else None) or getattr(project, "system_id", "SYS-001")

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


def _extract_design_systems(
    eidos_path: Path,
    specs_by_type: dict[str, list[dict[str, Any]]],
    resolve_ref: Any = None,
    conn: Any = None,
    repo_root: Path | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Scan and parse multi-design systems, W3C tokens.json, UI components, clients, flows, and screens."""

    def _res(val: Any, source_file_path: str | None = None) -> str:
        if resolve_ref is not None:
            try:
                return str(resolve_ref(val, source_file_path=source_file_path))
            except TypeError:
                return str(resolve_ref(val))
        return str(val or "").strip()

    # Reverse-map capabilities and clients from persisted knowledge graph edges
    clt_to_caps: dict[str, list[str]] = {}
    scr_to_caps: dict[str, list[str]] = {}
    flw_to_caps: dict[str, list[str]] = {}
    scr_to_client: dict[str, str] = {}
    flw_to_clients: dict[str, list[str]] = {}
    if conn is not None:
        for src_id, dst_id, rel_type in conn.execute(
            "SELECT source_id, target_id, rel_type FROM edges WHERE rel_type IN ('delivered_by', 'has_screen', 'has_flow');"
        ).fetchall():
            src = str(src_id or "").strip()
            target = str(dst_id or "").strip()
            if rel_type == "delivered_by":
                if target.startswith("CLT-"):
                    _add_unique(clt_to_caps.setdefault(target, []), src)
                elif target.startswith("SCR-"):
                    _add_unique(scr_to_caps.setdefault(target, []), src)
                elif target.startswith("FLOW-"):
                    _add_unique(flw_to_caps.setdefault(target, []), src)
            elif rel_type == "has_screen" and src.startswith("CLT-"):
                scr_to_client.setdefault(target, src)
            elif rel_type == "has_flow" and src.startswith("CLT-"):
                _add_unique(flw_to_clients.setdefault(target, []), src)

    systems: list[dict[str, Any]] = []
    design_specs = specs_by_type.get("design/system", [])
    repo_root_resolved = repo_root.resolve() if repo_root is not None else _resolve_portal_roots(eidos_path)[1]

    for ds in design_specs:
        fm = ds["frontmatter"]
        sys_id = ds["id"]
        ds_rel_path = ds.get("path", "")
        ds_file_path: Path | None = (repo_root_resolved / ds_rel_path) if ds_rel_path else None
        sys_dir = (
            ds_file_path.parent
            if (ds_file_path is not None and ds_file_path.exists())
            else (eidos_path / "design" / "systems" / sys_id.lower().replace("ds-", ""))
        )
        tok_cfg = fm.get("tokens") if isinstance(fm.get("tokens"), dict) else {}
        manifest_ref = tok_cfg.get("manifest")
        tokens_file: Path | None = None
        tokens_warning: str | None = None
        if isinstance(manifest_ref, str) and manifest_ref.strip():
            cand_rel = manifest_ref.strip()
            cand_path = Path(cand_rel)
            candidates = (
                (cand_path,)
                if cand_path.is_absolute()
                else (
                    sys_dir / cand_rel,
                    repo_root_resolved / cand_rel,
                    eidos_path / cand_rel,
                )
            )
            rejected_outside = False
            for candidate in candidates:
                cand_resolved = _safe_resolve_or_none(candidate)
                if cand_resolved is None:
                    continue
                if not cand_resolved.is_relative_to(repo_root_resolved):
                    rejected_outside = True
                    continue
                if _safe_is_file(cand_resolved):
                    tokens_file = cand_resolved
                    break
            if tokens_file is None and rejected_outside:
                tokens_warning = f"Blocked tokens.manifest '{cand_rel}': path resolves outside repository root."
        else:
            default_tokens = sys_dir / "tokens.json"
            default_resolved = _safe_resolve_or_none(default_tokens)
            if default_resolved is not None:
                if not default_resolved.is_relative_to(repo_root_resolved):
                    tokens_warning = "Blocked default tokens.json: path resolves outside repository root."
                elif _safe_is_file(default_resolved):
                    tokens_file = default_resolved

        tokens_data: dict[str, Any] = {}
        if tokens_file is not None and tokens_file.is_file():
            try:
                parsed_tok = orjson.loads(tokens_file.read_text(encoding="utf-8"))
                tokens_data = parsed_tok if isinstance(parsed_tok, dict) else {}
            except (orjson.JSONDecodeError, ValueError, OSError):
                tokens_data = {}

        raw_extends = fm.get("extends")
        resolved_extends = (
            _res(raw_extends, source_file_path=ds_rel_path or None)
            if isinstance(raw_extends, str) and raw_extends.strip()
            else raw_extends
        )
        raw_brand = fm.get("brand_name")
        brand_name = raw_brand.strip() if isinstance(raw_brand, str) and raw_brand.strip() else ds["title"]
        sys_entry: dict[str, Any] = {
            "id": sys_id,
            "title": ds["title"],
            "client": "core",
            "brand_name": brand_name,
            "extends": resolved_extends,
            "tokens": tokens_data,
        }
        if tokens_warning:
            sys_entry["tokens_warning"] = tokens_warning
        systems.append(sys_entry)

    default_ds_id = systems[0]["id"] if systems else "DS-001"

    # Clients (and map client -> design_system)
    clt_to_ds: dict[str, str] = {}
    ds_to_client: dict[str, str] = {}

    clients: list[dict[str, Any]] = []
    for clt in specs_by_type.get("design/client", []):
        fm = clt["frontmatter"]
        clt_id = clt["id"]
        clt_path = str(clt.get("path") or "") or None
        ds_ref = _res(fm.get("design_system", default_ds_id), source_file_path=clt_path) or default_ds_id
        clt_to_ds[clt_id] = ds_ref
        ds_to_client.setdefault(ds_ref, clt_id)

        raw_clt_screens = fm.get("screens", []) or []
        resolved_clt_screens = [
            (_res(ref, source_file_path=clt_path) or str(ref).strip()) if isinstance(ref, str) else ref
            for ref in (raw_clt_screens if isinstance(raw_clt_screens, list) else [])
        ]
        raw_clt_flows = fm.get("flows", []) or []
        resolved_clt_flows = [
            (_res(ref, source_file_path=clt_path) or str(ref).strip()) if isinstance(ref, str) else ref
            for ref in (raw_clt_flows if isinstance(raw_clt_flows, list) else [])
        ]

        clients.append(
            {
                "id": clt_id,
                "title": clt["title"],
                "platform": fm.get("platform", "web"),
                "design_system": ds_ref,
                "container": _res(fm.get("container", "N/A"), source_file_path=clt_path) or "N/A",
                "capabilities": clt_to_caps.get(clt_id, []),
                "screens": resolved_clt_screens,
                "flows": resolved_clt_flows,
                "body": clt["body"],
            }
        )

    for sys_item in systems:
        if sys_item["id"] in ds_to_client:
            sys_item["client"] = ds_to_client[sys_item["id"]]

    clients_by_id: dict[str, str] = {c["id"]: str(c.get("title") or c["id"]) for c in clients if c.get("id")}
    screens_by_id: dict[str, str] = {}
    screen_stem_counts: dict[str, int] = {}
    screen_stem_titles: dict[str, str] = {}
    for scr in specs_by_type.get("design/screen", []):
        stitle = str(scr.get("title") or scr["id"])
        screens_by_id[scr["id"]] = stitle
        spath = str(scr.get("path") or "").replace("\\", "/")
        while spath.startswith("./"):
            spath = spath[2:]
        if spath:
            screens_by_id[spath] = stitle
            if spath.startswith("eidos/"):
                screens_by_id[spath[6:]] = stitle
            stem = Path(spath).stem
            if stem:
                screen_stem_counts[stem] = screen_stem_counts.get(stem, 0) + 1
                screen_stem_titles[stem] = stitle
    for stem, cnt in screen_stem_counts.items():
        if cnt == 1 and stem not in screens_by_id:
            screens_by_id[stem] = screen_stem_titles[stem]

    # Flows
    flows: list[dict[str, Any]] = []
    for fl in specs_by_type.get("design/flow", []):
        fm = fl["frontmatter"]
        fl_id = fl["id"]
        fl_path = str(fl.get("path") or "") or None
        flow_type = fm.get("flow_type", "client_internal")
        raw_steps = fm.get("steps", [])
        steps: list[Any] = []
        for st in raw_steps if isinstance(raw_steps, list) else []:
            if isinstance(st, dict):
                st_copy = dict(st)
                raw_scr = st_copy.get("screen")
                if isinstance(raw_scr, str) and raw_scr.strip():
                    st_copy["screen"] = _res(raw_scr, source_file_path=fl_path) or raw_scr.strip()
                raw_clt = st_copy.get("client")
                if isinstance(raw_clt, str) and raw_clt.strip():
                    st_copy["client"] = _res(raw_clt, source_file_path=fl_path) or raw_clt.strip()
                steps.append(st_copy)
        body = fl.get("body", "")
        mermaid_steps = [s for s in steps if isinstance(s, dict)]
        mermaid = _extract_or_generate_flow_mermaid(
            fl_id,
            flow_type,
            mermaid_steps,
            body,
            clients_by_id=clients_by_id,
            screens_by_id=screens_by_id,
        )
        derived_clients = list(flw_to_clients.get(fl_id, []))
        flows.append(
            {
                "id": fl_id,
                "title": fl["title"],
                "status": fm.get("status", "active"),
                "flow_type": flow_type,
                "client": derived_clients[0] if derived_clients else None,
                "clients": derived_clients,
                "capabilities": flw_to_caps.get(fl_id, []),
                "steps": steps,
                "mermaid": mermaid,
                "body": body,
            }
        )

    # UI Components
    ui_components: list[dict[str, Any]] = []
    for uic in specs_by_type.get("design/ui-component", []):
        fm = uic["frontmatter"]
        uic_path = str(uic.get("path") or "") or None
        raw_variants = fm.get("variants")
        raw_states = fm.get("states")
        raw_uic_invs = fm.get("invariants")
        ui_components.append(
            {
                "id": uic["id"],
                "title": uic["title"],
                "design_system": _res(fm.get("design_system", default_ds_id), source_file_path=uic_path)
                or default_ds_id,
                "category": fm.get("category", "layouts"),
                "status": fm.get("status", "active"),
                "variants": raw_variants if isinstance(raw_variants, list) else [],
                "states": raw_states if isinstance(raw_states, list) else [],
                "invariants": [x for x in raw_uic_invs if isinstance(x, dict)]
                if isinstance(raw_uic_invs, list)
                else [],
                "body": uic["body"],
            }
        )

    # Screens and state machines
    screens: list[dict[str, Any]] = []
    for scr in specs_by_type.get("design/screen", []):
        fm = scr["frontmatter"]
        scr_id = scr["id"]
        raw_states = fm.get("states", [])
        states = raw_states if isinstance(raw_states, list) else []
        raw_slots = fm.get("slots")
        slots = raw_slots if isinstance(raw_slots, dict) else {}
        mermaid_state = _generate_screen_state_mermaid(scr_id, states, [])
        owning_client = scr_to_client.get(scr_id, "N/A")
        screens.append(
            {
                "id": scr_id,
                "title": scr["title"],
                "route": fm.get("route", "/"),
                "client": owning_client,
                "system_ref": clt_to_ds.get(owning_client, default_ds_id),
                "states": states,
                "slots": slots,
                "capabilities": scr_to_caps.get(scr_id, []),
                "mermaid": mermaid_state,
                "body": scr.get("body", ""),
                "path": scr.get("path", ""),
            }
        )

    return {
        "systems": systems,
        "ui_components": ui_components,
        "screens": screens,
        "clients": clients,
        "flows": flows,
    }
