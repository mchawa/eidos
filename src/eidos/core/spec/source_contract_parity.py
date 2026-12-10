"""Source-backed contract parity verifiers (code_interface, trpc, websocket, mcp, polyglot cli_args) (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Sequence
from pathlib import Path

from ast_grep_py import SgRoot

from eidos.core.spec.cli_contract_parity import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.schema_contract_parity import (
    CONTRAST_CUE_RE,
    _match_rust_raw_string_end,
    _match_triple_or_raw_quote_end,
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    format_spec_target_label,
    iter_contract_interface_sections,
    iter_section_lines_with_auth_column,
    load_contract_mapping_file,
    strip_asciidoc_comments,
    strip_c_comments,
)

_CODE_IFACE_EXTS = frozenset({".ts", ".tsx", ".d.ts", ".mts", ".cts", ".cs", ".go", ".rs", ".java", ".kt", ".kts"})
_TRPC_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts"})
_WS_EXTS = frozenset({".cs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".py"})
_MCP_EXTS = frozenset({".json", ".yaml", ".yml", ".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"})
_CLI_EXTS = frozenset({".py", ".go", ".rs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".cs"})

_WS_LIFECYCLE_EVENTS = frozenset(
    {
        "connection",
        "disconnect",
        "disconnecting",
        "connect",
        "connect_error",
        "error",
        "close",
        "open",
        "listening",
        "upgrade",
    }
)

_METHOD_STOPWORDS = frozenset(
    {"if", "for", "while", "switch", "catch", "return", "new", "typeof", "sizeof", "constructor"}
)

_TRPC_PROC_RE = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*)\s*:\s*[^,\n;{}]*?\.(query|mutation|subscription)\s*\(",
    re.DOTALL,
)
_TRPC_ROUTER_HINT_RE = re.compile(
    r"\b(?:[A-Za-z_$][A-Za-z0-9_$]*[Rr]outer[A-Za-z0-9_$]*|router)\s*(?:<[^>{}()]*>)?\s*\(\s*\{"
)
_TRPC_PROC_CALL_HINT_RE = re.compile(r"\.(?:query|mutation|subscription)\s*\(")
_BUILTIN_CLI_FLAGS = frozenset({"--help", "-h", "--version", "-V"})

_CS_SIGNALR_LIFECYCLE = frozenset({"OnConnectedAsync", "OnDisconnectedAsync", "Dispose"})
_CS_PREPROC_ATTR_KINDS = frozenset(
    {"preproc_if_in_attribute_list", "preproc_elif_in_attribute_list", "preproc_else_in_attribute_list"}
)
_NEST_SUB_MSG_RE = re.compile(r"@SubscribeMessage\s*\(\s*[\"']([^\"']+)[\"']\s*\)")
_SOCKET_IO_EVENT_RE = re.compile(r"\b(?:socket|io|ws|client|server)\.(?:on|emit)\s*\(\s*[\"']([^\"']+)[\"']")

_COBRA_USE_RE = re.compile(r'\bUse\s*:\s*"([A-Za-z0-9_:-]+)(?:\s[^"]*)?"')
_COBRA_FLAG_RE = re.compile(r'(?:Persistent)?Flags\(\)\.\w+\(\s*(?:&[^,]+,\s*)?"([A-Za-z0-9_-]+)"')
_CLAP_CMD_NEW_RE = re.compile(r'\bCommand::new\(\s*"([A-Za-z0-9_-]+)"\s*\)')
_JS_CLI_CMD_RE = re.compile(r"""\.command\(\s*["']([A-Za-z0-9_:-]+)(?:\s[^"']*)?["']""")
_JS_CLI_OPT_RE = re.compile(r"""\.(?:option|requiredOption)\(\s*["']([^"']+)["']""")
_CS_CLI_CMD_RE = re.compile(r'\bnew\s+(?:Root)?Command\s*\(\s*"([A-Za-z0-9_:-]+)"')
_CS_CLI_OPT_RE = re.compile(r'\bnew\s+Option(?:<[^>]+>)?\s*\(\s*"(--?[A-Za-z0-9_-]+)"')


def _strip_c_comments(
    text: str,
    *,
    is_rust: bool = False,
    is_go: bool = False,
    is_raw_triple: bool = False,
    allow_multi_quote_raw: bool = True,
) -> str:
    return strip_c_comments(
        text,
        is_rust=is_rust,
        is_go=is_go,
        is_raw_triple=is_raw_triple,
        allow_multi_quote_raw=allow_multi_quote_raw,
    )


def _skip_cs_verbatim_string(text: str, idx: int) -> int:
    """If ``text[idx:]`` starts a C# verbatim string (``@"..."``, ``$@"..."``, ``@$"..."``), return end index; else -1."""
    n = len(text)
    if text[idx] not in ("@", "$"):
        return -1
    j = idx
    saw_at = False
    while j < n and text[j] in ("@", "$"):
        if text[j] == "@":
            saw_at = True
        j += 1
    if not (saw_at and j < n and text[j] == '"'):
        return -1
    j += 1
    while j < n:
        if text[j] == '"':
            if j + 1 < n and text[j + 1] == '"':
                j += 2
            else:
                return j + 1
        else:
            j += 1
    return n


def _skip_rust_raw_string(text: str, idx: int) -> int:
    """If ``text[idx:]`` starts a Rust raw string (``r``, ``br``, or ``cr`` + ``#*"..."#*``), return end index; else -1."""
    return _match_rust_raw_string_end(text, idx)


def _extract_brace_body(
    text: str,
    open_brace_idx: int,
    *,
    is_rust: bool = False,
    is_go: bool = False,
    is_raw_triple: bool = False,
    allow_multi_quote_raw: bool = True,
) -> str:
    """Extract balanced ``{ ... }`` body starting at ``open_brace_idx``, skipping quoted/template/raw string literals."""
    n = len(text)
    if open_brace_idx < 0 or open_brace_idx >= n or text[open_brace_idx] != "{":
        return ""
    depth = 0
    idx = open_brace_idx
    in_template = False
    template_brace_depths: list[int] = []
    while idx < n:
        ch = text[idx]
        if in_template:
            if ch == "\\" and not is_go and idx + 1 < n:
                idx += 2
                continue
            if not is_go and ch == "$" and idx + 1 < n and text[idx + 1] == "{":
                template_brace_depths.append(depth)
                depth += 1
                in_template = False
                idx += 2
                continue
            if ch == "`":
                in_template = False
            idx += 1
            continue

        if not is_rust and not is_go:
            cs_end = _skip_cs_verbatim_string(text, idx)
            if cs_end != -1:
                idx = cs_end
                continue

        if is_rust:
            rs_end = _skip_rust_raw_string(text, idx)
            if rs_end != -1:
                idx = rs_end
                continue

        if ch == '"':
            if not is_rust and not is_go:
                tq_end = _match_triple_or_raw_quote_end(
                    text,
                    idx,
                    is_raw_triple=is_raw_triple,
                    allow_multi_quote_raw=allow_multi_quote_raw,
                )
                if tq_end != -1:
                    idx = tq_end
                    continue
            idx += 1
            while idx < n:
                c = text[idx]
                if c == "\\" and idx + 1 < n:
                    idx += 2
                elif c == '"':
                    idx += 1
                    break
                else:
                    idx += 1
            continue

        if ch == "`":
            in_template = True
            idx += 1
            continue

        if ch == "'":
            if is_rust:
                m_char = re.match(r"^'(?:\\(?:'|[^'\r\n]+)|[^'\\\r\n])'", text[idx:])
                if m_char:
                    idx += m_char.end()
                    continue
            else:
                j = idx + 1
                closed_sq = -1
                while j < n and text[j] not in "\r\n":
                    if text[j] == "\\" and j + 1 < n and text[j + 1] not in "\r\n":
                        j += 2
                    elif text[j] == "'":
                        closed_sq = j
                        break
                    else:
                        j += 1
                if closed_sq != -1:
                    idx = closed_sq + 1
                    continue

        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if template_brace_depths and depth == template_brace_depths[-1]:
                template_brace_depths.pop()
                in_template = True
                idx += 1
                continue
            if depth == 0:
                return text[open_brace_idx + 1 : idx]
        idx += 1
    return ""


def _camel_to_kebab(name: str) -> str:
    s1 = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", name)
    return re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1-\2", s1).lower()


def _advance_balanced_angle_brackets(text: str, open_idx: int) -> int:
    """Advance past a balanced ``<...>`` generic parameter list starting at ``open_idx``; return index after ``>`` or -1."""
    n = len(text)
    if open_idx < 0 or open_idx >= n or text[open_idx] != "<":
        return -1
    depth = 1
    i = open_idx + 1
    while i < n and depth > 0:
        ch = text[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch == "<":
            depth += 1
        elif ch == ">" and (i == 0 or text[i - 1] != "="):
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _strip_brace_blocks(
    chunk: str,
    *,
    is_raw_triple: bool = False,
    allow_multi_quote_raw: bool = True,
) -> str:
    """Strip balanced ``{ ... }`` method/property bodies outside string literals (including C# verbatim & triple-quoted/raw strings)."""
    out: list[str] = []
    depth = 0
    i = 0
    n = len(chunk)
    while i < n:
        cs_end = _skip_cs_verbatim_string(chunk, i)
        if cs_end != -1:
            if depth == 0:
                out.append(chunk[i:cs_end])
            i = cs_end
            continue
        ch = chunk[i]
        if ch == '"':
            tq_end = _match_triple_or_raw_quote_end(
                chunk,
                i,
                is_raw_triple=is_raw_triple,
                allow_multi_quote_raw=allow_multi_quote_raw,
            )
            if tq_end != -1:
                if depth == 0:
                    out.append(chunk[i:tq_end])
                i = tq_end
                continue
        if ch in ("'", '"', "`"):
            q = ch
            start = i
            i += 1
            while i < n:
                if chunk[i] == "\\" and i + 1 < n:
                    i += 2
                elif chunk[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            if depth == 0:
                out.append(chunk[start:i])
            continue
        if ch == "{":
            depth += 1
            i += 1
            continue
        if ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                out.append(";")
            i += 1
            continue
        if depth == 0:
            out.append(ch)
        i += 1
    return "".join(out)


_TRPC_MERGE_ROUTERS_RE = re.compile(
    r"(?:[A-Za-z_$][A-Za-z0-9_$]*\s*\.\s*)*(?:[A-Za-z_$][A-Za-z0-9_$]*[Mm]erge[Rr]outers[A-Za-z0-9_$]*|mergeRouters)\b"
)
_TRPC_PROP_KEY_RE = re.compile(r"""^\s*(?:([A-Za-z_$][A-Za-z0-9_$]*)|"([^"\\\r\n]+)"|'([^'\\\r\n]+)')\s*:""")


def _extract_paren_body(text: str, open_paren_idx: int) -> str:
    """Extract balanced ``( ... )`` body starting at ``open_paren_idx``, skipping TS/JS string and template literals."""
    n = len(text)
    if open_paren_idx < 0 or open_paren_idx >= n or text[open_paren_idx] != "(":
        return ""
    paren_depth = 0
    brace_depth = 0
    idx = open_paren_idx
    in_template = False
    template_brace_depths: list[int] = []
    while idx < n:
        ch = text[idx]
        if in_template:
            if ch == "\\" and idx + 1 < n:
                idx += 2
                continue
            if ch == "$" and idx + 1 < n and text[idx + 1] == "{":
                template_brace_depths.append(brace_depth)
                brace_depth += 1
                in_template = False
                idx += 2
                continue
            if ch == "`":
                in_template = False
            idx += 1
            continue
        if ch in ('"', "'"):
            q = ch
            idx += 1
            while idx < n:
                c = text[idx]
                if c == "\\" and idx + 1 < n:
                    idx += 2
                elif c == q:
                    idx += 1
                    break
                else:
                    idx += 1
            continue
        if ch == "`":
            in_template = True
            idx += 1
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            if brace_depth > 0:
                brace_depth -= 1
                if template_brace_depths and brace_depth == template_brace_depths[-1]:
                    template_brace_depths.pop()
                    in_template = True
                    idx += 1
                    continue
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth == 0:
                return text[open_paren_idx + 1 : idx]
        idx += 1
    return ""


def _split_top_level_commas(text: str) -> list[tuple[int, str]]:
    """Split ``text`` on top-level commas outside strings/templates/brackets, returning ``(offset, segment)`` pairs."""
    segments: list[tuple[int, str]] = []
    n = len(text)
    i = 0
    depth = 0
    brace_depth = 0
    in_q: str | None = None
    in_template = False
    template_brace_depths: list[int] = []
    esc = False
    start = 0
    while i < n:
        ch = text[i]
        if in_template:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == "$" and i + 1 < n and text[i + 1] == "{":
                template_brace_depths.append(brace_depth)
                brace_depth += 1
                depth += 1
                in_template = False
                i += 2
                continue
            if ch == "`":
                in_template = False
            i += 1
            continue
        if esc:
            esc = False
            i += 1
            continue
        if in_q is not None:
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ("'", '"'):
            in_q = ch
        elif ch == "`":
            in_template = True
        elif ch == "{":
            brace_depth += 1
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
            if brace_depth > 0:
                brace_depth -= 1
                if template_brace_depths and brace_depth == template_brace_depths[-1]:
                    template_brace_depths.pop()
                    in_template = True
        elif ch in "([":
            depth += 1
        elif ch in ")]" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            segments.append((start, text[start:i]))
            start = i + 1
        i += 1
    if start < n:
        segments.append((start, text[start:]))
    return segments


def _find_trpc_nested_router_brace(rhs: str) -> int:
    """Return opening ``{`` index if ``rhs`` is a nested plain object or ``router({...})`` call, else -1."""
    n = len(rhs)
    i = 0
    while i < n and rhs[i].isspace():
        i += 1
    if i >= n:
        return -1
    if rhs[i] == "{":
        return i
    m_call = re.match(
        r"(?:[A-Za-z_$][A-Za-z0-9_$]*\s*\.\s*)*(?:[A-Za-z_$][A-Za-z0-9_$]*[Rr]outer[A-Za-z0-9_$]*|router)\b",
        rhs[i:],
    )
    if not m_call:
        return -1
    pos = i + m_call.end()
    while pos < n and rhs[pos].isspace():
        pos += 1
    if pos < n and rhs[pos] == "<":
        after_ang = _advance_balanced_angle_brackets(rhs, pos)
        if after_ang == -1:
            return -1
        pos = after_ang
        while pos < n and rhs[pos].isspace():
            pos += 1
    if pos >= n or rhs[pos] != "(":
        return -1
    pos += 1
    while pos < n and rhs[pos].isspace():
        pos += 1
    return pos if (pos < n and rhs[pos] == "{") else -1


def _find_trpc_nested_router_braces(rhs: str) -> list[int]:
    """Return opening ``{`` indices in ``rhs`` for plain objects, ``router({...})``, or ``mergeRouters(...)`` calls."""
    single = _find_trpc_nested_router_brace(rhs)
    if single != -1:
        return [single]
    n = len(rhs)
    i = 0
    while i < n and rhs[i].isspace():
        i += 1
    if i >= n:
        return []
    if rhs[i] == "(":
        inner = _extract_paren_body(rhs, i)
        if not inner:
            return []
        after_paren = i + len(inner) + 2
        if re.match(r"\s*=>", rhs[after_paren:]):
            return []
        return [i + 1 + b for b in _find_trpc_nested_router_braces(inner)]
    m_merge = _TRPC_MERGE_ROUTERS_RE.match(rhs, i)
    if not m_merge:
        return []
    pos = m_merge.end()
    while pos < n and rhs[pos].isspace():
        pos += 1
    if pos < n and rhs[pos] == "<":
        after_ang = _advance_balanced_angle_brackets(rhs, pos)
        if after_ang == -1:
            return []
        pos = after_ang
        while pos < n and rhs[pos].isspace():
            pos += 1
    if pos >= n or rhs[pos] != "(":
        return []
    args_body = _extract_paren_body(rhs, pos)
    if not args_body:
        return []
    args_base = pos + 1
    braces: list[int] = []
    for arg_start, arg_text in _split_top_level_commas(args_body):
        for sub_brace in _find_trpc_nested_router_braces(arg_text):
            braces.append(args_base + arg_start + sub_brace)
    return braces


def _extract_trpc_procedures_with_paths(
    chunk: str,
    prefix: str = "",
    *,
    base_offset: int = 0,
    visited_router_braces: set[int] | None = None,
) -> list[tuple[str, str]]:
    """Extract ``(leaf_name, dotted_path)`` tRPC procedures across plain-object, ``router({...})``, and ``mergeRouters(...)`` sub-routers."""
    procs: list[tuple[str, str]] = []
    entries = _split_top_level_commas(chunk)

    for entry_start, entry in entries:
        m_spread = re.match(r"^\s*\.\.\.", entry)
        if m_spread:
            spread_rhs = entry[m_spread.end() :]
            spread_braces = _find_trpc_nested_router_braces(spread_rhs)
            for nested_brace_idx in spread_braces:
                nested_brace_abs = base_offset + entry_start + m_spread.end() + nested_brace_idx
                if visited_router_braces is not None:
                    visited_router_braces.add(nested_brace_abs)
                nested_body = _extract_brace_body(spread_rhs, nested_brace_idx)
                if nested_body:
                    procs.extend(
                        _extract_trpc_procedures_with_paths(
                            nested_body,
                            prefix=prefix,
                            base_offset=nested_brace_abs + 1,
                            visited_router_braces=visited_router_braces,
                        )
                    )
            continue
        m_key = _TRPC_PROP_KEY_RE.match(entry)
        if not m_key:
            continue
        key_name = m_key.group(1) or m_key.group(2) or m_key.group(3)
        if not key_name or not key_name.strip():
            continue
        dotted_key = f"{prefix}.{key_name}" if prefix else key_name
        rhs = entry[m_key.end() :]
        nested_brace_indices = _find_trpc_nested_router_braces(rhs)
        if nested_brace_indices:
            for nested_brace_idx in nested_brace_indices:
                nested_brace_abs = base_offset + entry_start + m_key.end() + nested_brace_idx
                if visited_router_braces is not None:
                    visited_router_braces.add(nested_brace_abs)
                nested_body = _extract_brace_body(rhs, nested_brace_idx)
                if nested_body:
                    procs.extend(
                        _extract_trpc_procedures_with_paths(
                            nested_body,
                            prefix=dotted_key,
                            base_offset=nested_brace_abs + 1,
                            visited_router_braces=visited_router_braces,
                        )
                    )
            continue
        # Scan rhs at depth 0 for `.query(`, `.mutation(`, or `.subscription(`
        r_depth = 0
        r_q: str | None = None
        r_esc = False
        j = 0
        rn = len(rhs)
        while j < rn:
            ch = rhs[j]
            if r_esc:
                r_esc = False
                j += 1
                continue
            if r_q is not None:
                if ch == "\\":
                    r_esc = True
                elif ch == r_q:
                    r_q = None
                j += 1
                continue
            if ch in ("'", '"', "`"):
                r_q = ch
                j += 1
                continue
            if ch in "([{":
                r_depth += 1
            elif ch in ")]}" and r_depth > 0:
                r_depth -= 1
            elif ch == "." and r_depth == 0 and re.match(r"\.(?:query|mutation|subscription)\s*\(", rhs[j:]):
                procs.append((key_name, dotted_key))
                break
            j += 1
    return procs


def _extract_trpc_procedures_from_chunk(chunk: str) -> list[str]:
    """Extract tRPC procedure names from a router object body (handling multiline chains, z.object({...}), and nested plain objects)."""
    return [leaf for leaf, _dotted in _extract_trpc_procedures_with_paths(chunk)]


def _normalize_cs_empty_raw_strings(raw_text: str) -> str:
    """Replace empty C# 3-quote raw strings (``\"\"\"\"\"\"``) with same-length ``\"\"    `` so tree-sitter-c-sharp does not treat them as unclosed 6-quote openers."""
    if '""""""' not in raw_text:
        return raw_text
    out: list[str] = []
    i = 0
    n = len(raw_text)
    while i < n:
        if raw_text[i] == '"' and raw_text.startswith('""""""', i) and (i == 0 or raw_text[i - 1] != '"'):
            end = _match_triple_or_raw_quote_end(raw_text, i, is_raw_triple=True, allow_multi_quote_raw=True)
            if end == i + 6:
                out.append('""    ')
                i = end
                continue
            if end > i + 6:
                out.append(raw_text[i:end])
                i = end
                continue
        out.append(raw_text[i])
        i += 1
    return "".join(out)


def _sg_parse_root(raw_text: str, lang: str):
    """Parse ``raw_text`` directly with ``ast_grep_py.SgRoot``."""
    if not raw_text:
        return None
    parse_text = _normalize_cs_empty_raw_strings(raw_text) if lang == "csharp" else raw_text
    try:
        return SgRoot(parse_text, lang).root()
    except (RuntimeError, ValueError):
        return None


def _extract_ts_methods_from_body(body_node) -> list[str]:
    """Extract method names from a TS ``interface_body`` or ``object_type`` AST node."""
    methods: list[str] = []
    if body_node is None:
        return methods
    for child in body_node.children():
        if child.kind() != "method_signature":
            continue
        if child.find(kind="ERROR") is not None:
            continue
        tp = child.field("type_parameters")
        if tp is not None and not tp.text().rstrip().endswith(">"):
            continue
        name_n = child.field("name")
        if name_n is not None:
            mname = name_n.text().strip()
            if mname and mname not in _METHOD_STOPWORDS:
                methods.append(mname)
    return methods


def _extract_code_interface_symbols_ast(path: Path, raw_text: str) -> list[tuple[str, list[str]]]:
    """Extract ``[(interface_or_trait_name, [method_names...]), ...]`` via direct ``SgRoot`` Tree-sitter AST queries."""
    low = path.name.lower()
    entries: list[tuple[str, list[str]]] = []

    if low.endswith((".ts", ".tsx", ".d.ts", ".mts", ".cts")):
        sg_lang = "tsx" if low.endswith(".tsx") else "typescript"
        root = _sg_parse_root(raw_text, sg_lang)
        if root is None:
            return entries
        for exp in root.find_all(kind="export_statement"):
            decls: list = []
            for ch in exp.children():
                ck = ch.kind()
                if ck in ("interface_declaration", "type_alias_declaration"):
                    decls.append(ch)
                elif ck == "ambient_declaration":
                    decls.extend(
                        sub
                        for sub in ch.children()
                        if sub.kind() in ("interface_declaration", "type_alias_declaration")
                    )
            for decl in decls:
                name_n = decl.field("name")
                if name_n is None:
                    continue
                iname = name_n.text().strip()
                if not iname:
                    continue
                if decl.kind() == "interface_declaration":
                    entries.append((iname, _extract_ts_methods_from_body(decl.field("body"))))
                else:
                    val_n = decl.field("value")
                    methods = (
                        _extract_ts_methods_from_body(val_n)
                        if val_n is not None and val_n.kind() == "object_type"
                        else []
                    )
                    entries.append((iname, methods))
        return entries

    if low.endswith(".cs"):
        root = _sg_parse_root(raw_text, "csharp")
        if root is None:
            return entries
        for decl in root.find_all(kind="interface_declaration"):
            mods = {c.text().strip() for c in decl.children() if c.kind() == "modifier"}
            if "public" not in mods:
                continue
            name_n = decl.field("name") or next((c for c in decl.children() if c.kind() == "identifier"), None)
            if name_n is None:
                continue
            iname = name_n.text().strip()
            body = next((c for c in decl.children() if c.kind() == "declaration_list"), None)
            methods: list[str] = []
            if body is not None:
                for ch in body.children():
                    if ch.kind() != "method_declaration":
                        continue
                    m_mods = {c.text().strip() for c in ch.children() if c.kind() == "modifier"}
                    if m_mods & {"private", "internal", "protected"}:
                        continue
                    mn = ch.field("name")
                    if mn is not None:
                        mname = mn.text().strip()
                        if mname and not mname.startswith("_") and mname not in _METHOD_STOPWORDS:
                            methods.append(mname)
            entries.append((iname, methods))
        return entries

    if low.endswith(".go"):
        root = _sg_parse_root(raw_text, "go")
        if root is None:
            return entries
        for spec in root.find_all(kind="type_spec"):
            name_n = spec.field("name")
            type_n = spec.field("type")
            if name_n is None or type_n is None or type_n.kind() != "interface_type":
                continue
            iname = name_n.text().strip()
            if not iname or not iname[0].isupper():
                continue
            methods = []
            for ch in type_n.children():
                if ch.kind() != "method_elem":
                    continue
                mn = ch.field("name")
                if mn is not None:
                    mname = mn.text().strip()
                    if mname and mname[0].isupper():
                        methods.append(mname)
            entries.append((iname, methods))
        return entries

    if low.endswith(".rs"):
        root = _sg_parse_root(raw_text, "rust")
        if root is None:
            return entries
        for decl in root.find_all(kind="trait_item"):
            vis = next((c for c in decl.children() if c.kind() == "visibility_modifier"), None)
            if vis is None or vis.text().strip() != "pub":
                continue
            name_n = decl.field("name")
            if name_n is None:
                continue
            iname = name_n.text().strip()
            body = decl.field("body")
            methods = []
            if body is not None:
                for ch in body.children():
                    if ch.kind() in ("function_signature_item", "function_item"):
                        mn = ch.field("name")
                        if mn is not None and mn.text().strip():
                            methods.append(mn.text().strip())
            entries.append((iname, methods))
        return entries

    if low.endswith((".kt", ".kts")):
        root = _sg_parse_root(raw_text, "kotlin")
        if root is None:
            return entries
        for decl in root.find_all(kind="class_declaration"):
            if not any(not c.is_named() and c.text() == "interface" for c in decl.children()):
                continue
            mods_n = next((c for c in decl.children() if c.kind() == "modifiers"), None)
            if mods_n is not None and any(
                v.text().strip() in ("private", "internal", "protected")
                for v in mods_n.find_all(kind="visibility_modifier")
            ):
                continue
            name_n = next((c for c in decl.children() if c.kind() in ("type_identifier", "simple_identifier")), None)
            if name_n is None:
                continue
            iname = name_n.text().strip()
            body = next((c for c in decl.children() if c.kind() == "class_body"), None)
            methods = []
            if body is not None:
                fn_nodes = []
                for ch in body.children():
                    if ch.kind() == "function_declaration":
                        fn_nodes.append(ch)
                    elif ch.kind() == "ERROR":
                        direct_fns = [sub for sub in ch.children() if sub.kind() == "function_declaration"]
                        if direct_fns:
                            fn_nodes.extend(direct_fns)
                        else:
                            # Recover Kotlin declarations trailing a multiline binary expression continuation
                            err_lines = ch.text().splitlines()
                            for ln_idx, ln_txt in enumerate(err_lines):
                                if "fun " not in ln_txt:
                                    continue
                                tail_src = "interface _K {\n" + "\n".join(err_lines[ln_idx:]) + "\n}\n"
                                sub_root = _sg_parse_root(tail_src, "kotlin")
                                if sub_root is not None:
                                    fn_nodes.extend(sub_root.find_all(kind="function_declaration"))
                                    break
                for fn in fn_nodes:
                    f_mods = next((c for c in fn.children() if c.kind() == "modifiers"), None)
                    if f_mods is not None and any(
                        v.text().strip() == "private" for v in f_mods.find_all(kind="visibility_modifier")
                    ):
                        continue
                    mn = next((c for c in fn.children() if c.kind() == "simple_identifier"), None)
                    if mn is not None:
                        mname = mn.text().strip()
                        if mname and not mname.startswith("_") and mname not in _METHOD_STOPWORDS:
                            methods.append(mname)
            entries.append((iname, methods))
        return entries

    # Java
    root = _sg_parse_root(raw_text, "java")
    if root is None:
        return entries
    for decl in root.find_all(kind="interface_declaration"):
        mods_n = next((c for c in decl.children() if c.kind() == "modifiers"), None)
        if mods_n is not None and any(
            not c.is_named() and c.text() in ("private", "protected") for c in mods_n.children()
        ):
            continue
        name_n = decl.field("name")
        if name_n is None:
            continue
        iname = name_n.text().strip()
        body = decl.field("body")
        methods = []
        if body is not None:
            for ch in body.children():
                if ch.kind() != "method_declaration":
                    continue
                m_mods = next((c for c in ch.children() if c.kind() == "modifiers"), None)
                if m_mods is not None and any(not c.is_named() and c.text() == "private" for c in m_mods.children()):
                    continue
                mn = ch.field("name")
                if mn is not None:
                    mname = mn.text().strip()
                    if mname and not mname.startswith("_") and mname not in _METHOD_STOPWORDS:
                        methods.append(mname)
        entries.append((iname, methods))
    return entries


def verify_code_interface_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for polyglot code_interface contracts (TS, C#, Go, Rust, Java/Kotlin) via ``SgRoot``."""
    source_files = collect_protocol_source_files(spec_file, _CODE_IFACE_EXTS)
    if not source_files:
        return

    defined_symbols: list[str] = []
    allowed_symbols: set[str] = set()
    iface_method_pairs: list[tuple[str, str]] = []
    for path in source_files:
        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for iface_name, extracted_methods in _extract_code_interface_symbols_ast(path, raw_text):
            defined_symbols.append(iface_name)
            allowed_symbols.add(iface_name)
            defined_symbols.extend(extracted_methods)
            for meth in extracted_methods:
                allowed_symbols.add(meth)
                allowed_symbols.add(f"{iface_name}.{meth}")
                allowed_symbols.add(f"{iface_name}::{meth}")
                iface_method_pairs.append((iface_name, meth))

    defined_symbols = list(dict.fromkeys(defined_symbols))
    if not defined_symbols:
        return

    body = strip_asciidoc_comments(doc.body or "")
    qualified_documented: set[str] = set()
    for iface_name, meth in iface_method_pairs:
        if re.search(
            rf"(?<![A-Za-z0-9_./:-]){re.escape(iface_name)}(?:\.|::){re.escape(meth)}(?![A-Za-z0-9_./:-])",
            body,
        ):
            qualified_documented.add(iface_name)
            qualified_documented.add(meth)
    forward_symbols = [sym for sym in defined_symbols if sym not in qualified_documented]

    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        forward_symbols,
        allowed_symbols=allowed_symbols,
        entity_label="code interface symbol",
        table_header_re=r"\b(?:interface|trait|method|symbol|member)\b",
        backtick_prefixes=("interface", "trait", "method", "type"),
        report=report,
    )


def _extract_trpc_fallback_router_chunks(text: str) -> list[str]:
    """Find object-literal ``{...}`` chunks containing tRPC procedure chains when no standard router helper matched."""
    chunks: list[str] = []
    n = len(text)
    i = 0
    in_q: str | None = None
    esc = False
    while i < n:
        ch = text[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_q is not None:
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_q = ch
            i += 1
            continue
        if ch == "{":
            prefix = text[:i].rstrip()
            is_obj_pos = bool(
                prefix and (prefix[-1] in ("(", "=", ":") or bool(re.search(r"\b(?:return|default)$", prefix)))
            )
            if is_obj_pos:
                body = _extract_brace_body(text, i)
                if body and _TRPC_PROC_CALL_HINT_RE.search(body):
                    chunks.append(body)
                    i += len(body) + 2
                    continue
        i += 1
    return chunks


def verify_trpc_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for TypeScript tRPC router procedures."""
    source_files = collect_protocol_source_files(spec_file, _TRPC_EXTS)
    if not source_files:
        return

    proc_pairs: list[tuple[str, str]] = []
    for path in source_files:
        try:
            text = _strip_c_comments(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        router_starts = [m.end() - 1 for m in _TRPC_ROUTER_HINT_RE.finditer(text)]
        file_pairs: list[tuple[str, str]] = []
        if router_starts:
            visited_router_braces: set[int] = set()
            for pos in router_starts:
                if pos in visited_router_braces:
                    continue
                visited_router_braces.add(pos)
                body_chunk = _extract_brace_body(text, pos)
                if body_chunk:
                    file_pairs.extend(
                        _extract_trpc_procedures_with_paths(
                            body_chunk,
                            base_offset=pos + 1,
                            visited_router_braces=visited_router_braces,
                        )
                    )
        if not file_pairs:
            for chunk in _extract_trpc_fallback_router_chunks(text):
                file_pairs.extend(_extract_trpc_procedures_with_paths(chunk))
        proc_pairs.extend(file_pairs)

    unique_pairs = list(dict.fromkeys(proc_pairs))
    if not unique_pairs:
        return

    body = strip_asciidoc_comments(doc.body or "")
    allowed_symbols: set[str] = set()
    suffix_counts: dict[str, int] = {}
    pair_suffixes: list[tuple[str, str, list[str]]] = []
    for leaf, dotted in unique_pairs:
        parts = dotted.split(".")
        suffixes = [".".join(parts[idx_p:]) for idx_p in range(len(parts))]
        pair_suffixes.append((leaf, dotted, suffixes))
        for sym in suffixes:
            allowed_symbols.add(sym)
            suffix_counts[sym] = suffix_counts.get(sym, 0) + 1

    def _doc_mentions(sym: str) -> bool:
        return bool(re.search(rf"(?<![A-Za-z0-9_./:-]){re.escape(sym)}(?![A-Za-z0-9_./:-])", body))

    forward_procedures: list[str] = []
    for leaf, dotted, suffixes in pair_suffixes:
        # Match by any unambiguous suffix of this procedure's dotted path (or its exact path if top-level collides with nested)
        candidate_syms = [s for s in suffixes if suffix_counts[s] == 1]
        if dotted not in candidate_syms:
            candidate_syms.insert(0, dotted)
        if not any(_doc_mentions(sym) for sym in candidate_syms):
            forward_procedures.append(dotted if suffix_counts[leaf] > 1 else leaf)

    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        forward_procedures,
        allowed_symbols=allowed_symbols,
        entity_label="tRPC procedure",
        table_header_re=r"\b(?:procedure|endpoint|query|mutation|subscription)\b",
        backtick_prefixes=("query", "mutation", "subscription", "procedure"),
        report=report,
    )


def _unquote_cs_literal(raw: str) -> str | None:
    """Unquote a C# string literal token (regular, verbatim ``@"..."``, or raw ``\"\"\"...\"\"\"``)."""
    t = raw.strip()
    if not t:
        return None
    if t.startswith('@"') and t.endswith('"') and len(t) >= 3:
        return t[2:-1].replace('""', '"')
    if t.startswith('"') and t.endswith('"') and len(t) >= 2:
        q = 0
        while q < len(t) and t[q] == '"':
            q += 1
        if q >= 3 and t.endswith('"' * q) and len(t) >= 2 * q:
            return t[q:-q].strip("\r\n").strip()
        return t[1:-1]
    return None


def _cs_base_type_leaf_name(type_node) -> str:
    """Return the trailing simple type identifier from a C# ``base_list`` entry node."""
    cur = type_node
    while cur is not None:
        k = cur.kind()
        if k == "identifier":
            return cur.text().strip()
        if k == "generic_name":
            ident = next((c for c in cur.children() if c.kind() == "identifier"), None)
            return ident.text().strip() if ident is not None else ""
        if k in ("qualified_name", "alias_qualified_name"):
            name_n = cur.field("name")
            if name_n is not None:
                cur = name_n
                continue
            named = [c for c in cur.children() if c.is_named()]
            if named:
                cur = named[-1]
                continue
        if k == "primary_constructor_base_type":
            t_n = cur.field("type")
            if t_n is not None:
                cur = t_n
                continue
            named = [c for c in cur.children() if c.is_named()]
            if named:
                cur = named[0]
                continue
        break
    return ""


def _extract_cs_decl_auth_ast(decl_node) -> tuple[str | None, tuple[str, ...], tuple[str, ...]]:
    """Extract ``(auth_mode, policies, roles)`` from direct C# ``attribute_list`` AST children of ``decl_node``."""
    attrs = []

    def _walk(node) -> None:
        for ch in node.children():
            k = ch.kind()
            if k == "attribute_list":
                attrs.extend(sub for sub in ch.children() if sub.kind() == "attribute")
            elif k in _CS_PREPROC_ATTR_KINDS:
                _walk(ch)

    _walk(decl_node)
    has_anon = False
    has_auth = False
    policies: list[str] = []
    roles: list[str] = []
    for attr in attrs:
        name_n = attr.field("name") or next(
            (c for c in attr.children() if c.kind() in ("identifier", "qualified_name", "alias_qualified_name")), None
        )
        short = name_n.text().rsplit(".", 1)[-1].rsplit("::", 1)[-1].strip() if name_n is not None else ""
        if short in ("AllowAnonymous", "AllowAnonymousAttribute"):
            has_anon = True
        elif short in ("Authorize", "AuthorizeAttribute"):
            has_auth = True
            arg_list = next((c for c in attr.children() if c.kind() == "attribute_argument_list"), None)
            if arg_list is None:
                continue
            for arg in arg_list.children():
                if arg.kind() != "attribute_argument":
                    continue
                named = [c for c in arg.children() if c.is_named()]
                has_eq = any(not c.is_named() and c.text() in ("=", ":") for c in arg.children())
                if has_eq and len(named) >= 2:
                    kname = named[0].text().strip()
                    lit = _unquote_cs_literal(named[-1].text())
                    if lit is None:
                        continue
                    if kname == "Policy" and lit.strip():
                        policies.append(lit.strip())
                    elif kname == "Roles":
                        roles.extend(r.strip() for r in lit.split(",") if r.strip())
                elif named:
                    lit = _unquote_cs_literal(named[-1].text())
                    if lit and lit.strip():
                        policies.append(lit.strip())
    if has_anon:
        return ("allow_anonymous", (), ())
    if has_auth:
        return ("authorize", tuple(dict.fromkeys(policies)), tuple(dict.fromkeys(roles)))
    return (None, (), ())


def _extract_signalr_hub_methods_ast(
    raw_text: str,
) -> list[tuple[str, tuple[str, tuple[str, ...], tuple[str, ...]]]]:
    """Extract SignalR ``Hub`` public method names and effective auth metadata via ``SgRoot`` in linear time."""
    root = _sg_parse_root(raw_text, "csharp")
    if root is None:
        return []
    out: list[tuple[str, tuple[str, tuple[str, ...], tuple[str, ...]]]] = []
    for cls in root.find_all(kind="class_declaration"):
        mods = {c.text().strip() for c in cls.children() if c.kind() == "modifier"}
        if "public" not in mods or (mods & {"abstract", "static"}):
            continue
        base_list = next((c for c in cls.children() if c.kind() == "base_list"), None)
        if base_list is None:
            continue
        if not any(
            _cs_base_type_leaf_name(c) == "Hub"
            for c in base_list.children()
            if c.is_named() and c.kind() != "argument_list"
        ):
            continue
        cls_auth = _extract_cs_decl_auth_ast(cls)
        body = next((c for c in cls.children() if c.kind() == "declaration_list"), None)
        if body is None:
            continue
        for ch in body.children():
            if ch.kind() != "method_declaration":
                continue
            m_mods = {c.text().strip() for c in ch.children() if c.kind() == "modifier"}
            if "public" not in m_mods:
                continue
            mn = ch.field("name")
            if mn is None:
                continue
            mname = mn.text().strip()
            if not mname or mname in _CS_SIGNALR_LIFECYCLE or mname in _METHOD_STOPWORDS:
                continue
            m_auth = _extract_cs_decl_auth_ast(ch)
            if m_auth[0] == "allow_anonymous":
                effective = m_auth
            elif m_auth[0] == "authorize" and cls_auth[0] == "authorize":
                effective = (
                    "authorize",
                    tuple(dict.fromkeys([*cls_auth[1], *m_auth[1]])),
                    tuple(dict.fromkeys([*cls_auth[2], *m_auth[2]])),
                )
            elif m_auth[0] is not None:
                effective = m_auth
            else:
                effective = cls_auth
            eff_tuple = (
                (effective[0], effective[1], effective[2]) if effective[0] is not None else ("unannotated", (), ())
            )
            out.append((mname, eff_tuple))
    return out


def find_auth_contradictions(
    doc_auth: tuple[str, tuple[str, ...], tuple[str, ...]],
    code_mode: str,
    code_policies: Sequence[str],
    code_roles: Sequence[str],
) -> list[tuple[str, str]]:
    """Return structured ``(mismatch_kind, value)`` contradictions between documented and effective code auth."""
    doc_mode, doc_pols, doc_roles = doc_auth
    mismatches: list[tuple[str, str]] = []
    if doc_mode == "authorize":
        if code_mode != "authorize":
            return [("expected_authorize", code_mode)]
        for pol in doc_pols:
            if pol not in code_policies:
                mismatches.append(("missing_policy", pol))
        for role in doc_roles:
            if role not in code_roles:
                mismatches.append(("missing_role", role))
    elif doc_mode == "allow_anonymous" and code_mode == "authorize":
        mismatches.append(("expected_anonymous", code_mode))
    return mismatches


def verify_websocket_contract(
    doc: SpecDocument,
    spec_file: Path | list[Path],
    report: ValidationReport,
    *,
    parse_doc_auth: Callable[[str, str], tuple[str, tuple[str, ...], tuple[str, ...]] | None] | None = None,
) -> None:
    """Verify bidirectional parity for SignalR hubs (with opt-in auth checks), NestJS @SubscribeMessage, and Socket.IO/WS events."""
    source_files = collect_protocol_source_files(spec_file, _WS_EXTS)
    if not source_files:
        return

    defined_events: list[str] = []
    hub_method_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}

    for path in source_files:
        suffix = path.suffix.lower()
        try:
            raw_text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if suffix == ".cs":
            for mname, eff_auth in _extract_signalr_hub_methods_ast(raw_text):
                defined_events.append(mname)
                hub_method_auth[mname] = eff_auth
        else:
            if suffix == ".py":
                from eidos.core.index.ast_preprocess import blank_comments_outside_strings

                text = blank_comments_outside_strings(raw_text, suffix)
            else:
                text = _strip_c_comments(raw_text)
            for m_ns in _NEST_SUB_MSG_RE.finditer(text):
                defined_events.append(m_ns.group(1).strip())
            for m_io in _SOCKET_IO_EVENT_RE.finditer(text):
                ev = m_io.group(1).strip()
                if ev and ev.lower() not in _WS_LIFECYCLE_EVENTS:
                    defined_events.append(ev)

    defined_events = list(dict.fromkeys(defined_events))
    if not defined_events:
        return

    target_label = format_spec_target_label(spec_file)
    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        target_label,
        body,
        defined_events,
        entity_label="WebSocket event/method",
        table_header_re=r"\b(?:event|hub|message|method)\b",
        backtick_prefixes=("event", "hub", "message"),
        report=report,
    )

    # Opt-in contradiction-only authorization parity for SignalR Hub methods
    if hub_method_auth and parse_doc_auth is not None:
        _ws_header_col_re = re.compile(
            r"^(?:hub\s+)?(?:method|event|hub|message|operation|endpoint|action|name)s?$",
            re.IGNORECASE,
        )

        def _has_hub_method(cells: list[str], line: str) -> bool:
            if any(_ws_header_col_re.fullmatch(c.strip()) for c in cells) and not any(
                f"`{m}`" in line for m in hub_method_auth
            ):
                return False
            return any(re.search(rf"(?<![A-Za-z0-9_]){re.escape(m)}(?![A-Za-z0-9_])", line) for m in hub_method_auth)

        for sec_chunk in iter_contract_interface_sections(body):
            for raw_line, _cells, auth_cell in iter_section_lines_with_auth_column(sec_chunk, _has_hub_method):
                auth_exp = parse_doc_auth(raw_line, auth_cell)
                if auth_exp is None:
                    continue
                for mname, (code_mode, code_pols, code_roles) in hub_method_auth.items():
                    if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(mname)}(?![A-Za-z0-9_])", raw_line):
                        continue
                    for kind, val in find_auth_contradictions(auth_exp, code_mode, code_pols, code_roles):
                        if kind == "expected_authorize":
                            detail = "[AllowAnonymous]" if val == "allow_anonymous" else f"effective auth '{val}'"
                            report.broken_references.append(
                                f"Contract auth drift in {doc.file_path.name}: SignalR hub method '{mname}' documents authorization "
                                f"but code marks it {detail} in '{target_label}'"
                            )
                        elif kind == "expected_anonymous":
                            report.broken_references.append(
                                f"Contract auth drift in {doc.file_path.name}: SignalR hub method '{mname}' documents anonymous access "
                                f"but code requires [Authorize] in '{target_label}'"
                            )
                        elif kind == "missing_policy":
                            report.broken_references.append(
                                f"Contract auth drift in {doc.file_path.name}: SignalR hub method '{mname}' documents policy '{val}' "
                                f"not present on [Authorize] in '{target_label}'"
                            )
                        elif kind == "missing_role":
                            report.broken_references.append(
                                f"Contract auth drift in {doc.file_path.name}: SignalR hub method '{mname}' documents role '{val}' "
                                f"not present on [Authorize] in '{target_label}'"
                            )


def _split_top_level_args(args_s: str) -> list[str]:
    """Split a Python argument list at depth 0 outside string literals."""
    parts: list[str] = []
    start = 0
    i = 0
    n = len(args_s)
    depth = 0
    while i < n:
        if args_s.startswith('"""', i) or args_s.startswith("'''", i):
            tq = args_s[i : i + 3]
            i += 3
            while i < n:
                if args_s[i] == "\\" and i + 1 < n:
                    i += 2
                elif args_s.startswith(tq, i):
                    i += 3
                    break
                else:
                    i += 1
            continue
        ch = args_s[i]
        if ch in ('"', "'"):
            q = ch
            i += 1
            while i < n:
                if args_s[i] == "\\" and i + 1 < n:
                    i += 2
                elif args_s[i] == q:
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(args_s[start:i])
            start = i + 1
        i += 1
    if start < n:
        parts.append(args_s[start:])
    return parts


def _extract_decorator_explicit_name(args_s: str, *, allow_uri: bool, token_re: str) -> str | None:
    """Extract top-level ``name=`` (or ``uri=``) keyword arg, falling back only to a leading positional string arg."""
    if not args_s or not args_s.strip():
        return None
    allowed_kw = ("name", "uri") if allow_uri else ("name",)
    token_full_re = re.compile(rf"^(?:{token_re})$")
    try:
        expr = ast.parse(f"f({args_s})", mode="eval").body
    except SyntaxError:
        expr = None
    if isinstance(expr, ast.Call):
        for kw in expr.keywords:
            if (
                kw.arg in allowed_kw
                and isinstance(kw.value, ast.Constant)
                and isinstance(kw.value.value, str)
                and token_full_re.fullmatch(kw.value.value)
            ):
                return kw.value.value
        if (
            expr.args
            and isinstance(expr.args[0], ast.Constant)
            and isinstance(expr.args[0].value, str)
            and token_full_re.fullmatch(expr.args[0].value)
        ):
            return expr.args[0].value
        return None

    # Safe depth-0 fallback when args_s is syntactically incomplete
    top_args = [p.strip() for p in _split_top_level_args(args_s) if p.strip()]
    kw_names = "|".join(allowed_kw)
    for item in top_args:
        m_kw = re.fullmatch(rf"(?:{kw_names})\s*=\s*([\"'])({token_re})\1", item)
        if m_kw:
            return m_kw.group(2)
    if top_args:
        m_pos = re.fullmatch(rf"([\"'])({token_re})\1", top_args[0])
        if m_pos:
            return m_pos.group(2)
    return None


def _skip_py_balanced_parens(text: str, open_idx: int) -> tuple[str, int]:
    """Extract balanced ``(...)`` content starting at ``open_idx``, returning ``(inner_text, end_idx_after_close)``."""
    n = len(text)
    if open_idx >= n or text[open_idx] != "(":
        return "", open_idx
    depth = 1
    i = open_idx + 1
    in_q: str | None = None
    triple_q: str | None = None
    while i < n and depth > 0:
        if triple_q is not None:
            if text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text.startswith(triple_q, i):
                triple_q = None
                i += 3
                continue
            i += 1
            continue
        if in_q is not None:
            if text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == in_q:
                in_q = None
            i += 1
            continue
        if text.startswith('"""', i) or text.startswith("'''", i):
            triple_q = text[i : i + 3]
            i += 3
            continue
        ch = text[i]
        if ch == "#":
            nl = text.find("\n", i + 1)
            i = n if nl == -1 else nl + 1
            continue
        if ch in ('"', "'"):
            in_q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return "", n


def _scan_registered_handler_symbols(
    suffix: str,
    text: str,
    *,
    py_decorators: str,
    py_registrations: str,
    js_registrations: str,
    allow_uri: bool,
    token_re: str,
) -> list[tuple[str, str]]:
    """Scan Python decorator/registration calls or JS/TS ``.tool``/``.registerTool`` calls returning ``(verb, symbol)``."""
    found: list[tuple[str, str]] = []
    if suffix == ".py":
        n = len(text)
        def_line_re = re.compile(r"^[ \t]*(?:async[ \t]+)?def[ \t]+([A-Za-z_][A-Za-z0-9_]*)\b")
        for m_dec in re.finditer(rf"^[ \t]*@[A-Za-z_][A-Za-z0-9_.]*\.({py_decorators})\b", text, re.MULTILINE):
            kind = m_dec.group(1)
            pos = m_dec.end()
            while pos < n and text[pos] in " \t":
                pos += 1
            args_s = ""
            if pos < n and text[pos] == "(":
                args_s, pos = _skip_py_balanced_parens(text, pos)
            # Advance to end of decorator line
            nl_pos = text.find("\n", pos)
            if nl_pos == -1:
                continue
            tail = text[pos:nl_pos].strip()
            if tail and not tail.startswith("#"):
                continue
            pos = nl_pos + 1
            # Walk subsequent blank/comment lines and stacked @decorators until def / async def
            while pos < n:
                line_end = text.find("\n", pos)
                if line_end == -1:
                    line_end = n
                line = text[pos:line_end].rstrip("\r")
                stripped = line.lstrip(" \t")
                if not stripped or stripped.startswith("#"):
                    pos = line_end + 1
                    continue
                if stripped.startswith("@"):
                    at_idx = pos + (len(line) - len(stripped))
                    # Advance past any multiline (...) arguments on the stacked decorator
                    scan = at_idx + 1
                    while scan < line_end and text[scan] not in "(#\r\n":
                        scan += 1
                    if scan < line_end and text[scan] == "(":
                        _, after_p = _skip_py_balanced_parens(text, scan)
                        next_nl = text.find("\n", after_p)
                        pos = (next_nl + 1) if next_nl != -1 else n
                    else:
                        pos = line_end + 1
                    continue
                m_def = def_line_re.match(line)
                if m_def:
                    fn_name = m_def.group(1)
                    explicit_sym = _extract_decorator_explicit_name(args_s, allow_uri=allow_uri, token_re=token_re)
                    found.append((kind, explicit_sym if explicit_sym else fn_name))
                break
        for m_reg in re.finditer(rf"\.({py_registrations})\s*\(\s*[\"']({token_re})[\"']", text):
            found.append((m_reg.group(1), m_reg.group(2)))
    else:
        for m_ts in re.finditer(rf"\.({js_registrations})\s*\(\s*[\"']({token_re})[\"']", text):
            found.append((m_ts.group(1), m_ts.group(2)))
    return found


def extract_mcp_symbols_from_text(suffix: str, text: str) -> tuple[list[str], list[str], list[str]]:
    """Extract (tools, resources, prompts) from Python or JS/TS MCP server source code."""
    tools: list[str] = []
    resources: list[str] = []
    prompts: list[str] = []
    for verb, sym in _scan_registered_handler_symbols(
        suffix,
        text,
        py_decorators="tool|resource|prompt",
        py_registrations="add_tool|register_tool|add_resource|register_resource|add_prompt|register_prompt",
        js_registrations="tool|registerTool|resource|registerResource|prompt|registerPrompt",
        allow_uri=True,
        token_re=r"[A-Za-z0-9_./:{}-]+",
    ):
        v_low = verb.lower()
        if "tool" in v_low:
            tools.append(sym)
        elif "resource" in v_low:
            resources.append(sym)
        else:
            prompts.append(sym)
    return tools, resources, prompts


def extract_json_rpc_methods_from_text(suffix: str, text: str) -> list[str]:
    """Extract JSON-RPC / MCP stdio method & tool names from Python or JS/TS handler source code."""
    token_re = r"[A-Za-z0-9_./:-]+"
    methods = [
        sym
        for _verb, sym in _scan_registered_handler_symbols(
            suffix,
            text,
            py_decorators="tool|method|rpc_method",
            py_registrations="register_method|register_tool|add_tool",
            js_registrations="tool|registerTool|method|registerMethod",
            allow_uri=False,
            token_re=token_re,
        )
    ]
    cmp_pat = (
        rf"\bmethod\s*==\s*[\"']({token_re})[\"']|\bcase\s+[\"']({token_re})[\"']\s*:"
        if suffix == ".py"
        else rf"\bmethod\s*===?\s*[\"']({token_re})[\"']|\bcase\s+[\"']({token_re})[\"']\s*:"
    )
    for m_cmp in re.finditer(cmp_pat, text):
        methods.append(m_cmp.group(1) or m_cmp.group(2))
    return methods


def verify_mcp_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify transport-agnostic MCP contracts across JSON/YAML manifests and Python/TypeScript servers (tools, resources, prompts)."""
    source_files = collect_protocol_source_files(spec_file, _MCP_EXTS)
    if not source_files:
        return

    is_multi_target = (isinstance(spec_file, Path) and spec_file.is_dir()) or (
        isinstance(spec_file, list) and (len(spec_file) > 1 or any(p.is_dir() for p in spec_file))
    )
    all_symbols: list[str] = []
    for path in source_files:
        suffix = path.suffix.lower()
        if suffix in (".json", ".yaml", ".yml"):
            if is_multi_target:
                from eidos.core.spec.parser import YamlError, safe_load_yaml

                try:
                    raw_txt = path.read_text(encoding="utf-8")
                    if suffix == ".json":
                        import orjson

                        parsed = orjson.loads(raw_txt)
                    else:
                        parsed = safe_load_yaml(raw_txt)
                except (OSError, ValueError, TypeError, YamlError):
                    continue
                if not isinstance(parsed, dict) or not any(k in parsed for k in ("tools", "resources", "prompts")):
                    continue
                data = parsed
            else:
                data = load_contract_mapping_file(doc, path, "MCP", report)
                if data is None:
                    return
            for section, name_keys in (
                ("tools", ("name",)),
                ("resources", ("uri", "name")),
                ("prompts", ("name",)),
            ):
                entries = data.get(section)
                if isinstance(entries, list):
                    for entry in entries:
                        if isinstance(entry, dict):
                            for nk in name_keys:
                                val = entry.get(nk)
                                if isinstance(val, str) and val.strip():
                                    all_symbols.append(val.strip())
                                    break
        else:
            try:
                from eidos.core.index.ast_preprocess import blank_comments_outside_strings

                text = blank_comments_outside_strings(
                    path.read_text(encoding="utf-8", errors="replace"),
                    suffix,
                )
            except OSError:
                continue
            tools, resources, prompts = extract_mcp_symbols_from_text(suffix, text)
            all_symbols.extend([*tools, *resources, *prompts])

    all_symbols = list(dict.fromkeys(all_symbols))
    if not all_symbols:
        return

    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        all_symbols,
        entity_label="MCP capability",
        table_header_re=r"\b(?:tool|resource|prompt|method|capability)\b",
        backtick_prefixes=("tool", "resource", "prompt"),
        token_pattern=r"[A-Za-z0-9_./:{}-]+",
        report=report,
    )


def _scan_rust_balanced_delim(text: str, open_idx: int, open_ch: str, close_ch: str) -> tuple[str, int]:
    """Extract balanced ``open_ch...close_ch`` content in Rust source, skipping raw/quoted strings and char literals."""
    n = len(text)
    if open_idx < 0 or open_idx >= n or text[open_idx] != open_ch:
        return "", open_idx
    depth = 1
    i = open_idx + 1
    while i < n and depth > 0:
        rs_end = _skip_rust_raw_string(text, i)
        if rs_end != -1:
            i = rs_end
            continue
        ch = text[i]
        if ch == '"':
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            continue
        if ch == "'":
            m_ch = re.match(r"^'(?:\\(?:'|[^'\r\n]+)|[^'\\\r\n])'", text[i:])
            if m_ch:
                i += m_ch.end()
                continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[open_idx + 1 : i], i + 1
        i += 1
    return "", n


def _skip_rust_ws_and_attrs(text: str, pos: int) -> int:
    """Advance ``pos`` past Rust whitespace and any stacked outer ``#[...]`` attributes."""
    n = len(text)
    while pos < n:
        while pos < n and text[pos].isspace():
            pos += 1
        if pos + 1 < n and text[pos] == "#" and text[pos + 1] == "[":
            _, next_pos = _scan_rust_balanced_delim(text, pos + 1, "[", "]")
            if next_pos <= pos + 1:
                break
            pos = next_pos
            continue
        break
    return pos


def _iter_rust_clap_subcommand_enum_bodies(text: str) -> list[str]:
    """Extract enum bodies annotated with ``#[derive(...Subcommand...)]`` allowing intervening ``#[...]`` attributes."""
    bodies: list[str] = []
    n = len(text)
    for m_drv in re.finditer(r"#\s*\[\s*derive\s*\(", text):
        derive_inner, after_paren = _scan_rust_balanced_delim(text, m_drv.end() - 1, "(", ")")
        if not re.search(r"\bSubcommand\b", derive_inner):
            continue
        pos = after_paren
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n or text[pos] != "]":
            continue
        pos = _skip_rust_ws_and_attrs(text, pos + 1)
        m_enum = re.match(r"(?:pub(?:\s*\([^)]*\))?\s+)?enum\s+[A-Za-z_][A-Za-z0-9_]*\s*\{", text[pos:])
        if not m_enum:
            continue
        open_brace = pos + m_enum.end() - 1
        bodies.append(_extract_brace_body(text, open_brace, is_rust=True))
    return bodies


def _extract_rust_clap_arg_flags(text: str) -> list[str]:
    """Extract Clap ``--flag`` names from balanced ``#[arg(...)]`` attributes (supporting ``long = "..."`` and ``)`` in help strings)."""
    flags_out: list[str] = []
    n = len(text)
    for m_arg in re.finditer(r"#\s*\[\s*arg\s*\(", text):
        arg_inner, after_paren = _scan_rust_balanced_delim(text, m_arg.end() - 1, "(", ")")
        pos = after_paren
        while pos < n and text[pos].isspace():
            pos += 1
        if pos >= n or text[pos] != "]":
            continue
        after_attr = pos + 1

        # Split arg_inner into top-level comma-separated options outside Rust strings & nested parens
        items: list[str] = []
        start = 0
        j = 0
        an = len(arg_inner)
        depth = 0
        while j < an:
            rs_end = _skip_rust_raw_string(arg_inner, j)
            if rs_end != -1:
                j = rs_end
                continue
            ch = arg_inner[j]
            if ch == '"':
                j += 1
                while j < an:
                    if arg_inner[j] == "\\" and j + 1 < an:
                        j += 2
                    elif arg_inner[j] == '"':
                        j += 1
                        break
                    else:
                        j += 1
                continue
            if ch == "'":
                m_ch = re.match(r"^'(?:\\(?:'|[^'\r\n]+)|[^'\\\r\n])'", arg_inner[j:])
                if m_ch:
                    j += m_ch.end()
                    continue
            if ch in "([{":
                depth += 1
            elif ch in ")]}" and depth > 0:
                depth -= 1
            elif ch == "," and depth == 0:
                items.append(arg_inner[start:j].strip())
                start = j + 1
            j += 1
        if start < an:
            items.append(arg_inner[start:].strip())

        has_bare_long = False
        explicit_long: str | None = None
        for item in items:
            if item == "long" or re.fullmatch(r"long\s*=\s*true", item):
                has_bare_long = True
            else:
                m_custom = re.fullmatch(
                    r'long\s*=\s*"([A-Za-z0-9_-]+)"'
                    r'|long\s*\(\s*"([A-Za-z0-9_-]+)"\s*\)'
                    r'|long\s*=\s*r(#*)"([A-Za-z0-9_-]+)"\3'
                    r'|long\s*\(\s*r(#*)"([A-Za-z0-9_-]+)"\5\s*\)',
                    item,
                )
                if m_custom:
                    explicit_long = m_custom.group(1) or m_custom.group(2) or m_custom.group(4) or m_custom.group(6)

        if explicit_long:
            flags_out.append(f"--{explicit_long.lstrip('-')}")
        elif has_bare_long:
            field_pos = _skip_rust_ws_and_attrs(text, after_attr)
            m_field = re.match(r"(?:pub(?:\s*\([^)]*\))?\s+)?(?:r#)?([A-Za-z_][A-Za-z0-9_]*)\s*:", text[field_pos:])
            if m_field:
                flags_out.append(f"--{m_field.group(1).replace('_', '-')}")
    return flags_out


def verify_polyglot_cli_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify cli_args contracts across Python directories and Go (cobra), Rust (clap), Node/TS (commander/yargs), and C# (System.CommandLine)."""
    source_files = collect_protocol_source_files(spec_file, _CLI_EXTS)
    if not source_files:
        return

    py_files = [p for p in source_files if p.suffix.lower() == ".py"]
    other_files = [p for p in source_files if p.suffix.lower() != ".py"]

    # Safely delegate Python CLI entrypoints without ever calling read_text on a directory
    if len(py_files) == 1:
        verify_cli_contract_commands(doc, py_files[0], report)
    elif len(py_files) > 1:
        verify_cli_contract_commands_multi(
            doc,
            py_files,
            report,
            target_label=format_spec_target_label(spec_file),
        )

    if not other_files:
        return

    commands: list[str] = []
    flags: list[str] = []

    for path in other_files:
        suffix = path.suffix.lower()
        try:
            is_cs = suffix == ".cs"
            text = _strip_c_comments(
                path.read_text(encoding="utf-8", errors="replace"),
                is_rust=(suffix == ".rs"),
                is_go=(suffix == ".go"),
                is_raw_triple=is_cs,
                allow_multi_quote_raw=is_cs,
            )
        except OSError:
            continue
        if suffix == ".go":
            for m in _COBRA_USE_RE.finditer(text):
                commands.append(m.group(1))
            for m_f in _COBRA_FLAG_RE.finditer(text):
                flags.append(f"--{m_f.group(1)}")
        elif suffix == ".rs":
            for enum_body in _iter_rust_clap_subcommand_enum_bodies(text):
                paren_d = 0
                brace_d = 0
                bracket_d = 0
                at_line_start = True
                eb_i = 0
                eb_n = len(enum_body)
                while eb_i < eb_n:
                    rs_end = _skip_rust_raw_string(enum_body, eb_i)
                    if rs_end != -1:
                        at_line_start = False
                        eb_i = rs_end
                        continue
                    c = enum_body[eb_i]
                    if c in "\r\n":
                        at_line_start = True
                        eb_i += 1
                        continue
                    if at_line_start and c in " \t":
                        eb_i += 1
                        continue
                    if at_line_start and paren_d == 0 and brace_d == 0 and bracket_d == 0 and c != "#":
                        m_var = re.match(r"([A-Z][A-Za-z0-9_]*)\b", enum_body[eb_i:])
                        if m_var:
                            commands.append(_camel_to_kebab(m_var.group(1)))
                    at_line_start = False
                    if c == '"':
                        eb_i += 1
                        while eb_i < eb_n:
                            if enum_body[eb_i] == "\\" and eb_i + 1 < eb_n:
                                eb_i += 2
                            elif enum_body[eb_i] == '"':
                                eb_i += 1
                                break
                            else:
                                eb_i += 1
                        continue
                    if c == "'":
                        m_ch = re.match(r"^'(?:\\(?:'|[^'\r\n]+)|[^'\\\r\n])'", enum_body[eb_i:])
                        if m_ch:
                            eb_i += m_ch.end()
                            continue
                    if c == "(":
                        paren_d += 1
                    elif c == ")" and paren_d > 0:
                        paren_d -= 1
                    elif c == "{":
                        brace_d += 1
                    elif c == "}" and brace_d > 0:
                        brace_d -= 1
                    elif c == "[":
                        bracket_d += 1
                    elif c == "]" and bracket_d > 0:
                        bracket_d -= 1
                    eb_i += 1
            for m_new in _CLAP_CMD_NEW_RE.finditer(text):
                commands.append(m_new.group(1))
            flags.extend(_extract_rust_clap_arg_flags(text))
        elif suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts"):
            for m_cmd in _JS_CLI_CMD_RE.finditer(text):
                commands.append(m_cmd.group(1))
            for m_opt in _JS_CLI_OPT_RE.finditer(text):
                for m_long in re.finditer(r"--([A-Za-z0-9_-]+)", m_opt.group(1)):
                    flags.append(f"--{m_long.group(1)}")
        elif suffix == ".cs":
            for m_cmd in _CS_CLI_CMD_RE.finditer(text):
                commands.append(m_cmd.group(1))
            for m_opt in _CS_CLI_OPT_RE.finditer(text):
                flags.append(m_opt.group(1))

    commands = list(dict.fromkeys(commands))
    flags = list(dict.fromkeys(flags))
    if not commands:
        return

    target_label = format_spec_target_label(spec_file)
    body = strip_asciidoc_comments(doc.body or "")
    allowed = set(commands) | set(flags) | _BUILTIN_CLI_FLAGS
    check_forward_and_reverse_symbols(
        doc,
        target_label,
        body,
        commands,
        allowed_symbols=allowed,
        entity_label="CLI command",
        table_header_re=r"\b(?:command|subcommand)\b",
        backtick_prefixes=("command", "subcommand"),
        report=report,
    )

    # Also verify extracted long flags forward (when documented via CLI flags) and reverse on `--flag` tokens
    for flg in flags:
        if not re.search(rf"(?<![A-Za-z0-9_-]){re.escape(flg)}(?![A-Za-z0-9_-])", body):
            report.broken_references.append(
                f"Contract drift in {doc.file_path.name}: CLI flag '{flg}' defined in '{target_label}' "
                f"is not documented in contract '{doc.doc_id}'"
            )
    if flags:
        flag_set = set(flags) | _BUILTIN_CLI_FLAGS
        seen_bad_flag: set[str] = set()
        for sec_chunk in iter_contract_interface_sections(body):
            for raw_line in sec_chunk.splitlines():
                for m_flg in re.finditer(r"`(--[A-Za-z][A-Za-z0-9_-]*)`", raw_line):
                    clause_before = re.split(r"[.;!?]", raw_line[: m_flg.start()])[-1]
                    if CONTRAST_CUE_RE.search(clause_before):
                        continue
                    cand_flg = m_flg.group(1)
                    if cand_flg not in flag_set and cand_flg not in seen_bad_flag:
                        seen_bad_flag.add(cand_flg)
                        report.broken_references.append(
                            f"Contract drift in {doc.file_path.name}: documented CLI flag '{cand_flg}' in contract '{doc.doc_id}' "
                            f"does not exist in '{target_label}'"
                        )
