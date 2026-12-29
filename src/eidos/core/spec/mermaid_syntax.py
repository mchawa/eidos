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
_LABEL_QUOTE_PREFIX_RE = re.compile(r"^[\s\[(/\\>|`]*$")
_SEQ_MSG_PREFIX_RE = re.compile(r"(?:<<?--?>>?|--?>>?|--?[x)]|->)\s*[^:\n]*:")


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
    in_quote = ""
    bracket_stack: list[str] = []
    bracket_pos_stack: list[int] = []
    in_pipe = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if in_quote == "'":
            cur.append(ch)
            if ch == "'":
                in_quote = ""
            i += 1
            continue
        if in_quote == '"':
            if ch == ";":
                cur_s = "".join(cur)
                after = line[i + 1 :]
                if (
                    _NEXT_DIRECTIVE_RE.match(after)
                    and not _NEXT_DIRECTIVE_RE.match(cur_s)
                    and (
                        (not bracket_stack and not in_pipe)
                        or not _has_closing_delimiter_ahead(after, bracket_stack, in_pipe)
                    )
                ):
                    parts.append(cur_s)
                    cur = []
                    in_quote = ""
                    bracket_stack.clear()
                    bracket_pos_stack.clear()
                    in_pipe = False
                    i += 1
                    continue
            cur.append(ch)
            if ch == '"':
                in_quote = ""
            i += 1
            continue
        if ch == "'":
            prev_ch = line[i - 1] if i > 0 else ""
            next_sq = line.find("'", i + 1)
            next_semi = line.find(";", i + 1)
            if not prev_ch.isalnum() and next_sq != -1 and (next_semi == -1 or next_sq < next_semi):
                in_quote = "'"
            cur.append(ch)
        elif ch == '"':
            cur_s = "".join(cur)
            has_close_dq = line.find('"', i + 1) != -1
            is_style_stmt = bool(_STYLE_STMT_HEAD_RE.match(cur_s))
            is_seq_msg = not bracket_stack and not in_pipe and bool(_SEQ_MSG_PREFIX_RE.search(cur_s))
            in_unquoted_label = bool(
                bracket_stack
                and bracket_stack[-1] in ("[", "(")
                and bracket_pos_stack
                and not _LABEL_QUOTE_PREFIX_RE.fullmatch(cur_s[bracket_pos_stack[-1] :])
            )
            if has_close_dq and not is_style_stmt and not is_seq_msg and not in_unquoted_label:
                in_quote = '"'
            cur.append(ch)
        elif ch in _CLOSE_BY_OPEN:
            bracket_stack.append(ch)
            cur.append(ch)
            bracket_pos_stack.append(len(cur))
        elif ch in "])}":
            if bracket_stack:
                bracket_stack.pop()
                bracket_pos_stack.pop()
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
                bracket_pos_stack.clear()
                in_pipe = False
        else:
            cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts
