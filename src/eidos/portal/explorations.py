"""Exploration and AsciiDoc section summary extraction for the Living Web Portal (CMP-PORTAL-GENERATOR)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import (
    extract_asciidoc_section_summary,
    scan_asciidoc_h2_sections,
    strip_asciidoc_comments,
)
from eidos.core.workspace.project import resolve_spec_and_repo_roots

_ADOC_DELIM_BLOCK_RE = re.compile(r"^(?:-{4,}|\.{4,}|\+{4,}|={4,}|\*{4,}|_{4,})$")
_MD_CODE_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
_ANY_ADOC_HEADING_RE = re.compile(r"^==+[ \t]+(.+?)[ \t]*$")
_ADOC_ATTR_BLOCK_RE = re.compile(r"^\[[^\]]+\]$")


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
