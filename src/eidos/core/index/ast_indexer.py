"""Polyglot AST Symbol Indexer and Structural AI Code Graph Engine (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import importlib
import re
from pathlib import Path
from typing import Any, ClassVar

from ast_grep_py import SgRoot

from eidos.core.index.ast_constants import (
    _compact_variable_signature,
    extract_polyglot_constants_and_types,
)
from eidos.core.index.ast_imports import BaseAstIndexer as BaseAstIndexer
from eidos.core.index.ast_php import extract_php_symbols
from eidos.core.index.ast_preprocess import (
    _C_CONTROL_KEYWORDS,
    AST_LANGUAGE_MAP,
    _blank_cpp_export_macros,
    _evaluate_boundary_export,
    _evaluate_symbol_visibility,
    _extract_c_declarator_name,
    _extract_header_signature,
    _extract_python_docstring,
    _extract_sfc_script_blocks,
    _extract_sg_node_name,
    _extract_ts_exported_names,
    _is_ts_enclosing_object_exported,
    _ts_variable_binding_names,
    _unwrap_js_parens,
)
from eidos.core.index.ast_preprocess import (
    INV_OR_POL_TOKEN_RE as INV_OR_POL_TOKEN_RE,
)
from eidos.core.index.ast_preprocess import (
    INVARIANT_PATTERN as INVARIANT_PATTERN,
)
from eidos.core.index.ast_preprocess import (
    MAX_REFS_PER_FILE as MAX_REFS_PER_FILE,
)
from eidos.core.index.ast_preprocess import (
    POLICY_PATTERN as POLICY_PATTERN,
)
from eidos.core.index.ast_preprocess import (
    CodeSymbol as CodeSymbol,
)
from eidos.core.index.ast_preprocess import (
    SymbolReference as SymbolReference,
)
from eidos.core.index.ast_preprocess import (
    TestFunctionBinding as TestFunctionBinding,
)
from eidos.core.index.ast_preprocess import (
    _extract_python_dunder_all_from_source as _extract_python_dunder_all_from_source,
)
from eidos.core.index.ast_preprocess import (
    _is_component_surface_symbol as _is_component_surface_symbol,
)
from eidos.core.index.ast_preprocess import (
    _is_public_symbol as _is_public_symbol,
)
from eidos.core.index.ast_preprocess import (
    _strip_commented_out_code_blocks as _strip_commented_out_code_blocks,
)
from eidos.core.index.ast_preprocess import (
    _strip_leading_decorators_from_signature as _strip_leading_decorators_from_signature,
)
from eidos.core.index.ast_preprocess import (
    classify_python_module_constant_or_type as classify_python_module_constant_or_type,
)
from eidos.core.index.ast_preprocess import (
    is_valid_reference_name as is_valid_reference_name,
)
from eidos.core.index.ast_references import (
    enclosing_caller_symbol,
    extract_callee_leaf,
    extract_polyglot_references,
    extract_sg_references_from_block,
    resolve_callee_node_name,
)
from eidos.core.index.ast_test_spans import (
    _CALLBACK_HEADER_OPEN_BRACE_RE as _CALLBACK_HEADER_OPEN_BRACE_RE,
)
from eidos.core.index.ast_test_spans import (
    _RUBY_DO_BLOCK_OPEN_RE as _RUBY_DO_BLOCK_OPEN_RE,
)
from eidos.core.index.ast_test_spans import (
    _has_function_level_fixture as _has_function_level_fixture,
)
from eidos.core.index.ast_test_spans import (
    _strip_header_line_comment as _strip_header_line_comment,
)
from eidos.core.index.ast_test_spans import (
    enclosing_class_name,
    extract_decorator_info,
    extract_go_subtests,
    extract_ts_test_call_title,
    iter_test_function_spans,
)
from eidos.core.index.ast_test_spans import (
    extract_test_file_cache_payload as _extract_test_file_cache_payload_impl,
)
from eidos.core.index.ast_test_spans import (
    scan_and_strip_ts_calls as scan_and_strip_ts_calls,
)


class AstGrepIndexer(BaseAstIndexer):
    """High-performance polyglot AST indexer backed by ast-grep (Tree-sitter core)."""

    LANGUAGE_MAP: ClassVar[dict[str, str]] = AST_LANGUAGE_MAP
    _C_CONTROL_KEYWORDS: ClassVar[frozenset[str]] = _C_CONTROL_KEYWORDS

    def _get_lang(self, path: Path) -> str | None:
        return self.LANGUAGE_MAP.get(path.suffix.lower())

    @staticmethod
    def _node_name(node: Any, lang: str = "") -> str | None:
        return _extract_sg_node_name(node, lang)

    @classmethod
    def _enclosing_class_name(cls, node: Any, lang: str = "") -> str | None:
        return enclosing_class_name(node, lang)

    @staticmethod
    def _extract_decorator_info(node: Any, lang: str = "") -> tuple[int, list[str]]:
        return extract_decorator_info(node, lang)

    @staticmethod
    def _extract_ts_test_call_title(c: Any) -> str | None:
        return extract_ts_test_call_title(c)

    @staticmethod
    def _extract_go_subtests(fn_node: Any, lines: list[str]) -> list[tuple[str, int, int, str]]:
        return extract_go_subtests(fn_node, lines)

    def _extract_sg_symbols_from_block(
        self,
        rel_path: str,
        content: str,
        lang: str,
        *,
        line_offset: int = 0,
        sfc_lang: str | None = None,
    ) -> list[CodeSymbol]:
        parse_content = _blank_cpp_export_macros(content) if lang in ("c", "cpp") else content
        try:
            root = SgRoot(parse_content, lang)
            node = root.root()
        except (RuntimeError, ValueError):
            return []

        symbols: list[CodeSymbol] = []
        content_lines = content.splitlines()
        parse_lines = parse_content.splitlines() if parse_content is not content else content_lines
        py_dunder_all = _extract_python_dunder_all_from_source(content, py_root=node) if lang == "python" else None
        ts_exports = (
            _extract_ts_exported_names(content, ts_root=node)
            if lang in ("typescript", "tsx", "javascript", "jsx")
            else None
        )

        def _node_header_sig(ast_node: Any, rng_obj: Any, *, body_node_override: Any = None) -> str:
            s_ln = rng_obj.start.line
            s_col = rng_obj.start.column
            if parse_lines is not content_lines and s_ln < len(content_lines) and s_ln < len(parse_lines) and s_col > 0:
                p_line = parse_lines[s_ln]
                c_line = content_lines[s_ln]
                scan_col = min(s_col, len(p_line), len(c_line))
                while scan_col > 0 and p_line[scan_col - 1].isspace():
                    scan_col -= 1
                if c_line[scan_col:s_col].strip():
                    while scan_col < s_col and c_line[scan_col].isspace():
                        scan_col += 1
                    s_col = scan_col
            body_node = body_node_override if body_node_override is not None else ast_node.field("body")
            if body_node is None and lang == "kotlin":
                body_node = next(
                    (c for c in ast_node.children() if c.kind() in ("function_body", "class_body")),
                    None,
                )
            if body_node is not None:
                b_start = body_node.range().start
                b_ln = b_start.line
                b_col = b_start.column
                if s_ln == b_ln and s_ln < len(content_lines):
                    return _extract_header_signature(content_lines[s_ln][s_col:b_col], lang=lang)
                if b_ln > s_ln and s_ln < len(content_lines):
                    first = content_lines[s_ln][s_col:]
                    mid = content_lines[s_ln + 1 : min(b_ln, s_ln + 60)]
                    last = [content_lines[b_ln][:b_col]] if b_ln < len(content_lines) and b_ln <= s_ln + 60 else []
                    return _extract_header_signature("\n".join([first, *mid, *last]), lang=lang)
            e_ln = rng_obj.end.line
            if s_ln == e_ln and s_ln < len(content_lines):
                return _extract_header_signature(content_lines[s_ln][s_col : rng_obj.end.column], lang=lang)
            slice_lines = content_lines[s_ln : min(e_ln + 1, s_ln + 60)]
            if not slice_lines:
                return _extract_header_signature(ast_node.text(), lang=lang)
            first = slice_lines[0][s_col:]
            return _extract_header_signature("\n".join([first, *slice_lines[1:]]), lang=lang)

        all_fn_kinds = frozenset(
            {
                "function_definition",
                "function_declaration",
                "function_signature",
                "method_definition",
                "method_signature",
                "function_item",
                "function_signature_item",
                "method_declaration",
                "method_elem",
                "method_spec",
                "method",
                "singleton_method",
                "local_function_statement",
            }
        )

        def _extract_interface_member_summary(iface_node: Any, ck_name: str) -> str:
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
                            msig = _extract_header_signature(ch.text()).rstrip(";").strip()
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
                            msig = _extract_header_signature(ch.text()).rstrip(";").strip()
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
                            msig = _extract_header_signature(ch.text()).rstrip(";").strip()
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

        # 1. Classes, Structs & Interfaces
        class_kinds = {
            "python": ["class_definition"],
            "typescript": [
                "class_declaration",
                "abstract_class_declaration",
                "enum_declaration",
                "interface_declaration",
                "type_alias_declaration",
            ],
            "tsx": [
                "class_declaration",
                "abstract_class_declaration",
                "enum_declaration",
                "interface_declaration",
                "type_alias_declaration",
            ],
            "javascript": ["class_declaration"],
            "jsx": ["class_declaration"],
            "rust": ["struct_item", "enum_item", "trait_item"],
            "go": ["type_spec"],
            "java": ["class_declaration", "interface_declaration", "enum_declaration", "record_declaration"],
            "kotlin": ["class_declaration", "object_declaration"],
            "c": ["struct_specifier", "enum_specifier"],
            "cpp": ["class_specifier", "struct_specifier", "enum_specifier"],
            "csharp": [
                "class_declaration",
                "interface_declaration",
                "struct_declaration",
                "enum_declaration",
                "record_declaration",
            ],
            "ruby": ["class", "module"],
            "php": ["class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"],
            "swift": ["class_declaration", "protocol_declaration"],
        }.get(lang, [])

        class_nodes: dict[str, Any] = {}
        class_ranges: list[tuple[str, int, int]] = []
        class_is_public: dict[str, bool] = {}
        interface_or_trait_names: set[str] = set()
        for ck in class_kinds:
            for m in node.find_all(kind=ck):
                if lang in ("c", "cpp") and not any(
                    ch.kind() in ("field_declaration_list", "enumerator_list") for ch in m.children()
                ):
                    continue
                anc = m.parent()
                nested_in_fn = False
                while anc is not None:
                    if anc.kind() in all_fn_kinds or (lang == "python" and anc.kind() == "class_definition"):
                        nested_in_fn = True
                        break
                    anc = anc.parent()
                if nested_in_fn:
                    continue
                cname = self._node_name(m, lang)
                if cname:
                    rng = m.range()
                    dec_start, dec_list = self._extract_decorator_info(m, lang)
                    hdr_sig = _node_header_sig(m, rng)
                    if ck == "type_spec":
                        type_node = m.field("type")
                        type_kind = type_node.kind() if type_node is not None else ""
                        if "interface" in type_kind:
                            kind_label = "interface"
                        elif "struct" in type_kind:
                            kind_label = "struct"
                        else:
                            kind_label = "class"
                        sig = f"type {hdr_sig}"
                    elif lang == "kotlin":
                        is_iface = any(c.kind() == "interface" for c in m.children())
                        kind_label = "interface" if is_iface else "class"
                        sig = hdr_sig
                    elif lang == "rust":
                        if ck == "struct_item":
                            kind_label = "struct"
                        elif ck == "enum_item":
                            kind_label = "enum"
                        elif ck == "trait_item":
                            kind_label = "interface"
                        else:
                            kind_label = "class"
                        sig = hdr_sig
                    elif lang in ("c", "cpp"):
                        kind_label = (
                            "struct" if ck == "struct_specifier" else ("enum" if ck == "enum_specifier" else "class")
                        )
                        sig = hdr_sig
                    elif lang == "csharp":
                        kind_label = (
                            "interface"
                            if ck == "interface_declaration"
                            else (
                                "struct"
                                if ck == "struct_declaration"
                                else ("enum" if ck == "enum_declaration" else "class")
                            )
                        )
                        sig = hdr_sig
                    elif lang == "php":
                        kind_label = (
                            "interface"
                            if ck in ("interface_declaration", "trait_declaration")
                            else ("enum" if ck == "enum_declaration" else "class")
                        )
                        sig = hdr_sig
                    elif lang == "swift":
                        if ck == "protocol_declaration":
                            kind_label = "interface"
                        elif any(c.kind() == "struct" for c in m.children()):
                            kind_label = "struct"
                        elif any(c.kind() == "enum" for c in m.children()):
                            kind_label = "enum"
                        else:
                            kind_label = "class"
                        sig = hdr_sig
                    else:
                        kind_label = (
                            "interface"
                            if ("interface" in ck or "type_alias" in ck)
                            else ("enum" if "enum" in ck else "class")
                        )
                        sig = hdr_sig
                    if kind_label == "interface" and ck != "type_alias_declaration":
                        interface_or_trait_names.add(cname)
                        sig = f"{sig}{_extract_interface_member_summary(m, ck)}"
                    if lang in ("typescript", "tsx", "javascript", "jsx"):
                        parent = m.parent()
                        if parent is not None and parent.kind() == "ambient_declaration":
                            if not sig.startswith("declare "):
                                sig = f"declare {sig}"
                            parent = parent.parent()
                        if parent is not None and parent.kind() == "export_statement" and not sig.startswith("export "):
                            sig = f"export {sig}"
                    if dec_list:
                        missing_decos = [d for d in dec_list if not sig.startswith(d) and d not in sig]
                        if missing_decos:
                            sig = f"{' '.join(missing_decos)} {sig}"
                    doc = _extract_python_docstring(m) if lang == "python" else None
                    sym = CodeSymbol(
                        name=cname,
                        kind=kind_label,
                        file_path=rel_path,
                        line_start=dec_start + line_offset,
                        line_end=rng.end.line + 1 + line_offset,
                        docstring=doc,
                        signature=sig,
                    )
                    sym.is_public = _evaluate_symbol_visibility(
                        sym,
                        py_dunder_all=py_dunder_all,
                        ts_exports=ts_exports,
                        class_is_public=class_is_public,
                    )
                    sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
                    class_is_public[cname] = bool(class_is_public.get(cname, False) or sym.is_public)
                    symbols.append(sym)
                    class_nodes.setdefault(cname, m)
                    class_ranges.append((cname, m.range().start.line, m.range().end.line))
                    if lang == "csharp" and ck == "record_declaration":
                        plist = m.field("parameters") or next(
                            (ch for ch in m.children() if ch.kind() == "parameter_list"),
                            None,
                        )
                        if plist is not None:
                            for param in plist.children():
                                if param.kind() != "parameter":
                                    continue
                                pname = self._node_name(param, lang)
                                if not pname:
                                    continue
                                prng = param.range()
                                ptxt = re.sub(r"\s+", " ", param.text().strip())
                                psig = f"{'public' if sym.is_public else 'internal'} {ptxt}"
                                psym = CodeSymbol(
                                    name=pname,
                                    kind="method",
                                    file_path=rel_path,
                                    line_start=prng.start.line + 1 + line_offset,
                                    line_end=prng.end.line + 1 + line_offset,
                                    parent_symbol=cname,
                                    signature=psig,
                                    is_public=bool(sym.is_public),
                                    is_boundary_export=bool(sym.is_public),
                                )
                                symbols.append(psym)

        # 2. Functions & Methods
        fn_kinds = {
            "python": ["function_definition"],
            "typescript": [
                "function_signature",
                "method_signature",
                "function_declaration",
                "generator_function_declaration",
                "method_definition",
            ],
            "tsx": [
                "function_signature",
                "method_signature",
                "function_declaration",
                "generator_function_declaration",
                "method_definition",
            ],
            "javascript": ["function_declaration", "generator_function_declaration", "method_definition"],
            "jsx": ["function_declaration", "generator_function_declaration", "method_definition"],
            "rust": ["function_signature_item", "function_item"],
            "go": ["function_declaration", "method_declaration", "method_elem"],
            "java": ["method_declaration"],
            "kotlin": ["function_declaration"],
            "c": ["function_definition", "declaration"],
            "cpp": ["field_declaration", "declaration", "function_definition"],
            "csharp": [
                "method_declaration",
                "property_declaration",
                "event_declaration",
                "event_field_declaration",
                "indexer_declaration",
                "field_declaration",
            ],
            "ruby": ["method", "singleton_method"],
            "php": ["function_definition", "method_declaration"],
            "swift": ["function_declaration"],
        }.get(lang, [])

        cpp_member_vis: dict[tuple[str, str], bool] = {}
        ts_overload_sig_targets: set[tuple[str, str]] = set()

        for fk in fn_kinds:
            for m in node.find_all(kind=fk):
                if (
                    lang in ("c", "cpp")
                    and fk in ("declaration", "field_declaration")
                    and not list(m.find_all(kind="function_declarator"))
                ):
                    continue
                if lang == "csharp" and fk == "field_declaration":
                    mod_tokens = {ch.text().strip() for ch in m.children() if ch.kind() == "modifier"}
                    if not (mod_tokens & {"public", "internal"}) or "private" in mod_tokens:
                        continue
                # Skip nested local helper functions defined inside another function or method
                anc = m.parent()
                nested_in_fn = False
                enclosing_py_classes = 0
                while anc is not None:
                    if anc.kind() in all_fn_kinds:
                        nested_in_fn = True
                        break
                    if lang == "python" and anc.kind() == "class_definition":
                        enclosing_py_classes += 1
                    anc = anc.parent()
                if nested_in_fn or enclosing_py_classes > 1:
                    continue

                fname = self._node_name(m, lang)
                if not fname:
                    continue
                rng = m.range()
                dec_start, dec_list = self._extract_decorator_info(m, lang)

                # Determine innermost parent class if any
                parent_cls = None
                best_span: int | None = None
                m_start_ln = rng.start.line
                m_end_ln = rng.end.line
                for cname, c_start_ln, c_end_ln in class_ranges:
                    if c_start_ln <= m_start_ln and c_end_ln >= m_end_ln:
                        span = c_end_ln - c_start_ln
                        if best_span is None or span <= best_span:
                            best_span = span
                            parent_cls = cname
                rust_is_trait_impl = False
                if parent_cls is None and fk == "method_declaration":
                    recv = m.field("receiver")
                    if recv is not None:
                        recv_clean = re.sub(r"\[[^\]]*\]", "", recv.text())
                        recv_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", recv_clean)
                        for rtok in reversed(recv_tokens):
                            if rtok in class_nodes:
                                parent_cls = rtok
                                break
                        if parent_cls is None and recv_tokens:
                            parent_cls = recv_tokens[-1]
                elif parent_cls is None and lang == "rust":
                    anc_impl = m.parent()
                    while anc_impl is not None:
                        if anc_impl.kind() == "impl_item":
                            rust_is_trait_impl = any(ch.kind() == "for" for ch in anc_impl.children())
                            impl_type = anc_impl.field("type")
                            if impl_type is not None:
                                raw_impl_t = impl_type.text()
                                while "<" in raw_impl_t:
                                    stripped_t = re.sub(r"<[^<>]*>", "", raw_impl_t)
                                    if stripped_t == raw_impl_t:
                                        break
                                    raw_impl_t = stripped_t
                                raw_impl_t = re.sub(r"&\s*(?:'[A-Za-z_][A-Za-z0-9_]*\s*)?(?:mut\s+)?", "", raw_impl_t)
                                type_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", raw_impl_t)
                                for rtok in reversed(type_tokens):
                                    if rtok in class_nodes:
                                        parent_cls = rtok
                                        break
                                if parent_cls is None and type_tokens:
                                    parent_cls = type_tokens[-1]
                            break
                        anc_impl = anc_impl.parent()

                elif parent_cls is None and lang == "cpp":
                    decl_name = _extract_c_declarator_name(m)
                    if decl_name and "::" in decl_name:
                        qual_prefix = decl_name.rsplit("::", 1)[0]
                        qual_prefix_no_tpl = re.sub(r"<[^<>]*>", "", qual_prefix)
                        qual_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", qual_prefix_no_tpl)
                        for qtok in reversed(qual_tokens):
                            if qtok in class_nodes:
                                parent_cls = qtok
                                break
                        if parent_cls is None and qual_tokens and qual_tokens[-1][0].isupper():
                            parent_cls = qual_tokens[-1]

                if lang in ("typescript", "tsx"):
                    ts_target_key = (parent_cls or "", fname)
                    if fk in ("function_signature", "method_signature"):
                        ts_overload_sig_targets.add(ts_target_key)
                    elif (
                        fk in ("function_declaration", "method_definition") and ts_target_key in ts_overload_sig_targets
                    ):
                        continue

                kind_label = "method" if parent_cls or "method" in fk else "function"
                sig = _node_header_sig(m, rng)
                if lang == "csharp" and fk in (
                    "property_declaration",
                    "event_declaration",
                    "event_field_declaration",
                    "indexer_declaration",
                    "field_declaration",
                ):
                    sig = re.split(r"\s*(?:=>|=|\{)", sig, maxsplit=1)[0].rstrip(";").strip()
                if fk in (
                    "function_signature",
                    "method_signature",
                    "function_signature_item",
                    "method_elem",
                    "method_spec",
                ) or (parent_cls in interface_or_trait_names and sig.endswith(";")):
                    sig = sig.rstrip(";").strip()
                cpp_member_is_private = False
                if lang == "cpp" and parent_cls:
                    member_node = m
                    while (parent_node := member_node.parent()) is not None and parent_node.kind() in (
                        "template_declaration",
                        "friend_declaration",
                    ):
                        member_node = parent_node
                    flist = member_node.parent()
                    if flist is not None and flist.kind() == "field_declaration_list":
                        access_val: str | None = None
                        prev_sib = member_node.prev()
                        while prev_sib is not None:
                            if prev_sib.kind() == "access_specifier":
                                access_val = prev_sib.text().strip()
                                break
                            prev_sib = prev_sib.prev()
                        if access_val is not None:
                            cpp_member_is_private = access_val in ("private", "protected")
                        else:
                            enc_type = flist.parent()
                            if (
                                enc_type is not None
                                and enc_type.kind() == "class_specifier"
                                and any(ch.kind() == "access_specifier" for ch in flist.children())
                            ):
                                cpp_member_is_private = True
                        cpp_member_vis[(parent_cls, fname)] = cpp_member_is_private
                    else:
                        cpp_member_is_private = cpp_member_vis.get((parent_cls, fname), False)
                if lang == "ruby":
                    rb_vis = "public"
                    p_node = m.parent()
                    if p_node is not None and p_node.kind() == "argument_list":
                        p_node = p_node.parent()
                    if p_node is not None and p_node.kind() == "call":
                        m_field = p_node.field("method")
                        if m_field is not None:
                            m_txt = m_field.text().strip()
                            if m_txt in ("private", "protected", "public"):
                                rb_vis = m_txt
                            elif m_txt == "private_class_method":
                                rb_vis = "private"
                    elif fk == "method":
                        prev_sib = m.prev()
                        while prev_sib is not None:
                            if prev_sib.kind() == "identifier" and prev_sib.text().strip() in (
                                "private",
                                "protected",
                                "public",
                            ):
                                rb_vis = prev_sib.text().strip()
                                break
                            prev_sib = prev_sib.prev()
                    if rb_vis in ("private", "protected") and not sig.startswith(f"{rb_vis} "):
                        sig = f"{rb_vis} {sig}"
                elif lang in ("typescript", "tsx", "javascript", "jsx") and kind_label != "method":
                    parent = m.parent()
                    if parent is not None and parent.kind() == "ambient_declaration":
                        if not sig.startswith("declare "):
                            sig = f"declare {sig}"
                        parent = parent.parent()
                    if parent is not None and parent.kind() == "export_statement" and not sig.startswith("export "):
                        sig = f"export {sig}"
                if dec_list:
                    missing_decos = [d for d in dec_list if not sig.startswith(d) and d not in sig]
                    if missing_decos:
                        sig = f"{' '.join(missing_decos)} {sig}"
                doc = _extract_python_docstring(m) if lang == "python" else None
                sym = CodeSymbol(
                    name=fname,
                    kind=kind_label,
                    file_path=rel_path,
                    line_start=dec_start + line_offset,
                    line_end=rng.end.line + 1 + line_offset,
                    docstring=doc,
                    parent_symbol=parent_cls,
                    signature=sig,
                )
                ts_obj_exp = (
                    _is_ts_enclosing_object_exported(m, ts_exports)
                    if lang in ("typescript", "tsx", "javascript", "jsx")
                    and kind_label == "method"
                    and parent_cls is None
                    else None
                )
                sym.is_public = _evaluate_symbol_visibility(
                    sym,
                    py_dunder_all=py_dunder_all,
                    ts_exports=ts_exports,
                    class_is_public=class_is_public,
                    cpp_member_is_private=cpp_member_is_private,
                    parent_is_interface_or_trait=bool(parent_cls and parent_cls in interface_or_trait_names),
                    rust_is_trait_impl=rust_is_trait_impl,
                    ts_method_enclosing_exported=ts_obj_exp,
                )
                sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
                symbols.append(sym)

        if lang in ("typescript", "tsx", "javascript", "jsx"):
            seen_fn_names = {s.name for s in symbols if s.kind == "function" and not s.parent_symbol}
            seen_top_names = {s.name for s in symbols if not s.parent_symbol}
            callable_val_kinds = (
                "arrow_function",
                "function_expression",
                "function",
                "generator_function",
            )
            fn_like_kinds = all_fn_kinds | set(callable_val_kinds)
            is_js_ts_module = sfc_lang is None
            for vdecl in node.find_all(kind="variable_declarator"):
                val_node = _unwrap_js_parens(vdecl.field("value")) if is_js_ts_module else vdecl.field("value")
                name_node = vdecl.field("name")
                is_callable = val_node is not None and val_node.kind() in callable_val_kinds
                if is_js_ts_module and (name_node is None or name_node.kind() != "identifier"):
                    is_callable = False
                if not is_callable and not is_js_ts_module:
                    continue
                anc = vdecl.parent()
                nested_in_fn_or_cls = False
                stmt_node = vdecl
                is_exported_decl = False
                while anc is not None:
                    akind = anc.kind()
                    if akind in fn_like_kinds or akind in ("class_declaration", "class_body"):
                        nested_in_fn_or_cls = True
                        break
                    if not is_callable and akind not in (
                        "program",
                        "lexical_declaration",
                        "variable_declaration",
                        "export_statement",
                        "ambient_declaration",
                    ):
                        nested_in_fn_or_cls = True
                        break
                    if akind in ("lexical_declaration", "variable_declaration"):
                        stmt_node = anc
                    elif akind == "export_statement":
                        stmt_node = anc
                        is_exported_decl = True
                    anc = anc.parent()
                if nested_in_fn_or_cls:
                    continue
                names = [self._node_name(vdecl, lang)] if is_callable else _ts_variable_binding_names(vdecl)
                for fname in names:
                    if not fname:
                        continue
                    if is_callable and fname in seen_fn_names:
                        continue
                    if not is_callable and fname in seen_top_names:
                        continue
                    if is_callable:
                        seen_fn_names.add(fname)
                    seen_top_names.add(fname)
                    rng = stmt_node.range() if is_callable else vdecl.range()
                    if is_callable:
                        dp = vdecl.parent()
                        sig_node = (
                            vdecl
                            if dp is not None and sum(1 for c in dp.children() if c.kind() == "variable_declarator") > 1
                            else stmt_node
                        )
                        sig = _node_header_sig(
                            sig_node,
                            sig_node.range(),
                            body_node_override=val_node.field("body") if val_node is not None else None,
                        )
                    else:
                        sig = _compact_variable_signature(vdecl.text())
                    if is_exported_decl and not sig.startswith("export "):
                        sig = f"export {sig}"
                    sym = CodeSymbol(
                        name=fname,
                        kind="function" if is_callable else "variable",
                        file_path=rel_path,
                        line_start=rng.start.line + 1 + line_offset,
                        line_end=rng.end.line + 1 + line_offset,
                        parent_symbol=None,
                        signature=sig,
                    )
                    sym.is_public = _evaluate_symbol_visibility(
                        sym,
                        py_dunder_all=py_dunder_all,
                        ts_exports=ts_exports,
                        class_is_public=class_is_public,
                    )
                    sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
                    symbols.append(sym)

            # CommonJS direct / aliased module-level exports: exports.NAME = ..., module.exports.NAME = ...,
            # and module.exports = { key: expr } for symbols not already declared at top level.
            if is_js_ts_module:
                for stmt in node.children():
                    if stmt.kind() != "expression_statement":
                        continue
                    assign = next((c for c in stmt.children() if c.kind() == "assignment_expression"), None)
                    if assign is None:
                        continue
                    left = assign.field("left")
                    right = assign.field("right")
                    if left is None or right is None or left.kind() != "member_expression":
                        continue
                    left_text = left.text().strip()
                    cjs_entries: list[tuple[str, bool, Any, str]] = []
                    if left_text == "module.exports":
                        rhs = _unwrap_js_parens(right)
                        if rhs is not None and rhs.kind() == "object":
                            for prop in rhs.children():
                                if prop.kind() == "pair":
                                    key = prop.field("key")
                                    pval = _unwrap_js_parens(prop.field("value"))
                                    if key is not None and key.kind() in ("property_identifier", "identifier"):
                                        kname = key.text().strip()
                                        is_fn = pval is not None and (
                                            pval.kind() in callable_val_kinds
                                            or (pval.kind() == "identifier" and pval.text().strip() in seen_fn_names)
                                        )
                                        psig = _compact_variable_signature(prop.text())
                                        cjs_entries.append((kname, is_fn, prop, psig))
                    else:
                        obj = left.field("object")
                        prop_node = left.field("property")
                        if (
                            obj is not None
                            and prop_node is not None
                            and obj.text().strip() in ("exports", "module.exports")
                            and prop_node.kind() == "property_identifier"
                        ):
                            ename = prop_node.text().strip()
                            rhs = _unwrap_js_parens(right)
                            is_fn = rhs is not None and (
                                rhs.kind() in callable_val_kinds
                                or (rhs.kind() == "identifier" and rhs.text().strip() in seen_fn_names)
                            )
                            cjs_body = (
                                rhs.field("body")
                                if (is_fn and rhs is not None and rhs.kind() in callable_val_kinds)
                                else None
                            )
                            esig = (
                                _node_header_sig(stmt, stmt.range(), body_node_override=cjs_body)
                                if is_fn
                                else _compact_variable_signature(stmt.text())
                            )
                            cjs_entries.append((ename, is_fn, stmt, esig))

                    for ename, is_fn, target_node, esig in cjs_entries:
                        if not ename or ename in seen_top_names:
                            continue
                        seen_top_names.add(ename)
                        if is_fn:
                            seen_fn_names.add(ename)
                        erng = target_node.range()
                        sym = CodeSymbol(
                            name=ename,
                            kind="function" if is_fn else "variable",
                            file_path=rel_path,
                            line_start=erng.start.line + 1 + line_offset,
                            line_end=erng.end.line + 1 + line_offset,
                            parent_symbol=None,
                            signature=esig,
                        )
                        sym.is_public = _evaluate_symbol_visibility(
                            sym,
                            py_dunder_all=py_dunder_all,
                            ts_exports=ts_exports,
                            class_is_public=class_is_public,
                        )
                        sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
                        symbols.append(sym)

            if sfc_lang == "vue":
                for call in node.find_all(kind="call_expression"):
                    fn_node = call.field("function")
                    if fn_node is not None and fn_node.text().strip() == "defineProps":
                        crng = call.range()
                        csig = re.sub(r"\s+", " ", call.text().strip())
                        sym = CodeSymbol(
                            name="defineProps",
                            kind="interface",
                            file_path=rel_path,
                            line_start=crng.start.line + 1 + line_offset,
                            line_end=crng.end.line + 1 + line_offset,
                            signature=csig,
                            is_public=True,
                            is_boundary_export=True,
                        )
                        symbols.append(sym)
            elif sfc_lang == "svelte":
                for exp in node.find_all(kind="export_statement"):
                    if not re.match(r"^export\s+let\b", exp.text().strip()):
                        continue
                    erng = exp.range()
                    esig = _node_header_sig(exp, erng)
                    for vd in exp.find_all(kind="variable_declarator"):
                        pname = self._node_name(vd, lang)
                        if pname:
                            sym = CodeSymbol(
                                name=pname,
                                kind="interface",
                                file_path=rel_path,
                                line_start=erng.start.line + 1 + line_offset,
                                line_end=erng.end.line + 1 + line_offset,
                                signature=esig,
                                is_public=True,
                                is_boundary_export=True,
                            )
                            symbols.append(sym)

        self._extract_polyglot_constants_and_types(
            node=node,
            rel_path=rel_path,
            lang=lang,
            line_offset=line_offset,
            symbols=symbols,
            all_fn_kinds=all_fn_kinds,
            py_dunder_all=py_dunder_all,
            ts_exports=ts_exports,
            class_is_public=class_is_public,
        )

        return symbols

    def _extract_polyglot_constants_and_types(
        self,
        *,
        node: Any,
        rel_path: str,
        lang: str,
        line_offset: int,
        symbols: list[CodeSymbol],
        all_fn_kinds: frozenset[str],
        py_dunder_all: set[str] | None,
        ts_exports: set[str] | None,
        class_is_public: dict[str, bool],
    ) -> None:
        extract_polyglot_constants_and_types(
            node=node,
            rel_path=rel_path,
            lang=lang,
            line_offset=line_offset,
            symbols=symbols,
            all_fn_kinds=all_fn_kinds,
            py_dunder_all=py_dunder_all,
            ts_exports=ts_exports,
            class_is_public=class_is_public,
        )

    def extract_symbols(self, file_path: Path | str, content: str | None = None) -> list[CodeSymbol]:
        p = Path(file_path)
        lang = self._get_lang(p)
        if not lang:
            return []

        if content is None:
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return []

        rel_path = str(p)
        if lang == "php":
            return extract_php_symbols(rel_path, content)
        if lang in ("vue", "svelte"):
            symbols: list[CodeSymbol] = []
            for block_text, line_offset in _extract_sfc_script_blocks(content):
                symbols.extend(
                    self._extract_sg_symbols_from_block(
                        rel_path,
                        block_text,
                        "tsx",
                        line_offset=line_offset,
                        sfc_lang=lang,
                    )
                )
            return symbols

        return self._extract_sg_symbols_from_block(rel_path, content, lang)

    @classmethod
    def _enclosing_caller_symbol(cls, node: Any, lang: str = "") -> str:
        return enclosing_caller_symbol(node, lang)

    @staticmethod
    def _extract_callee_leaf(expr_text: str) -> str:
        return extract_callee_leaf(expr_text)

    @classmethod
    def _resolve_callee_node_name(cls, callee_node: Any) -> str:
        return resolve_callee_node_name(callee_node)

    def _extract_sg_references_from_block(
        self,
        block_text: str,
        sg_lang: str,
        *,
        line_offset: int = 0,
        max_refs: int = MAX_REFS_PER_FILE,
    ) -> list[SymbolReference]:
        return extract_sg_references_from_block(block_text, sg_lang, line_offset=line_offset, max_refs=max_refs)

    def extract_references(
        self,
        file_path: Path | str,
        content: str | None = None,
        *,
        max_refs: int = MAX_REFS_PER_FILE,
    ) -> list[SymbolReference]:
        """Extract polyglot AST call, instantiation, and inheritance symbol references."""
        return extract_polyglot_references(file_path, content, max_refs=max_refs)

    def _iter_test_function_spans(
        self, file_path: Path | str, content: str | None = None
    ) -> list[tuple[str, int, int, str]]:
        return iter_test_function_spans(file_path, content)

    def list_test_functions(self, file_path: Path | str, content: str | None = None) -> dict[str, str]:
        result: dict[str, str] = {}
        for tname, _lstart, _lend, full_text in self._iter_test_function_spans(file_path, content):
            result[tname] = f"{result[tname]}\n{full_text}" if tname in result else full_text
        return result

    def extract_test_bindings(self, file_path: Path | str, content: str | None = None) -> list[TestFunctionBinding]:
        rel_path = str(Path(file_path))
        by_name: dict[str, TestFunctionBinding] = {}
        for tname, lstart, lend, full_text in self._iter_test_function_spans(file_path, content):
            invs = sorted(set(INVARIANT_PATTERN.findall(full_text)))
            pols = sorted(set(POLICY_PATTERN.findall(full_text)))
            if not invs and not pols:
                continue
            if tname in by_name:
                existing = by_name[tname]
                existing.invariants = sorted(set(existing.invariants) | set(invs))
                existing.policies = sorted(set(existing.policies) | set(pols))
                existing.line_end = max(existing.line_end, lend)
            else:
                by_name[tname] = TestFunctionBinding(
                    test_file=rel_path,
                    test_name=tname,
                    line_start=lstart,
                    line_end=lend,
                    invariants=invs,
                    policies=pols,
                )
        return list(by_name.values())

    def extract_http_endpoints(
        self,
        file_path: Path | str,
        content: str | None = None,
        *,
        _symbols: list[CodeSymbol] | None = None,
    ) -> list[CodeSymbol]:
        """Extract server HTTP route definitions across Python, TS/JS, Go, Rust, Java/Kotlin, and C#."""
        p = Path(file_path)
        if content is None:
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return []
        return importlib.import_module("eidos.core.index.ast_http")._extract_polyglot_http_endpoints(
            self, p, content, _symbols=_symbols
        )

    def extract_http_requests(
        self,
        file_path: Path | str,
        content: str | None = None,
        *,
        _symbols: list[CodeSymbol] | None = None,
    ) -> list[CodeSymbol]:
        """Extract client HTTP request calls across TS/JS/Vue/Svelte and Python."""
        p = Path(file_path)
        if content is None:
            try:
                content = p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return []
        return importlib.import_module("eidos.core.index.ast_http")._extract_polyglot_http_requests(
            self, p, content, _symbols=_symbols
        )


