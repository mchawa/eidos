"""SgRoot-native polyglot inheritance and re-export AST extraction (CMP-ARCHITECTURE-BOUNDARY-VALIDATOR)."""

from __future__ import annotations

import ast
import contextlib
import re
from typing import Any

from eidos.core.index.ast.preprocess import parse_sg_root
from eidos.core.index.ast.visibility import _extract_ts_exported_names, _is_rust_test_or_private_mod_item

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_POLYGLOT_BASE_LANG_MAP: dict[str, str] = {
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".cs": "csharp",
    ".cpp": "cpp",
    ".c": "c",
    ".h": "cpp",
    ".hpp": "cpp",
    ".swift": "swift",
    ".php": "php",
    ".rb": "ruby",
}

_CLASS_DECL_KINDS: tuple[str, ...] = (
    "class_declaration",
    "abstract_class_declaration",
    "interface_declaration",
    "struct_declaration",
    "record_declaration",
    "enum_declaration",
    "object_declaration",
    "companion_object",
    "class_specifier",
    "struct_specifier",
    "protocol_declaration",
    "trait_item",
    "class",
)

_BASE_CLAUSE_KINDS: frozenset[str] = frozenset(
    {
        "base_list",
        "superclass",
        "super_interfaces",
        "extends_interfaces",
        "class_heritage",
        "extends_clause",
        "implements_clause",
        "extends_type_clause",
        "delegation_specifier",
        "base_class_clause",
        "inheritance_specifier",
        "base_clause",
        "class_interface_clause",
        "trait_bounds",
    }
)

_SKIP_BASE_NODE_KINDS: frozenset[str] = frozenset(
    {
        "lifetime",
        "removed_trait_bound",
        "use_bounds",
        "type_arguments",
        "type_argument_list",
        "template_argument_list",
        "arguments",
        "argument_list",
        "value_arguments",
        "parameters",
        "type_parameters",
        "access_specifier",
        "virtual",
        "modifier",
        "marker_annotation",
        "annotation",
    }
)

_LEAF_IDENT_KINDS: frozenset[str] = frozenset(
    {"identifier", "type_identifier", "property_identifier", "simple_identifier", "constant", "name"}
)

_QUALIFIED_BASE_KINDS: frozenset[str] = frozenset(
    {
        "member_expression",
        "scoped_type_identifier",
        "nested_type_identifier",
        "qualified_name",
        "alias_qualified_name",
        "qualified_identifier",
        "scope_resolution",
    }
)

_SKIP_RUST_USE_NAMES: frozenset[str] = frozenset({"", "_", "*", "self", "super", "crate"})


def _is_comment_node(node: Any) -> bool:
    """Return True for any Tree-sitter comment node kind (comment, line_comment, block_comment, multiline_comment)."""
    from eidos.core.index.ast.preprocess import is_comment_node

    return is_comment_node(node)


def _extract_python_ast_base_name(base_node: ast.AST) -> str | None:
    """Extract the base class leaf identifier from a Python ``ast.ClassDef.bases`` expression."""
    if isinstance(base_node, ast.Name):
        return base_node.id
    if isinstance(base_node, ast.Attribute):
        return base_node.attr
    if isinstance(base_node, ast.Subscript):
        return _extract_python_ast_base_name(base_node.value)
    return None


def _non_comment_named_children(node: Any) -> list[Any]:
    from eidos.core.index.ast.preprocess import non_comment_named_children

    return non_comment_named_children(node)


def _extract_type_leaf(node: Any) -> str | None:
    """Extract the trailing base type identifier from a single AST node without traversing type/call arguments."""
    if node is None or _is_comment_node(node):
        return None
    nk = node.kind()
    if nk in _SKIP_BASE_NODE_KINDS:
        return None
    if nk in _LEAF_IDENT_KINDS:
        txt = node.text().strip()
        return txt if _IDENT_RE.fullmatch(txt) else None
    if nk in _QUALIFIED_BASE_KINDS:
        kids = _non_comment_named_children(node)
        return _extract_type_leaf(kids[-1]) if kids else None
    if nk in (
        "generic_type",
        "generic_name",
        "template_type",
        "dependent_name",
        "instantiation_expression",
        "annotated_type",
        "primary_constructor_base_type",
        "parenthesized_expression",
        "dynamic_type",
    ):
        cand = next((c for c in _non_comment_named_children(node) if c.kind() not in _SKIP_BASE_NODE_KINDS), None)
        return _extract_type_leaf(cand)
    if nk == "user_type":
        # Kotlin/Swift qualified user_type puts dotted type_identifiers as flat siblings before type_arguments.
        leaf_candidates = [
            ch
            for ch in node.children()
            if not _is_comment_node(ch)
            and ch.kind() in ("type_identifier", "simple_identifier", "identifier", "user_type")
        ]
        return _extract_type_leaf(leaf_candidates[-1]) if leaf_candidates else None
    if nk in ("constructor_invocation", "explicit_delegation"):
        cand = next((c for c in _non_comment_named_children(node) if c.kind() == "user_type"), None)
        return _extract_type_leaf(cand)
    if nk == "call_expression":
        return _extract_type_leaf(node.field("function"))
    if nk == "function_type":
        return _extract_type_leaf(node.field("trait"))
    if nk == "higher_ranked_trait_bound":
        return _extract_type_leaf(node.field("type"))
    return None


