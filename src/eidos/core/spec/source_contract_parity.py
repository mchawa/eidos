"""Source-backed contract parity verifiers (code_interface, trpc, websocket, mcp, polyglot cli_args) (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from pathlib import Path

from eidos.core.index.ast_http import _parse_cs_authorize_args
from eidos.core.spec.cli_contract_parity import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.schema_contract_parity import (
    CONTRAST_CUE_RE,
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

_TS_IFACE_RE = re.compile(r"\bexport\s+(?:declare\s+)?(?:interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)")
_CS_IFACE_RE = re.compile(r"\bpublic\s+(?:partial\s+)?interface\s+([A-Za-z_][A-Za-z0-9_]*)")
_GO_IFACE_RE = re.compile(r"\btype\s+([A-Za-z_][A-Za-z0-9_]*)\s+interface\s*\{")
_RS_TRAIT_RE = re.compile(r"\bpub\s+trait\s+([A-Za-z_][A-Za-z0-9_]*)")
_JVM_IFACE_RE = re.compile(r"\b(?:public\s+)?interface\s+([A-Za-z_][A-Za-z0-9_]*)")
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

_CS_SIGNALR_CLASS_RE = re.compile(
    r"((?:\[[^\]]+\]\s*)*)\bpublic\s+(?:partial\s+)?class\s+([A-Za-z_][A-Za-z0-9_]*)\s*:\s*Hub(?:<[^>]+>)?\b"
)
_CS_HUB_METHOD_RE = re.compile(
    r"((?:\[[^\]]+\]\s*)*)\bpublic\s+(?:async\s+)?(?:virtual\s+|override\s+)?[A-Za-z0-9_<>,?\[\].\s]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_CS_SIGNALR_LIFECYCLE = frozenset({"OnConnectedAsync", "OnDisconnectedAsync", "Dispose"})
_NEST_SUB_MSG_RE = re.compile(r"@SubscribeMessage\s*\(\s*[\"']([^\"']+)[\"']\s*\)")
_SOCKET_IO_EVENT_RE = re.compile(r"\b(?:socket|io|ws|client|server)\.(?:on|emit)\s*\(\s*[\"']([^\"']+)[\"']")

_COBRA_USE_RE = re.compile(r'\bUse\s*:\s*"([A-Za-z0-9_:-]+)(?:\s[^"]*)?"')
_COBRA_FLAG_RE = re.compile(r'(?:Persistent)?Flags\(\)\.\w+\(\s*(?:&[^,]+,\s*)?"([A-Za-z0-9_-]+)"')
_CLAP_SUBCMD_ENUM_RE = re.compile(
    r"#\[derive\([^)]*\bSubcommand\b[^)]*\)\]\s*(?:pub\s+)?enum\s+[A-Za-z_][A-Za-z0-9_]*\s*\{",
    re.DOTALL,
)
_CLAP_CMD_NEW_RE = re.compile(r'\bCommand::new\(\s*"([A-Za-z0-9_-]+)"\s*\)')
_CLAP_ARG_LONG_RE = re.compile(r"#\[arg\([^)]*\blong\b[^)]*\)\]\s*(?:pub\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*:")
_JS_CLI_CMD_RE = re.compile(r"""\.command\(\s*["']([A-Za-z0-9_:-]+)(?:\s[^"']*)?["']""")
_JS_CLI_OPT_RE = re.compile(r"""\.(?:option|requiredOption)\(\s*["']([^"']+)["']""")
_CS_CLI_CMD_RE = re.compile(r'\bnew\s+(?:Root)?Command\s*\(\s*"([A-Za-z0-9_:-]+)"')
_CS_CLI_OPT_RE = re.compile(r'\bnew\s+Option(?:<[^>]+>)?\s*\(\s*"(--?[A-Za-z0-9_-]+)"')


def _strip_c_comments(text: str, *, is_rust: bool = False) -> str:
    return strip_c_comments(text, is_rust=is_rust)


def _strip_cs_or_jvm_member_metadata(chunk: str, lang: str) -> str:
    """Strip C# ``[...]`` attributes or Java/Kotlin ``@Annotation(...)`` metadata before method scanning."""
    if lang == "cs":
        out: list[str] = []
        depth = 0
        for ch in chunk:
            if ch == "[":
                depth += 1
            elif ch == "]" and depth > 0:
                depth -= 1
            elif depth == 0:
                out.append(ch)
        return "".join(out)
    if lang == "jvm":
        out_jvm: list[str] = []
        i = 0
        n = len(chunk)
        while i < n:
            if chunk[i] == "@":
                m_ann = re.match(r"^@[A-Za-z_][A-Za-z0-9_.]*", chunk[i:])
                if m_ann:
                    i += m_ann.end()
                    while i < n and chunk[i] in " \t":
                        i += 1
                    if i < n and chunk[i] == "(":
                        pdepth = 0
                        while i < n:
                            if chunk[i] == "(":
                                pdepth += 1
                            elif chunk[i] == ")":
                                pdepth -= 1
                                if pdepth == 0:
                                    i += 1
                                    break
                            i += 1
                    continue
            out_jvm.append(chunk[i])
            i += 1
        return "".join(out_jvm)
    return chunk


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
    """If ``text[idx:]`` starts a Rust raw string (``r"..."`` / ``r#"..."#``), return end index; else -1."""
    n = len(text)
    if text[idx] != "r" or (idx > 0 and (text[idx - 1].isalnum() or text[idx - 1] == "_")):
        return -1
    j = idx + 1
    while j < n and text[j] == "#":
        j += 1
    if j >= n or text[j] != '"':
        return -1
    closing = '"' + ("#" * (j - idx - 1))
    end_r = text.find(closing, j + 1)
    return (end_r + len(closing)) if end_r != -1 else n


def _extract_brace_body(
    text: str,
    open_brace_idx: int,
    *,
    is_rust: bool = False,
    is_go: bool = False,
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


def _extract_interface_methods(body_chunk: str, lang: str) -> list[str]:
    methods: list[str] = []
    if lang == "rust":
        for m in re.finditer(r"\b(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]", body_chunk):
            methods.append(m.group(1))
    elif lang == "go":
        for m in re.finditer(r"^\s*([A-Z][A-Za-z0-9_]*)\s*\(", body_chunk, re.MULTILINE):
            methods.append(m.group(1))
    elif lang == "ts":
        for m in re.finditer(
            r"^\s*(?:readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\??\s*(?:<[^>]*>)?\s*\(", body_chunk, re.MULTILINE
        ):
            if m.group(1) not in _METHOD_STOPWORDS:
                methods.append(m.group(1))
    else:
        cleaned_chunk = _strip_member_metadata_and_bodies(body_chunk, lang)
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\(", cleaned_chunk):
            cand = m.group(1)
            if cand not in _METHOD_STOPWORDS and not cand.startswith("_"):
                methods.append(cand)
    return methods


def _strip_brace_blocks(chunk: str) -> str:
    """Strip balanced ``{ ... }`` method/property bodies outside string literals."""
    out: list[str] = []
    depth = 0
    in_q: str | None = None
    esc = False
    for ch in chunk:
        if esc:
            if depth == 0:
                out.append(ch)
            esc = False
            continue
        if in_q is not None:
            if depth == 0:
                out.append(ch)
            if ch == "\\":
                esc = True
            elif ch == in_q:
                in_q = None
            continue
        if ch in ("'", '"', "`"):
            in_q = ch
            if depth == 0:
                out.append(ch)
            continue
        if ch == "{":
            depth += 1
            continue
        if ch == "}" and depth > 0:
            depth -= 1
            if depth == 0:
                out.append(";")
            continue
        if depth == 0:
            out.append(ch)
    return "".join(out)


def _strip_paren_contents_and_expr_bodies(chunk: str, lang: str) -> str:
    """Collapse balanced ``(...)`` parameter lists to ``()`` and strip C# ``=> ...;`` / JVM ``= ...`` bodies."""
    out: list[str] = []
    n = len(chunk)
    i = 0

    def _consume_string(pos: int) -> int:
        if lang == "cs":
            cs_end = _skip_cs_verbatim_string(chunk, pos)
            if cs_end != -1:
                return cs_end
        q = chunk[pos]
        if q not in ('"', "'"):
            return -1
        pos += 1
        while pos < n:
            c = chunk[pos]
            if c == "\\" and pos + 1 < n:
                pos += 2
            elif c == q:
                return pos + 1
            else:
                pos += 1
        return n

    while i < n:
        str_end = _consume_string(i)
        if str_end != -1:
            out.append(chunk[i:str_end])
            i = str_end
            continue

        ch = chunk[i]
        if ch == "(":
            p_depth = 1
            i += 1
            while i < n and p_depth > 0:
                s_end = _consume_string(i)
                if s_end != -1:
                    i = s_end
                    continue
                if chunk[i] == "(":
                    p_depth += 1
                elif chunk[i] == ")":
                    p_depth -= 1
                i += 1
            out.append("()")
            continue

        if lang == "cs" and ch == "=" and i + 1 < n and chunk[i + 1] == ">":
            i += 2
            p_depth = 0
            while i < n:
                s_end = _consume_string(i)
                if s_end != -1:
                    i = s_end
                    continue
                c = chunk[i]
                if c == "(":
                    p_depth += 1
                elif c == ")" and p_depth > 0:
                    p_depth -= 1
                elif c == ";" and p_depth == 0:
                    out.append(";")
                    i += 1
                    break
                i += 1
            continue

        if (
            lang == "jvm"
            and ch == "="
            and (i == 0 or chunk[i - 1] not in ("=", "!", "<", ">"))
            and (i + 1 >= n or chunk[i + 1] not in ("=", ">"))
        ):
            i += 1
            p_depth = 0
            saw_token = False
            while i < n:
                s_end = _consume_string(i)
                if s_end != -1:
                    saw_token = True
                    i = s_end
                    continue
                c = chunk[i]
                if c == "(":
                    p_depth += 1
                    saw_token = True
                elif c == ")" and p_depth > 0:
                    p_depth -= 1
                elif c == ";" and p_depth == 0:
                    out.append(";")
                    i += 1
                    break
                elif c in ("\n", "\r") and p_depth == 0 and saw_token:
                    out.append(c)
                    i += 1
                    break
                elif not c.isspace():
                    saw_token = True
                i += 1
            continue

        out.append(ch)
        i += 1
    return "".join(out)


def _strip_member_metadata_and_bodies(body_chunk: str, lang: str) -> str:
    return _strip_paren_contents_and_expr_bodies(
        _strip_brace_blocks(_strip_cs_or_jvm_member_metadata(body_chunk, lang)),
        lang,
    )


def _extract_trpc_procedures_from_chunk(chunk: str) -> list[str]:
    """Extract top-level tRPC procedure names from a router object body (handling multiline chains & z.object({...}))."""
    procs: list[str] = []
    n = len(chunk)
    i = 0
    depth = 0
    in_q: str | None = None
    esc = False
    # Split router body into top-level comma-separated key: value entries
    entries: list[str] = []
    start = 0
    while i < n:
        ch = chunk[i]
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
        if ch in ("'", '"', "`"):
            in_q = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            entries.append(chunk[start:i])
            start = i + 1
        i += 1
    if start < n:
        entries.append(chunk[start:])

    for entry in entries:
        m_key = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", entry)
        if not m_key:
            continue
        rhs = entry[m_key.end() :]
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
                procs.append(m_key.group(1))
                break
            j += 1
    return procs


def verify_code_interface_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for polyglot code_interface contracts (TS, C#, Go, Rust, Java/Kotlin)."""
    source_files = collect_protocol_source_files(spec_file, _CODE_IFACE_EXTS)
    if not source_files:
        return

    defined_symbols: list[str] = []
    allowed_symbols: set[str] = set()
    iface_method_pairs: list[tuple[str, str]] = []
    for path in source_files:
        low = path.name.lower()
        try:
            text = _strip_c_comments(
                path.read_text(encoding="utf-8", errors="replace"),
                is_rust=low.endswith(".rs"),
            )
        except OSError:
            continue
        if low.endswith((".ts", ".tsx", ".d.ts", ".mts", ".cts")):
            pattern, lang = _TS_IFACE_RE, "ts"
        elif low.endswith(".cs"):
            pattern, lang = _CS_IFACE_RE, "cs"
        elif low.endswith(".go"):
            pattern, lang = _GO_IFACE_RE, "go"
        elif low.endswith(".rs"):
            pattern, lang = _RS_TRAIT_RE, "rust"
        else:
            pattern, lang = _JVM_IFACE_RE, "jvm"

        for m in pattern.finditer(text):
            iface_name = m.group(1)
            defined_symbols.append(iface_name)
            allowed_symbols.add(iface_name)
            search_start = m.end() - 1 if m.end() > 0 and text[m.end() - 1] == "{" else m.end()
            brace_pos = text.find("{", search_start)
            if brace_pos != -1 and brace_pos - search_start < 120:
                between = text[search_start:brace_pos]
                if ";" in between:
                    continue
                if re.search(
                    r"\n\s*(?:export\b|function\b|class\b|interface\b|type\b|const\b|let\b|var\b|public\b|private\b|protected\b|internal\b|fun\b|val\b)",
                    between,
                ):
                    continue
                if lang == "ts" and "=" in between and not re.fullmatch(r"[^=\n]*=\s*", between):
                    continue
                brace_body = _extract_brace_body(
                    text,
                    brace_pos,
                    is_rust=(lang == "rust"),
                    is_go=(lang == "go"),
                )
                extracted_methods = _extract_interface_methods(brace_body, lang)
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
        i += 1
    return chunks


def verify_trpc_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for TypeScript tRPC router procedures."""
    source_files = collect_protocol_source_files(spec_file, _TRPC_EXTS)
    if not source_files:
        return

    procedures: list[str] = []
    for path in source_files:
        try:
            text = _strip_c_comments(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        router_starts = [m.end() - 1 for m in _TRPC_ROUTER_HINT_RE.finditer(text)]
        file_procs: list[str] = []
        if router_starts:
            for pos in router_starts:
                file_procs.extend(_extract_trpc_procedures_from_chunk(_extract_brace_body(text, pos)))
        if not file_procs:
            for chunk in _extract_trpc_fallback_router_chunks(text):
                file_procs.extend(_extract_trpc_procedures_from_chunk(chunk))
        procedures.extend(file_procs)

    procedures = list(dict.fromkeys(procedures))
    if not procedures:
        return

    body = strip_asciidoc_comments(doc.body or "")
    check_forward_and_reverse_symbols(
        doc,
        format_spec_target_label(spec_file),
        body,
        procedures,
        entity_label="tRPC procedure",
        table_header_re=r"\b(?:procedure|endpoint|query|mutation|subscription)\b",
        backtick_prefixes=("query", "mutation", "subscription", "procedure"),
        report=report,
    )


def _extract_cs_attr_auth(attr_block: str) -> tuple[str | None, tuple[str, ...], tuple[str, ...]]:
    if re.search(r"\[\s*AllowAnonymous\s*\]", attr_block):
        return ("allow_anonymous", (), ())
    auth_matches = list(re.finditer(r"\[\s*Authorize(?:\s*\(([^)]*)\))?\s*\]", attr_block))
    if not auth_matches:
        return (None, (), ())
    policies: list[str] = []
    roles: list[str] = []
    for am in auth_matches:
        args = (am.group(1) or "").strip()
        if args:
            p_list, r_list = _parse_cs_authorize_args(args)
            policies.extend(p_list)
            roles.extend(r_list)
    return ("authorize", tuple(dict.fromkeys(policies)), tuple(dict.fromkeys(roles)))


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
        if suffix == ".py":
            from eidos.core.index.ast_preprocess import blank_comments_outside_strings

            text = blank_comments_outside_strings(raw_text, suffix)
        else:
            text = _strip_c_comments(raw_text)
        if suffix == ".cs":
            for m_cls in _CS_SIGNALR_CLASS_RE.finditer(text):
                cls_auth = _extract_cs_attr_auth(m_cls.group(1) or "")
                brace_pos = text.find("{", m_cls.end())
                if brace_pos == -1:
                    continue
                cls_body = _extract_brace_body(text, brace_pos)
                for m_meth in _CS_HUB_METHOD_RE.finditer(cls_body):
                    mname = m_meth.group(2)
                    if mname in _CS_SIGNALR_LIFECYCLE or mname in _METHOD_STOPWORDS:
                        continue
                    defined_events.append(mname)
                    m_auth = _extract_cs_attr_auth(m_meth.group(1) or "")
                    effective = m_auth if m_auth[0] is not None else cls_auth
                    if effective[0] is not None:
                        hub_method_auth[mname] = (effective[0], effective[1], effective[2])
                    else:
                        hub_method_auth[mname] = ("unannotated", (), ())
        else:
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

        def _has_hub_method(_cells: list[str], line: str) -> bool:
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


def _extract_decorator_explicit_name(args_s: str, *, allow_uri: bool, token_re: str) -> str | None:
    """Extract explicit ``name=`` (or ``uri=``) keyword arg, falling back only to a leading positional string arg."""
    kw_pat = r"\b(?:name|uri)\s*=\s*" if allow_uri else r"\bname\s*=\s*"
    m_kw = re.search(rf"{kw_pat}[\"']({token_re})[\"']", args_s)
    if m_kw:
        return m_kw.group(1)
    m_pos = re.match(rf"^\s*[\"']({token_re})[\"'](?:\s*,|\s*$)", args_s)
    if m_pos:
        return m_pos.group(1)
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
            text = _strip_c_comments(
                path.read_text(encoding="utf-8", errors="replace"),
                is_rust=(suffix == ".rs"),
            )
        except OSError:
            continue
        if suffix == ".go":
            for m in _COBRA_USE_RE.finditer(text):
                commands.append(m.group(1))
            for m_f in _COBRA_FLAG_RE.finditer(text):
                flags.append(f"--{m_f.group(1)}")
        elif suffix == ".rs":
            for m_enum in _CLAP_SUBCMD_ENUM_RE.finditer(text):
                enum_body = _extract_brace_body(text, m_enum.end() - 1, is_rust=True)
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
            for m_arg in _CLAP_ARG_LONG_RE.finditer(text):
                flags.append(f"--{m_arg.group(1).replace('_', '-')}")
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
