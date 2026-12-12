"""SgNode-native declaration header signatures and polyglot AST extraction helpers (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import ast
import inspect
import re
from typing import Any

from eidos.core.index.ast.lexers import (
    _apply_blank_spans,
    _collect_sg_comment_spans,
    _sg_parse_root_safe,
    parse_sg_root,
)

_KOTLIN_BODY_CHILD_KINDS = frozenset({"class_body", "function_body", "enum_class_body"})
_CSHARP_BODY_CHILD_KINDS = frozenset({"accessor_list", "declaration_list", "block", "arrow_expression_clause"})
_TS_CALLABLE_VAL_KINDS = frozenset({"arrow_function", "function_expression", "function", "generator_function"})
_TS_TYPE_ALIAS_HEAD_RE = re.compile(r"^(?:export\s+)?(?:declare\s+)?type\s+[A-Za-z_$][\w$]*")
_DUNDER_ALL_ASSIGN_RE = re.compile(r"^[ \t]*__all__\s*(?:(?::[^=\n]+)?\+?=\s*|\.(?:extend|append)\s*\()", re.MULTILINE)
_C_CONTROL_KEYWORDS: frozenset[str] = frozenset(
    {"if", "for", "while", "switch", "return", "sizeof", "catch", "else", "do"}
)
_PY_UPPER_CONST_RE = re.compile(r"^[A-Z][A-Z0-9_]+$")
_PY_FINAL_ANN_RE = re.compile(r"^(?:typing\.|typing_extensions\.)?Final(?:\[|$)")
_PY_TYPE_ALIAS_ANN_RE = re.compile(r"^(?:typing\.|typing_extensions\.)?TypeAlias$")


def _compact_header_whitespace(header: str) -> str:
    header = re.sub(r"\s+", " ", header).strip()
    header = re.sub(r"\(\s+", "(", header)
    header = re.sub(r",\s*\)", ")", header)
    return re.sub(r"\s+\)", ")", header)


def _strip_comments_in_slice(text: str, lang: str, *, root_node: Any = None, limit_end: int | None = None) -> str:
    """Strip comments from ``text`` using concrete ``SgNode`` comment children (or ``SgRoot`` spans)."""
    if not text:
        return text
    if root_node is not None:
        end_cap = len(text) if limit_end is None else limit_end
        base_start = root_node.range().start.index
        spans: list[tuple[int, int]] = []

        def _walk(n: Any) -> None:
            rng = n.range()
            rs = rng.start.index - base_start
            re_ = rng.end.index - base_start
            if rs >= end_cap:
                return
            if "comment" in n.kind():
                s_clamped = max(0, rs)
                e_clamped = min(end_cap, re_)
                if s_clamped < e_clamped:
                    spans.append((s_clamped, e_clamped))
                return
            for ch in n.children():
                _walk(ch)

        _walk(root_node)
        if spans:
            return _apply_blank_spans(text, spans)
        return text

    if lang:
        spans = _collect_sg_comment_spans(text, lang)
        if spans:
            return _apply_blank_spans(text, spans)
    return text


def _strip_nested_square_brackets(text: str) -> str:
    """Strip balanced ``[...]`` generic parameter lists (e.g. Go ``Store[[]byte]`` -> ``Store``)."""
    if "[" not in text:
        return text
    out: list[str] = []
    depth = 0
    for ch in text:
        if ch == "[":
            depth += 1
        elif ch == "]" and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _find_sg_decl_body_node(node: Any, lang: str) -> Any | None:
    """Locate the concrete AST body child of ``node`` using ``field('body')`` plus language-specific unnamed body kinds."""
    if node is None:
        return None
    kind = node.kind()
    if kind == "type_alias_declaration":
        return None
    if kind in ("export_statement", "decorated_definition", "ambient_declaration"):
        for ch in node.children():
            if ch.is_named() and ch.kind() not in ("decorator", "comment"):
                sub_body = _find_sg_decl_body_node(ch, lang)
                if sub_body is not None:
                    return sub_body
        return None
    if kind in ("lexical_declaration", "variable_declaration"):
        vdecl = next((c for c in node.children() if c.kind() == "variable_declarator"), None)
        if vdecl is not None:
            return _find_sg_decl_body_node(vdecl, lang)
    if kind == "variable_declarator":
        val = node.field("value")
        while val is not None and val.kind() == "parenthesized_expression":
            val = next((c for c in val.children() if c.is_named()), None)
        if val is not None and val.kind() in _TS_CALLABLE_VAL_KINDS:
            body = val.field("body")
            while body is not None and body.kind() == "arrow_function":
                body = body.field("body")
            return body
        return None

    body = node.field("body")
    if body is not None:
        return body
    if lang == "kotlin":
        return next((c for c in node.children() if c.kind() in _KOTLIN_BODY_CHILD_KINDS), None)
    if lang == "csharp":
        return next((c for c in node.children() if c.kind() in _CSHARP_BODY_CHILD_KINDS), None)
    if lang == "go" and kind == "type_declaration":
        spec = next((c for c in node.children() if c.kind() == "type_spec"), None)
        if spec is not None:
            return _find_sg_decl_body_node(spec, lang)
    if lang == "go" and kind == "type_spec":
        tn = node.field("type")
        if tn is not None and tn.kind() == "struct_type":
            return next((c for c in tn.children() if c.kind() == "field_declaration_list"), None)
        if tn is not None and tn.kind() == "interface_type":
            return next((c for c in tn.children() if not c.is_named() and c.text() == "{"), None)
    if lang == "ruby" and kind in ("method", "singleton_method", "class", "module"):
        return next((c for c in node.children() if not c.is_named() and c.text() in (";", "end")), None)
    if lang in ("c", "cpp") and kind in ("class_specifier", "struct_specifier", "union_specifier"):
        return next((c for c in node.children() if c.kind() == "field_declaration_list"), None)
    return None


def _extract_node_header_signature(
    node: Any,
    *,
    lang: str = "",
    content_lines: list[str] | None = None,
    parse_lines: list[str] | None = None,
    body_node_override: Any = None,
) -> str:
    """Slice declaration header directly from a parsed ``SgNode`` using ``node.field('body')`` / Kotlin unnamed body kinds."""
    if node is None:
        return ""
    rng_obj = node.range()
    body_node = body_node_override if body_node_override is not None else _find_sg_decl_body_node(node, lang)

    raw_header = ""
    if content_lines is not None:
        s_ln = rng_obj.start.line
        s_col = rng_obj.start.column
        if (
            parse_lines is not None
            and parse_lines is not content_lines
            and s_ln < len(content_lines)
            and s_ln < len(parse_lines)
            and s_col > 0
        ):
            p_line = parse_lines[s_ln]
            c_line = content_lines[s_ln]
            scan_col = min(s_col, len(p_line), len(c_line))
            while scan_col > 0 and p_line[scan_col - 1].isspace():
                scan_col -= 1
            if c_line[scan_col:s_col].strip():
                while scan_col < s_col and c_line[scan_col].isspace():
                    scan_col += 1
                s_col = scan_col
        if body_node is not None:
            b_start = body_node.range().start
            b_ln, b_col = b_start.line, b_start.column
            if s_ln == b_ln and s_ln < len(content_lines):
                raw_header = content_lines[s_ln][s_col:b_col]
            elif b_ln > s_ln and s_ln < len(content_lines):
                first = content_lines[s_ln][s_col:]
                mid = content_lines[s_ln + 1 : min(b_ln, s_ln + 60)]
                last = [content_lines[b_ln][:b_col]] if b_ln < len(content_lines) and b_ln <= s_ln + 60 else []
                raw_header = "\n".join([first, *mid, *last])
        if not raw_header:
            e_ln = rng_obj.end.line
            if s_ln == e_ln and s_ln < len(content_lines):
                raw_header = content_lines[s_ln][s_col : rng_obj.end.column]
            else:
                slice_lines = list(content_lines[s_ln : min(e_ln + 1, s_ln + 60)])
                if slice_lines:
                    if e_ln < s_ln + 60 and e_ln < len(content_lines):
                        slice_lines[-1] = slice_lines[-1][: rng_obj.end.column]
                    slice_lines[0] = slice_lines[0][s_col:]
                    raw_header = "\n".join(slice_lines)
                else:
                    raw_header = node.text()
    else:
        node_txt = node.text()
        if body_node is not None:
            rel_body = body_node.range().start.index - rng_obj.start.index
            if 0 <= rel_body <= len(node_txt):
                raw_header = _strip_comments_in_slice(node_txt[:rel_body], lang, root_node=node, limit_end=rel_body)
            else:
                raw_header = _strip_comments_in_slice(node_txt, lang, root_node=node)
        else:
            raw_header = _strip_comments_in_slice(node_txt, lang, root_node=node)

    if (
        content_lines is not None
        and raw_header
        and (("//" in raw_header or "/*" in raw_header) or (lang in ("python", "ruby") and "#" in raw_header))
    ):
        raw_header = _strip_comments_in_slice(raw_header, lang)

    cleaned = raw_header.rstrip()
    if lang == "python" and cleaned.endswith(":"):
        cleaned = cleaned[:-1].rstrip()
    return _compact_header_whitespace(cleaned)


def _infer_header_sg_lang(node_text: str) -> str:
    """Infer an ``SgRoot`` grammar for standalone ``_extract_header_signature(node_text)`` calls without ``lang``."""
    stripped = node_text.lstrip()
    if re.match(r"^(?:@[^\n]+\n\s*)*(?:async\s+)?def\b", stripped):
        return "python"
    if re.match(r"^(?:@[^\n]+\n\s*)*class\b[^:{\n]*:\s*(?:\n|$)", stripped):
        lines = stripped.splitlines()[1:]
        for raw_ln in lines:
            nxt = raw_ln.strip()
            if not nxt:
                continue
            if nxt.startswith(("public ", "private ", "protected ", "virtual ")) or "{" in nxt:
                return "cpp"
            break
        return "python"
    if re.search(r"\bclass\b[^{]*:\s*(?:public|private|protected|virtual)\b", stripped):
        return "cpp"
    if re.match(r"^(?:/\*.*?\*/\s*)*(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const)\s+)?fn\b", stripped, re.DOTALL):
        return "rust"
    if re.match(r"^(?:/\*.*?\*/\s*)*fun\b", stripped, re.DOTALL):
        return "kotlin"
    if re.match(r"^(?:/\*.*?\*/\s*)*func\b", stripped, re.DOTALL):
        return "go"
    return "typescript"


def _extract_header_signature(node_text: str, *, lang: str = "") -> str:
    """Extract normalized declaration header signature (before body block) via ``SgRoot``."""
    if not node_text or not node_text.strip():
        return ""
    eff_lang = lang or _infer_header_sg_lang(node_text[:4096])
    is_ts_type_alias = eff_lang in ("typescript", "tsx") and bool(
        _TS_TYPE_ALIAS_HEAD_RE.match(node_text[:4096].lstrip())
    )

    root = _sg_parse_root_safe(node_text, eff_lang)
    target = (
        next((ch for ch in root.children() if ch.is_named() and "comment" not in ch.kind()), None)
        if root is not None
        else None
    )
    leading_decorators: list[str] = []
    if (
        target is None or target.kind() == "ERROR" or (eff_lang == "csharp" and target.kind() == "global_statement")
    ) and eff_lang in ("csharp", "typescript", "tsx", "javascript", "jsx", "java", "kotlin", "swift"):
        wrapped_root = _sg_parse_root_safe(f"class _C {{\n{node_text}\n}}", eff_lang)
        if wrapped_root is not None and wrapped_root.find(kind="ERROR") is None:
            cls_n = next((ch for ch in wrapped_root.children() if ch.is_named() and "comment" not in ch.kind()), None)
            cls_body = (
                cls_n.field("body")
                or next((c for c in cls_n.children() if c.kind() in ("declaration_list", "class_body")), None)
                if cls_n is not None
                else None
            )
            member = None
            if cls_body is not None:
                for c in cls_body.children():
                    if not c.is_named() or "comment" in c.kind():
                        continue
                    if c.kind() in ("decorator", "attribute_item", "inner_attribute_item"):
                        dec_clean = _compact_header_whitespace(
                            _strip_comments_in_slice(c.text(), eff_lang, root_node=c)
                        )
                        if dec_clean:
                            leading_decorators.append(dec_clean)
                        continue
                    member = c
                    break
            if member is not None:
                target = member

    if target is not None and target.kind() != "ERROR":
        if is_ts_type_alias:
            clean = _strip_comments_in_slice(target.text(), eff_lang, root_node=target)
            return _compact_header_whitespace(clean)
        hdr = _extract_node_header_signature(target, lang=eff_lang)
        if leading_decorators:
            return _compact_header_whitespace(" ".join([*leading_decorators, hdr]))
        return hdr

    # Syntax-incomplete snippet fallback (e.g., partial headers already sliced before body)
    head_slice = node_text[:4096] if len(node_text) > 4096 else node_text
    clean = _strip_comments_in_slice(head_slice, eff_lang)
    if eff_lang == "python":
        first_lines: list[str] = []
        for ln in clean.splitlines():
            st = ln.strip()
            if not st:
                continue
            first_lines.append(st)
            if st.endswith(":"):
                break
        clean = " ".join(first_lines).rstrip()
        if clean.endswith(":"):
            clean = clean[:-1].rstrip()
    return _compact_header_whitespace(clean)


def _strip_leading_decorators_from_signature(sig: str) -> str:
    """Strip leading ``@decorator(...)`` / ``#[attribute]`` / C# ``[Attribute]`` prefixes from a signature string."""
    if not sig or not sig.startswith(("@", "#[", "#![", "[")):
        return sig
    s = sig
    while s:
        if s.startswith(("#[", "#![", "[")):
            is_rust = s.startswith(("#[", "#!["))
            attr_kind = (
                "attribute_item" if s.startswith("#[") else ("inner_attribute_item" if is_rust else "attribute_list")
            )
            probe = f"{s} fn _f() {{}}" if is_rust else f"{s} {{}}"
            root = _sg_parse_root_safe(probe, "rust" if is_rust else "csharp")
            first = root.find(kind=attr_kind) if root is not None else None
            if first is not None and first.range().start.index == 0 and first.find(kind="ERROR") is None:
                s = s[first.range().end.index :].lstrip()
                continue
            # Balanced fallback for raw attribute snippets
            end_idx = _find_balanced_bracket_or_paren(s, "[", "]")
            if end_idx == -1:
                break
            s = s[end_idx + 1 :].lstrip()
            continue
        if s.startswith("@"):
            m = re.match(r"^@[A-Za-z_$][A-Za-z0-9_$.:]*", s)
            if not m:
                break
            rest = s[m.end() :].lstrip()
            if rest.startswith("("):
                end_idx = _find_balanced_bracket_or_paren(rest, "(", ")")
                if end_idx == -1:
                    break
                s = rest[end_idx + 1 :].lstrip()
            elif m.group(0).endswith(":") and rest.startswith("["):
                end_idx = _find_balanced_bracket_or_paren(rest, "[", "]")
                if end_idx == -1:
                    break
                s = rest[end_idx + 1 :].lstrip()
            else:
                s = rest
            continue
        break
    return s