def _collect_base_clause_leaves(clause_node: Any, sg_lang: str) -> list[str]:
    """Walk a single language base-clause AST subtree and return extracted base leaf identifiers."""
    ck = clause_node.kind()
    leaves: list[str] = []

    if ck == "class_heritage":
        sub_clauses = [
            c
            for c in clause_node.children()
            if not _is_comment_node(c) and c.kind() in ("extends_clause", "implements_clause")
        ]
        if sub_clauses:
            for sc in sub_clauses:
                leaves.extend(_collect_base_clause_leaves(sc, sg_lang))
            return leaves

    if ck in ("super_interfaces", "extends_interfaces"):
        for ch in _non_comment_named_children(clause_node):
            items = _non_comment_named_children(ch) if ch.kind() == "type_list" else [ch]
            for item in items:
                leaf = _extract_type_leaf(item)
                if leaf:
                    leaves.append(leaf)
        return leaves

    if ck == "trait_bounds":

        def _collect_rust_bound_leaves(bnode: Any) -> None:
            if bnode is None or _is_comment_node(bnode):
                return
            bk = bnode.kind()
            if bk in _SKIP_BASE_NODE_KINDS:
                return
            if bk in ("bounded_type", "tuple_type", "parenthesized_type", "dynamic_type"):
                for inner in _non_comment_named_children(bnode):
                    _collect_rust_bound_leaves(inner)
                return
            leaf = _extract_type_leaf(bnode)
            if leaf:
                leaves.append(leaf)

        for ch in _non_comment_named_children(clause_node):
            _collect_rust_bound_leaves(ch)
        return leaves

    for ch in _non_comment_named_children(clause_node):
        if ch.kind() in _SKIP_BASE_NODE_KINDS:
            continue
        leaf = _extract_type_leaf(ch)
        if leaf:
            leaves.append(leaf)
    return leaves


def _php_clean_name(node: Any) -> str:
    """Reconstruct a PHP qualified/relative/simple name from AST leaves while stripping every comment node."""
    if node is None or _is_comment_node(node):
        return ""
    kids = list(node.children())
    if not kids:
        return node.text().strip()
    return "".join(_php_clean_name(k) for k in kids if not _is_comment_node(k)).strip()


def _resolve_php_base_name(raw_php_b: str, php_ns: str, php_scope_aliases: dict[str, str]) -> str:
    """Resolve a PHP base class/interface name against the active namespace and ``use`` alias table."""
    cleaned = raw_php_b.strip()
    if not cleaned:
        return ""
    if cleaned.startswith("\\"):
        return cleaned.lstrip("\\")
    if cleaned.lower().startswith("namespace\\"):
        rel_ns_tail = cleaned.split("\\", 1)[1]
        return f"{php_ns}\\{rel_ns_tail}" if php_ns else rel_ns_tail
    if "\\" not in cleaned and cleaned.lower() in php_scope_aliases:
        return php_scope_aliases[cleaned.lower()]
    if "\\" in cleaned:
        head_b, rest_b = cleaned.split("\\", 1)
        if head_b.lower() in php_scope_aliases:
            return f"{php_scope_aliases[head_b.lower()]}\\{rest_b}"
        return f"{php_ns}\\{cleaned}" if php_ns else cleaned
    return f"{php_ns}\\{cleaned}" if php_ns else cleaned


def _collect_php_scopes(
    root: Any,
) -> tuple[list[tuple[tuple[int, int], str]], dict[tuple[str, int, int], dict[str, str]]]:
    """Collect file-scoped PHP namespaces and ``use`` alias tables keyed by enclosing namespace scope."""
    php_file_namespaces: list[tuple[tuple[int, int], str]] = []
    php_use_aliases_by_scope: dict[tuple[str, int, int], dict[str, str]] = {}

    for top_ch in root.children():
        if top_ch.kind() == "namespace_definition" and top_ch.field("body") is None:
            ns_n = top_ch.field("name")
            ns_txt = _php_clean_name(ns_n).strip("\\") if ns_n is not None else ""
            st = top_ch.range().start
            php_file_namespaces.append(((st.line, st.column), ns_txt))

    for udecl in root.find_all(kind="namespace_use_declaration"):
        decl_children = [c for c in udecl.children() if not _is_comment_node(c)]
        if any(
            c.kind() in ("function", "const") or c.text().strip().lower() in ("function", "const")
            for c in decl_children
        ):
            continue
        _u_ns, u_scope = _php_node_ns_and_scope(udecl, php_file_namespaces)
        scope_map = php_use_aliases_by_scope.setdefault(u_scope, {})
        grp_prefix_node = next((c for c in decl_children if c.kind() == "namespace_name"), None)
        grp_prefix = _php_clean_name(grp_prefix_node).strip("\\") if grp_prefix_node is not None else ""
        for uclause in udecl.find_all(kind="namespace_use_clause"):
            u_children = [c for c in uclause.children() if not _is_comment_node(c)]
            if not u_children:
                continue
            first_tok = u_children[0].text().strip().lower()
            if u_children[0].kind() in ("function", "const") or first_tok in ("function", "const"):
                continue
            tgt_txt = _php_clean_name(u_children[0]).lstrip("\\")
            if not tgt_txt:
                continue
            fqn_u = f"{grp_prefix}\\{tgt_txt}" if grp_prefix else tgt_txt
            alias_u = fqn_u.rsplit("\\", 1)[-1]
            for idx_u, uch in enumerate(u_children):
                if uch.kind() == "as" and idx_u + 1 < len(u_children):
                    alias_u = _php_clean_name(u_children[idx_u + 1])
                    break
            if alias_u:
                scope_map[alias_u.lower()] = fqn_u

    return php_file_namespaces, php_use_aliases_by_scope


