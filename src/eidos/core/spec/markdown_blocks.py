"""Unified CommonMark block, fence, blockquote, and inline-code scanner (CMP-SPEC-PARSER).

Provides a single strictly linear-time (``O(N)``) ``markdown-it-py`` and pointer-scan foundation
shared across ``markdown_dialect.py``, ``mermaid_validator.py``, ``plugin/managed_block.py``,
``lifecycle/memory/format.py``, and ``contracts/schema.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token

_CM_EOL_RE = re.compile(r"\r\n|\n|\r")
_MARKDOWN_FENCE_OPEN_RE = re.compile(r"^([ \t]*)(`{3,}|~{3,})([^\r\n]*)$")

_PARSER_CACHE: dict[tuple[bool, bool, bool, bool, bool], MarkdownIt] = {}


@dataclass(frozen=True)
class MarkdownFenceBlock:
    """A CommonMark fenced code block token enriched with blockquote nesting depth and closure state."""

    fence_char: str
    fence_len: int
    info: str
    lang: str
    content: str
    start_line: int
    end_line: int
    blockquote_depth: int
    closed: bool


def _get_markdown_parser(
    *,
    allow_html: bool,
    enable_gfm: bool,
    parse_inline: bool,
    disable_text_join: bool,
    disable_links: bool,
) -> MarkdownIt:
    """Return a cached ``markdown-it-py`` CommonMark parser configured for the requested scan mode."""
    key = (allow_html, enable_gfm, parse_inline, disable_text_join, disable_links)
    parser = _PARSER_CACHE.get(key)
    if parser is None:
        parser = MarkdownIt("commonmark", {"html": allow_html})
        if enable_gfm:
            parser.enable(["table", "strikethrough"])
        if not parse_inline:
            parser.disable("inline")
        else:
            if disable_text_join:
                parser.disable("text_join")
            if disable_links:
                parser.disable(["link", "image"])
        _PARSER_CACHE[key] = parser
    return parser


def split_commonmark_lines(text: str) -> list[tuple[str, str]]:
    """Split text strictly on CommonMark CRLF/LF/CR boundaries, preserving exact line endings and offsets."""
    lines: list[tuple[str, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _CM_EOL_RE.search(text, pos)
        if match is None:
            lines.append((text[pos:], ""))
            break
        lines.append((text[pos : match.start()], match.group(0)))
        pos = match.end()
    return lines


def normalize_commonmark_newlines(text: str) -> str:
    """Normalize CRLF and CR line endings to LF in ``O(N)`` time."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def match_fence_open(line: str, *, max_indent: int | None = None) -> tuple[str, int, str] | None:
    """Return ``(fence_char, fence_len, info)`` when ``line`` opens a CommonMark fenced code block.

    Rejects backtick fences containing backticks in the info string (CommonMark §4.5) and
    inline tilde spans like ``~~~foo~~~`` that carry a matching closing tilde run on the same line.
    """
    match = _MARKDOWN_FENCE_OPEN_RE.match(line)
    if match is None:
        return None
    indent, fence, info = match.group(1), match.group(2), match.group(3)
    if max_indent is not None and len(indent.expandtabs(4)) > max_indent:
        return None
    fence_char = fence[0]
    fence_len = len(fence)
    if fence_char == "`" and "`" in info:
        return None
    if fence_char == "~" and ("~" * fence_len) in info:
        return None
    return fence_char, fence_len, info


def is_matching_fence_close(
    line: str,
    fence_char: str,
    min_len: int,
    *,
    max_indent: int | None = 3,
) -> bool:
    """Return True when ``line`` closes a CommonMark fence of ``fence_char`` with length >= ``min_len``.

    Enforces CommonMark §4.5's ``<= 3`` leading-column indent rule by default (4+ columns is code
    content rather than a closing fence). Pass ``max_indent=None`` only when container indentation
    has already been stripped.
    """
    if not fence_char or min_len <= 0:
        return False
    no_eol = line.rstrip("\r\n")
    stripped_right = no_eol.rstrip(" \t")
    content = stripped_right.lstrip(" \t")
    if len(content) < min_len or set(content) != {fence_char}:
        return False
    if max_indent is not None:
        indent = stripped_right[: len(stripped_right) - len(content)]
        if len(indent.expandtabs(4)) > max_indent:
            return False
    return True