def _find_balanced_bracket_or_paren(text: str, open_ch: str, close_ch: str) -> int:
    """Return index of matching ``close_ch`` balancing ``open_ch`` outside quoted strings, or ``-1``."""
    depth = 0
    in_q: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_q is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_q:
                in_q = None
            i += 1
            continue
        if ch in ('"', "'", "`"):
            in_q = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _strip_nested_angle_brackets(text: str) -> str:
    """Iteratively remove balanced ``<...>`` generic/template argument segments from ``text``."""
    out = text
    while "<" in out:
        stripped = re.sub(r"<[^<>]*>", "", out)
        if stripped == out:
            break
        out = stripped
    return out


def _extract_static_str_collection(node: Any) -> set[str] | None:
    """Extract string literals from a static list/tuple/set AST node, returning None if any element is dynamic."""
    if node is None or node.kind() not in ("list", "tuple", "set"):
        return None
    items: set[str] = set()
    for elt in node.children():
        ek = elt.kind()
        if ek in ("[", "]", "(", ")", "{", "}", ",", "comment"):
            continue
        if ek != "string" or any(c.kind() == "interpolation" for c in elt.children()):
            return None
        sc = "".join(c.text() for c in elt.children() if c.kind() == "string_content")
        items.add(sc)
    return items