def _php_node_ns_and_scope(
    node: Any,
    php_file_namespaces: list[tuple[tuple[int, int], str]],
) -> tuple[str, tuple[str, int, int]]:
    """Return ``(namespace_name, scope_key)`` for an AST node inside braced or file-scoped PHP namespaces."""
    anc = node.parent()
    while anc is not None:
        if anc.kind() == "namespace_definition":
            ns_n = anc.field("name")
            ns_txt = _php_clean_name(ns_n).strip("\\") if ns_n is not None else ""
            st = anc.range().start
            return ns_txt, ("braced", st.line, st.column)
        anc = anc.parent()
    c_pos = (node.range().start.line, node.range().start.column)
    active_ns, active_pos = "", (-1, -1)
    for ns_pos, ns_txt in php_file_namespaces:
        if ns_pos <= c_pos:
            active_ns, active_pos = ns_txt, ns_pos
        else:
            break
    return active_ns, ("file", active_pos[0], active_pos[1])


def _extract_decl_class_names(name_node: Any) -> list[str]:
    """Return comment-free canonical class name(s), including the unqualified leaf for qualified/generic names."""
    if name_node is None or _is_comment_node(name_node):
        return []
    leaf = _extract_type_leaf(name_node)
    toks: list[str] = []

    def _collect_name_toks(n: Any) -> None:
        if _is_comment_node(n) or n.kind() in ("type_arguments", "type_argument_list", "template_argument_list"):
            return
        kids = list(n.children())
        if not kids:
            t = n.text().strip()
            if t:
                toks.append(t)
            return
        for k in kids:
            _collect_name_toks(k)

    _collect_name_toks(name_node)
    clean_full = "".join(toks).strip()
    names: list[str] = []
    if clean_full:
        names.append(clean_full)
    if leaf and leaf not in names:
        names.append(leaf)
    return names


def _extract_go_embedded_leaf(node: Any) -> str | None:
    """Extract the embedded type leaf identifier from a Go struct anonymous field or interface type_elem."""
    if node is None or _is_comment_node(node):
        return None
    nk = node.kind()
    if nk == "type_identifier":
        txt = node.text().strip()
        return txt if _IDENT_RE.fullmatch(txt) else None
    if nk == "pointer_type":
        kids = _non_comment_named_children(node)
        return _extract_go_embedded_leaf(kids[0]) if kids else None
    if nk == "qualified_type":
        return _extract_go_embedded_leaf(node.field("name"))
    if nk == "generic_type":
        return _extract_go_embedded_leaf(node.field("type"))
    if nk == "type_elem":
        kids = _non_comment_named_children(node)
        return _extract_go_embedded_leaf(kids[0]) if len(kids) == 1 else None
    return None


def extract_polyglot_base_classes(source: str, suffix: str) -> dict[str, set[str]]:
    """Extract class/interface/trait/protocol/enum/object/Go-embedded base type names via pure ``SgRoot`` AST traversal."""
    bases_by_class: dict[str, set[str]] = {}
    sg_lang = _POLYGLOT_BASE_LANG_MAP.get(suffix)
    if not sg_lang:
        return bases_by_class
    if sg_lang == "go":
        if "type" not in source or ("struct" not in source and "interface" not in source):
            return bases_by_class
        with contextlib.suppress(RuntimeError, ValueError):
            root = parse_sg_root(source, "go").root()
            for tspec in root.find_all(kind="type_spec"):
                name_node = tspec.field("name")
                type_node = tspec.field("type")
                if name_node is None or type_node is None:
                    continue
                cname = name_node.text().strip()
                if not cname or not _IDENT_RE.fullmatch(cname):
                    continue
                tk = type_node.kind()
                if tk == "struct_type":
                    flist = next((c for c in type_node.children() if c.kind() == "field_declaration_list"), None)
                    if flist is None:
                        continue
                    for fdecl in flist.children():
                        if fdecl.kind() != "field_declaration":
                            continue
                        if any(c.kind() == "field_identifier" for c in fdecl.children()):
                            continue
                        for ch in _non_comment_named_children(fdecl):
                            leaf = _extract_go_embedded_leaf(ch)
                            if leaf:
                                bases_by_class.setdefault(cname, set()).add(leaf)
                                break
                elif tk == "interface_type":
                    for ch in _non_comment_named_children(type_node):
                        if ch.kind() == "type_elem":
                            leaf = _extract_go_embedded_leaf(ch)
                            if leaf:
                                bases_by_class.setdefault(cname, set()).add(leaf)
        return bases_by_class
    if not any(tok in source for tok in (":", "extends", "implements", "<")):
        return bases_by_class

    with contextlib.suppress(RuntimeError, ValueError):
        root = parse_sg_root(source, sg_lang).root()
        php_file_namespaces: list[tuple[tuple[int, int], str]] = []
        php_use_aliases_by_scope: dict[tuple[str, int, int], dict[str, str]] = {}
        if sg_lang == "php":
            php_file_namespaces, php_use_aliases_by_scope = _collect_php_scopes(root)

        for ck in _CLASS_DECL_KINDS:
            with contextlib.suppress(RuntimeError, ValueError):
                for cnode in root.find_all(kind=ck):
                    name_node = cnode.field("name")
                    if name_node is None:
                        name_node = next(
                            (
                                ch
                                for ch in cnode.children()
                                if not _is_comment_node(ch)
                                and ch.kind()
                                in ("type_identifier", "simple_identifier", "identifier", "constant", "user_type")
                            ),
                            None,
                        )
                    class_names = _extract_decl_class_names(name_node)
                    if not class_names:
                        continue
                    cname = class_names[0]

                    php_ns = ""
                    php_scope_aliases: dict[str, str] = {}
                    if sg_lang == "php":
                        php_ns, php_scope = _php_node_ns_and_scope(cnode, php_file_namespaces)
                        php_scope_aliases = php_use_aliases_by_scope.get(php_scope, {})
                    fqn_cname = f"{php_ns}\\{cname}" if (sg_lang == "php" and php_ns) else cname

                    for ch in cnode.children():
                        if _is_comment_node(ch):
                            continue
                        if sg_lang == "rust" and ck == "trait_item" and ch.kind() == "where_clause":
                            for pred in _non_comment_named_children(ch):
                                if pred.kind() != "where_predicate":
                                    continue
                                pred_kids = _non_comment_named_children(pred)
                                left_n = pred.field("left") or (pred_kids[0] if pred_kids else None)
                                if _extract_type_leaf(left_n) != "Self":
                                    continue
                                for bnd in pred_kids:
                                    if bnd.kind() == "trait_bounds":
                                        for base_leaf in _collect_base_clause_leaves(bnd, sg_lang):
                                            for target_cname in class_names:
                                                bases_by_class.setdefault(target_cname, set()).add(base_leaf)
                            continue
                        if ch.kind() not in _BASE_CLAUSE_KINDS:
                            continue
                        if sg_lang == "php":
                            for ref_node in _non_comment_named_children(ch):
                                if ref_node.kind() not in ("name", "qualified_name", "relative_name"):
                                    continue
                                raw_php_b = _php_clean_name(ref_node)
                                resolved_php_b = _resolve_php_base_name(raw_php_b, php_ns, php_scope_aliases)
                                if resolved_php_b:
                                    bases_by_class.setdefault(fqn_cname, set()).add(resolved_php_b)
                                    if fqn_cname != cname:
                                        bases_by_class.setdefault(cname, set()).add(resolved_php_b)
                        else:
                            for base_leaf in _collect_base_clause_leaves(ch, sg_lang):
                                for target_cname in class_names:
                                    bases_by_class.setdefault(target_cname, set()).add(base_leaf)

    return bases_by_class


def _collect_non_comment_tokens(node: Any, out: list[str]) -> None:
    """Collect leaf token texts from an AST subtree while skipping every Tree-sitter comment node."""
    if _is_comment_node(node):
        return
    kids = list(node.children())
    if not kids:
        tok = node.text().strip()
        if tok:
            out.append(tok)
        return
    for ch in kids:
        _collect_non_comment_tokens(ch, out)


def _normalize_rust_visibility(vnode: Any) -> str:
    """Normalize a Rust ``visibility_modifier`` AST node by stripping all comment nodes and collapsing whitespace."""
    toks: list[str] = []
    _collect_non_comment_tokens(vnode, toks)
    joined = " ".join(toks)
    return joined.replace(" ( ", "(").replace(" (", "(").replace("( ", "(").replace(" )", ")")


def _collect_rust_use_node(node: Any, out: set[str], parent_leaf: str = "") -> None:
    """Collect leaf re-exported names from a Rust ``use_declaration`` argument AST subtree."""
    if _is_comment_node(node):
        return
    nk = node.kind()
    if nk == "identifier":
        rname = node.text().strip()
        if rname not in _SKIP_RUST_USE_NAMES:
            out.add(rname)
    elif nk == "scoped_identifier":
        n_node = node.field("name")
        if n_node is not None:
            rname = n_node.text().strip()
            if rname not in _SKIP_RUST_USE_NAMES:
                out.add(rname)
    elif nk == "use_as_clause":
        a_node = node.field("alias")
        if a_node is not None:
            rname = a_node.text().strip()
            if rname not in _SKIP_RUST_USE_NAMES:
                out.add(rname)
    elif nk == "scoped_use_list":
        path_node = node.field("path")
        next_leaf = ""
        if path_node is not None:
            if path_node.kind() == "scoped_identifier":
                path_name_node = path_node.field("name")
                next_leaf = path_name_node.text().strip() if path_name_node is not None else ""
            elif path_node.kind() == "identifier":
                next_leaf = path_node.text().strip()
        list_node = node.field("list")
        if list_node is not None:
            _collect_rust_use_node(list_node, out, next_leaf)
    elif nk == "use_list":
        for ch in node.children():
            if _is_comment_node(ch):
                continue
            if ch.kind() == "self":
                if parent_leaf not in _SKIP_RUST_USE_NAMES:
                    out.add(parent_leaf)
            elif ch.kind() in ("identifier", "scoped_identifier", "use_as_clause", "scoped_use_list", "use_list"):
                _collect_rust_use_node(ch, out, parent_leaf)


def _unwrap_js_parens(node: Any) -> Any:
    """Unwrap nested JS/TS ``parenthesized_expression`` wrappers while skipping comment nodes."""
    cur = node
    while cur is not None and cur.kind() == "parenthesized_expression":
        inner = [c for c in cur.children() if c.kind() not in ("(", ")") and not _is_comment_node(c)]
        cur = inner[0] if inner else None
    return cur


def _extract_js_export_name(node: Any) -> str:
    """Extract an exported symbol name from a JS/TS identifier or ES2022 string ModuleExportName node."""
    if node is None or _is_comment_node(node):
        return ""
    nk = node.kind()
    if nk in ("identifier", "type_identifier", "property_identifier"):
        name = node.text().strip()
        return name if name and name != "default" else ""
    if nk == "string":
        frag = next((c for c in node.children() if c.kind() == "string_fragment"), None)
        raw = frag.text() if frag is not None else node.text().strip()
        if frag is None and len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1]
        name = raw.strip()
        return name if name and name != "default" else ""
    return ""


def _is_module_exports_member(member_node: Any) -> bool:
    """Return True if ``member_node`` is AST ``module.exports`` (comment- and whitespace-tolerant)."""
    if member_node is None or member_node.kind() != "member_expression":
        return False
    obj = member_node.field("object")
    prop = member_node.field("property")
    return (
        obj is not None
        and prop is not None
        and obj.kind() == "identifier"
        and obj.text().strip() == "module"
        and prop.kind() == "property_identifier"
        and prop.text().strip() == "exports"
    )


def _collect_js_pattern_names(pattern_node: Any, out: set[str]) -> None:
    """Recursively collect bound identifier names from JS/TS object/array destructuring patterns."""
    if pattern_node is None or _is_comment_node(pattern_node):
        return
    pk = pattern_node.kind()
    if pk in ("identifier", "shorthand_property_identifier_pattern"):
        name = pattern_node.text().strip()
        if name and name != "default":
            out.add(name)
    elif pk == "pair_pattern":
        _collect_js_pattern_names(pattern_node.field("value"), out)
    elif pk in ("assignment_pattern", "object_assignment_pattern"):
        _collect_js_pattern_names(pattern_node.field("left"), out)
    elif pk in ("rest_pattern", "object_pattern", "array_pattern"):
        for ch in pattern_node.children():
            _collect_js_pattern_names(ch, out)


def _is_top_level_or_umd_assignment(assign_node: Any) -> bool:
    """Return True if ``assign_node`` sits at module top level or inside UMD/conditional wrappers (not regular named functions/classes)."""
    anc = assign_node.parent()
    while anc is not None:
        ak = anc.kind()
        if ak in ("method_definition", "class_declaration", "class"):
            return False
        if ak in ("function_declaration", "generator_function_declaration"):
            return False
        if ak in ("function_expression", "arrow_function", "generator_function"):
            # Allow IIFE wrapper: `(function(...) { ... })(...)` or `!(function...)()`
            p = anc.parent()
            while p is not None and p.kind() == "parenthesized_expression":
                p = p.parent()
            if p is None or p.kind() != "call_expression":
                return False
        anc = anc.parent()
    return True


def _record_cjs_rhs_reexports(rhs_node: Any, out: set[str]) -> None:
    """Extract CommonJS re-exported symbol names from a ``module.exports = <rhs>`` value."""
    rhs = _unwrap_js_parens(rhs_node)
    if rhs is None:
        return
    rk = rhs.kind()
    if rk == "identifier":
        rname = rhs.text().strip()
        if rname:
            out.add(rname)
    elif rk == "member_expression":
        prop = rhs.field("property")
        if prop is not None and prop.kind() == "property_identifier":
            rname = prop.text().strip()
            if rname:
                out.add(rname)
    elif rk == "object":
        for prop in rhs.children():
            if _is_comment_node(prop):
                continue
            pk = prop.kind()
            if pk == "shorthand_property_identifier":
                rname = prop.text().strip()
                if rname:
                    out.add(rname)
            elif pk == "pair":
                rname = _extract_js_export_name(prop.field("key"))
                if rname:
                    out.add(rname)


def extract_polyglot_reexport_names_by_scope(source: str, suffix: str) -> tuple[set[str], set[str]]:
    """Extract ``(container_public, component_public)`` re-exported symbol names from TS/JS and Rust via ``SgRoot``."""
    reexports: set[str] = set()
    if suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"):
        if "export" not in source:
            return reexports, set(reexports)
        sg_lang = (
            "tsx"
            if suffix in (".tsx", ".jsx")
            else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
        )
        with contextlib.suppress(RuntimeError, ValueError):
            root = parse_sg_root(source, sg_lang).root()
            for exp in root.find_all(kind="export_statement"):
                for ch in exp.children():
                    if _is_comment_node(ch):
                        continue
                    ck = ch.kind()
                    if ck == "export_clause":
                        for spec in ch.find_all(kind="export_specifier"):
                            target = spec.field("alias") or spec.field("name")
                            ename = _extract_js_export_name(target)
                            if ename:
                                reexports.add(ename)
                    elif ck == "namespace_export":
                        for id_node in ch.children():
                            ename = _extract_js_export_name(id_node)
                            if ename:
                                reexports.add(ename)
                    elif ck in ("lexical_declaration", "variable_declaration"):
                        for decl in ch.find_all(kind="variable_declarator"):
                            name_n = decl.field("name")
                            if name_n is not None and name_n.kind() in ("object_pattern", "array_pattern"):
                                _collect_js_pattern_names(name_n, reexports)
                    elif ck in ("identifier", "type_identifier", "parenthesized_expression"):
                        unwrapped = _unwrap_js_parens(ch)
                        if unwrapped is not None and unwrapped.kind() in ("identifier", "type_identifier"):
                            ename = _extract_js_export_name(unwrapped)
                            if ename:
                                reexports.add(ename)
            if "exports" in source:
                seen_assign_ids: set[int] = set()
                for assign in root.find_all(kind="assignment_expression"):
                    if assign.range().start.index in seen_assign_ids or not _is_top_level_or_umd_assignment(assign):
                        continue
                    # Skip nested RHS of an already-processed chained assignment
                    parent_n = assign.parent()
                    while parent_n is not None and parent_n.kind() == "parenthesized_expression":
                        parent_n = parent_n.parent()
                    if parent_n is not None and parent_n.kind() == "assignment_expression":
                        continue
                    # Unwrap chained CJS assignments (e.g. exports = module.exports = { ... }).
                    lhs_nodes: list[Any] = []
                    cur_assign: Any = assign
                    final_rhs: Any = None
                    while cur_assign is not None and cur_assign.kind() == "assignment_expression":
                        seen_assign_ids.add(cur_assign.range().start.index)
                        lhs_nodes.append(cur_assign.field("left"))
                        final_rhs = cur_assign.field("right")
                        cur_assign = _unwrap_js_parens(final_rhs)
                    if any(_is_module_exports_member(lhs) for lhs in lhs_nodes):
                        _record_cjs_rhs_reexports(final_rhs, reexports)
                    else:
                        for left in lhs_nodes:
                            if left is None:
                                continue
                            lk = left.kind()
                            if lk == "member_expression":
                                obj = left.field("object")
                                prop = left.field("property")
                                is_exports_target = obj is not None and (
                                    (obj.kind() == "identifier" and obj.text().strip() == "exports")
                                    or _is_module_exports_member(obj)
                                )
                                if is_exports_target and prop is not None and prop.kind() == "property_identifier":
                                    rname = prop.text().strip()
                                    if rname:
                                        reexports.add(rname)
                            elif lk == "subscript_expression":
                                obj = left.field("object")
                                idx_n = left.field("index")
                                is_exports_target = obj is not None and (
                                    (obj.kind() == "identifier" and obj.text().strip() == "exports")
                                    or _is_module_exports_member(obj)
                                )
                                if is_exports_target and idx_n is not None and idx_n.kind() == "string":
                                    rname = _extract_js_export_name(idx_n)
                                    if rname:
                                        reexports.add(rname)
        return reexports, set(reexports)

    if suffix == ".rs":
        pub_reexports: set[str] = set()
        cmp_reexports: set[str] = set()
        if "use" not in source:
            return pub_reexports, cmp_reexports

        with contextlib.suppress(RuntimeError, ValueError):
            rs_root = parse_sg_root(source, "rust").root()
            for udecl in rs_root.find_all(kind="use_declaration"):
                if _is_rust_test_or_private_mod_item(udecl):
                    continue
                vis_node = next((ch for ch in udecl.children() if ch.kind() == "visibility_modifier"), None)
                if vis_node is None:
                    continue
                vis_compact = _normalize_rust_visibility(vis_node)
                if vis_compact in ("pub(self)", "pub(in self)"):
                    continue
                is_container_pub = vis_compact == "pub"
                skip_enclosed = False
                anc = udecl.parent()
                while anc is not None:
                    ak = anc.kind()
                    if ak in ("function_item", "closure_expression", "block"):
                        skip_enclosed = True
                        break
                    if ak == "mod_item":
                        mod_vis = next((ch for ch in anc.children() if ch.kind() == "visibility_modifier"), None)
                        if mod_vis is None:
                            skip_enclosed = True
                            break
                        mod_vis_compact = _normalize_rust_visibility(mod_vis)
                        if mod_vis_compact in ("pub(self)", "pub(in self)"):
                            skip_enclosed = True
                            break
                        if mod_vis_compact != "pub":
                            is_container_pub = False
                    anc = anc.parent()
                if skip_enclosed:
                    continue
                arg = udecl.field("argument")
                if arg is None:
                    continue
                collected: set[str] = set()
                _collect_rust_use_node(arg, collected)
                if is_container_pub:
                    pub_reexports.update(collected)
                    cmp_reexports.update(collected)
                else:
                    cmp_reexports.update(collected)
        return pub_reexports, cmp_reexports

    return reexports, set(reexports)


def extract_polyglot_reexport_names(source: str, suffix: str) -> set[str]:
    """Extract container-public re-exported symbol names from TS/JS barrels and Rust ``pub use``."""
    pub_reexports, _cmp_reexports = extract_polyglot_reexport_names_by_scope(source, suffix)
    return pub_reexports


def _node_is_inside_callable(node: Any, callable_kinds: frozenset[str]) -> bool:
    anc = node.parent()
    while anc is not None:
        if anc.kind() in callable_kinds:
            return True
        anc = anc.parent()
    return False


def _extract_ts_member_ident(node: Any) -> str:
    if node is None or _is_comment_node(node):
        return ""
    nk = node.kind()
    if nk == "private_property_identifier":
        return ""
    if nk in ("property_identifier", "identifier", "type_identifier"):
        txt = node.text().strip()
        return txt if (_IDENT_RE.fullmatch(txt) and not txt.startswith("_")) else ""
    if nk == "string":
        raw = node.text().strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            raw = raw[1:-1].strip()
        return raw if (_IDENT_RE.fullmatch(raw) and not raw.startswith("_")) else ""
    return ""


