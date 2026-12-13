"""Mermaid node-ID sanitization, statement splitting, and unsafe click/link/callback directive stripping."""

from __future__ import annotations

import html
import json
import re

_MERMAID_EDGE_OP_RE = re.compile(r"^(?:--|==|-\.|\|\||\}\{|\|<|->|->>|-x|-\)|o--|\*--|:)")
_MERMAID_LINK_EDGE_OP_RE = re.compile(r"^(?:--|==|-\.|\|\||\}\{|\|<|->|->>|-x|-\)|o--|\*--)")
_MERMAID_EDGE_TOKEN_RE = re.compile(
    r"^(?:<?(?:--+|=+|-\.+-?|~+)[>ox]?|[ox<*]--+[>ox]?|\.\.[>|]|<\|--|--\|>|->>?|-->>?|-x|-\)|[|}o][|}o]--[o{|][o{|]|<--?>?|:)$"
)
_DANGEROUS_SCHEME_RE = re.compile(r"(?:javascript|data|vbscript)\s*:", flags=re.IGNORECASE)
_DANGEROUS_COMPACT_SCHEME_RE = re.compile(r"(?:javascript|data|vbscript):", flags=re.IGNORECASE)
_FLOWCHART_MERMAID_RESERVED_IDS: frozenset[str] = frozenset(
    {
        "callback",
        "call",
        "class",
        "classdef",
        "click",
        "default",
        "direction",
        "end",
        "flowchart",
        "graph",
        "href",
        "link",
        "links",
        "linkstyle",
        "style",
        "subgraph",
    }
)


def _sanitize_mermaid_node_id(raw_id: str) -> str:
    """Return a Mermaid-safe alphanumeric/underscore identifier preserving canonical IDs like CMP-FOO -> CMP_FOO."""
    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", str(raw_id or "").strip()).strip("_")
    if not cleaned:
        return "node"
    if cleaned[0].isdigit() or cleaned.lower() in _FLOWCHART_MERMAID_RESERVED_IDS:
        return f"n_{cleaned}"
    return cleaned


def _decode_mermaid_entities(text: str) -> str:
    """Iteratively decode HTML entities and Mermaid's native `#<dec>;` / `#x<hex>;` / `#<name>;` entities."""
    cur = text
    for _ in range(5):
        unescaped = html.unescape(cur)
        expanded = re.sub(
            r"(?<!&)#([0-9]+|[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);",
            lambda m: f"&#{m.group(1)};" if re.fullmatch(r"[0-9]+|[xX][0-9a-fA-F]+", m.group(1)) else f"&{m.group(1)};",
            unescaped,
        )
        nxt = html.unescape(expanded)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _is_unsafe_mermaid_url(raw_url: str) -> bool:
    """Return True when a Mermaid href/link URL uses any scheme other than http/https (or control-obfuscated scheme)."""
    decoded = _decode_mermaid_entities(raw_url)
    normalized = re.sub(r"[\x00-\x20\x7f\ufffd]+", "", decoded)
    if _DANGEROUS_SCHEME_RE.search(decoded) or _DANGEROUS_COMPACT_SCHEME_RE.search(normalized):
        return True
    scheme_match = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", normalized)
    return bool(scheme_match and scheme_match.group(1).lower() not in ("http", "https"))


def _is_unsafe_mermaid_click_statement(stmt: str) -> bool:
    """Return True if a Mermaid statement is an unsafe click/link/links/callback directive (mirrors frontend mermaid.ts)."""
    s = stmt.strip()
    m_click = re.match(r"^click\s+(\S+)\s+([\s\S]+)$", s, flags=re.IGNORECASE)
    if m_click:
        node_id = m_click.group(1)
        rest = m_click.group(2).strip()
        # Exclude valid diagram edges where a node/participant/entity happens to be named `click`
        if _MERMAID_EDGE_TOKEN_RE.match(node_id) or _MERMAID_EDGE_OP_RE.match(rest):
            return False
        # 1. Strip any `click ... call ...` directive (including Gantt `click id href "..." call fn()`)
        unquoted_rest = re.sub(r'"[^"]*"|\'[^\']*\'', " ", rest)
        if re.search(r"\bcall\b", unquoted_rest, flags=re.IGNORECASE):
            return True
        # 2. Strip control-char / entity-obfuscated dangerous URL schemes
        decoded = _decode_mermaid_entities(rest)
        compact = re.sub(r"[\x00-\x20\x7f\ufffd]+", "", decoded)
        if _DANGEROUS_SCHEME_RE.search(decoded) or _DANGEROUS_COMPACT_SCHEME_RE.search(compact):
            return True
        # 3. Allow safe http/https/relative href directives; strip callback-without-`call` directives
        m = re.match(
            r'^(?:href\s+)?(["\'])(.*?)\1(?:\s+(["\'])(?:(?!\3).)*\3)?(?:\s+_(?:self|blank|parent|top))?\s*$',
            rest,
            flags=re.IGNORECASE,
        )
        if not m:
            return True
        return _is_unsafe_mermaid_url(m.group(2))

    # classDiagram `callback ClassName "fn" ["tooltip"]`
    m_cb = re.match(r"^callback\s+(\S+)\s+([\s\S]+)$", s, flags=re.IGNORECASE)
    if m_cb:
        cb_tok = m_cb.group(1)
        cb_rest = m_cb.group(2).strip()
        return not (_MERMAID_EDGE_TOKEN_RE.match(cb_tok) or _MERMAID_EDGE_OP_RE.match(cb_rest))

    # sequenceDiagram `link Participant: Label @ URL` (check BEFORE classDiagram link; only handles @-links)
    m_seq_link = re.match(r"^link\s+([^:\s\"'][^:\"\']*?)\s*:\s*([\s\S]+)$", s, flags=re.IGNORECASE)
    if m_seq_link:
        first_tok = m_seq_link.group(1).strip().split()[0]
        body = m_seq_link.group(2).strip()
        if _MERMAID_EDGE_TOKEN_RE.match(first_tok):
            return False
        if "@" in body:
            first_url = body.split("@", 1)[1].strip()
            last_url = body.rsplit("@", 1)[1].strip()
            return (not first_url) or _is_unsafe_mermaid_url(first_url) or _is_unsafe_mermaid_url(last_url)

    # classDiagram `link ClassName "url" ["tooltip"]` — fail closed on non-edge unrecognized forms
    m_link = re.match(r"^link\s+(\S+)\s+([\s\S]+)$", s, flags=re.IGNORECASE)
    if m_link:
        target_tok = m_link.group(1)
        rest = m_link.group(2).strip()
        if _MERMAID_EDGE_TOKEN_RE.match(target_tok) or _MERMAID_LINK_EDGE_OP_RE.match(rest):
            return False
        m_cls = re.match(
            r'^(["\'])(.*?)\1(?:\s+(["\'])(?:(?!\3).)*\3)?(?:\s+_(?:self|blank|parent|top))?\s*$',
            rest,
            flags=re.IGNORECASE,
        )
        if not m_cls:
            return True
        return _is_unsafe_mermaid_url(m_cls.group(2))

    # sequenceDiagram `links Participant: {"Label": "url", ...}`
    m_links = re.match(r"^links\s+([^:\s][^:]*?)\s*:\s*([\s\S]+)$", s, flags=re.IGNORECASE)
    if m_links:
        first_tok = m_links.group(1).strip().split()[0]
        if _MERMAID_EDGE_TOKEN_RE.match(first_tok):
            return False
        raw_json = m_links.group(2).strip()
        if not raw_json.startswith("{"):
            return False
        try:
            parsed = json.loads(raw_json)
        except ValueError:
            return True
        return any(not isinstance(v, str) or _is_unsafe_mermaid_url(v) for v in parsed.values())

    return False


_CLOSE_BY_OPEN = {"[": "]", "(": ")", "{": "}"}


def _has_closing_delimiter_ahead(after: str, bracket_stack: list[str], in_pipe: bool) -> bool:
    """Return True when the active open pipe or top bracket actually closes later on the same line."""
    if in_pipe:
        return "|" in after
    if bracket_stack:
        return _CLOSE_BY_OPEN[bracket_stack[-1]] in after
    return False


def _split_mermaid_statements(line: str) -> list[str]:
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
            next_is_directive = bool(re.match(r"^\s*(?:click|links?|callback)\b", after, flags=re.IGNORECASE))
            is_html_entity = bool(re.search(r"&(?:[A-Za-z][A-Za-z0-9]*|#[0-9]+|#x[0-9a-fA-F]+)$", cur_s))
            is_mermaid_num_entity = (
                bool(re.search(r"#[0-9]+$", cur_s))
                and not re.match(r"^\s*(?:style|classDef|linkStyle)\b", cur_s, flags=re.IGNORECASE)
                and not re.search(r"(?:fill|stroke|color|background)\s*:\s*#[0-9]+$", cur_s, flags=re.IGNORECASE)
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


def _sanitize_mermaid_block(raw_code: str) -> str:
    """Strip unsafe Mermaid directives (`%%{init:...}%%`, YAML frontmatter config) and unsafe click/link/callback directives."""
    cleaned = re.sub(r"\r\n?", "\n", raw_code or "")
    while True:
        next_cleaned = re.sub(r"^[\s\ufeff]+", "", cleaned)
        next_cleaned = re.sub(
            r"^---(?:[^\S\n]|\ufeff)*\n(?:[\s\S]*?\n)?(?:[^\S\n]|\ufeff)*---(?:[^\S\n]|\ufeff)*(?:\n|\Z)",
            "",
            next_cleaned,
        )
        next_cleaned = re.sub(r"%%\{[\s\S]*?(?:\}%%|\Z)", "", next_cleaned)
        safe_lines: list[str] = []
        for line in next_cleaned.split("\n"):
            stmts = _split_mermaid_statements(line)
            kept = [s for s in stmts if not _is_unsafe_mermaid_click_statement(s)]
            if len(kept) == len(stmts):
                safe_lines.append(line)
                continue
            non_empty = [s.strip() for s in kept if s.strip()]
            if non_empty:
                indent_match = re.match(r"^(\s*)", line)
                indent = indent_match.group(1) if indent_match else ""
                safe_lines.append(f"{indent}{'; '.join(non_empty)}")
        next_cleaned = "\n".join(safe_lines)
        if next_cleaned == cleaned:
            break
        cleaned = next_cleaned
    return cleaned.strip()