def _extract_python_docstring(node: Any) -> str | None:
    """Extract and cleandoc the Python docstring from a class_definition or function_definition SgNode."""
    body = node.field("body")
    if body is None:
        return None
    first_stmt = next((ch for ch in body.children() if ch.kind() not in ("comment", ":", "newline")), None)
    if first_stmt is None:
        return None
    str_node = (
        first_stmt
        if first_stmt.kind() == "string"
        else (
            next((ch for ch in first_stmt.children() if ch.kind() == "string"), None)
            if first_stmt.kind() == "expression_statement"
            else None
        )
    )
    if str_node is None:
        return None
    raw = "".join(c.text() for c in str_node.children() if c.kind() in ("string_content", "escape_sequence"))
    return inspect.cleandoc(raw)


def _extract_python_dunder_all_from_source(content: str, py_root: Any = None) -> set[str] | None:
    """Return explicitly declared ``__all__`` symbol names if defined statically at module top level, else ``None``."""
    if "__all__" not in content or not _DUNDER_ALL_ASSIGN_RE.search(content):
        return None
    if py_root is None:
        py_root = _sg_parse_root_safe(content, "python")
        if py_root is None:
            return None
    names: set[str] = set()
    found = False
    assign_kinds = ("assignment", "augmented_assignment")
    for stmt in py_root.children():
        assigns = [stmt] if stmt.kind() in assign_kinds else [c for c in stmt.children() if c.kind() in assign_kinds]
        for assign in assigns:
            left = assign.field("left")
            if left is not None and left.text().strip() == "__all__":
                static_items = _extract_static_str_collection(assign.field("right"))
                if static_items is None:
                    return None
                found = True
                if assign.kind() == "assignment":
                    names = set(static_items)
                else:
                    names.update(static_items)
        calls = [stmt] if stmt.kind() == "call" else [c for c in stmt.children() if c.kind() == "call"]
        for call in calls:
            fn = call.field("function")
            fn_txt = fn.text().strip() if fn is not None else ""
            if fn_txt in ("__all__.extend", "__all__.append"):
                args_node = call.field("arguments")
                arg_items = [
                    c
                    for c in (args_node.children() if args_node is not None else ())
                    if c.kind() not in ("(", ")", ",", "comment")
                ]
                if len(arg_items) != 1:
                    return None
                if fn_txt == "__all__.extend":
                    ext_items = _extract_static_str_collection(arg_items[0])
                    if ext_items is None:
                        return None
                    found = True
                    names.update(ext_items)
                else:
                    arg0 = arg_items[0]
                    if arg0.kind() != "string" or any(c.kind() == "interpolation" for c in arg0.children()):
                        return None
                    found = True
                    names.add("".join(c.text() for c in arg0.children() if c.kind() == "string_content"))
    return names if found else None