def _is_inline_tilde_span_line(line: str) -> bool:
    """Return True for lines like ``~~~strike~~~`` that CommonMark would misparse as a tilde code fence."""
    match = _MARKDOWN_FENCE_OPEN_RE.match(line)
    if match is None:
        return False
    indent, fence, info = match.group(1), match.group(2), match.group(3)
    return len(indent.expandtabs(4)) <= 3 and fence[0] == "~" and fence in info


def _consume_ws_cols(
    line: str,
    pos: int,
    col: int,
    extra_spaces: int,
    max_cols: int,
) -> tuple[int, int, int, int]:
    """Consume up to ``max_cols`` CommonMark visual columns (4-column tab stops) of spaces/tabs from ``line``."""
    consumed = 0
    if extra_spaces > 0:
        take = min(extra_spaces, max_cols)
        extra_spaces -= take
        col += take
        consumed += take
    n = len(line)
    while consumed < max_cols and pos < n:
        ch = line[pos]
        if ch == " ":
            pos += 1
            col += 1
            consumed += 1
        elif ch == "\t":
            tab_w = 4 - (col % 4)
            pos += 1
            need = max_cols - consumed
            if tab_w <= need:
                col += tab_w
                consumed += tab_w
            else:
                col += need
                consumed += need
                extra_spaces = tab_w - need
        else:
            break
    return pos, col, extra_spaces, consumed


def _match_list_marker_at(
    line: str,
    pos: int,
    col: int,
    lead_cols: int,
) -> tuple[int, int, int, int] | None:
    """If ``line[pos:]`` starts a CommonMark list marker, return ``(req_cols, next_pos, next_col, next_extra)``."""
    n = len(line)
    if pos >= n:
        return None
    ch = line[pos]
    if ch in ("-", "*", "+"):
        m_end = pos + 1
        if m_end < n and line[m_end] not in (" ", "\t"):
            return None
        if ch in ("-", "*"):
            count_ch = 0
            is_thematic = True
            for scan_ch in line[pos:]:
                if scan_ch == ch:
                    count_ch += 1
                elif scan_ch not in (" ", "\t"):
                    is_thematic = False
                    break
            if is_thematic and count_ch >= 3:
                return None
    elif "0" <= ch <= "9":
        m_end = pos + 1
        while m_end < n and m_end - pos < 9 and "0" <= line[m_end] <= "9":
            m_end += 1
        if m_end >= n or line[m_end] not in (".", ")"):
            return None
        m_end += 1
        if m_end < n and line[m_end] not in (" ", "\t"):
            return None
    else:
        return None

    marker_len = m_end - pos
    after_col = col + marker_len
    ws_end = m_end
    while ws_end < n and line[ws_end] in (" ", "\t"):
        ws_end += 1
    p2, c2, e2, after_cols = _consume_ws_cols(line, m_end, after_col, 0, 5)
    if ws_end == n or after_cols >= 5:
        sp_cols = 1
        next_pos, next_col, next_extra, _ = _consume_ws_cols(line, m_end, after_col, 0, 1)
    else:
        sp_cols = after_cols
        next_pos, next_col, next_extra = p2, c2, e2
    return lead_cols + marker_len + sp_cols, next_pos, next_col, next_extra


def neutralize_inline_tilde_spans(text: str) -> str:
    """Escape leading inline tilde spans (``~~~foo~~~``) outside real fences so CommonMark never opens a fence."""
    if not text or "~~~" not in text:
        return text
    out: list[str] = []
    # Active CommonMark container stack: ``0`` denotes a blockquote ``>``; positive ``int`` denotes
    # a list item requiring that many leading visual columns of indentation.
    containers: list[int] = []
    bq_indices: list[int] = []
    in_fence_char: str | None = None
    in_fence_len = 0
    in_fence_depth = 0

    for body, ending in split_commonmark_lines(text):
        n = len(body)
        pos = 0
        col = 0
        extra = 0

        if not body.strip(" \t"):
            if bq_indices:
                cut = bq_indices[0]
                del containers[cut:]
                bq_indices.clear()
                if in_fence_char is not None and len(containers) < in_fence_depth:
                    in_fence_char = None
                    in_fence_len = 0
                    in_fence_depth = 0
            out.append(body + ending)
            continue

        matched = 0
        for req in containers:
            if req == 0:
                p1, c1, e1, _ = _consume_ws_cols(body, pos, col, extra, 3)
                if e1 == 0 and p1 < n and body[p1] == ">":
                    pos, col, extra, _ = _consume_ws_cols(body, p1 + 1, c1 + 1, 0, 1)
                    matched += 1
                    continue
                break
            p1, c1, e1, got = _consume_ws_cols(body, pos, col, extra, req)
            if got == req:
                pos, col, extra = p1, c1, e1
                matched += 1
                continue
            if p1 == n and e1 == 0:
                next_bq = next((idx for idx in bq_indices if idx >= matched), None)
                matched = next_bq if next_bq is not None else len(containers)
                pos, col, extra = n, c1, 0
            break

        if matched < len(containers):
            del containers[matched:]
            while bq_indices and bq_indices[-1] >= matched:
                bq_indices.pop()

        remainder = (" " * extra) + body[pos:]

        if in_fence_char is not None:
            if len(containers) < in_fence_depth:
                in_fence_char = None
                in_fence_len = 0
                in_fence_depth = 0
            else:
                if is_matching_fence_close(remainder, in_fence_char, in_fence_len, max_indent=3):
                    in_fence_char = None
                    in_fence_len = 0
                    in_fence_depth = 0
                out.append(body + ending)
                continue

        while pos < n:
            p1, c1, e1, lead_cols = _consume_ws_cols(body, pos, col, extra, 3)
            if e1 > 0 or p1 >= n or (lead_cols == 3 and body[p1] in (" ", "\t")):
                break
            if body[p1] == ">":
                bq_indices.append(len(containers))
                containers.append(0)
                pos, col, extra, _ = _consume_ws_cols(body, p1 + 1, c1 + 1, 0, 1)
                continue
            list_match = _match_list_marker_at(body, p1, c1, lead_cols)
            if list_match is not None:
                req_cols, pos, col, extra = list_match
                containers.append(req_cols)
                continue
            break

        remainder = (" " * extra) + body[pos:]

        fence_open = match_fence_open(remainder, max_indent=3)
        if fence_open is not None:
            in_fence_char, in_fence_len, _ = fence_open
            in_fence_depth = len(containers)
            out.append(body + ending)
            continue
        if _is_inline_tilde_span_line(remainder):
            tilde_pos = body.find("~", pos)
            out.append(body[:tilde_pos] + "\\" + body[tilde_pos:] + ending)
            continue
        out.append(body + ending)
    return "".join(out)


def strip_blockquote_prefix(text: str, max_depth: int) -> str:
    """Strip up to ``max_depth`` leading CommonMark blockquote ``>`` markers in ``O(N)`` time."""
    stripped = text.strip()
    if max_depth <= 0 or not stripped.startswith(">"):
        return stripped
    pos = 0
    n = len(stripped)
    stripped_markers = 0
    while stripped_markers < max_depth and pos < n and stripped[pos] == ">":
        pos += 1
        while pos < n and stripped[pos] in (" ", "\t"):
            pos += 1
        stripped_markers += 1
    return stripped[pos:].strip()


def parse_commonmark_tokens(
    text: str,
    *,
    env: dict[str, object] | None = None,
    allow_html: bool = True,
    enable_gfm: bool = True,
    parse_inline: bool = True,
    disable_text_join: bool = False,
    neutralize_inline_tildes: bool = False,
) -> list[Token]:
    """Parse LF-normalized CommonMark/GFM text into ``markdown-it-py`` AST tokens.

    Skips the inline link/image pass when ``](`` and ``]:`` are absent and ``env`` carries no
    pre-populated references, preserving bit-for-bit identical token streams while keeping repeated
    unclosed ``[`` payloads strictly fast.
    """
    if not text:
        return []
    source = neutralize_inline_tilde_spans(text) if neutralize_inline_tildes else text
    disable_links = parse_inline and ("](" not in source and "]:" not in source and not (env and env.get("references")))
    parser = _get_markdown_parser(
        allow_html=allow_html,
        enable_gfm=enable_gfm,
        parse_inline=parse_inline,
        disable_text_join=disable_text_join,
        disable_links=disable_links,
    )
    return parser.parse(source, env if env is not None else {})


def iter_tokens_with_blockquote_depth(tokens: Sequence[Token]) -> Iterator[tuple[int, Token, int]]:
    """Yield ``(index, token, blockquote_depth)`` tracking CommonMark blockquote nesting across ``tokens``."""
    blockquote_depth = 0
    for idx, tok in enumerate(tokens):
        if tok.type == "blockquote_open":
            blockquote_depth += 1
        elif tok.type == "blockquote_close":
            blockquote_depth = max(0, blockquote_depth - 1)
        yield idx, tok, blockquote_depth


