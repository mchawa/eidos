"""Source-backed contract parity facade (code_interface, websocket, and decomposed RPC/CLI re-exports)."""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import parse_sg_root
from eidos.core.spec.contracts.schema import (
    _match_rust_raw_string_end,
    _match_triple_or_raw_quote_end,
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    format_spec_target_label,
    iter_contract_interface_sections,
    iter_section_lines_with_auth_column,
    strip_c_comments,
    strip_markdown_comments,
)
from eidos.core.spec.contracts.source_cli import (
    _extract_rust_clap_arg_flags as _extract_rust_clap_arg_flags,
)
from eidos.core.spec.contracts.source_cli import (
    verify_polyglot_cli_contract as verify_polyglot_cli_contract,
)
from eidos.core.spec.contracts.source_rpc import (
    _check_rpc_source_syntax_if_empty,
    _read_rpc_source_text,
    _report_missing_spec_targets,
    _sg_lang_for_js_ts,
    _sg_parse_rpc_root,
    _ts_call_leaf_name,
    _unquote_js_string_node,
    _unwrap_ts_expr,
)
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_procedures_from_chunk as _extract_trpc_procedures_from_chunk,
)
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_procedures_with_paths as _extract_trpc_procedures_with_paths,
)
from eidos.core.spec.contracts.source_rpc import (
    extract_json_rpc_methods_from_text as extract_json_rpc_methods_from_text,
)
from eidos.core.spec.contracts.source_rpc import (
    extract_mcp_symbols_from_text as extract_mcp_symbols_from_text,
)
from eidos.core.spec.contracts.source_rpc import (
    verify_mcp_contract as verify_mcp_contract,
)
from eidos.core.spec.contracts.source_rpc import (
    verify_trpc_contract as verify_trpc_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport

_CODE_IFACE_EXTS = frozenset({".ts", ".tsx", ".d.ts", ".mts", ".cts", ".cs", ".go", ".rs", ".java", ".kt", ".kts"})
_WS_EXTS = frozenset({".cs", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts", ".py"})
_SUPPORTED_SG_LANGS = frozenset({"typescript", "tsx", "csharp", "go", "rust", "kotlin", "java"})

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

_CS_SIGNALR_LIFECYCLE = frozenset({"OnConnectedAsync", "OnDisconnectedAsync", "Dispose"})
_CS_PREPROC_ATTR_KINDS = frozenset(
    {"preproc_if_in_attribute_list", "preproc_elif_in_attribute_list", "preproc_else_in_attribute_list"}
)
_WS_RECEIVER_NAMES = frozenset({"socket", "io", "ws", "client", "server"})
_WS_EVENT_METHODS = frozenset({"on", "emit"})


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


def _sg_parse_root(raw_text: str, lang: str):
    """Parse ``raw_text`` via ``parse_sg_root`` after verifying ``lang`` against the supported allowlist."""
    if not raw_text or lang not in _SUPPORTED_SG_LANGS:
        return None
    try:
        return parse_sg_root(raw_text, lang).root()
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
        from eidos.core.index.ast.preprocess import is_rust_test_or_private_mod_item

        root = _sg_parse_root(raw_text, "rust")
        if root is None:
            return entries
        for decl in root.find_all(kind="trait_item"):
            if is_rust_test_or_private_mod_item(decl):
                continue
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


def _code_iface_sg_lang(path: Path) -> str:
    low = path.name.lower()
    if low.endswith(".tsx"):
        return "tsx"
    if low.endswith((".ts", ".d.ts", ".mts", ".cts")):
        return "typescript"
    if low.endswith(".cs"):
        return "csharp"
    if low.endswith(".go"):
        return "go"
    if low.endswith(".rs"):
        return "rust"
    if low.endswith((".kt", ".kts")):
        return "kotlin"
    return "java"


def verify_code_interface_contract(doc: SpecDocument, spec_file: Path | list[Path], report: ValidationReport) -> None:
    """Verify bidirectional parity for polyglot code_interface contracts (TS, C#, Go, Rust, Java/Kotlin) via ``SgRoot``."""
    _report_missing_spec_targets(doc, spec_file, "code interface", report)
    source_files = collect_protocol_source_files(spec_file, _CODE_IFACE_EXTS)
    if not source_files:
        return

    defined_symbols: list[str] = []
    allowed_symbols: set[str] = set()
    iface_method_pairs: list[tuple[str, str]] = []
    for path in source_files:
        raw_text = _read_rpc_source_text(doc, path, "code interface", report)
        if raw_text is None:
            continue
        extracted = _extract_code_interface_symbols_ast(path, raw_text)
        if not extracted:
            root = _sg_parse_root(raw_text, _code_iface_sg_lang(path))
            if root is not None and root.find(kind="ERROR") is not None:
                report.broken_references.append(
                    f"Invalid code interface specification_file in {doc.file_path.name}: '{path.name}' contains syntax errors and yielded no interfaces"
                )
        for iface_name, extracted_methods in extracted:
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

    body = strip_markdown_comments(doc.body or "")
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
            cur = cur.field("name") or next((c for c in reversed(cur.children()) if c.is_named()), None)
            continue
        if k == "primary_constructor_base_type":
            cur = cur.field("type") or next((c for c in cur.children() if c.is_named()), None)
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
                named = [
                    c
                    for c in arg.children()
                    if c.is_named() and c.kind() not in ("comment", "line_comment", "block_comment")
                ]
                has_eq = any(not c.is_named() and c.text() in ("=", ":") for c in arg.children())
                if has_eq and len(named) >= 2:
                    kname = named[0].text().strip().lower()
                    lit = _unquote_cs_literal(named[-1].text())
                    if lit is None:
                        continue
                    if kname == "policy" and lit.strip():
                        policies.append(lit.strip())
                    elif kname == "roles":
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
            if "public" not in m_mods or "static" in m_mods:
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


def _first_named_arg(call_node: Any) -> Any | None:
    """Return the first named non-comment argument node of an ``ast-grep`` call expression, or ``None``."""
    args_node = call_node.field("arguments")
    if args_node is None:
        return None
    return next(
        (
            ch
            for ch in args_node.children()
            if ch.is_named() and ch.kind() not in ("comment", "line_comment", "block_comment")
        ),
        None,
    )


def _sg_receiver_leaf(obj: Any, attr_kind: str, attr_field: str) -> str:
    """Return the leaf identifier name of an ``identifier`` or member/attribute expression node."""
    if obj is None:
        return ""
    if obj.kind() == "identifier":
        return obj.text().strip()
    if obj.kind() == attr_kind:
        prop = obj.field(attr_field)
        return prop.text().strip() if prop is not None else ""
    return ""


def _extract_js_ts_websocket_events_ast(raw_text: str, suffix: str) -> list[str]:
    """Extract NestJS ``@SubscribeMessage`` and Socket.IO/WS ``on``/``emit`` events via Tree-sitter ``SgRoot``."""
    root = _sg_parse_rpc_root(raw_text, _sg_lang_for_js_ts(suffix))
    if root is None:
        return []
    events: list[str] = []

    for dec in root.find_all(kind="decorator"):
        call = next((ch for ch in dec.children() if ch.kind() == "call_expression"), None)
        if call is None or _ts_call_leaf_name(call) != "SubscribeMessage":
            continue
        arg0 = _unwrap_ts_expr(_first_named_arg(call))
        ev = _unquote_js_string_node(arg0)
        if ev is not None and ev.strip():
            events.append(ev.strip())

    for call in root.find_all(kind="call_expression"):
        fn = _unwrap_ts_expr(call.field("function"))
        if fn is None or fn.kind() != "member_expression":
            continue
        prop = fn.field("property")
        if prop is None or prop.text().strip() not in _WS_EVENT_METHODS:
            continue
        recv = _sg_receiver_leaf(_unwrap_ts_expr(fn.field("object")), "member_expression", "property")
        if recv not in _WS_RECEIVER_NAMES:
            continue
        arg0 = _unwrap_ts_expr(_first_named_arg(call))
        ev = _unquote_js_string_node(arg0)
        if ev is not None:
            cleaned = ev.strip()
            if cleaned and cleaned.lower() not in _WS_LIFECYCLE_EVENTS:
                events.append(cleaned)

    return events


def _extract_python_websocket_events_ast(raw_text: str) -> list[str]:
    """Extract Python Socket.IO/WS ``on``/``emit`` events via stdlib ``ast`` with ``SgRoot`` error-recovery fallback."""
    try:
        tree = ast.parse(raw_text)
    except (SyntaxError, ValueError):
        tree = None

    if tree is not None:
        matches: list[tuple[int, int, str]] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not isinstance(fn, ast.Attribute) or fn.attr not in _WS_EVENT_METHODS:
                continue
            recv = fn.value
            recv_name = (
                recv.id if isinstance(recv, ast.Name) else (recv.attr if isinstance(recv, ast.Attribute) else "")
            )
            if recv_name not in _WS_RECEIVER_NAMES:
                continue
            if not node.args or not isinstance(node.args[0], ast.Constant) or not isinstance(node.args[0].value, str):
                continue
            ev = node.args[0].value.strip()
            if ev and ev.lower() not in _WS_LIFECYCLE_EVENTS:
                matches.append((getattr(node, "lineno", 0), getattr(node, "col_offset", 0), ev))
        matches.sort(key=lambda item: (item[0], item[1]))
        return [ev for _ln, _col, ev in matches]

    root = _sg_parse_rpc_root(raw_text, "python")
    if root is None:
        return []
    events: list[str] = []
    for call in root.find_all(kind="call"):
        fn = call.field("function")
        if fn is None or fn.kind() != "attribute":
            continue
        attr = fn.field("attribute")
        if attr is None or attr.text().strip() not in _WS_EVENT_METHODS:
            continue
        if _sg_receiver_leaf(fn.field("object"), "attribute", "attribute") not in _WS_RECEIVER_NAMES:
            continue
        arg0 = _first_named_arg(call)
        if arg0 is None or arg0.kind() != "string" or any(ch.kind() == "interpolation" for ch in arg0.children()):
            continue
        try:
            val = ast.literal_eval(arg0.text().strip())
        except (SyntaxError, ValueError):
            continue
        if isinstance(val, str):
            ev = val.strip()
            if ev and ev.lower() not in _WS_LIFECYCLE_EVENTS:
                events.append(ev)
    return events


def verify_websocket_contract(
    doc: SpecDocument,
    spec_file: Path | list[Path],
    report: ValidationReport,
    *,
    parse_doc_auth: Callable[[str, str], tuple[str, tuple[str, ...], tuple[str, ...]] | None] | None = None,
) -> None:
    """Verify bidirectional parity for SignalR hubs (with opt-in auth checks), NestJS @SubscribeMessage, and Socket.IO/WS events."""
    _report_missing_spec_targets(doc, spec_file, "WebSocket", report)
    source_files = collect_protocol_source_files(spec_file, _WS_EXTS)
    if not source_files:
        return

    defined_events: list[str] = []
    hub_method_auth: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {}

    for path in source_files:
        suffix = path.suffix.lower()
        raw_text = _read_rpc_source_text(doc, path, "WebSocket", report)
        if raw_text is None:
            continue
        if suffix == ".cs":
            hub_methods = _extract_signalr_hub_methods_ast(raw_text)
            if not hub_methods:
                root = _sg_parse_root(raw_text, "csharp")
                if root is not None and root.find(kind="ERROR") is not None:
                    report.broken_references.append(
                        f"Invalid WebSocket specification_file in {doc.file_path.name}: '{path.name}' contains syntax errors and yielded no events"
                    )
            for mname, eff_auth in hub_methods:
                defined_events.append(mname)
                hub_method_auth[mname] = eff_auth
        elif suffix == ".py":
            py_events = _extract_python_websocket_events_ast(raw_text)
            if not py_events:
                _check_rpc_source_syntax_if_empty(doc, path, suffix, raw_text, "WebSocket", report)
            defined_events.extend(py_events)
        else:
            js_events = _extract_js_ts_websocket_events_ast(raw_text, suffix)
            if not js_events:
                _check_rpc_source_syntax_if_empty(doc, path, suffix, raw_text, "WebSocket", report)
            defined_events.extend(js_events)

    defined_events = list(dict.fromkeys(defined_events))
    if not defined_events:
        return

    target_label = format_spec_target_label(spec_file)
    body = strip_markdown_comments(doc.body or "")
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

        from eidos.core.spec.contracts.schema import CONTRAST_CUE_RE, split_markdown_table_cells

        def _strip_ws_row_contrast(row_text: str) -> str:
            if "|" in row_text:
                parts = split_markdown_table_cells(row_text)
                if parts:
                    cleaned: list[str] = []
                    for part in parts:
                        m_c = CONTRAST_CUE_RE.search(part)
                        cleaned.append(part[: m_c.start()] if m_c else part)
                    return " | ".join(cleaned)
            m_c = CONTRAST_CUE_RE.search(row_text)
            return row_text[: m_c.start()] if m_c else row_text

        for sec_chunk in iter_contract_interface_sections(body):
            for raw_line, _cells, auth_cell in iter_section_lines_with_auth_column(sec_chunk, _has_hub_method):
                m_ac = CONTRAST_CUE_RE.search(auth_cell) if auth_cell else None
                clean_auth_cell = auth_cell[: m_ac.start()].strip() if (m_ac and m_ac.start() > 0) else auth_cell
                auth_exp = parse_doc_auth(_strip_ws_row_contrast(raw_line.strip()), clean_auth_cell)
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
