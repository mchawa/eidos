"""Pure-stdlib Mermaid syntax primitives shared by SpecValidator and Portal sanitization (CMP-MERMAID-VALIDATOR).

Centralizes UTF-8 BOM/frontmatter stripping, inline ``%%`` comment stripping, and delimiter-aware
``;`` statement splitting so spec-level structural validation (``core/spec/mermaid_validator.py``)
and portal sanitization (``portal/mermaid_sanitize.py``) share one canonical lexer without violating
C4 ``core -> portal`` import boundaries.
"""

from __future__ import annotations

import re

_CLOSE_BY_OPEN: dict[str, str] = {"[": "]", "(": ")", "{": "}"}
_LEADING_FRONTMATTER_RE = re.compile(
    r"\A---(?:[^\S\n]|\ufeff)*\n(?:[\s\S]*?\n)?(?:[^\S\n]|\ufeff)*---(?:[^\S\n]|\ufeff)*(?:\n|\Z)"
)
_NEXT_DIRECTIVE_RE = re.compile(r"^\s*(?:click|links?|callback)\b", flags=re.IGNORECASE)
_HTML_ENTITY_TAIL_RE = re.compile(r"&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$")
_MERMAID_NUM_ENTITY_TAIL_RE = re.compile(r"#[0-9]+$")
_STYLE_STMT_HEAD_RE = re.compile(r"^\s*(?:style|classDef|linkStyle)\b", flags=re.IGNORECASE)
_CSS_HEX_COLOR_TAIL_RE = re.compile(r"(?:fill|stroke|color|background)\s*:\s*#[0-9]+$", flags=re.IGNORECASE)


def strip_mermaid_leading_bom_and_frontmatter(raw_code: str) -> str:
    """Normalize line endings, strip leading whitespace/UTF-8 BOM, and strip leading YAML frontmatter."""
    cleaned = re.sub(r"\r\n?", "\n", raw_code or "")
    cleaned = re.sub(r"\A[\s\ufeff]+", "", cleaned)
    m_fm = _LEADING_FRONTMATTER_RE.match(cleaned)
    if m_fm:
        cleaned = re.sub(r"\A[\s\ufeff]+", "", cleaned[m_fm.end() :])
    return cleaned.strip()


def strip_mermaid_inline_comment(line: str) -> str:
    """Strip an unquoted trailing Mermaid ``%%`` comment while preserving ``%%`` inside double-quoted labels."""
    in_q = False
    n = len(line)
    for i in range(n):
        ch = line[i]
        if ch == '"':
            in_q = not in_q
            continue
        if not in_q and ch == "%" and i + 1 < n and line[i + 1] == "%":
            return line[:i]
    return line


def _has_closing_delimiter_ahead(after: str, bracket_stack: list[str], in_pipe: bool) -> bool:
    """Return True when the active open pipe or top bracket actually closes later on the same line."""
    if in_pipe:
        return "|" in after
    if bracket_stack:
        return _CLOSE_BY_OPEN[bracket_stack[-1]] in after
    return False


def split_mermaid_statements(line: str) -> list[str]:
    """Split a Mermaid line on unquoted ';' delimiters while preserving entities inside closed labels."""
    parts: list[str] = []
    cur: list[str] = []
    in_q = False
    bracket_stack: list[str] = []
    in_pipe = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_q:
            cur.append(ch)
            if ch == '"':
                in_q = False
            i += 1
            continue
        if ch == '"':
            in_q = True
            cur.append(ch)
        elif ch in _CLOSE_BY_OPEN:
            bracket_stack.append(ch)
            cur.append(ch)
        elif ch in "])}":
            if bracket_stack:
                bracket_stack.pop()
            cur.append(ch)
        elif ch == "|":
            in_pipe = not in_pipe
            cur.append(ch)
        elif ch == ";":
            cur_s = "".join(cur)
            after = line[i + 1 :]
            next_is_directive = bool(_NEXT_DIRECTIVE_RE.match(after))
            is_html_entity = bool(_HTML_ENTITY_TAIL_RE.search(cur_s))
            is_mermaid_num_entity = (
                bool(_MERMAID_NUM_ENTITY_TAIL_RE.search(cur_s))
                and not _STYLE_STMT_HEAD_RE.match(cur_s)
                and not _CSS_HEX_COLOR_TAIL_RE.search(cur_s)
            )
            keep_entity = False
            if (is_html_entity or is_mermaid_num_entity) and (
                not next_is_directive
                or ((bracket_stack or in_pipe) and _has_closing_delimiter_ahead(after, bracket_stack, in_pipe))
            ):
                keep_entity = True
            if keep_entity:
                cur.append(ch)
            else:
                parts.append(cur_s)
                cur = []
                bracket_stack.clear()
                in_pipe = False
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts
