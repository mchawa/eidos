"""Mermaid node-ID sanitization, statement splitting, and unsafe click/link/callback directive stripping."""

from __future__ import annotations

import html
import json
import re

from eidos.core.spec.mermaid_syntax import (
    _has_closing_delimiter_ahead as _has_closing_delimiter_ahead,
)
from eidos.core.spec.mermaid_syntax import (
    split_mermaid_statements as _split_mermaid_statements,
)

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


_MERMAID_ENTITY_SENTINELS: tuple[tuple[str, str], ...] = (
    ("\ufb02\u00b0\u00b0", "&#"),
    ("\ufb02\u00b0", "&"),
    ("\u00b6\u00df", ";"),
)


def _decode_mermaid_entities(text: str) -> str:
    """Iteratively decode Mermaid internal entity sentinels, HTML entities, and Mermaid native `#...;` entities."""
    cur = text
    for _ in range(8):
        desentinel = cur
        for sentinel, replacement in _MERMAID_ENTITY_SENTINELS:
            if sentinel in desentinel:
                desentinel = desentinel.replace(sentinel, replacement)
        unescaped = html.unescape(desentinel)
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


_MERMAID_SHAPE_YAML_QUOTE_PRECEDERS = frozenset({"", " ", "\t", "\r", "\n", ":", ",", "{", "[", "?", "-"})
_MERMAID_SHAPE_IMG_KEY_RE = re.compile(r"(?:^|[\s,{;?])['\"]?img['\"]?\s*(?::|\n|\r|$)", flags=re.IGNORECASE)
_MERMAID_SHAPE_IMG_TYPE_RE = re.compile(r"(?:^|[\s,{;?])['\"]?shape['\"]?\s*:\s*['\"]?image", flags=re.IGNORECASE)
_MERMAID_SHAPE_YAML_EXPLICIT_KEY_RE = re.compile(r"(?:^|[\n,{[])\s*\?(?:\s|$)")
_MERMAID_SHAPE_YAML_INDIRECTION_RE = re.compile(
    r"(?:^|[\s,{:[?-])(?:[&*][^\s,{}[\]]|!(?:\s|[^\s,{}[\]])|<<\s*:)|:\s*[|>]|(?:^|\n)%"
)
_MERMAID_SHAPE_SAFE_ESCAPES: dict[str, str] = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "n": "\n",
    "t": "\t",
    "r": "\r",
    " ": " ",
}


def _scan_mermaid_shape_yaml(inner: str) -> tuple[bool, str, str]:
    """Scan Mermaid v12 ``@{ ... }`` YAML content in linear time; returns ``(unsafe, structural, normalized)``."""
    structural: list[str] = []
    normalized: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        prev = inner[i - 1] if i > 0 else ""
        if ch in ("\u2028", "\u2029"):
            return True, "", ""
        if ch == "#" and (i == 0 or prev.isspace()):
            while i < n and inner[i] != "\n":
                i += 1
            if i < n:
                structural.append("\n")
                normalized.append("\n")
                i += 1
            else:
                structural.append(" ")
                normalized.append(" ")
            continue
        if ch == '"' and prev in _MERMAID_SHAPE_YAML_QUOTE_PRECEDERS:
            j = i + 1
            decoded_parts: list[str] = []
            closed = False
            while j < n:
                c = inner[j]
                if c == "\\":
                    if j + 1 >= n:
                        return True, "", ""
                    mapped = _MERMAID_SHAPE_SAFE_ESCAPES.get(inner[j + 1])
                    if mapped is None:
                        return True, "", ""
                    decoded_parts.append(mapped)
                    j += 2
                    continue
                if c == '"':
                    closed = True
                    j += 1
                    break
                decoded_parts.append(c)
                j += 1
            if not closed:
                return True, "", ""
            decoded = "".join(decoded_parts)
            if decoded.strip().lower() == "img":
                k = j
                while k < n:
                    if inner[k] in (" ", "\t", "\r"):
                        k += 1
                    elif inner[k] == "#":
                        while k < n and inner[k] != "\n":
                            k += 1
                    else:
                        break
                if k >= n or inner[k] in (":", "\n"):
                    return True, "", ""
            structural.append(" ")
            normalized.append(f'"{decoded.replace(chr(34), " ")}"')
            i = j
            continue
        if ch == "'" and prev in _MERMAID_SHAPE_YAML_QUOTE_PRECEDERS:
            j = i + 1
            decoded_parts = []
            closed = False
            while j < n:
                c = inner[j]
                if c == "'":
                    if j + 1 < n and inner[j + 1] == "'":
                        decoded_parts.append("'")
                        j += 2
                        continue
                    closed = True
                    j += 1
                    break
                decoded_parts.append(c)
                j += 1
            if not closed:
                return True, "", ""
            decoded = "".join(decoded_parts)
            if decoded.strip().lower() == "img":
                k = j
                while k < n:
                    if inner[k] in (" ", "\t", "\r"):
                        k += 1
                    elif inner[k] == "#":
                        while k < n and inner[k] != "\n":
                            k += 1
                    else:
                        break
                if k >= n or inner[k] in (":", "\n"):
                    return True, "", ""
            structural.append(" ")
            normalized.append(f'"{decoded.replace(chr(34), " ")}"')
            i = j
            continue
        structural.append(ch)
        normalized.append(ch)
        i += 1
    return False, "".join(structural), "".join(normalized)


