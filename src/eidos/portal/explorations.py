"""Exploration and Markdown section summary extraction for the Living Web Portal (CMP-PORTAL-GENERATOR)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import (
    extract_markdown_section_summary,
    scan_markdown_h2_sections,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.core.workspace.project import resolve_spec_and_repo_roots

_ANY_MD_HEADING_RE = re.compile(r"^#{2,6}[ \t]+(.+?)[ \t]*#*[ \t]*$")


def _add_unique(lst: list[str], item: str) -> None:
    """Append ``item`` to ``lst`` when non-empty and not already present."""
    if item and item not in lst:
        lst.append(item)


def _coerce_portal_str(value: Any, default: str = "") -> str:
    """Coerce a YAML scalar (str/int/float/bool/date) to a string, falling back on None/blank/containers."""
    if value is None or isinstance(value, (dict, list)):
        return default
    if isinstance(value, bool):
        return "true" if value else "false"
    text = str(value)
    return text if text.strip() else default


def _coerce_portal_str_list(value: Any) -> list[str]:
    """Coerce a YAML list of scalar items into a list of non-empty strings."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        text = _coerce_portal_str(item).strip()
        if text:
            out.append(text)
    return out


def _strip_fenced_blocks(text: str) -> str:
    """Remove Markdown fenced code blocks from ``text``."""
    return strip_markdown_fenced_blocks(text)


def _scan_any_heading_sections(prose_body: str) -> list[tuple[str, str]]:
    """Split comment- and fence-stripped Markdown prose at any H2+ (``^#{2,6}[ \\t]+``) heading."""
    if not prose_body:
        return []
    sections: list[tuple[str, list[str]]] = []
    for line in prose_body.splitlines():
        m_head = _ANY_MD_HEADING_RE.match(line)
        if m_head:
            sections.append((m_head.group(1).strip(), []))
            continue
        if sections:
            sections[-1][1].append(line)
    return [(heading, "\n".join(buf).strip()) for heading, buf in sections]


def _first_subsection_paragraph(section_text: str) -> str:
    """Extract the first prose paragraph or bullet from a comment- and fence-stripped subsection."""
    para: list[str] = []
    for raw_line in strip_markdown_comments(section_text).splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if para:
                break
            continue
        if stripped.startswith("|"):
            if para:
                break
            continue
        if stripped.startswith("#"):
            if para:
                break
            continue
        para.append(stripped)
    if not para:
        return ""
    if len(para) == 1:
        para[0] = re.sub(r"^(?:[-*+]|\d+\.)[ \t]+", "", para[0]).strip()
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
    raw = extract_markdown_section_summary(
        body,
        primary_heading_pattern,
        bullet_label_pattern=bullet_label,
    ) or extract_markdown_section_summary(body, fallback_heading_pattern)
    if not raw:
        prose_body = _strip_fenced_blocks(strip_markdown_comments(body or ""))
        raw = _extract_subsection_summary(prose_body, primary_heading_pattern) or _extract_subsection_summary(
            prose_body, fallback_heading_pattern
        )
    return re.sub(
        rf"^(?:[-*+][ \t]+)?\*{{1,2}}{re.escape(bullet_label)}:?\*{{1,2}}:?[ \t]*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()


def _parse_exit_criteria_section(sec_body: str) -> list[str]:
    """Parse bulleted or prose exit criteria items from a fence-stripped section body."""
    if not sec_body or not sec_body.strip():
        return []
    criteria_items: list[str] = []
    for line in sec_body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("|", "#", "---", "```", "~~~")):
            continue
        if re.match(r"^(?:[-*+][ \t]+)?\*{1,2}Hypothesis:?\*{1,2}:?", stripped, re.IGNORECASE):
            continue
        m_bul = re.match(r"^(?:[-*+]|\d+\.)[ \t]+(.+)$", stripped)
        if m_bul:
            val = re.sub(r"^\*{1,2}Exit Criteria:?\*{1,2}:?[ \t]*", "", m_bul.group(1), flags=re.IGNORECASE).strip()
            if val and not re.match(r"^\*{1,2}Hypothesis:?\*{1,2}:?", val, re.IGNORECASE):
                criteria_items.append(" ".join(val.split()))
    if not criteria_items:
        for line in sec_body.splitlines():
            stripped = line.strip()
            if (
                stripped
                and not stripped.startswith(("|", "#", "---", "```", "~~~"))
                and not re.match(r"^(?:[-*+][ \t]+)?\*{1,2}Hypothesis:?\*{1,2}:?", stripped, re.IGNORECASE)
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
    clean_body = strip_markdown_comments(body or "")
    prose_body = _strip_fenced_blocks(clean_body)
    h2_sections, _ = scan_markdown_h2_sections(clean_body)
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
        exit_criteria = {
            str(k): (_coerce_portal_str(v).strip() if not isinstance(v, (dict, list)) else v)
            for k, v in raw_ec.items()
            if v is not None and str(v).strip()
        }
    elif isinstance(raw_ec, list) and raw_ec:
        exit_criteria = _coerce_portal_str_list(raw_ec)
    elif raw_ec is not None and not isinstance(raw_ec, (dict, list)):
        coerced_ec = _coerce_portal_str(raw_ec).strip()
        if coerced_ec:
            exit_criteria = [coerced_ec]

    if not exit_criteria:
        criteria_items: list[str] = []
        # Inline bullet or unbulleted bold header form: `- **Exit Criteria**: ...`, `**Exit Criteria**:`, etc.
        m_inline_ec = re.search(
            r"^[ \t]*((?:[-*+])[ \t]+)?\*{1,2}Exit Criteria:?\*{1,2}:?[ \t]*(.*)",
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
                    m_sub = re.match(r"^[ \t]+[-*+][ \t]+(.+)$", line)
                else:
                    if re.match(r"^[ \t]*[-*+][ \t]+\*{1,2}[^*]+(?::\*{1,2}|\*{1,2}[ \t]*:)", line):
                        break
                    m_sub = re.match(r"^[ \t]*[-*+][ \t]+(.+)$", line)
                if not m_sub:
                    break
                cleaned = " ".join(m_sub.group(1).split()).strip()
                if cleaned:
                    criteria_items.append(cleaned)
            if inline_head and not criteria_items:
                criteria_items.append(inline_head)

        if not criteria_items:
            # Section form: H2 `## ... Exit Criteria ...` first, then fence/comment-safe H3+ `### ...` fallback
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
    explicit_rec = (
        _coerce_portal_str(decision_dict.get("recommendation")).strip()
        or _coerce_portal_str(fm.get("recommendation")).strip()
    )

    if not explicit_rec:
        m_rec_inline = re.search(
            r"^[ \t]*(?:[-*+][ \t]+)?\*{1,2}(?:Recommendation|Decision):?\*{1,2}:?[ \t]*([^\n]+)",
            prose_body,
            re.MULTILINE | re.IGNORECASE,
        )
        if m_rec_inline:
            explicit_rec = " ".join(m_rec_inline.group(1).split()).strip()

    if outcome_sec_content:
        for line in outcome_sec_content.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("|", "#", "---", "```", "~~~")):
                continue
            cleaned = re.sub(r"^(?:[-*+]|\d+\.)[ \t]+", "", stripped).strip()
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