def is_fence_token_closed(
    tok: Token,
    raw_lines: Sequence[str],
    blockquote_depth: int = 0,
) -> bool:
    """Return True iff a ``markdown-it-py`` ``fence`` token has an explicit closing fence line.

    Honors CommonMark blockquote nesting depth so an unclosed fence inside a list or nested
    blockquote ending with ``> ``` `` / ``> > ``` `` is accurately detected as unclosed.
    """
    if tok.map is None:
        return False
    start_line, end_line = tok.map
    fence_char = tok.markup[0] if tok.markup else "`"
    fence_len = len(tok.markup) if tok.markup else 3
    end_idx = end_line - 1
    end_text = raw_lines[end_idx].strip() if 0 <= end_idx < len(raw_lines) else ""
    if blockquote_depth > 0:
        end_text = strip_blockquote_prefix(end_text, blockquote_depth)
    content_lines = tok.content.count("\n") + (1 if tok.content and not tok.content.endswith("\n") else 0)
    return (end_line - start_line - content_lines >= 2) and len(end_text) >= fence_len and set(end_text) == {fence_char}


def iter_markdown_fence_blocks(
    text: str,
    *,
    neutralize_inline_tildes: bool = False,
) -> Iterator[MarkdownFenceBlock]:
    """Yield CommonMark fenced code blocks with exact blockquote nesting depth and closure state."""
    if not text:
        return
    normalized = normalize_commonmark_newlines(text)
    raw_lines = normalized.split("\n")
    tokens = parse_commonmark_tokens(
        normalized,
        allow_html=True,
        enable_gfm=True,
        parse_inline=False,
        neutralize_inline_tildes=neutralize_inline_tildes,
    )
    for _idx, tok, blockquote_depth in iter_tokens_with_blockquote_depth(tokens):
        if tok.type != "fence" or tok.map is None:
            continue
        start_line, end_line = tok.map
        fence_char = tok.markup[0] if tok.markup else "`"
        fence_len = len(tok.markup) if tok.markup else 3
        info = (tok.info or "").strip()
        lang = info.split(None, 1)[0].lower() if info else ""
        yield MarkdownFenceBlock(
            fence_char=fence_char,
            fence_len=fence_len,
            info=info,
            lang=lang,
            content=tok.content,
            start_line=start_line,
            end_line=end_line,
            blockquote_depth=blockquote_depth,
            closed=is_fence_token_closed(tok, raw_lines, blockquote_depth),
        )


def extract_code_block_line_ranges(
    tokens: Sequence[Token],
    *,
    include_indented: bool = True,
    max_lines: int | None = None,
) -> list[tuple[int, int]]:
    """Return sorted 0-based ``[start_line, end_line)`` ranges for code-block tokens in ``tokens``."""
    target_types = ("fence", "code_block") if include_indented else ("fence",)
    ranges: list[tuple[int, int]] = []
    for tok in tokens:
        if tok.type in target_types and tok.map is not None:
            start_line, end_line = tok.map
            if max_lines is not None:
                end_line = min(end_line, max_lines)
            if start_line < end_line:
                ranges.append((start_line, end_line))
    ranges.sort()
    return ranges


def _scan_code_block_lines(
    text: str,
    *,
    include_indented: bool,
    neutralize_inline_tildes: bool,
) -> tuple[list[tuple[str, str]], list[tuple[int, int]]]:
    """Split ``text`` on CommonMark line boundaries and locate all code-block line ranges."""
    if not text:
        return [], []
    line_pairs = split_commonmark_lines(text)
    normalized = "\n".join(body for body, _ in line_pairs)
    if line_pairs and line_pairs[-1][1]:
        normalized += "\n"
    tokens = parse_commonmark_tokens(
        normalized,
        allow_html=True,
        enable_gfm=False,
        parse_inline=False,
        neutralize_inline_tildes=neutralize_inline_tildes,
    )
    ranges = extract_code_block_line_ranges(
        tokens,
        include_indented=include_indented,
        max_lines=len(line_pairs),
    )
    return line_pairs, ranges


def find_code_block_line_ranges(
    text: str,
    *,
    include_indented: bool = True,
    neutralize_inline_tildes: bool = True,
) -> list[tuple[int, int]]:
    """Return sorted 0-based ``[start_line, end_line)`` ranges for CommonMark fenced and indented code blocks."""
    _line_pairs, ranges = _scan_code_block_lines(
        text,
        include_indented=include_indented,
        neutralize_inline_tildes=neutralize_inline_tildes,
    )
    return ranges