def _extract_c_declarator_name(node: Any) -> str | None:
    """Unwrap a C/C++ ``function_declarator`` and return its (optionally ``::``-qualified) declarator name."""
    fdecl = node.field("declarator")
    while fdecl is not None and fdecl.kind() != "function_declarator":
        fdecl = fdecl.field("declarator") or next(
            (c for c in fdecl.children() if c.kind() == "function_declarator" or c.kind().endswith("_declarator")),
            None,
        )
    if fdecl is None:
        return None
    inner = fdecl.field("declarator")
    while inner is not None and inner.kind() not in (
        "identifier",
        "field_identifier",
        "qualified_identifier",
        "destructor_name",
    ):
        inner = inner.field("declarator") or next(
            (
                c
                for c in inner.children()
                if c.kind() in ("identifier", "field_identifier", "qualified_identifier", "destructor_name")
                or c.kind().endswith("_declarator")
            ),
            None,
        )
    if inner is None:
        return None
    full_txt = inner.text().strip()
    leaf = full_txt.split("::")[-1].strip()
    return full_txt if leaf and leaf not in _C_CONTROL_KEYWORDS else None


def _extract_sg_node_name(node: Any, lang: str = "") -> str | None:
    if lang in ("c", "cpp") and node.kind() in ("function_definition", "declaration", "field_declaration"):
        decl_name = _extract_c_declarator_name(node)
        return decl_name.split("::")[-1].strip() if decl_name else None
    if lang == "csharp" and node.kind() == "indexer_declaration":
        return "this"
    if lang == "csharp" and node.kind() in ("event_field_declaration", "field_declaration"):
        for vdecl in node.find_all(kind="variable_declarator"):
            nf = vdecl.field("name")
            if nf is not None and nf.text().strip():
                return nf.text().strip()
            for ch in vdecl.children():
                if ch.kind() == "identifier" and ch.text().strip():
                    return ch.text().strip()
        return None
    name_field = node.field("name")
    if name_field is not None:
        return name_field.text()
    for child in node.children():
        if child.kind() in ("type_identifier", "simple_identifier", "identifier", "constant", "name"):
            return child.text()
    return None


def classify_python_module_constant_or_type(
    name: str,
    type_annotation: str = "",
    *,
    py_dunder_all: set[str] | None = None,
) -> str | None:
    """Classify a Python module-scope assignment name/annotation as ``'constant'``, ``'type'``, or ``None``."""
    clean = (name or "").strip()
    if not clean or len(clean) < 2:
        return None
    if clean.startswith("__") and clean.endswith("__"):
        return None
    explicit_export = py_dunder_all is not None and clean in py_dunder_all
    if clean.startswith("_") and not explicit_export:
        return None
    ann = (type_annotation or "").strip()
    if len(ann) >= 2 and ann[0] in ("'", '"') and ann[-1] == ann[0]:
        ann = ann[1:-1].strip()
    if ann and _PY_TYPE_ALIAS_ANN_RE.match(ann):
        return "type"
    if ann and _PY_FINAL_ANN_RE.match(ann):
        return "constant"
    if _PY_UPPER_CONST_RE.fullmatch(clean) and any(ch.isalpha() for ch in clean):
        return "constant"
    if explicit_export:
        return "constant"
    return None


def _parse_python_ast(source: str) -> ast.Module:
    """Parse Python source into an AST, normalizing PEP 695/696 type aliases and type parameters on Python >=3.11."""
    root = parse_sg_root(source, "python").root()
    edits: list[tuple[int, int, str]] = []
    for ta in root.find_all(kind="type_alias_statement"):
        left = ta.field("left")
        alias_ident = left.text().split("[", 1)[0].strip() if left is not None else ""
        if alias_ident.isidentifier():
            rng = ta.range()
            s_idx, e_idx = rng.start.index, rng.end.index
            nl_pad = "\n" * source[s_idx:e_idx].count("\n")
            edits.append((s_idx, e_idx, f"{alias_ident} = None{nl_pad}"))
    for tp in root.find_all(kind="type_parameter"):
        parent = tp.parent()
        if parent is not None and parent.kind() in ("class_definition", "function_definition"):
            rng = tp.range()
            s_idx, e_idx = rng.start.index, rng.end.index
            nl_cont = "\\\n" * source[s_idx:e_idx].count("\n")
            edits.append((s_idx, e_idx, nl_cont))
    if edits:
        edits.sort(key=lambda item: item[0], reverse=True)
        parts: list[str] = []
        cursor = len(source)
        for s_idx, e_idx, repl in edits:
            if e_idx <= cursor:
                parts.append(source[e_idx:cursor])
                parts.append(repl)
                cursor = s_idx
        parts.append(source[:cursor])
        source = "".join(reversed(parts))
    return ast.parse(source)