def _java_decl_modifiers(node: Any) -> set[str]:
    mods: set[str] = set()
    mod_node = next((c for c in node.children() if c.kind() == "modifiers"), None)
    if mod_node is not None:
        for ch in mod_node.children():
            if not ch.is_named():
                tok = ch.text().strip()
                if tok:
                    mods.add(tok)
    return mods


def _extract_polyglot_type_members_by_scope(
    source: str,
    suffix: str,
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """Extract ``(container_public, component_public)`` enum members and class/struct/interface fields for TS/JS, Java, and Go."""
    pub_members: dict[str, set[str]] = {}
    cmp_members: dict[str, set[str]] = {}

    if suffix in (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"):
        if not any(kw in source for kw in ("enum", "class", "interface")):
            return pub_members, cmp_members
        sg_lang = (
            "tsx"
            if suffix in (".tsx", ".jsx")
            else ("typescript" if suffix in (".ts", ".mts", ".cts") else "javascript")
        )
        ts_fn_ancs = frozenset(
            {
                "function_declaration",
                "function_expression",
                "arrow_function",
                "generator_function_declaration",
                "generator_function",
                "method_definition",
            }
        )
        with contextlib.suppress(RuntimeError, ValueError):
            root = parse_sg_root(source, sg_lang).root()
            ts_exports = _extract_ts_exported_names(source, ts_root=root, lang=sg_lang, include_local_names=True)

            def _ts_type_is_exported(tnode: Any, cname: str) -> bool:
                anc = tnode.parent()
                if anc is not None and anc.kind() == "ambient_declaration":
                    anc = anc.parent()
                return (anc is not None and anc.kind() == "export_statement") or cname in ts_exports

            def _record_ts_member(cname: str, mname: str, is_pub: bool) -> None:
                if not mname:
                    return
                cmp_members.setdefault(cname, set()).add(mname)
                if is_pub:
                    pub_members.setdefault(cname, set()).add(mname)

            for enode in root.find_all(kind="enum_declaration"):
                if _node_is_inside_callable(enode, ts_fn_ancs):
                    continue
                cname = _extract_type_leaf(enode.field("name"))
                if not cname or cname.startswith(("_", "#")):
                    continue
                is_pub = _ts_type_is_exported(enode, cname)
                body = enode.field("body") or next((c for c in enode.children() if c.kind() == "enum_body"), None)
                if body is None:
                    continue
                for ch in _non_comment_named_children(body):
                    ck = ch.kind()
                    if ck == "enum_assignment":
                        mnode = ch.field("name") or next(iter(_non_comment_named_children(ch)), None)
                        _record_ts_member(cname, _extract_ts_member_ident(mnode), is_pub)
                    else:
                        _record_ts_member(cname, _extract_ts_member_ident(ch), is_pub)

            for ckind in ("class_declaration", "abstract_class_declaration"):
                for cnode in root.find_all(kind=ckind):
                    if _node_is_inside_callable(cnode, ts_fn_ancs):
                        continue
                    cname = _extract_type_leaf(cnode.field("name"))
                    if not cname or cname.startswith(("_", "#")):
                        continue
                    is_pub = _ts_type_is_exported(cnode, cname)
                    body = cnode.field("body") or next((c for c in cnode.children() if c.kind() == "class_body"), None)
                    if body is None:
                        continue
                    for ch in _non_comment_named_children(body):
                        ck = ch.kind()
                        if ck in ("public_field_definition", "field_definition", "abstract_field_definition"):
                            acc = {c.text().strip() for c in ch.children() if c.kind() == "accessibility_modifier"}
                            if acc & {"private", "protected"}:
                                continue
                            name_n = ch.field("name") or next(
                                (
                                    c
                                    for c in ch.children()
                                    if c.kind() in ("property_identifier", "private_property_identifier", "identifier")
                                ),
                                None,
                            )
                            _record_ts_member(cname, _extract_ts_member_ident(name_n), is_pub)
                        elif ck == "method_definition":
                            mname_n = ch.field("name")
                            if mname_n is None or mname_n.text().strip() != "constructor":
                                continue
                            params = ch.field("parameters") or next(
                                (c for c in ch.children() if c.kind() == "formal_parameters"), None
                            )
                            if params is None:
                                continue
                            for param in _non_comment_named_children(params):
                                if param.kind() not in ("required_parameter", "optional_parameter"):
                                    continue
                                p_acc = {
                                    c.text().strip() for c in param.children() if c.kind() == "accessibility_modifier"
                                }
                                has_ro = any(c.kind() == "readonly" for c in param.children())
                                if (p_acc & {"private", "protected"}) or not ("public" in p_acc or has_ro):
                                    continue
                                pat_n = param.field("pattern") or next(
                                    (c for c in param.children() if c.kind() == "identifier"), None
                                )
                                _record_ts_member(cname, _extract_ts_member_ident(pat_n), is_pub)

            for inode in root.find_all(kind="interface_declaration"):
                if _node_is_inside_callable(inode, ts_fn_ancs):
                    continue
                cname = _extract_type_leaf(inode.field("name"))
                if not cname or cname.startswith(("_", "#")):
                    continue
                is_pub = _ts_type_is_exported(inode, cname)
                body = inode.field("body") or next(
                    (c for c in inode.children() if c.kind() in ("interface_body", "object_type")), None
                )
                if body is None:
                    continue
                for ch in _non_comment_named_children(body):
                    if ch.kind() == "property_signature":
                        _record_ts_member(cname, _extract_ts_member_ident(ch.field("name")), is_pub)
        return pub_members, cmp_members

    if suffix == ".java":
        java_type_kinds = ("enum_declaration", "class_declaration", "interface_declaration", "record_declaration")
        java_fn_ancs = frozenset({"method_declaration", "constructor_declaration", "block"})
        with contextlib.suppress(RuntimeError, ValueError):
            root = parse_sg_root(source, "java").root()

            def _java_enclosing_is_private(tnode: Any) -> bool:
                anc = tnode.parent()
                while anc is not None:
                    if anc.kind() in java_type_kinds and "private" in _java_decl_modifiers(anc):
                        return True
                    anc = anc.parent()
                return False

            def _record_java_fields(cname: str, container: Any) -> None:
                for ch in _non_comment_named_children(container):
                    if ch.kind() not in ("field_declaration", "constant_declaration"):
                        continue
                    if "private" in _java_decl_modifiers(ch):
                        continue
                    for vd in _non_comment_named_children(ch):
                        if vd.kind() != "variable_declarator":
                            continue
                        fn = vd.field("name") or next((c for c in vd.children() if c.kind() == "identifier"), None)
                        fname = fn.text().strip() if fn is not None else ""
                        if fname and _IDENT_RE.fullmatch(fname) and not fname.startswith("_"):
                            pub_members.setdefault(cname, set()).add(fname)
                            cmp_members.setdefault(cname, set()).add(fname)

            for tk in java_type_kinds:
                for tnode in root.find_all(kind=tk):
                    if _node_is_inside_callable(tnode, java_fn_ancs) or _java_enclosing_is_private(tnode):
                        continue
                    if "private" in _java_decl_modifiers(tnode):
                        continue
                    name_n = tnode.field("name")
                    cname = name_n.text().strip() if name_n is not None else ""
                    if not cname or not _IDENT_RE.fullmatch(cname) or cname.startswith("_"):
                        continue
                    body = tnode.field("body")
                    if tk == "enum_declaration" and body is not None:
                        for ch in _non_comment_named_children(body):
                            if ch.kind() == "enum_constant":
                                ec_n = ch.field("name") or next(
                                    (c for c in ch.children() if c.kind() == "identifier"), None
                                )
                                ec_name = ec_n.text().strip() if ec_n is not None else ""
                                if ec_name and _IDENT_RE.fullmatch(ec_name) and not ec_name.startswith("_"):
                                    pub_members.setdefault(cname, set()).add(ec_name)
                                    cmp_members.setdefault(cname, set()).add(ec_name)
                            elif ch.kind() == "enum_body_declarations":
                                _record_java_fields(cname, ch)
                    elif body is not None:
                        _record_java_fields(cname, body)
                    if tk == "record_declaration":
                        params = tnode.field("parameters") or next(
                            (c for c in tnode.children() if c.kind() == "formal_parameters"), None
                        )
                        if params is not None:
                            for param in _non_comment_named_children(params):
                                if param.kind() != "formal_parameter":
                                    continue
                                param_node = param.field("name") or next(
                                    (c for c in reversed(list(param.children())) if c.kind() == "identifier"), None
                                )
                                pname = param_node.text().strip() if param_node is not None else ""
                                if pname and _IDENT_RE.fullmatch(pname) and not pname.startswith("_"):
                                    pub_members.setdefault(cname, set()).add(pname)
                                    cmp_members.setdefault(cname, set()).add(pname)
        return pub_members, cmp_members

    if suffix == ".go":
        if "struct" not in source:
            return pub_members, cmp_members
        with contextlib.suppress(RuntimeError, ValueError):
            root = parse_sg_root(source, "go").root()
            for tspec in root.find_all(kind="type_spec"):
                name_n = tspec.field("name")
                type_n = tspec.field("type")
                if name_n is None or type_n is None or type_n.kind() != "struct_type":
                    continue
                sname = name_n.text().strip()
                if not sname or not _IDENT_RE.fullmatch(sname) or sname.startswith("_"):
                    continue
                pub_struct = sname[0].isupper()
                flist = next((c for c in type_n.children() if c.kind() == "field_declaration_list"), None)
                if flist is None:
                    continue
                for fdecl in flist.children():
                    if fdecl.kind() != "field_declaration":
                        continue
                    fids = [c for c in fdecl.children() if c.kind() == "field_identifier"]
                    if fids:
                        for fi in fids:
                            fname = fi.text().strip()
                            if fname and fname[0].isupper() and _IDENT_RE.fullmatch(fname):
                                cmp_members.setdefault(sname, set()).add(fname)
                                if pub_struct:
                                    pub_members.setdefault(sname, set()).add(fname)
                    else:
                        for ch in _non_comment_named_children(fdecl):
                            emb = _extract_go_embedded_leaf(ch)
                            if emb and emb[0].isupper():
                                cmp_members.setdefault(sname, set()).add(emb)
                                if pub_struct:
                                    pub_members.setdefault(sname, set()).add(emb)
                                break
        return pub_members, cmp_members

    return pub_members, cmp_members