def _is_unsafe_mermaid_shape_data(inner: str) -> bool:
    """Return True if a Mermaid v12 ``@{ ... }`` shape metadata block can trigger image loading."""
    if _MERMAID_SHAPE_IMG_KEY_RE.search(inner) or _MERMAID_SHAPE_IMG_TYPE_RE.search(inner):
        return True
    unsafe, structural, normalized = _scan_mermaid_shape_yaml(inner)
    if unsafe:
        return True
    return bool(
        _MERMAID_SHAPE_IMG_KEY_RE.search(normalized)
        or _MERMAID_SHAPE_IMG_TYPE_RE.search(normalized)
        or _MERMAID_SHAPE_YAML_EXPLICIT_KEY_RE.search(structural)
        or _MERMAID_SHAPE_YAML_INDIRECTION_RE.search(structural)
    )


def _strip_unsafe_mermaid_image_shapes(code: str) -> str:
    """Strip Mermaid v12 ``@{ ... img ... }`` image-shape metadata blocks before rendering."""
    if "@{" not in code:
        return code
    out: list[str] = []
    i = 0
    n = len(code)
    while i < n:
        if code[i] == "@" and i + 1 < n and code[i + 1] == "{":
            j = i + 2
            in_double_quote = False
            in_single_quote = False
            brace_depth = 1
            first_unquoted_close = -1
            while j < n and brace_depth > 0:
                ch = code[j]
                prev = "" if j == i + 2 else code[j - 1]
                if in_double_quote:
                    if ch == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if ch == '"':
                        in_double_quote = False
                elif in_single_quote:
                    if ch == "'":
                        if j + 1 < n and code[j + 1] == "'":
                            j += 2
                            continue
                        in_single_quote = False
                elif ch == "#" and (j == i + 2 or prev.isspace()):
                    while j < n and code[j] != "\n":
                        if code[j] == "}" and first_unquoted_close < 0:
                            first_unquoted_close = j
                        j += 1
                    continue
                elif ch == '"' and prev in _MERMAID_SHAPE_YAML_QUOTE_PRECEDERS:
                    in_double_quote = True
                elif ch == "'" and prev in _MERMAID_SHAPE_YAML_QUOTE_PRECEDERS:
                    in_single_quote = True
                elif ch == "{":
                    brace_depth += 1
                elif ch == "}":
                    if first_unquoted_close < 0:
                        first_unquoted_close = j
                    brace_depth -= 1
                j += 1
            end_idx = j if brace_depth == 0 else (first_unquoted_close + 1 if first_unquoted_close >= 0 else n)
            inner = code[i + 2 : end_idx - 1] if end_idx > i + 2 and code[end_idx - 1] == "}" else code[i + 2 : end_idx]
            if _is_unsafe_mermaid_shape_data(inner):
                i = end_idx
                continue
            out.append(code[i:end_idx])
            i = end_idx
            continue
        out.append(code[i])
        i += 1
    return "".join(out)


def _sanitize_mermaid_block(raw_code: str) -> str:
    """Strip unsafe Mermaid directives (`%%{init:...}%%`, YAML frontmatter config), `@{ img }` shapes, and unsafe clicks."""
    cleaned = re.sub(r"\r\n?", "\n", raw_code or "")
    while True:
        next_cleaned = re.sub(r"^[\s\ufeff]+", "", cleaned)
        next_cleaned = re.sub(
            r"^---(?:[^\S\n]|\ufeff)*\n(?:[\s\S]*?\n)?(?:[^\S\n]|\ufeff)*---(?:[^\S\n]|\ufeff)*(?:\n|\Z)",
            "",
            next_cleaned,
        )
        # Strip Mermaid detectDirective's `%%}%%...` comment lines BEFORE `%%{...}%%` inside the fixed-point
        # loop so `%%%}%%\n%{init:...}%%` can never reassemble a live directive across comment removal.
        next_cleaned = re.sub(r"%%\}%%[^\n]*(?:\n|\Z)", "", next_cleaned)
        next_cleaned = re.sub(r"%%\{[\s\S]*?(?:\}%%|\Z)", "", next_cleaned)
        next_cleaned = _strip_unsafe_mermaid_image_shapes(next_cleaned)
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
