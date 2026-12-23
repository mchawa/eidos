"""Strict Eidos Markdown (CommonMark + GFM) dialect linter (CMP-SPEC-VALIDATOR).

Enforces a single portable Markdown dialect that renders identically across GitHub, GitLab,
VS Code, and the Eidos Living Web Portal:
- CommonMark 0.31.2 + GFM pipe tables + GFM strikethrough + fenced ``mermaid`` blocks
- Canonical GitHub/GitLab 5 Alerts: ``> [!NOTE]``, ``> [!TIP]``, ``> [!IMPORTANT]``, ``> [!WARNING]``, ``> [!CAUTION]``
- ATX headings (``#``, ``##``, ...) and fenced code blocks (`` ``` `` / ``~~~``) only
- Standard HTML comments (``<!-- ... -->``) permitted; raw HTML/JSX, Setext headings, 4-space indented
  code blocks, Obsidian wikilinks, MkDocs admonitions, Pandoc fenced divs/attribute lists, GitLab
  multiline quotes, footnotes, and leftover AsciiDoc syntax are rejected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token

CANONICAL_ALERT_TYPES: frozenset[str] = frozenset({"NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"})

_MD_LINT_PARSER = MarkdownIt("commonmark", {"html": True}).enable(["table", "strikethrough"])

_HTML_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
_ALERT_MARKER_RE = re.compile(r"^\[!([A-Za-z0-9_-]+)\]([+-])?(.*)$")
_WIKILINK_RE = re.compile(r"!?\[\[[^\[\]\r\n]+\]\]")
_MKDOCS_ADMONITION_RE = re.compile(r"^(?:!!!|\?\?\?\+?)[ \t]+[A-Za-z0-9_-]+")
_PANDOC_FENCED_DIV_RE = re.compile(r"^:{3,}(?:[ \t]+|\{|$)")
_PANDOC_ATTR_LIST_RE = re.compile(r"[ \t]+\{[.#][A-Za-z0-9_.:=# \t-]+\}[ \t]*$")
_GITLAB_MULTILINE_QUOTE_RE = re.compile(r"^>>>(?:[ \t]|$)")
_FOOTNOTE_RE = re.compile(r"\[\^[^\s\]]+\]")
_ASCIIDOC_LINE_RE = re.compile(
    r"^(?:"
    r"={1,6}[ \t]+\S"
    r"|:(?:toc|doctype|icons|sectnums|source-highlighter|nofooter|showtitle|idprefix|idseparator)!?:"
    r"|\|===$"
    r"|\[(?:source,[^\]]*|mermaid(?:[#.][^\]]*)?|quote(?:,[^\]]*)?|NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]$"
    r"|(?:include|ifdef|ifndef|endif)::"
    r")"
)
_ASCIIDOC_INLINE_MACRO_RE = re.compile(r"\b(?:xref|link):[^\s\[]+\[")


@dataclass(frozen=True)
class DialectViolation:
    """Single Markdown dialect violation with 1-based body line number."""

    rule: str
    body_line: int
    message: str


def _is_pure_html_comment(raw_html: str) -> bool:
    """Return True iff ``raw_html`` consists exclusively of valid ``<!-- ... -->`` HTML comments."""
    stripped = raw_html.strip()
    if not stripped.startswith("<!--"):
        return False
    remainder = _HTML_COMMENT_RE.sub("", stripped).strip()
    return remainder == ""


def _iter_plain_text_lines(inline_tok: Token, base_line: int) -> list[tuple[int, str]]:
    """Reconstruct prose lines from an ``inline`` token, replacing inline code/image/HTML spans with a neutral sentinel."""
    children = getattr(inline_tok, "children", None) or []
    if not children:
        return [(base_line, getattr(inline_tok, "content", ""))]
    lines_out: list[tuple[int, str]] = []
    cur_parts: list[str] = []
    cur_line = base_line
    for child in children:
        ctype = child.type
        if ctype in ("softbreak", "hardbreak"):
            lines_out.append((cur_line, "".join(cur_parts)))
            cur_parts = []
            cur_line += 1
        elif ctype in ("code_inline", "image"):
            cur_parts.append("_")
        elif ctype == "text":
            cur_parts.append(child.content)
        elif ctype == "html_inline":
            if _is_pure_html_comment(child.content):
                cur_line += child.content.count("\n")
            else:
                cur_parts.append("_")
    lines_out.append((cur_line, "".join(cur_parts)))
    return lines_out


_FOOTNOTE_DEF_LINE_RE = re.compile(r"^[ \t]{0,3}\[\^[^\s\]]+\]:")


def _find_footnote_def_lines(raw_lines: list[str], fenced_ranges: list[tuple[int, int]]) -> list[int]:
    """Return 1-based line numbers of non-fenced lines defining CommonMark footnote references (``[^id]:``)."""
    lines_out: list[int] = []
    for idx, raw_line in enumerate(raw_lines):
        if any(start <= idx < end for start, end in fenced_ranges):
            continue
        if _FOOTNOTE_DEF_LINE_RE.match(raw_line):
            lines_out.append(idx + 1)
    return lines_out


def lint_markdown_dialect(body: str) -> list[DialectViolation]:
    """Lint a Markdown specification body against the strict Eidos Markdown (CommonMark/GFM) dialect."""
    if not body or not body.strip():
        return []

    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = normalized.split("\n")
    env: dict[str, object] = {}
    tokens = _MD_LINT_PARSER.parse(normalized, env)

    violations: list[DialectViolation] = []
    seen_keys: set[tuple[str, int, str]] = set()

    def _add(rule: str, body_line: int, message: str) -> None:
        key = (rule, body_line, message)
        if key not in seen_keys:
            seen_keys.add(key)
            violations.append(DialectViolation(rule=rule, body_line=body_line, message=message))

    fenced_ranges: list[tuple[int, int]] = [
        (tok.map[0], tok.map[1]) for tok in tokens if tok.type == "fence" and tok.map is not None
    ]
    refs = env.get("references")
    if isinstance(refs, dict) and any(str(k).startswith("^") for k in refs):
        def_lines = _find_footnote_def_lines(raw_lines, fenced_ranges) or [1]
        for ln in def_lines:
            _add(
                "footnote_syntax",
                ln,
                "Markdown footnote syntax ('[^id]') is not portable across CommonMark viewers; inline the note or use a standard section.",
            )

    blockquote_depth = 0
    in_heading = False
    in_paragraph = False
    first_block_in_blockquote: list[bool] = []

    for idx, tok in enumerate(tokens):
        ttype = tok.type
        line_1 = (tok.map[0] + 1) if tok.map else 1

        if ttype == "blockquote_open":
            blockquote_depth += 1
            first_block_in_blockquote.append(True)
            if tok.map and tok.map[0] < len(raw_lines):
                src_line = raw_lines[tok.map[0]].lstrip(" \t")
                if blockquote_depth == 1 and _GITLAB_MULTILINE_QUOTE_RE.match(src_line):
                    _add(
                        "gitlab_multiline_quote",
                        line_1,
                        "GitLab-only '>>>' multiline blockquotes are forbidden; use standard CommonMark '>' blockquotes.",
                    )
            continue

        if ttype == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
            if first_block_in_blockquote:
                first_block_in_blockquote.pop()
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            continue

        if ttype == "heading_open":
            in_heading = True
            if tok.markup in ("=", "-"):
                _add(
                    "setext_heading",
                    line_1,
                    "Setext headings ('===' / '---' underlines) are forbidden; use ATX headings ('#', '##', ...).",
                )
            continue

        if ttype == "heading_close":
            in_heading = False
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            continue

        if ttype == "paragraph_open":
            in_paragraph = True
            continue

        if ttype == "paragraph_close":
            in_paragraph = False
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            continue

        if ttype in ("hr", "bullet_list_close", "ordered_list_close", "table_close"):
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            continue

        if ttype == "fence":
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            if tok.map is not None:
                start_ln, end_ln = tok.map
                fence_char = tok.markup[0] if tok.markup else "`"
                fence_len = len(tok.markup) if tok.markup else 3
                end_idx = end_ln - 1
                end_text = raw_lines[end_idx].strip() if 0 <= end_idx < len(raw_lines) else ""
                if tok.level > 0:
                    end_text = re.sub(r"^(?:>\s*)+", "", end_text).strip()
                closed = (end_ln - start_ln >= 2) and len(end_text) >= fence_len and set(end_text) == {fence_char}
                if not closed:
                    _add(
                        "unclosed_fence",
                        line_1,
                        "Unclosed fenced code block is forbidden; close every '```' or '~~~' fence explicitly.",
                    )
            continue

        if ttype == "code_block":
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            _add(
                "indented_code",
                line_1,
                "4-space indented code blocks are forbidden; use fenced code blocks ('```lang').",
            )
            continue

        if ttype == "html_block":
            if first_block_in_blockquote:
                first_block_in_blockquote[-1] = False
            if not _is_pure_html_comment(tok.content):
                _add(
                    "raw_html",
                    line_1,
                    "Raw HTML/JSX block is forbidden in Eidos Markdown; use pure CommonMark/GFM syntax.",
                )
            continue

        if ttype != "inline":
            continue

        # Inspect inline children for raw HTML tags and non-portable syntax outside inline code spans
        child_line = line_1
        for child in tok.children or ():
            if child.type in ("softbreak", "hardbreak"):
                child_line += 1
                continue
            if child.type == "html_inline":
                if _is_pure_html_comment(child.content):
                    child_line += child.content.count("\n")
                else:
                    tag_preview = child.content.strip()
                    if len(tag_preview) > 40:
                        tag_preview = tag_preview[:37] + "..."
                    _add(
                        "raw_html",
                        child_line,
                        f"Raw inline HTML/JSX '{tag_preview}' is forbidden; wrap literal placeholders in backticks or use CommonMark syntax.",
                    )
            elif child.type == "text":
                txt = child.content
                if _WIKILINK_RE.search(txt):
                    _add(
                        "obsidian_wikilink",
                        child_line,
                        "Obsidian '[[wikilink]]' / '![[embed]]' syntax is forbidden; use standard Markdown links '[label](./file.md)'.",
                    )
                if _FOOTNOTE_RE.search(txt):
                    _add(
                        "footnote_syntax",
                        child_line,
                        "Markdown footnote syntax ('[^id]') is not portable across CommonMark viewers; inline the note or use a standard section.",
                    )
                if _ASCIIDOC_INLINE_MACRO_RE.search(txt):
                    _add(
                        "asciidoc_syntax",
                        child_line,
                        "AsciiDoc 'xref:' / 'link:' macros are forbidden in Eidos Markdown; use standard Markdown links '[label](./file.md)'.",
                    )

        prose_lines = _iter_plain_text_lines(tok, line_1)

        # Heading attribute lists ({#id .class})
        if in_heading and prose_lines:
            last_ln, last_text = prose_lines[-1]
            if _PANDOC_ATTR_LIST_RE.search(last_text):
                _add(
                    "pandoc_attr_list",
                    last_ln,
                    "Pandoc/Kramdown heading attribute lists ('{#id .class}') are forbidden in Eidos Markdown.",
                )

        # Blockquote alert validation (raw first line catches inline code/comment suffixes on `[!TYPE]`)
        if blockquote_depth > 0 and in_paragraph and first_block_in_blockquote:
            raw_first = (tok.content.split("\n", 1)[0] if tok.content else "").strip()
            m_alert = _ALERT_MARKER_RE.match(raw_first)
            if m_alert:
                raw_type, fold_flag, trailing = m_alert.group(1), m_alert.group(2), m_alert.group(3)
                parent_tok_level = tokens[idx - 1].level if idx > 0 else 0
                if not first_block_in_blockquote[-1]:
                    _add(
                        "invalid_alert",
                        line_1,
                        "Alert marker ('> [!NOTE]') must appear as the first block of a top-level blockquote.",
                    )
                elif blockquote_depth > 1 or parent_tok_level > 1:
                    _add(
                        "invalid_alert",
                        line_1,
                        "Alert blockquotes ('> [!NOTE]') must be top-level and cannot be nested inside another blockquote or list.",
                    )
                elif raw_type not in CANONICAL_ALERT_TYPES:
                    _add(
                        "invalid_alert",
                        line_1,
                        f"Non-canonical alert marker '[!{raw_type}]'; use uppercase GitHub/GitLab standard alerts: [!NOTE], [!TIP], [!IMPORTANT], [!WARNING], or [!CAUTION].",
                    )
                elif fold_flag or trailing.strip():
                    _add(
                        "invalid_alert",
                        line_1,
                        "Obsidian/GitLab-only collapsible flags ('+'/'-') and custom inline alert titles are forbidden; keep '> [!TYPE]' alone on the first line.",
                    )

        # Paragraph line-level dialect checks (MkDocs admonitions, Pandoc fenced divs, leftover AsciiDoc)
        if in_paragraph:
            for pline, ptext in prose_lines:
                s_txt = ptext.strip()
                if not s_txt:
                    continue
                if _MKDOCS_ADMONITION_RE.match(s_txt):
                    _add(
                        "mkdocs_admonition",
                        pline,
                        "MkDocs/PyMdown '!!!'/'???' admonitions are forbidden; use GitHub/GitLab alerts ('> [!NOTE]').",
                    )
                elif _PANDOC_FENCED_DIV_RE.match(s_txt):
                    _add(
                        "pandoc_fenced_div",
                        pline,
                        "Pandoc/Docusaurus ':::' fenced divs are forbidden; use standard Markdown headings or '> [!NOTE]' alerts.",
                    )
                elif _ASCIIDOC_LINE_RE.match(s_txt):
                    _add(
                        "asciidoc_syntax",
                        pline,
                        "AsciiDoc syntax is forbidden in Eidos Markdown specifications; use CommonMark/GFM syntax.",
                    )

    return violations


__all__ = [
    "CANONICAL_ALERT_TYPES",
    "DialectViolation",
    "lint_markdown_dialect",
]
