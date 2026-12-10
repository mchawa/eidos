"""Source-backed contract parity verifiers (code_interface, trpc, websocket, mcp, polyglot cli_args) (CMP-CONTRACT-PARITY-VALIDATOR)."""

from __future__ import annotations

import ast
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

_TS_IFACE_RE = re.compile(r"\bexport\s+(?:declare\s+)?(?:interface|type)\s+([A-Za-z_][A-Za-z0-9_]*)")
_CS_IFACE_RE = re.compile(r"\bpublic\s+(?:partial\s+)?interface\s+([A-Za-z_][A-Za-z0-9_]*)")
_GO_IFACE_RE = re.compile(r"\btype\s+([A-Z][A-Za-z0-9_]*)(?:\s*\[(?:[^\[\]]|\[[^\[\]]*\])+\])?\s+interface\s*\{")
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
    r"((?:\[[^\]]+\]\s*)*)\bpublic\s+(?:(?:sealed|partial)\s+)*class\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s*\([^)]*\))?\s*:\s*(?:[A-Za-z_][A-Za-z0-9_.]*\.)?Hub(?:<[^>]+>)?\b"
)
_CS_TYPE_DECL_KW_RE = re.compile(r"\b(?:record|class|struct|interface|enum|delegate)\b")
_CS_HUB_METHOD_RE = re.compile(
    r"((?:\[[^\]]+\]\s*)*)\bpublic\s+"
    r"(?!(?:(?:sealed|partial|readonly|abstract|static|ref|new|unsafe|file)\s+)*(?:record|class|struct|interface|enum|delegate)\b)"
    r"(?:async\s+)?(?:virtual\s+|override\s+)?[A-Za-z0-9_<>,?\[\].\s]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_CS_SIGNALR_LIFECYCLE = frozenset({"OnConnectedAsync", "OnDisconnectedAsync", "Dispose"})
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
    if lang in ("jvm", "java", "kotlin"):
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


def _has_open_paren_after_generics(text: str, delim_idx: int) -> bool:
    """Return True if ``text[delim_idx]`` is ``(`` or a balanced ``<...>`` followed by optional whitespace and ``(``."""
    n = len(text)
    if delim_idx >= n:
        return False
    if text[delim_idx] == "(":
        return True
    if text[delim_idx] != "<":
        return False
    after_ang = _advance_balanced_angle_brackets(text, delim_idx)
    if after_ang == -1:
        return False
    while after_ang < n and text[after_ang] in " \t\r\n":
        after_ang += 1
    return after_ang < n and text[after_ang] == "("


_DECL_BOUNDARY_RE = re.compile(
    r"\n\s*(?:export\b|function\b|class\b|interface\b|type\b|const\b|let\b|var\b|public\b|private\b|protected\b|internal\b|fun\b|val\b)"
)
_KOTLIN_DECL_MODIFIERS = frozenset(
    {
        "public",
        "private",
        "protected",
        "internal",
        "expect",
        "actual",
        "final",
        "open",
        "abstract",
        "sealed",
        "const",
        "external",
        "override",
        "lateinit",
        "tailrec",
        "vararg",
        "suspend",
        "inner",
        "inline",
        "value",
        "infix",
        "operator",
    }
)


_JVM_IFACE_MODIFIERS = frozenset(
    {
        "public",
        "private",
        "protected",
        "internal",
        "static",
        "abstract",
        "sealed",
        "non-sealed",
        "strictfp",
        "fun",
        "expect",
        "actual",
        "external",
    }
)
_KOTLIN_MEMBER_START_RE = re.compile(
    r"^(?:"
    r"(?:(?:public|private|protected|internal|expect|actual|final|open|abstract|sealed|const|"
    r"external|override|lateinit|tailrec|vararg|suspend|inner|inline|value|infix|operator|"
    r"enum|data|annotation)\s+)*"
    r"(?:(?:fun|val|var|typealias|interface|class|companion)\b|object\s+[A-Za-z_])"
    r")"
)
_KOTLIN_EXPR_CONT_AFTER_SEMI_RE = re.compile(r"^(?:\?\.|\?:|\.|!!|::|&&|\|\||===|!==|==|!=|<=|>=|[+\-*/%<>])|^else\b")


def _is_non_public_jvm_interface(text: str, match_start: int, lang: str) -> bool:
    """Return True if a Java/Kotlin ``interface`` match is ``private``/``internal``/``protected`` or ``@interface``."""
    before = text[:match_start].rstrip()
    if before.endswith("@"):
        return True
    prev_bound = max(text.rfind(";", 0, match_start), text.rfind("{", 0, match_start), text.rfind("}", 0, match_start))
    prefix = _strip_cs_or_jvm_member_metadata(text[prev_bound + 1 : match_start], lang)
    tokens = re.findall(r"non-sealed|[A-Za-z_][A-Za-z0-9_]*|[^\sA-Za-z0-9_]", prefix)
    for tok in reversed(tokens):
        if tok in ("private", "internal", "protected"):
            return True
        if tok not in _JVM_IFACE_MODIFIERS:
            break
    return False


def _strip_balanced_angle_brackets(text: str) -> str:
    """Remove balanced ``<...>`` generic parameter/argument lists from ``text``."""
    if "<" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "<":
            after = _advance_balanced_angle_brackets(text, i)
            if after != -1:
                i = after
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _find_interface_open_brace(text: str, search_start: int) -> int:
    """Find the opening ``{`` of an interface/type body starting at ``search_start``, skipping balanced ``<...>`` generics."""
    n = len(text)
    i = search_start
    scanned_outside = 0
    while i < n and scanned_outside < 120:
        ch = text[i]
        if ch == "{":
            return i
        if ch == ";":
            return -1
        if ch == "<":
            after = _advance_balanced_angle_brackets(text, i)
            if after != -1:
                i = after
                continue
        i += 1
        scanned_outside += 1
    return -1


def _is_private_interface_method(cleaned_chunk: str, match_start: int, lang: str) -> bool:
    """Return True if the Java/C#/Kotlin interface method at ``match_start`` is declared ``private``."""
    if lang == "kotlin":
        prev_sep = max(cleaned_chunk.rfind(";", 0, match_start), cleaned_chunk.rfind(")", 0, match_start))
        segment = cleaned_chunk[prev_sep + 1 : match_start]
        fun_matches = list(re.finditer(r"\bfun\b", segment))
        if not fun_matches:
            return False
        before_fun = segment[: fun_matches[-1].start()]
        tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*|[^\sA-Za-z0-9_]", before_fun)
        for tok in reversed(tokens):
            if tok == "private":
                return True
            if tok not in _KOTLIN_DECL_MODIFIERS:
                break
        return False

    prev_sep = cleaned_chunk.rfind(";", 0, match_start)
    decl_prefix = cleaned_chunk[prev_sep + 1 : match_start]
    if lang == "cs":
        return bool(re.search(r"(?<!@)\b(?:private|internal|protected)\b", decl_prefix))
    return bool(re.search(r"\bprivate\b", decl_prefix))


def _extract_interface_methods(body_chunk: str, lang: str) -> list[str]:
    methods: list[str] = []
    if lang == "rust":
        for m in re.finditer(r"\b(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]", body_chunk):
            methods.append(m.group(1))
    elif lang == "go":
        for m in re.finditer(r"^\s*([A-Z][A-Za-z0-9_]*)\s*\(", body_chunk, re.MULTILINE):
            methods.append(m.group(1))
    elif lang == "ts":
        for m in re.finditer(r"^\s*(?:readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\??\s*([<(])", body_chunk, re.MULTILINE):
            if m.group(1) not in _METHOD_STOPWORDS and _has_open_paren_after_generics(body_chunk, m.end() - 1):
                methods.append(m.group(1))
    else:
        cleaned_chunk = _strip_member_metadata_and_bodies(body_chunk, lang)
        for m in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*([<(])", cleaned_chunk):
            cand = m.group(1)
            if (
                cand not in _METHOD_STOPWORDS
                and not cand.startswith("_")
                and _has_open_paren_after_generics(cleaned_chunk, m.end() - 1)
                and not _is_private_interface_method(cleaned_chunk, m.start(), lang)
            ):
                methods.append(cand)
    return methods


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
        if chunk[pos] == '"':
            tq_end = _match_triple_or_raw_quote_end(
                chunk,
                pos,
                is_raw_triple=lang in ("cs", "kotlin"),
                allow_multi_quote_raw=(lang == "cs"),
            )
            if tq_end != -1:
                return tq_end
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
            lang in ("jvm", "java", "kotlin")
            and ch == "="
            and (i == 0 or chunk[i - 1] not in ("=", "!", "<", ">"))
            and (i + 1 >= n or chunk[i + 1] not in ("=", ">"))
        ):
            i += 1
            p_depth = 0
            b_depth = 0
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
                elif c == "[":
                    b_depth += 1
                    saw_token = True
                elif c == "]" and b_depth > 0:
                    b_depth -= 1
                elif c == ";" and p_depth == 0 and b_depth == 0:
                    if lang == "kotlin":
                        peek = i + 1
                        while peek < n and chunk[peek] in " \t\r\n":
                            peek += 1
                        if peek < n and _KOTLIN_EXPR_CONT_AFTER_SEMI_RE.match(chunk[peek:]):
                            i += 1
                            continue
                    out.append(";")
                    i += 1
                    break
                elif c in ("\n", "\r") and p_depth == 0 and b_depth == 0 and saw_token:
                    if lang == "kotlin":
                        peek = i + 1
                        while peek < n and chunk[peek] in " \t\r\n":
                            peek += 1
                        if peek >= n or _KOTLIN_MEMBER_START_RE.match(chunk[peek:]):
                            out.append(";")
                            out.append(c)
                            i += 1
                            break
                    else:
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
        _strip_brace_blocks(
            _strip_cs_or_jvm_member_metadata(body_chunk, lang),
            is_raw_triple=lang in ("cs", "kotlin"),
            allow_multi_quote_raw=(lang == "cs"),
        ),
        lang,
    )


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
        is_cs = low.endswith(".cs")
        is_kotlin = low.endswith((".kt", ".kts"))
        is_rust = low.endswith(".rs")
        is_go = low.endswith(".go")
        try:
            text = _strip_c_comments(
                path.read_text(encoding="utf-8", errors="replace"),
                is_rust=is_rust,
                is_go=is_go,
                is_raw_triple=(is_cs or is_kotlin),
                allow_multi_quote_raw=is_cs,
            )
        except OSError:
            continue
        if low.endswith((".ts", ".tsx", ".d.ts", ".mts", ".cts")):
            pattern, lang = _TS_IFACE_RE, "ts"
        elif is_cs:
            pattern, lang = _CS_IFACE_RE, "cs"
        elif is_go:
            pattern, lang = _GO_IFACE_RE, "go"
        elif is_rust:
            pattern, lang = _RS_TRAIT_RE, "rust"
        elif is_kotlin:
            pattern, lang = _JVM_IFACE_RE, "kotlin"
        else:
            pattern, lang = _JVM_IFACE_RE, "java"

        for m in pattern.finditer(text):
            if lang in ("java", "kotlin") and _is_non_public_jvm_interface(text, m.start(), lang):
                continue
            iface_name = m.group(1)
            defined_symbols.append(iface_name)
            allowed_symbols.add(iface_name)
            search_start = m.end() - 1 if m.end() > 0 and text[m.end() - 1] == "{" else m.end()
            brace_pos = _find_interface_open_brace(text, search_start)
            if brace_pos != -1:
                between = text[search_start:brace_pos]
                between_no_generics = _strip_balanced_angle_brackets(between)
                if len(between_no_generics) >= 120:
                    continue
                if ";" in between_no_generics:
                    continue
                if _DECL_BOUNDARY_RE.search(between_no_generics):
                    continue
                if (
                    lang == "ts"
                    and "=" in between_no_generics
                    and not re.fullmatch(r"[^=\n]*=\s*", between_no_generics)
                ):
                    continue
                brace_body = _extract_brace_body(
                    text,
                    brace_pos,
                    is_rust=is_rust,
                    is_go=is_go,
                    is_raw_triple=(is_cs or is_kotlin),
                    allow_multi_quote_raw=is_cs,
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
            is_cs = suffix == ".cs"
            text = _strip_c_comments(raw_text, is_raw_triple=is_cs, allow_multi_quote_raw=is_cs)
        if suffix == ".cs":
            for m_cls in _CS_SIGNALR_CLASS_RE.finditer(text):
                cls_auth = _extract_cs_attr_auth(m_cls.group(1) or "")
                brace_pos = text.find("{", m_cls.end())
                if brace_pos == -1:
                    continue
                cls_body = _extract_brace_body(text, brace_pos, is_raw_triple=True, allow_multi_quote_raw=True)
                hub_top_body = _strip_brace_blocks(cls_body, is_raw_triple=True, allow_multi_quote_raw=True)
                for m_meth in _CS_HUB_METHOD_RE.finditer(hub_top_body):
                    mname = m_meth.group(2)
                    if mname in _CS_SIGNALR_LIFECYCLE or mname in _METHOD_STOPWORDS:
                        continue
                    ret_segment = hub_top_body[m_meth.end(1) : m_meth.start(2)]
                    if _CS_TYPE_DECL_KW_RE.search(ret_segment):
                        continue
                    defined_events.append(mname)
                    m_auth = _extract_cs_attr_auth(m_meth.group(1) or "")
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
