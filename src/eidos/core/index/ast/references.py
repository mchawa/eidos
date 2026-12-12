"""Polyglot AST call, instantiation, and inheritance reference-site extraction (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.php import extract_php_references
from eidos.core.index.ast.preprocess import (
    _C_CONTROL_KEYWORDS,
    AST_LANGUAGE_MAP,
    MAX_REFS_PER_FILE,
    SymbolReference,
    _blank_cpp_export_macros,
    _extract_c_declarator_name,
    _extract_sfc_script_blocks,
    _extract_sg_node_name,
    _strip_nested_angle_brackets,
    _strip_nested_square_brackets,
    is_valid_reference_name,
    parse_sg_root,
)


def enclosing_caller_symbol(node: Any, lang: str = "") -> str:
    """Resolve enclosing ``Class.method`` / ``func`` / ``Class`` symbol for a reference site."""
    fn_name = ""
    cls_name = ""
    anc = node.parent()
    while anc is not None:
        k = anc.kind()
        if not fn_name and k in (
            "function_definition",
            "function_declaration",
            "generator_function_declaration",
            "method_definition",
            "method_declaration",
            "function_item",
            "method",
            "singleton_method",
            "constructor_declaration",
        ):
            fn_name = _extract_sg_node_name(anc, lang) or ""
            if lang == "go" and k == "method_declaration" and not cls_name:
                recv = anc.field("receiver")
                if recv is not None:
                    recv_clean = _strip_nested_square_brackets(recv.text())
                    m = re.search(r"\*?([A-Za-z_][A-Za-z0-9_]*)\s*\)", recv_clean)
                    if m:
                        cls_name = m.group(1)
            elif lang == "cpp" and k == "function_definition" and not cls_name:
                decl_name = _extract_c_declarator_name(anc)
                if decl_name and "::" in decl_name:
                    qual_prefix, leaf_fn = decl_name.rsplit("::", 1)
                    if leaf_fn.strip():
                        fn_name = leaf_fn.strip()
                    qual_no_tpl = qual_prefix
                    while True:
                        stripped_tpl = re.sub(r"<[^<>]*>", "", qual_no_tpl)
                        if stripped_tpl == qual_no_tpl:
                            break
                        qual_no_tpl = stripped_tpl
                    qual_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", qual_no_tpl)
                    if qual_tokens:
                        cls_name = qual_tokens[-1]
        elif not fn_name and k in ("arrow_function", "function_expression", "function", "generator_function"):
            holder = anc.parent()
            while holder is not None and holder.kind() in (
                "parenthesized_expression",
                "as_expression",
                "satisfies_expression",
            ):
                holder = holder.parent()
            if holder is not None and holder.kind() in (
                "variable_declarator",
                "public_field_definition",
                "field_definition",
            ):
                name_node = holder.field("name") or holder.field("property")
                if name_node is not None and name_node.kind() in ("identifier", "property_identifier"):
                    fn_name = name_node.text().strip()
            if not fn_name and k in ("function_expression", "function", "generator_function"):
                fn_name = _extract_sg_node_name(anc, lang) or ""
        elif not cls_name and k in (
            "class_definition",
            "class_declaration",
            "abstract_class_declaration",
            "object_declaration",
            "class_specifier",
            "struct_specifier",
            "struct_declaration",
            "record_declaration",
            "interface_declaration",
            "protocol_declaration",
            "trait_item",
            "impl_item",
            "class",
            "module",
        ):
            if k == "impl_item":
                impl_type = anc.field("type")
                if impl_type is not None:
                    raw_impl_type = impl_type.text().strip()
                    while "<" in raw_impl_type and ">" in raw_impl_type:
                        stripped_type = re.sub(r"<[^<>]*>", "", raw_impl_type)
                        if stripped_type == raw_impl_type:
                            break
                        raw_impl_type = stripped_type
                    type_tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", raw_impl_type)
                    cls_name = type_tokens[-1] if type_tokens else ""
            else:
                cls_name = _extract_sg_node_name(anc, lang) or ""
        anc = anc.parent()
    if cls_name and fn_name:
        return f"{cls_name}.{fn_name}"
    return fn_name or cls_name


def extract_callee_leaf(expr_text: str) -> str:
    """Extract the trailing identifier leaf from a call or type expression (safe on chained/turbofish calls)."""
    clean = expr_text.strip()
    if not clean:
        return ""
    # Strip trailing balanced generic arguments (`::<T>` / `<T>` / nested `<A<B>>`) without truncating chained receivers
    while clean.endswith(">"):
        if len(clean) >= 2 and clean[-2] in ("-", "="):
            break
        angle_depth = 0
        open_idx = -1
        for i in range(len(clean) - 1, -1, -1):
            ch = clean[i]
            if ch == ">":
                if i > 0 and clean[i - 1] in ("-", "="):
                    continue
                angle_depth += 1
            elif ch == "<":
                angle_depth -= 1
                if angle_depth == 0:
                    open_idx = i
                    break
        if open_idx < 0:
            break
        prefix = clean[:open_idx].rstrip()
        if prefix.endswith("::"):
            prefix = prefix[:-2].rstrip()
        if prefix == clean:
            break
        clean = prefix
    # Extract the last member/path segment outside trailing call/index/generic syntax
    best_sep = -1
    paren_depth = 0
    angle_depth = 0
    for i, ch in enumerate(clean):
        if ch in "([":
            paren_depth += 1
        elif ch in ")]" and paren_depth > 0:
            paren_depth -= 1
        elif ch == "<" and paren_depth == 0:
            angle_depth += 1
        elif ch == ">" and paren_depth == 0 and angle_depth > 0 and (i == 0 or clean[i - 1] not in ("-", "=")):
            angle_depth -= 1
        elif paren_depth == 0 and angle_depth == 0:
            if ch == ":":
                rest_after = clean[i + 2 :] if clean.startswith("::", i) else clean[i + 1 :]
                if rest_after.lstrip().startswith("<"):
                    continue
                best_sep = i
            elif ch == "." or (ch == ">" and i > 0 and clean[i - 1] == "-"):
                best_sep = i
    tail = clean[best_sep + 1 :] if best_sep >= 0 else clean
    tail = _strip_nested_angle_brackets(tail)
    tail = tail.split("<", 1)[0].split("(", 1)[0].split("[", 1)[0].strip()
    return tail.lstrip("*&!?:").rstrip(":")


def resolve_callee_node_name(callee_node: Any) -> str:
    """Resolve the exact trailing identifier from an AST callee expression node (handles chains & turbofish)."""
    cur = callee_node
    for _ in range(6):
        if cur is None:
            return ""
        k = cur.kind()
        if k in ("generic_function", "template_function", "generic_name", "type_instantiation_expression"):
            inner = cur.field("function") or cur.field("name")
            if inner is not None:
                cur = inner
                continue
        if k == "attribute":
            attr = cur.field("attribute")
            if attr is not None:
                return attr.text().strip()
        elif k == "member_expression":
            prop = cur.field("property")
            if prop is not None:
                return prop.text().strip()
        elif k in ("field_expression", "selector_expression"):
            fld = cur.field("field")
            if fld is not None:
                return fld.text().strip()
        elif k in ("member_access_expression", "scoped_identifier", "qualified_identifier"):
            nm = cur.field("name")
            if nm is not None:
                return nm.text().strip()
        elif k == "navigation_expression":
            suffixes = [c for c in cur.children() if c.kind() == "navigation_suffix"]
            if suffixes:
                return extract_callee_leaf(suffixes[-1].text())
        break
    return extract_callee_leaf(cur.text()) if cur is not None else ""


def extract_sg_references_from_block(
    block_text: str,
    sg_lang: str,
    *,
    line_offset: int = 0,
    max_refs: int = MAX_REFS_PER_FILE,
) -> list[SymbolReference]:
    if max_refs <= 0:
        return []
    parse_block = _blank_cpp_export_macros(block_text) if sg_lang in ("c", "cpp") else block_text
    try:
        root = parse_sg_root(parse_block, sg_lang).root()
    except (RuntimeError, ValueError):
        return []

    refs: list[SymbolReference] = []
    seen: set[tuple[str, str, str, int]] = set()

    def _add(caller: str, raw_name: str, ref_kind: str, line_num: int) -> bool:
        leaf = extract_callee_leaf(raw_name)
        if not is_valid_reference_name(leaf) or leaf in _C_CONTROL_KEYWORDS:
            return False
        key = (caller, leaf, ref_kind, line_num)
        if key in seen:
            return False
        seen.add(key)
        refs.append(
            SymbolReference(
                caller_symbol=caller,
                referenced_symbol=leaf,
                ref_kind=ref_kind,
                line_num=line_num,
            )
        )
        return len(refs) >= max_refs

    def _safe_find_all(parent: Any, kind: str) -> list[Any]:
        try:
            return list(parent.find_all(kind=kind))
        except RuntimeError:
            return []

    # 1. Function / method calls (plus Ruby `ClassName.new` instantiations)
    call_kinds_by_lang: dict[str, tuple[str, ...]] = {
        "python": ("call",),
        "typescript": ("call_expression",),
        "tsx": ("call_expression",),
        "javascript": ("call_expression",),
        "jsx": ("call_expression",),
        "go": ("call_expression",),
        "rust": ("call_expression",),
        "c": ("call_expression",),
        "cpp": ("call_expression",),
        "kotlin": ("call_expression",),
        "swift": ("call_expression",),
        "java": ("method_invocation",),
        "csharp": ("invocation_expression",),
        "ruby": ("call", "method_call"),
    }
    for ckind in call_kinds_by_lang.get(sg_lang, ("call_expression",)):
        for cnode in _safe_find_all(root, ckind):
            line_num = cnode.range().start.line + 1 + line_offset
            caller = enclosing_caller_symbol(cnode, sg_lang)
            if sg_lang == "ruby":
                method_node = cnode.field("method")
                recv_node = cnode.field("receiver")
                if method_node is not None and method_node.text().strip() == "new" and recv_node is not None:
                    if _add(caller, recv_node.text(), "instantiation", line_num):
                        return refs
                    continue
            callee_node = cnode.field("function") or cnode.field("name") or cnode.field("method")
            if callee_node is None:
                children = list(cnode.children())
                callee_node = children[0] if children else None
            if callee_node is None:
                continue
            callee_name = resolve_callee_node_name(callee_node)
            if _add(caller, callee_name, "call", line_num):
                return refs

    # 2. Instantiations (`new Foo()`, `Foo{...}`)
    inst_kinds_by_lang: dict[str, tuple[str, ...]] = {
        "typescript": ("new_expression",),
        "tsx": ("new_expression",),
        "javascript": ("new_expression",),
        "jsx": ("new_expression",),
        "cpp": ("new_expression",),
        "java": ("object_creation_expression",),
        "csharp": ("object_creation_expression",),
        "rust": ("struct_expression",),
        "go": ("composite_literal",),
    }
    for ikind in inst_kinds_by_lang.get(sg_lang, ()):
        for inode in _safe_find_all(root, ikind):
            target_node = inode.field("constructor") or inode.field("type") or inode.field("name")
            if target_node is None:
                continue
            line_num = inode.range().start.line + 1 + line_offset
            caller = enclosing_caller_symbol(inode, sg_lang)
            if _add(caller, target_node.text(), "instantiation", line_num):
                return refs

    # 3. Inheritance / base class / trait implementation clauses
    if sg_lang == "python":
        for cls_node in _safe_find_all(root, "class_definition"):
            caller = _extract_sg_node_name(cls_node, sg_lang) or ""
            sup = cls_node.field("superclasses")
            if sup is None:
                continue
            for ch in sup.children():
                if ch.kind() in ("identifier", "attribute", "subscript") and _add(
                    caller, ch.text(), "inheritance", ch.range().start.line + 1 + line_offset
                ):
                    return refs
    elif sg_lang == "rust":
        for impl_node in _safe_find_all(root, "impl_item"):
            trait_node = impl_node.field("trait")
            type_node = impl_node.field("type")
            if trait_node is not None:
                caller = ""
                if type_node is not None:
                    raw_t = type_node.text().strip()
                    while "<" in raw_t and ">" in raw_t:
                        stripped_t = re.sub(r"<[^<>]*>", "", raw_t)
                        if stripped_t == raw_t:
                            break
                        raw_t = stripped_t
                    t_toks = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", re.sub(r"'[A-Za-z_][A-Za-z0-9_]*", " ", raw_t))
                    t_toks = [t for t in t_toks if t not in ("mut", "const", "dyn")]
                    caller = t_toks[-1] if t_toks else ""
                if _add(caller, trait_node.text(), "inheritance", trait_node.range().start.line + 1 + line_offset):
                    return refs
    else:
        inheritance_kinds_by_lang: dict[str, tuple[str, ...]] = {
            "typescript": ("extends_clause", "extends_type_clause", "implements_clause"),
            "tsx": ("extends_clause", "extends_type_clause", "implements_clause"),
            "javascript": ("class_heritage",),
            "jsx": ("class_heritage",),
            "java": ("superclass", "super_interfaces", "extends_interfaces"),
            "csharp": ("base_list",),
            "cpp": ("base_class_clause",),
            "kotlin": ("delegation_specifier",),
            "swift": ("inheritance_specifier",),
            "ruby": ("superclass",),
        }
        ident_kinds = ("type_identifier", "identifier", "property_identifier", "constant")
        qual_parent_kinds = (
            "scoped_type_identifier",
            "scoped_identifier",
            "qualified_name",
            "alias_qualified_name",
            "nested_type_identifier",
            "member_expression",
            "scope_resolution",
            "user_type",
        )
        type_arg_kinds = (
            "type_arguments",
            "type_argument_list",
            "template_argument_list",
            "generic_argument_list",
        )
        for hkind in inheritance_kinds_by_lang.get(sg_lang, ()):
            for hnode in _safe_find_all(root, hkind):
                caller = enclosing_caller_symbol(hnode, sg_lang)
                for ik in ident_kinds:
                    for ident in _safe_find_all(hnode, ik):
                        # Skip namespace/package prefix identifiers inside qualified type names (e.g. `com.acme.Base`)
                        # and runtime constructor value arguments inside base-class invocations (e.g. `: Base(cfg)`).
                        skip_prefix = False
                        p_chk = ident.parent()
                        while p_chk is not None and p_chk != hnode:
                            if p_chk.kind() in ("value_arguments", "argument_list"):
                                skip_prefix = True
                                break
                            if p_chk.kind() in type_arg_kinds:
                                break
                            if p_chk.kind() in qual_parent_kinds:
                                p_name = p_chk.field("name") or p_chk.field("property")
                                if p_name is not None and p_name.range().start != ident.range().start:
                                    skip_prefix = True
                                    break
                                if p_name is None:
                                    # Fallback: rightmost identifier child in qualified_name / scoped_type_identifier
                                    named_kids = [
                                        c
                                        for c in p_chk.children()
                                        if c.kind() in ident_kinds or c.kind() in qual_parent_kinds
                                    ]
                                    if named_kids and named_kids[-1].range().start != ident.range().start:
                                        skip_prefix = True
                                        break
                            p_chk = p_chk.parent()
                        if skip_prefix:
                            continue
                        # Tag identifiers nested inside generic type arguments as `type_ref` rather than `inheritance`
                        is_type_arg = False
                        p_anc = ident.parent()
                        while p_anc is not None and p_anc != hnode:
                            if p_anc.kind() in type_arg_kinds:
                                is_type_arg = True
                                break
                            p_anc = p_anc.parent()
                        rkind = "type_ref" if is_type_arg else "inheritance"
                        if _add(caller, ident.text(), rkind, ident.range().start.line + 1 + line_offset):
                            return refs

    return refs


def extract_polyglot_references(
    file_path: Path | str,
    content: str | None = None,
    *,
    max_refs: int = MAX_REFS_PER_FILE,
) -> list[SymbolReference]:
    """Extract polyglot AST call, instantiation, and inheritance symbol references."""
    p = Path(file_path)
    lang = AST_LANGUAGE_MAP.get(p.suffix.lower())
    if not lang:
        return []

    if content is None:
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []

    if lang == "php":
        return extract_php_references(str(p), content, max_refs=max_refs)
    if lang in ("vue", "svelte"):
        refs: list[SymbolReference] = []
        for block_text, line_offset in _extract_sfc_script_blocks(content):
            remaining = max_refs - len(refs)
            if remaining <= 0:
                break
            refs.extend(
                extract_sg_references_from_block(
                    block_text,
                    "tsx",
                    line_offset=line_offset,
                    max_refs=remaining,
                )
            )
        return refs

    return extract_sg_references_from_block(content, lang, max_refs=max_refs)