def _is_nested_callable_node(node: Any, lang: str, all_fn_kinds: set[str] | frozenset[str] | tuple[str, ...]) -> bool:
    """Return True if ``node`` is nested inside another callable, field initializer, anonymous class, or nested Python class."""
    anc = node.parent()
    enclosing_py_classes = 0
    saw_ts_object = False
    while anc is not None:
        akind = anc.kind()
        if akind in all_fn_kinds:
            return True
        if lang in ("typescript", "tsx", "javascript", "jsx"):
            if akind in ("public_field_definition", "field_definition", "property_definition", "class_static_block"):
                return True
            if akind == "object":
                saw_ts_object = True
            elif saw_ts_object and akind in ("class_body", "class_declaration", "abstract_class_declaration", "class"):
                return True
        elif (lang == "java" and akind in ("object_creation_expression", "field_declaration")) or (
            lang == "kotlin" and akind in ("object_literal", "property_declaration")
        ):
            return True
        if lang == "python" and akind == "class_definition":
            enclosing_py_classes += 1
        anc = anc.parent()
    return enclosing_py_classes > 1


def _extract_interface_member_summary(iface_node: Any, ck_name: str, lang: str) -> str:
    """Summarize interface/trait member signatures for structural contract diffing via ``SgNode`` header slicing."""
    member_sigs: list[str] = []
    if lang in ("typescript", "tsx") and ck_name == "interface_declaration":
        body = iface_node.field("body") or next(
            (c for c in iface_node.children() if c.kind() in ("interface_body", "object_type")),
            None,
        )
        if body is not None:
            for ch in body.children():
                if ch.kind() in (
                    "method_signature",
                    "property_signature",
                    "call_signature",
                    "construct_signature",
                    "index_signature",
                ):
                    msig = re.sub(r"\s+", " ", ch.text().strip()).rstrip(";,")
                    if msig:
                        member_sigs.append(msig)
    elif lang == "go" and ck_name == "type_spec":
        tnode = iface_node.field("type")
        if tnode is not None and "interface" in tnode.kind():
            for ch in tnode.children():
                if ch.kind() not in ("interface", "{", "}", ";", ",", "comment"):
                    msig = re.sub(r"\s+", " ", ch.text().strip()).rstrip(";")
                    if msig:
                        member_sigs.append(msig)
    elif lang == "rust" and ck_name == "trait_item":
        body = iface_node.field("body") or next(
            (c for c in iface_node.children() if c.kind() == "declaration_list"),
            None,
        )
        if body is not None:
            for ch in body.children():
                ch_k = ch.kind()
                if ch_k == "function_item":
                    msig = _extract_node_header_signature(ch, lang=lang).rstrip(";").strip()
                    if msig:
                        member_sigs.append(msig)
                elif ch_k in ("function_signature_item", "associated_type", "const_item", "type_item"):
                    msig = re.sub(r"\s+", " ", ch.text().strip()).rstrip(";")
                    if msig:
                        member_sigs.append(msig)
    elif lang == "java" and ck_name == "interface_declaration":
        body = iface_node.field("body") or next(
            (c for c in iface_node.children() if c.kind() == "interface_body"),
            None,
        )
        if body is not None:
            for ch in body.children():
                ch_k = ch.kind()
                if ch_k == "method_declaration":
                    msig = _extract_node_header_signature(ch, lang=lang).rstrip(";").strip()
                    if msig:
                        member_sigs.append(msig)
                elif ch_k in ("constant_declaration", "field_declaration"):
                    msig = re.sub(r"\s+", " ", ch.text().strip()).rstrip(";")
                    if msig:
                        member_sigs.append(msig)
    elif lang == "csharp" and ck_name == "interface_declaration":
        body = iface_node.field("body") or next(
            (c for c in iface_node.children() if c.kind() == "declaration_list"),
            None,
        )
        if body is not None:
            for ch in body.children():
                ch_k = ch.kind()
                if ch_k == "method_declaration":
                    msig = _extract_node_header_signature(ch, lang=lang).rstrip(";").strip()
                    if msig:
                        member_sigs.append(msig)
                elif ch_k in (
                    "property_declaration",
                    "indexer_declaration",
                    "event_field_declaration",
                    "event_declaration",
                ):
                    msig = re.sub(r"\s+", " ", ch.text().strip()).rstrip(";")
                    if msig:
                        member_sigs.append(msig)
    return f" {{ {'; '.join(member_sigs)} }}" if member_sigs else ""