def extract_test_file_cache_payload(
    rel_path: str,
    content: str,
    ast_idx: Any = None,
) -> tuple[dict[str, list[str]], list[str], str, str]:
    """Extract fixture-filtered test function tokens and file-level tokens in a single AST pass."""
    return _extract_test_file_cache_payload_impl(
        rel_path,
        content,
        ast_idx=ast_idx,
        default_indexer_factory=get_ast_indexer,
    )


def get_ast_indexer() -> BaseAstIndexer:
    """Factory retrieving the unified polyglot AST indexer (AstGrepIndexer)."""
    return AstGrepIndexer()


_LAZY_AST_DIFF_EXPORTS = frozenset(
    {
        "AST_DIFF_EXTS",
        "_AST_DIFF_EXTS",
        "STYLE_EXTS",
        "PublicSymbolDiff",
        "public_symbol_map",
        "boundary_symbol_map",
        "diff_symbol_maps",
        "diff_public_symbols",
        "has_structural_changes",
        "classify_design_changes",
        "_extract_ui_contract",
        "_build_overload_safe_symbol_map",
        "_extract_overload_param_suffix",
    }
)
_LAZY_AST_HTTP_EXPORTS = frozenset(
    {
        "normalize_http_route_path",
        "_extract_polyglot_http_endpoints",
        "_extract_polyglot_http_requests",
    }
)


def __getattr__(name: str) -> Any:
    if name in _LAZY_AST_DIFF_EXPORTS:
        return getattr(importlib.import_module("eidos.core.index.ast_diff"), name)
    if name in _LAZY_AST_HTTP_EXPORTS:
        return getattr(importlib.import_module("eidos.core.index.ast_http"), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
