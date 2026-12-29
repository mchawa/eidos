"""Polyglot public module/package constant and type-alias AST extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from typing import Any

from eidos.core.index.ast.preprocess import (
    CodeSymbol,
    _extract_sg_node_name,
    classify_python_module_constant_or_type,
)
from eidos.core.index.ast.visibility import (
    _evaluate_boundary_export,
    _evaluate_symbol_visibility,
    _is_rust_test_or_private_mod_item,
    _is_ts_node_in_namespace_or_module,
    _unwrap_js_parens,
)


def _compact_variable_signature(raw_text: str, *, max_len: int = 200) -> str:
    """Normalize whitespace and cap variable declaration signatures to prevent multi-line literal bloat."""
    compact = re.sub(r"\s+", " ", raw_text[: max_len * 4].strip())
    if len(compact) > max_len:
        return f"{compact[: max_len - 3].rstrip()}..."
    return compact


def _unwrap_callable_body(val_node: Any) -> Any:
    """Return the innermost body node of a JS/TS function_expression or (possibly curried) arrow_function."""
    if val_node is None:
        return None
    body = val_node.field("body")
    while body is not None and body.kind() == "arrow_function":
        body = body.field("body")
    return body


def extract_js_ts_cjs_and_default_symbols(
    *,
    node: Any,
    rel_path: str,
    lang: str,
    line_offset: int,
    symbols: list[CodeSymbol],
    node_header_sig: Any,
    py_dunder_all: set[str] | None,
    ts_exports: set[str] | None,
    class_is_public: dict[str, bool],
    seen_fn_keys: set[tuple[str, str]],
    seen_top_keys: set[tuple[str, str]],
) -> None:
    """Extract anonymous ``export default`` callables and CommonJS ``module.exports`` / ``exports.*`` symbols (C14)."""
    callable_val_kinds = ("arrow_function", "function_expression", "function", "generator_function")
    local_sym_by_name: dict[str, CodeSymbol] = {}
    local_methods_by_class: dict[str, list[CodeSymbol]] = {}
    for s in symbols:
        if not s.parent_symbol:
            local_sym_by_name.setdefault(s.name, s)
        elif s.kind == "method":
            local_methods_by_class.setdefault(s.parent_symbol, []).append(s)

    # 1. Anonymous `export default function(...) {}` and `export default (...) => ...`
    for exp in node.find_all(kind="export_statement"):
        if _is_ts_node_in_namespace_or_module(exp):
            continue
        if not any(c.kind() == "default" or c.text() == "default" for c in exp.children()):
            continue
        for ch in exp.children():
            val = _unwrap_js_parens(ch)
            if val is None or val.kind() not in callable_val_kinds:
                continue
            if val.kind() != "arrow_function" and val.field("name") is not None:
                continue
            if ("", "default") in seen_top_keys:
                break
            seen_top_keys.add(("", "default"))
            seen_fn_keys.add(("", "default"))
            erng = exp.range()
            esig = node_header_sig(exp, erng, body_node_override=_unwrap_callable_body(val))
            symbols.append(
                CodeSymbol(
                    name="default",
                    kind="function",
                    file_path=rel_path,
                    line_start=erng.start.line + 1 + line_offset,
                    line_end=erng.end.line + 1 + line_offset,
                    parent_symbol=None,
                    signature=esig,
                    is_public=True,
                    is_boundary_export=True,
                )
            )
            break

    def _build_cjs_entry(ename: str, val_node: Any, target_node: Any) -> tuple[str, str, Any, str, str | None]:
        if val_node is not None and val_node.kind() in callable_val_kinds:
            sig = node_header_sig(target_node, target_node.range(), body_node_override=_unwrap_callable_body(val_node))
            return (ename, "function", target_node, sig, None)
        if val_node is not None and val_node.kind() == "identifier":
            ref_name = val_node.text().strip()
            ref_sym = local_sym_by_name.get(ref_name)
            if ref_sym is not None and ref_sym.kind == "function":
                sig = f"{ename}: {ref_sym.signature}" if ref_sym.signature else target_node.text().strip()
                return (ename, "function", target_node, sig, None)
            if ref_sym is not None and ref_sym.kind == "class":
                sig = f"{ename}: {ref_sym.signature}" if ref_sym.signature else target_node.text().strip()
                return (ename, "class", target_node, sig, ref_name)
        return (ename, "variable", target_node, _compact_variable_signature(target_node.text()), None)

    # 2. CommonJS `module.exports = ...` and `exports.<name> = ...` / `module.exports.<name> = ...`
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
        # (export_name, kind_label, target_node, signature, aliased_local_class_name)
        cjs_entries: list[tuple[str, str, Any, str, str | None]] = []
        if left_text == "module.exports":
            rhs = _unwrap_js_parens(right)
            if rhs is not None and rhs.kind() == "object":
                for prop in rhs.children():
                    if prop.kind() != "pair":
                        continue
                    key = prop.field("key")
                    pval = _unwrap_js_parens(prop.field("value"))
                    if key is not None and key.kind() in ("property_identifier", "identifier"):
                        cjs_entries.append(_build_cjs_entry(key.text().strip(), pval, prop))
            elif rhs is not None and rhs.kind() in callable_val_kinds:
                rname_n = None if rhs.kind() == "arrow_function" else rhs.field("name")
                rname = (rname_n.text().strip() if rname_n is not None else "") or "default"
                esig = node_header_sig(stmt, stmt.range(), body_node_override=_unwrap_callable_body(rhs))
                cjs_entries.append((rname, "function", stmt, esig, None))
        else:
            obj = left.field("object")
            prop_node = left.field("property")
            if (
                obj is not None
                and prop_node is not None
                and obj.text().strip() in ("exports", "module.exports")
                and prop_node.kind() == "property_identifier"
            ):
                cjs_entries.append(_build_cjs_entry(prop_node.text().strip(), _unwrap_js_parens(right), stmt))

        for ename, ekind, target_node, esig, aliased_cls in cjs_entries:
            if not ename or ("", ename) in seen_top_keys:
                continue
            seen_top_keys.add(("", ename))
            if ekind == "function":
                seen_fn_keys.add(("", ename))
            erng = target_node.range()
            sym = CodeSymbol(
                name=ename,
                kind=ekind,
                file_path=rel_path,
                line_start=erng.start.line + 1 + line_offset,
                line_end=erng.end.line + 1 + line_offset,
                parent_symbol=None,
                signature=esig,
            )
            sym.is_public = _evaluate_symbol_visibility(
                sym,
                ast_node=target_node,
                py_dunder_all=py_dunder_all,
                ts_exports=ts_exports,
                class_is_public=class_is_public,
            )
            sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
            symbols.append(sym)
            if aliased_cls and sym.is_public:
                for ms in local_methods_by_class.get(aliased_cls, ()):
                    if ms.name.startswith(("_", "#")):
                        continue
                    symbols.append(
                        CodeSymbol(
                            name=ms.name,
                            kind="method",
                            file_path=rel_path,
                            line_start=ms.line_start,
                            line_end=ms.line_end,
                            parent_symbol=ename,
                            signature=ms.signature,
                            is_public=True,
                            is_boundary_export=True,
                        )
                    )


def extract_polyglot_constants_and_types(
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
    """Extract public module/package-level constants (kind='constant') and type aliases (kind='type') across languages."""
    seen_top: set[tuple[str, str]] = {(s.parent_symbol or "", s.name) for s in symbols}

    def _append_sym(
        name: str,
        kind: str,
        target_node: Any,
        sig: str,
        *,
        parent_symbol: str | None = None,
    ) -> None:
        clean = (name or "").strip()
        key = (parent_symbol or "", clean)
        if not clean or key in seen_top:
            return
        rng = target_node.range()
        sym = CodeSymbol(
            name=clean,
            kind=kind,
            file_path=rel_path,
            line_start=rng.start.line + 1 + line_offset,
            line_end=rng.end.line + 1 + line_offset,
            parent_symbol=parent_symbol,
            signature=sig,
        )
        sym.is_public = _evaluate_symbol_visibility(
            sym,
            ast_node=target_node,
            py_dunder_all=py_dunder_all,
            ts_exports=ts_exports,
            class_is_public=class_is_public,
        )
        if not sym.is_public:
            return
        seen_top.add(key)
        sym.is_boundary_export = _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
        symbols.append(sym)

    def _is_nested_inside(ast_node: Any, forbidden_kinds: frozenset[str]) -> bool:
        anc = ast_node.parent()
        while anc is not None:
            if anc.kind() in forbidden_kinds:
                return True
            anc = anc.parent()
        return False

    if lang == "python":
        wrapper_kinds = frozenset(
            {
                "if_statement",
                "elif_clause",
                "else_clause",
                "try_statement",
                "except_clause",
                "finally_clause",
                "with_statement",
                "match_statement",
                "case_clause",
                "block",
            }
        )
        py_main_guard_re = re.compile(r'__name__\s*==\s*[\'"]__main__[\'"]')

        def _collect_py_assign_targets(lhs_node: Any) -> list[str]:
            lk = lhs_node.kind()
            if lk == "identifier":
                return [lhs_node.text().strip()]
            if lk in ("pattern_list", "tuple_pattern", "list_pattern"):
                names: list[str] = []
                for ch in lhs_node.children():
                    names.extend(_collect_py_assign_targets(ch))
                return names
            return []

        def _walk_py_module_stmts(parent_node: Any) -> None:
            for stmt in parent_node.children():
                sk = stmt.kind()
                if sk in wrapper_kinds:
                    if sk == "if_statement":
                        cond = stmt.field("condition")
                        if cond is not None and py_main_guard_re.search(cond.text()):
                            # Skip the __main__ consequence block, but still walk elif/else branches.
                            for alt in stmt.children():
                                if alt.kind() in ("elif_clause", "else_clause"):
                                    _walk_py_module_stmts(alt)
                            continue
                    _walk_py_module_stmts(stmt)
                    continue
                if sk == "type_alias_statement":
                    left = stmt.field("left")
                    if left is None:
                        type_kids = [c for c in stmt.children() if c.kind() == "type"]
                        left = type_kids[0] if type_kids else None
                    if left is not None:
                        alias_name = left.text().split("[", 1)[0].strip()
                        if alias_name.isidentifier() and (
                            not alias_name.startswith("_")
                            or (py_dunder_all is not None and alias_name in py_dunder_all)
                        ):
                            _append_sym(alias_name, "type", stmt, _compact_variable_signature(stmt.text()))
                elif sk == "expression_statement":
                    assign = next((c for c in stmt.children() if c.kind() == "assignment"), None)
                    if assign is None:
                        continue
                    sig = _compact_variable_signature(assign.text())
                    cur_assign: Any = assign
                    while cur_assign is not None and cur_assign.kind() == "assignment":
                        left = cur_assign.field("left")
                        type_node = cur_assign.field("type")
                        type_ann = type_node.text().strip() if type_node is not None else ""
                        if left is not None:
                            for lhs_name in _collect_py_assign_targets(left):
                                sym_kind = classify_python_module_constant_or_type(
                                    lhs_name, type_ann, py_dunder_all=py_dunder_all
                                )
                                if sym_kind is not None:
                                    _append_sym(lhs_name, sym_kind, assign, sig)
                        rhs = cur_assign.field("right")
                        cur_assign = rhs if (rhs is not None and rhs.kind() == "assignment") else None

        _walk_py_module_stmts(node)

    elif lang == "rust":
        forbidden = all_fn_kinds | frozenset(
            {"impl_item", "trait_item", "struct_item", "enum_item", "block", "closure_expression"}
        )
        for rkind, sym_kind in (("const_item", "constant"), ("static_item", "constant"), ("type_item", "type")):
            for item in node.find_all(kind=rkind):
                if _is_nested_inside(item, forbidden) or _is_rust_test_or_private_mod_item(item):
                    continue
                rname = _extract_sg_node_name(item, lang)
                if rname and rname != "_":
                    _append_sym(rname, sym_kind, item, _compact_variable_signature(item.text()))

    elif lang == "go":
        forbidden = all_fn_kinds | frozenset({"func_literal", "block"})
        for spec in node.find_all(kind="const_spec"):
            if _is_nested_inside(spec, forbidden):
                continue
            sig = _compact_variable_signature(f"const {spec.text()}")
            for ch in spec.children():
                if ch.kind() == "=" or ch.kind().endswith("_type") or ch.kind() == "type_identifier":
                    break
                if ch.kind() == "identifier":
                    _append_sym(ch.text().strip(), "constant", spec, sig)
        for spec in node.find_all(kind="var_spec"):
            if _is_nested_inside(spec, forbidden):
                continue
            sig = _compact_variable_signature(f"var {spec.text()}")
            for ch in spec.children():
                if ch.kind() == "=" or ch.kind().endswith("_type") or ch.kind() == "type_identifier":
                    break
                if ch.kind() == "identifier":
                    vname = ch.text().strip()
                    if vname and vname[0].isupper():
                        _append_sym(vname, "constant", spec, sig)
        for alias in node.find_all(kind="type_alias"):
            if _is_nested_inside(alias, forbidden):
                continue
            aname = _extract_sg_node_name(alias, lang)
            if aname:
                _append_sym(aname, "type", alias, _compact_variable_signature(f"type {alias.text()}"))

    elif lang == "ruby":
        forbidden = all_fn_kinds | frozenset({"block", "do_block", "lambda"})

        def _ruby_enclosing_chain(ast_node: Any) -> str | None:
            parts: list[str] = []
            anc = ast_node.parent()
            while anc is not None:
                if anc.kind() in ("class", "module"):
                    nm = _extract_sg_node_name(anc, lang)
                    if nm:
                        parts.append(nm)
                anc = anc.parent()
            return "::".join(reversed(parts)) if parts else None

        private_rb_consts: set[tuple[str | None, str]] = set()
        for call in node.find_all(kind="call"):
            m_field = call.field("method")
            if m_field is None or m_field.text().strip() != "private_constant":
                continue
            parent_scope = _ruby_enclosing_chain(call)
            args = call.field("arguments")
            if args is not None:
                for sym_lit in args.find_all(kind="simple_symbol"):
                    private_rb_consts.add((parent_scope, sym_lit.text().lstrip(":").strip()))
                for delim_sym in args.find_all(kind="delimited_symbol"):
                    sc = "".join(c.text() for c in delim_sym.children() if c.kind() == "string_content").strip()
                    if sc:
                        private_rb_consts.add((parent_scope, sc))
                for bare_sym in args.find_all(kind="bare_symbol"):
                    bs = bare_sym.text().strip()
                    if bs:
                        private_rb_consts.add((parent_scope, bs))
                for str_lit in args.find_all(kind="string"):
                    sc = "".join(c.text() for c in str_lit.children() if c.kind() == "string_content").strip()
                    if sc:
                        private_rb_consts.add((parent_scope, sc))
        for assign in node.find_all(kind="assignment"):
            if _is_nested_inside(assign, forbidden):
                continue
            left = assign.field("left")
            if left is None or left.kind() != "constant":
                continue
            cname = left.text().strip()
            parent_cls = _ruby_enclosing_chain(assign)
            if (parent_cls, cname) in private_rb_consts:
                continue
            _append_sym(
                cname,
                "constant",
                assign,
                _compact_variable_signature(assign.text()),
                parent_symbol=parent_cls,
            )

    elif lang == "kotlin":
        forbidden = all_fn_kinds | frozenset(
            {
                "class_declaration",
                "object_declaration",
                "object_literal",
                "class_body",
                "lambda_literal",
                "anonymous_function",
                "function_body",
                "getter",
                "setter",
                "statements",
            }
        )
        for prop in node.find_all(kind="property_declaration"):
            if _is_nested_inside(prop, forbidden):
                continue
            if not any(c.kind() == "binding_pattern_kind" and c.text().strip() == "val" for c in prop.children()):
                continue
            vdecl = next((c for c in prop.children() if c.kind() == "variable_declaration"), None)
            pname = _extract_sg_node_name(vdecl, lang) if vdecl is not None else _extract_sg_node_name(prop, lang)
            if pname:
                _append_sym(pname, "constant", prop, _compact_variable_signature(prop.text().strip()))
        for ta in node.find_all(kind="type_alias"):
            if _is_nested_inside(ta, forbidden):
                continue
            tname = _extract_sg_node_name(ta, lang)
            if tname:
                _append_sym(tname, "type", ta, _compact_variable_signature(ta.text()))

    elif lang == "swift":
        forbidden = all_fn_kinds | frozenset(
            {
                "class_declaration",
                "protocol_declaration",
                "class_body",
                "function_body",
                "lambda_literal",
                "computed_property",
                "getter",
                "setter",
                "if_statement",
                "do_statement",
                "statements",
            }
        )

        def _swift_pattern_names(pat_node: Any) -> list[str]:
            out_names: list[str] = []
            for ch in pat_node.children():
                ck = ch.kind()
                if ck == "simple_identifier":
                    nm = ch.text().strip()
                    if nm and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", nm):
                        out_names.append(nm)
                elif ck == "pattern":
                    out_names.extend(_swift_pattern_names(ch))
            return out_names

        for prop in node.find_all(kind="property_declaration"):
            if _is_nested_inside(prop, forbidden):
                continue
            if any(c.kind() == "computed_property" for c in prop.children()):
                continue
            if not any(c.kind() == "value_binding_pattern" and c.text().strip() == "let" for c in prop.children()):
                continue
            prop_kids = list(prop.children())
            patterns = [c for c in prop_kids if c.kind() == "pattern"]
            if len(patterns) <= 1:
                sig = _compact_variable_signature(prop.text().strip())
                for ch in patterns:
                    for pname in _swift_pattern_names(ch):
                        _append_sym(pname, "constant", prop, sig)
            else:
                mods_prefix = " ".join(
                    c.text().strip()
                    for c in prop_kids
                    if c.kind() in ("modifiers", "value_binding_pattern") and c.text().strip()
                )
                for idx_k, ch in enumerate(prop_kids):
                    if ch.kind() != "pattern":
                        continue
                    type_part = ""
                    for nxt in prop_kids[idx_k + 1 :]:
                        if nxt.kind() == "pattern":
                            break
                        if nxt.kind() == "type_annotation":
                            type_part = nxt.text().strip()
                            break
                    part_sig = _compact_variable_signature(f"{mods_prefix} {ch.text().strip()}{type_part}".strip())
                    for pname in _swift_pattern_names(ch):
                        _append_sym(pname, "constant", prop, part_sig)
        for ta in node.find_all(kind="typealias_declaration"):
            if _is_nested_inside(ta, forbidden):
                continue
            tname = _extract_sg_node_name(ta, lang)
            if tname:
                _append_sym(tname, "type", ta, _compact_variable_signature(ta.text()))

    elif lang in ("c", "cpp"):
        forbidden = all_fn_kinds | frozenset(
            {
                "class_specifier",
                "struct_specifier",
                "enum_specifier",
                "field_declaration_list",
                "compound_statement",
            }
        )

        def _in_anonymous_cpp_namespace(target: Any) -> bool:
            anc = target.parent()
            while anc is not None:
                if anc.kind() == "namespace_definition":
                    has_name = anc.field("name") is not None or any(
                        c.kind() in ("namespace_identifier", "nested_namespace_specifier", "identifier")
                        for c in anc.children()
                    )
                    if not has_name:
                        return True
                anc = anc.parent()
            return False

        def _unwrap_c_leaf_name(decl_node: Any) -> str | None:
            cur = decl_node
            while cur is not None:
                ck = cur.kind()
                if ck == "qualified_identifier":
                    return None
                if ck in ("identifier", "type_identifier"):
                    return cur.text().strip()
                nxt = cur.field("declarator")
                if nxt is None:
                    nxt = next(
                        (
                            c
                            for c in cur.children()
                            if c.kind() in ("identifier", "type_identifier", "qualified_identifier")
                            or c.kind().endswith("_declarator")
                        ),
                        None,
                    )
                cur = nxt
            return None

        def _declarator_has_const(decl_node: Any) -> bool:
            cur = decl_node.field("declarator") if decl_node.kind() == "init_declarator" else decl_node
            while cur is not None:
                if any(
                    c.kind() == "type_qualifier" and c.text().strip() in ("const", "constexpr") for c in cur.children()
                ):
                    return True
                cur = cur.field("declarator")
            return False

        for decl in node.find_all(kind="declaration"):
            if _is_nested_inside(decl, forbidden) or _in_anonymous_cpp_namespace(decl):
                continue
            if decl.find_all(kind="function_declarator"):
                continue
            top_quals = {c.text().strip() for c in decl.children() if c.kind() == "type_qualifier"}
            has_top_const = bool(top_quals & {"const", "constexpr"})
            decl_kids = [
                c
                for c in decl.children()
                if c.kind() in ("init_declarator", "identifier") or c.kind().endswith("_declarator")
            ]
            if not decl_kids:
                continue
            full_sig = _compact_variable_signature(decl.text())
            decl_prefix = ""
            if len(decl_kids) > 1:
                prefix_parts: list[str] = []
                first_dk = decl_kids[0]
                for ch in decl.children():
                    if ch == first_dk:
                        break
                    prefix_parts.append(ch.text().strip())
                decl_prefix = " ".join(p for p in prefix_parts if p)
            for dk in decl_kids:
                if not has_top_const and not _declarator_has_const(dk):
                    continue
                dname = _unwrap_c_leaf_name(dk)
                if dname and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", dname):
                    item_sig = (
                        _compact_variable_signature(f"{decl_prefix} {dk.text().strip()}") if decl_prefix else full_sig
                    )
                    _append_sym(dname, "constant", decl, item_sig)
        for td in node.find_all(kind="type_definition"):
            if _is_nested_inside(td, forbidden) or _in_anonymous_cpp_namespace(td):
                continue
            td_sig = _compact_variable_signature(td.text())
            td_type = td.field("type")
            td_kids = [
                c
                for c in td.children()
                if c != td_type and (c.kind() == "type_identifier" or c.kind().endswith("_declarator"))
            ]
            for tk in td_kids:
                tname = _unwrap_c_leaf_name(tk)
                if tname and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", tname):
                    _append_sym(tname, "type", td, td_sig)
        if lang == "cpp":
            for al in node.find_all(kind="alias_declaration"):
                if _is_nested_inside(al, forbidden) or _in_anonymous_cpp_namespace(al):
                    continue
                aname = _extract_sg_node_name(al, lang)
                if aname:
                    _append_sym(aname, "type", al, _compact_variable_signature(al.text()))