def mask_commonmark_code_blocks(
    text: str,
    *,
    include_indented: bool = True,
    neutralize_inline_tildes: bool = True,
) -> str:
    """Replace CommonMark fenced and 4-space indented code blocks (including list-nested fences) with spaces.

    Preserves exact string length, character offsets, and CRLF/LF/CR line endings in ``O(N)`` time.
    """
    if not text:
        return ""
    line_pairs, ranges = _scan_code_block_lines(
        text,
        include_indented=include_indented,
        neutralize_inline_tildes=neutralize_inline_tildes,
    )
    if not ranges:
        return text
    out: list[str] = []
    r_idx = 0
    r_len = len(ranges)
    for idx, (body, ending) in enumerate(line_pairs):
        while r_idx < r_len and ranges[r_idx][1] <= idx:
            r_idx += 1
        if r_idx < r_len and ranges[r_idx][0] <= idx < ranges[r_idx][1]:
            out.append(" " * len(body) + ending)
        else:
            out.append(body + ending)
    return "".join(out)


def iter_unmasked_lines(
    raw_lines: Sequence[str],
    masked_ranges: Sequence[tuple[int, int]],
) -> Iterator[tuple[int, str]]:
    """Yield ``(0_based_line_idx, raw_line)`` for lines outside ``masked_ranges`` in ``O(L + M)`` time."""
    sorted_ranges = sorted(masked_ranges)
    r_idx = 0
    r_len = len(sorted_ranges)
    for idx, raw_line in enumerate(raw_lines):
        while r_idx < r_len and sorted_ranges[r_idx][1] <= idx:
            r_idx += 1
        if r_idx < r_len and sorted_ranges[r_idx][0] <= idx < sorted_ranges[r_idx][1]:
            continue
        yield idx, raw_line


def iter_inline_code_spans(text: str) -> list[tuple[int, int]]:
    """Find CommonMark inline backtick code spans ``(start, end)`` in strictly ``O(N)`` time."""
    if "`" not in text:
        return []
    n = len(text)
    runs: list[tuple[int, int, int]] = []
    runs_by_len: dict[int, list[tuple[int, int]]] = {}
    i = 0
    while i < n:
        if text[i] == "`":
            j = i + 1
            while j < n and text[j] == "`":
                j += 1
            k = j - i
            runs.append((i, j, k))
            runs_by_len.setdefault(k, []).append((i, j))
            i = j
        else:
            i += 1

    spans: list[tuple[int, int]] = []
    cursor_by_len: dict[int, int] = {}
    pos = 0
    for r_start, _r_end, k in runs:
        if r_start < pos:
            continue
        bucket = runs_by_len[k]
        c = cursor_by_len.get(k, 0)
        b_len = len(bucket)
        while c < b_len and bucket[c][0] <= r_start:
            c += 1
        cursor_by_len[k] = c
        if c < b_len:
            c_end = bucket[c][1]
            spans.append((r_start, c_end))
            cursor_by_len[k] = c + 1
            pos = c_end
    return spans


def escape_outside_inline_code(text: str, transform: Callable[[str], str]) -> str:
    """Apply ``transform`` strictly to segments outside CommonMark inline backtick code spans in ``O(N)`` time."""
    if not text:
        return text
    if "`" not in text:
        return transform(text)
    spans = iter_inline_code_spans(text)
    if not spans:
        return transform(text)
    parts: list[str] = []
    pos = 0
    for span_start, span_end in spans:
        if span_start > pos:
            parts.append(transform(text[pos:span_start]))
        parts.append(text[span_start:span_end])
        pos = span_end
    if pos < len(text):
        parts.append(transform(text[pos:]))
    return "".join(parts)


def escape_pipes_outside_backticks(cell: str) -> str:
    """Escape literal ``|`` characters outside CommonMark inline backtick code spans in ``O(N)`` time."""
    if "|" not in cell:
        return cell
    return escape_outside_inline_code(cell, lambda seg: seg.replace("|", r"\|"))


__all__ = [
    "MarkdownFenceBlock",
    "escape_outside_inline_code",
    "escape_pipes_outside_backticks",
    "extract_code_block_line_ranges",
    "find_code_block_line_ranges",
    "is_fence_token_closed",
    "is_matching_fence_close",
    "iter_inline_code_spans",
    "iter_markdown_fence_blocks",
    "iter_tokens_with_blockquote_depth",
    "iter_unmasked_lines",
    "mask_commonmark_code_blocks",
    "match_fence_open",
    "neutralize_inline_tilde_spans",
    "normalize_commonmark_newlines",
    "parse_commonmark_tokens",
    "split_commonmark_lines",
    "strip_blockquote_prefix",
]
