"""PHP-specific static AST extraction: namespace-qualified symbols, imports, and PHPUnit/Pest test discovery (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.preprocess import CodeSymbol, parse_sg_root

_PHP_CLASS_KINDS = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "trait_declaration",
        "enum_declaration",
    }
)

_PHP_BUILTIN_TYPES = frozenset(
    {
        "self",
        "parent",
        "static",
        "int",
        "float",
        "string",
        "bool",
        "array",
        "object",
        "callable",
        "iterable",
        "mixed",
        "void",
        "never",
        "null",
        "true",
        "false",
        "resource",
    }
)

_PHP_GUARD_KINDS = frozenset(
    {
        "if_statement",
        "switch_statement",
        "match_expression",
        "conditional_expression",
        "while_statement",
        "for_statement",
        "foreach_statement",
        "do_statement",
        "catch_clause",
        "anonymous_function",
        "arrow_function",
        "function_definition",
    }
)

_PHP_INCLUDE_KINDS = (
    "require_expression",
    "require_once_expression",
    "include_expression",
    "include_once_expression",
)

_PHP_REFERENCE_KINDS = (
    "base_clause",
    "class_interface_clause",
    "use_declaration",
    "named_type",
    "object_creation_expression",
    "attribute",
)

_PHP_SCOPED_ACCESS_KINDS = (
    "scoped_call_expression",
    "class_constant_access_expression",
    "scoped_property_access_expression",
)

_PHP_TEST_ATTR_FQN = "phpunit\\framework\\attributes\\test"


def _php_root(content: str) -> Any:
    """Parse PHP source with normalized line endings so line coordinates stay consistent on CRLF input."""
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    return parse_sg_root(normalized, "php").root()


def _php_name(node: Any) -> str:
    name = node.field("name") or node.field("function")
    return name.text().strip() if name is not None else ""


def _php_ancestors(node: Any) -> list[Any]:
    out: list[Any] = []
    parent = node.parent()
    while parent is not None:
        out.append(parent)
        parent = parent.parent()
    return out


def _php_namespace(node: Any) -> str:
    """Resolve lexical PHP namespace across braced (`namespace Foo {}`) and semicolon (`namespace Foo;`) forms."""
    current = node
    while current.parent() is not None:
        parent = current.parent()
        if parent.kind() == "namespace_definition":
            names = [c.text().strip() for c in parent.children() if c.kind() == "namespace_name"]
            return names[0] if names else ""
        preceding_ns: str | None = None
        cur_start = current.range().start.index
        for sibling in parent.children():
            if sibling.range().start.index >= cur_start:
                break
            if sibling.kind() == "namespace_definition":
                names = [c.text().strip() for c in sibling.children() if c.kind() == "namespace_name"]
                preceding_ns = names[0] if names else ""
        if preceding_ns is not None:
            return preceding_ns
        current = parent
    return ""


def _php_qualified(node: Any) -> str:
    return "\\".join(filter(None, (_php_namespace(node), _php_name(node))))


def _php_visibility(node: Any) -> str:
    """Return read visibility (`public`, `protected`, or `private`), ignoring asymmetric write-only `*(set)` modifiers."""
    for child in node.children():
        if child.kind() == "visibility_modifier" and "(set)" not in child.text().replace(" ", ""):
            return child.text().strip().lower()
    return "public"


_MAX_PHP_TOKEN_NODES = 100_000


def _php_tokens(node: Any) -> str:
    """Normalize declaration tokens while excluding comments, method bodies, and executable property hook bodies."""
    tokens: list[str] = []
    stack: list[Any] = [node]
    visited = 0
    while stack:
        visited += 1
        if visited > _MAX_PHP_TOKEN_NODES:
            break
        cur = stack.pop()
        kind = cur.kind()
        if kind == "comment":
            continue
        if kind in {"string", "encapsed_string", "heredoc", "nowdoc"}:
            raw_text = cur.text()
            if raw_text:
                tokens.append(raw_text)
            continue
        children = cur.children()
        if kind == "property_hook":
            kept_children: list[Any] = []
            for child in children:
                ckind = child.kind()
                if ckind in {"compound_statement", "=>"}:
                    break
                if ckind != ";":
                    kept_children.append(child)
            if kept_children:
                stack.extend(reversed(kept_children))
            continue
        if kind in {"method_declaration", "function_definition"}:
            children = [c for c in children if c.kind() != "compound_statement"]
        if not children:
            tok = cur.text().strip()
            if tok:
                tokens.append(tok)
            continue
        stack.extend(reversed(children))
    return " ".join(tokens)


def _php_preceding_comments(node: Any) -> list[str]:
    """Return immediately preceding comment AST sibling texts attached to ``node`` in source order."""
    parent = node.parent()
    if parent is None:
        return []
    siblings = parent.children()
    target_start = node.range().start.index
    idx = -1
    for i, sib in enumerate(siblings):
        if sib.range().start.index == target_start and sib.range().end.index == node.range().end.index:
            idx = i
            break
    if idx <= 0:
        return []
    comments: list[str] = []
    expected_line = node.range().start.line
    for i in range(idx - 1, -1, -1):
        sib = siblings[i]
        if sib.kind() == "comment":
            if expected_line - sib.range().end.line <= 1:
                comments.append(sib.text().strip())
                expected_line = sib.range().start.line
            else:
                break
        elif sib.kind() in {"attribute_list"}:
            expected_line = sib.range().start.line
        else:
            break
    comments.reverse()
    return comments


def _php_doc(node: Any) -> str:
    """Extract immediately preceding PHPDoc (`/** ... */`) or comment lines attached to ``node``."""
    return "\n".join(_php_preceding_comments(node))


def _php_phpdoc_only(node: Any) -> str | None:
    """Return cleaned PHPDoc block (`/** ... */`) immediately preceding ``node``, even if followed by ``//`` or ``#`` comments."""
    comments = _php_preceding_comments(node)
    for raw_cmt in reversed(comments):
        doc = raw_cmt.strip()
        if len(doc) >= 5 and doc.startswith("/**") and doc.endswith("*/"):
            inner = doc[3:-2]
            cleaned_lines = [re.sub(r"^\s*\*\s?", "", ln).rstrip() for ln in inner.splitlines()]
            cleaned = "\n".join(cleaned_lines).strip()
            if cleaned:
                return cleaned
    return None


def _php_literal(node: Any) -> str | None:
    """Decode a static PHP string literal without variable interpolation or unsupported escapes."""
    if node.kind() not in {"string", "encapsed_string"} or node.find_all(kind="variable_name"):
        return None
    text = node.text()
    if len(text) < 2:
        return None
    if text[0] == "'":
        return re.sub(r"\\([\\'])", r"\1", text[1:-1])
    if text[0] != '"':
        return None
    body = text[1:-1]
    escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "$": "$"}
    if not re.fullmatch(r'(?:[^\\]+|\\[nrt\\"$])*', body):
        return None
    return re.sub(r'\\([nrt\\"$])', lambda m: escapes[m.group(1)], body)


def _php_scope_index(node: Any, root: Any) -> int:
    for anc in _php_ancestors(node):
        if anc.kind() == "namespace_definition":
            return anc.range().start.index
    cur_start = node.range().start.index
    preceding = [c for c in root.children() if c.kind() == "namespace_definition" and c.range().start.index < cur_start]
    return preceding[-1].range().start.index if preceding else -1


def _php_build_use_alias_table(root: Any) -> dict[tuple[str, int, str], dict[str, str]]:
    """Build ``(namespace, scope_index, category) -> {lower_alias: fqn}`` map once per parsed PHP AST."""
    table: dict[tuple[str, int, str], dict[str, str]] = {}
    for declaration in root.find_all(kind="namespace_use_declaration"):
        ns = _php_namespace(declaration)
        scope_idx = _php_scope_index(declaration, root)
        prefix = next((c.text().strip() for c in declaration.children() if c.kind() == "namespace_name"), "")
        default_cat = next(
            (c.kind().lower() for c in declaration.children() if c.kind().lower() in {"function", "const"}),
            "class",
        )
        for clause in declaration.find_all(kind="namespace_use_clause"):
            clause_cat = next(
                (c.kind().lower() for c in clause.children() if c.kind().lower() in {"function", "const"}),
                default_cat,
            )
            text = re.sub(r"^(?:function|const)\s+", "", clause.text().strip(), flags=re.IGNORECASE).strip()
            parts = re.split(r"\s+as\s+", text, flags=re.IGNORECASE)
            raw_target = parts[0].strip().strip("\\")
            target = "\\".join(filter(None, (prefix.strip("\\"), raw_target))).strip("\\")
            if not target:
                continue
            alias = parts[1].strip() if len(parts) > 1 else target.rsplit("\\", 1)[-1]
            table.setdefault((ns, scope_idx, clause_cat), {})[alias.lower()] = target
    return table


def _php_resolve_name(
    name: str,
    node: Any,
    root: Any,
    category: str = "class",
    alias_table: dict[tuple[str, int, str], dict[str, str]] | None = None,
) -> str:
    """Resolve a PHP symbol name (FQN, relative, aliased, or namespace-local) to canonical FQN without leading ``\\``."""
    clean = name.strip()
    if not clean:
        return ""
    if clean.startswith("\\"):
        return clean.lstrip("\\")
    namespace = _php_namespace(node)
    if clean.lower().startswith("namespace\\"):
        return "\\".join(filter(None, (namespace, clean[10:].lstrip("\\"))))
    first, _, rest = clean.partition("\\")
    table = alias_table if alias_table is not None else _php_build_use_alias_table(root)
    alias = table.get((namespace, _php_scope_index(node, root), category), {}).get(first.lower())
    if alias:
        return "\\".join(filter(None, (alias, rest)))
    return "\\".join(filter(None, (namespace, clean)))


def extract_php_declared_namespaces(content: str) -> list[str]:
    """Extract declared PHP namespace names via Tree-sitter, failing closed on syntax errors."""
    try:
        root = _php_root(content)
    except (RuntimeError, ValueError):
        return []
    if root.find_all(kind="ERROR"):
        return []
    namespaces: list[str] = []
    seen: set[str] = set()
    for nd in root.find_all(kind="namespace_definition"):
        for ch in nd.children():
            if ch.kind() == "namespace_name":
                ns = ch.text().strip().strip("\\")
                if ns and ns not in seen:
                    seen.add(ns)
                    namespaces.append(ns)
    return namespaces


def extract_php_symbols(file_path: str, content: str) -> list[CodeSymbol]:
    """Extract namespace-qualified PHP declarations and normalized API fingerprints, failing closed on syntax errors."""
    try:
        root = _php_root(content)
    except (RuntimeError, ValueError):
        return []
    if root.find_all(kind="ERROR"):
        return []

    target_kinds = (
        "class_declaration",
        "interface_declaration",
        "trait_declaration",
        "enum_declaration",
        "function_definition",
        "method_declaration",
        "property_declaration",
        "property_promotion_parameter",
        "const_declaration",
        "enum_case",
    )
    symbols: list[CodeSymbol] = []
    for node in root.find_all(any=[{"kind": k} for k in target_kinds]):
        ancestors = _php_ancestors(node)
        kind = node.kind()

        # Skip anonymous class members and declarations nested inside functions/closures.
        if any(a.kind() == "anonymous_class" for a in ancestors):
            continue
        if kind == "function_definition" and any(
            a.kind() in {"function_definition", "method_declaration", "anonymous_function", "arrow_function"}
            for a in ancestors
        ):
            continue
        if kind in _PHP_CLASS_KINDS and any(
            a.kind() in {"function_definition", "method_declaration", "anonymous_function", "arrow_function"}
            for a in ancestors
        ):
            continue

        owner = next((a for a in ancestors if a.kind() in _PHP_CLASS_KINDS), None)
        parent_sym = _php_qualified(owner) if owner is not None else None

        if kind == "property_promotion_parameter" and owner is None:
            continue

        vis = _php_visibility(node)
        signature = _php_tokens(node)
        doc = _php_phpdoc_only(node)
        rng = node.range()
        line_start = rng.start.line + 1
        line_end = rng.end.line + 1

        sym_kind = "function"
        names: list[str] = []
        is_public = vis != "private"

        if kind in _PHP_CLASS_KINDS:
            sym_kind = {
                "interface_declaration": "interface",
                "trait_declaration": "interface",
                "enum_declaration": "enum",
            }.get(kind, "class")
            qname = _php_qualified(node)
            names = [qname] if qname else []
            body = next(
                (c for c in node.children() if c.kind() in {"declaration_list", "enum_declaration_list"}),
                None,
            )
            header = " ".join(filter(None, (_php_tokens(c) for c in node.children() if c != body)))
            members: list[str] = []
            if body is not None:
                for member in body.children():
                    if member.kind() in {"{", "}", "comment"}:
                        continue
                    if _php_visibility(member) != "private":
                        mtok = _php_tokens(member)
                        if mtok:
                            members.append(mtok)
                    elif member.kind() == "method_declaration" and _php_name(member).lower() == "__construct":
                        # Public/protected promoted properties on a private constructor remain part of the type surface.
                        params_node = member.field("parameters")
                        if params_node is not None:
                            for param in params_node.find_all(kind="property_promotion_parameter"):
                                if _php_visibility(param) != "private":
                                    ptok = _php_tokens(param)
                                    if ptok:
                                        members.append(ptok)
            signature = f"{header} {{ {' ; '.join(members)} }}"
            is_public = True
        elif kind == "function_definition":
            sym_kind = "function"
            leaf = _php_name(node)
            qname = _php_qualified(node)
            names = [qname] if qname else []
            is_public = bool(leaf) and not leaf.startswith("_")
        elif kind == "method_declaration":
            sym_kind = "method"
            leaf = _php_name(node)
            names = [leaf] if leaf else []
        elif kind == "property_declaration":
            sym_kind = "property"
            names = [
                c.text().strip()
                for element in node.children()
                if element.kind() == "property_element"
                for c in element.children()
                if c.kind() == "variable_name"
            ]
        elif kind == "property_promotion_parameter":
            sym_kind = "property"
            pname_node = node.field("name")
            if pname_node is not None and pname_node.kind() == "variable_name":
                names = [pname_node.text().strip()]
            else:
                direct_var = next((c for c in node.children() if c.kind() == "variable_name"), None)
                names = [direct_var.text().strip()] if direct_var is not None else []
        elif kind == "const_declaration":
            sym_kind = "constant"
            raw_names = [
                (_php_name(c) or (c.children()[0].text().strip() if c.children() else ""))
                for c in node.children()
                if c.kind() == "const_element"
            ]
            if parent_sym is None:
                ns = _php_namespace(node)
                names = ["\\".join(filter(None, (ns, n))) for n in raw_names if n]
                if len(signature) > 200:
                    signature = f"{signature[:197].rstrip()}..."
            else:
                names = [n for n in raw_names if n]
        elif kind == "enum_case":
            sym_kind = "enum_case"
            leaf = _php_name(node)
            names = [leaf] if leaf else []
            is_public = True

        for sym_name in names:
            if not sym_name:
                continue
            sym_public = is_public
            if kind == "const_declaration" and parent_sym is None:
                sym_public = not sym_name.rsplit("\\", 1)[-1].startswith("_")
            symbols.append(
                CodeSymbol(
                    name=sym_name,
                    kind=sym_kind,
                    file_path=file_path,
                    line_start=line_start,
                    line_end=line_end,
                    parent_symbol=parent_sym,
                    signature=signature,
                    docstring=doc,
                    is_public=sym_public,
                    is_boundary_export=sym_public,
                )
            )

    # Extract top-level / namespace-level define("NAME", value) constants outside classes and callables.
    php_ident_seg_re = re.compile(r"^[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*$")
    seen_const_names = {s.name for s in symbols if s.kind == "constant" and s.parent_symbol is None}
    for call in root.find_all(kind="function_call_expression"):
        ancestors = _php_ancestors(call)
        if any(
            a.kind()
            in (
                _PHP_CLASS_KINDS
                | {
                    "anonymous_class",
                    "function_definition",
                    "method_declaration",
                    "anonymous_function",
                    "arrow_function",
                }
            )
            for a in ancestors
        ):
            continue
        fn_node = call.field("function")
        if fn_node is None or fn_node.text().strip().lstrip("\\").lower() != "define":
            continue
        args_node = call.field("arguments")
        if args_node is None:
            continue
        arg_nodes = [c for c in args_node.children() if c.kind() == "argument"]
        if len(arg_nodes) < 2:
            continue
        name_arg = next(
            (a for a in arg_nodes if a.field("name") is not None and a.field("name").text().strip() == "constant_name"),
            None,
        )
        if name_arg is None and arg_nodes[0].field("name") is None:
            name_arg = arg_nodes[0]
        if name_arg is None:
            continue
        lit_node = next((c for c in name_arg.children() if c.kind() in {"string", "encapsed_string"}), None)
        const_name = _php_literal(lit_node) if lit_node is not None else None
        if not const_name:
            continue
        clean_const = const_name.strip().lstrip("\\")
        segs = clean_const.split("\\")
        if not clean_const or not all(php_ident_seg_re.match(seg) for seg in segs) or clean_const in seen_const_names:
            continue
        leaf = segs[-1]
        is_pub = bool(leaf) and not leaf.startswith("_")
        if not is_pub:
            continue
        seen_const_names.add(clean_const)
        rng = call.range()
        sig = _php_tokens(call)
        if len(sig) > 200:
            sig = f"{sig[:197].rstrip()}..."
        parent_stmt = call.parent()
        doc_owner = parent_stmt if (parent_stmt is not None and parent_stmt.kind() == "expression_statement") else call
        symbols.append(
            CodeSymbol(
                name=clean_const,
                kind="constant",
                file_path=file_path,
                line_start=rng.start.line + 1,
                line_end=rng.end.line + 1,
                parent_symbol=None,
                signature=sig,
                docstring=_php_phpdoc_only(doc_owner),
                is_public=is_pub,
                is_boundary_export=is_pub,
            )
        )
    return symbols


def extract_php_imports(path: Path, content: str) -> list[str]:
    """Extract PHP namespace imports, resolved symbol references, and static literal include/require paths."""
    try:
        root = _php_root(content)
    except (RuntimeError, ValueError):
        return []
    if root.find_all(kind="ERROR"):
        return []

    imports: set[str] = set()
    alias_table = _php_build_use_alias_table(root)

    for scoped_aliases in alias_table.values():
        imports.update(scoped_aliases.values())

    def _add_ref(raw_text: str, ref_node: Any, category: str = "class") -> None:
        cleaned = raw_text.strip()
        if not cleaned or cleaned.lstrip("\\").lower() in _PHP_BUILTIN_TYPES:
            return
        resolved = _php_resolve_name(cleaned, ref_node, root, category, alias_table)
        if resolved and resolved.lower() not in _PHP_BUILTIN_TYPES:
            imports.add(resolved)

    for node in root.find_all(any=[{"kind": k} for k in _PHP_REFERENCE_KINDS]):
        for child in node.children():
            if child.kind() in {"name", "qualified_name", "relative_name"}:
                _add_ref(child.text(), node, "class")
                if node.kind() == "attribute":
                    break

    for node in root.find_all(any=[{"kind": k} for k in _PHP_SCOPED_ACCESS_KINDS]):
        scope_node = node.field("scope")
        if scope_node is not None and scope_node.kind() in {"name", "qualified_name", "relative_name"}:
            _add_ref(scope_node.text(), node, "class")

    for bin_node in root.find_all(kind="binary_expression"):
        b_children = [c for c in bin_node.children() if c.kind() != "comment"]
        if len(b_children) == 3 and b_children[1].text().strip().lower() == "instanceof":
            rhs = b_children[2]
            if rhs.kind() in {"name", "qualified_name", "relative_name"}:
                _add_ref(rhs.text(), bin_node, "class")

    for node in root.find_all(kind="qualified_name"):
        if any(a.kind() == "namespace_use_declaration" for a in _php_ancestors(node)):
            continue
        parent = node.parent()
        cat = "function" if parent is not None and parent.kind() == "function_call_expression" else "class"
        _add_ref(node.text(), node, cat)

    def _eval_path_expr(expr: Any, *, max_nodes: int = 8192) -> tuple[str | None, bool]:
        stack: list[Any] = [expr]
        parts: list[str] = []
        used_magic = False
        visited = 0
        while stack:
            cur = stack.pop()
            visited += 1
            if visited > max_nodes:
                return None, False
            ekind = cur.kind()
            if ekind in {"string", "encapsed_string"}:
                lit = _php_literal(cur)
                if lit is None:
                    return None, False
                parts.append(lit)
            elif ekind == "name" and cur.text() == "__DIR__":
                parts.append(".")
                used_magic = True
            elif ekind == "name" and cur.text() == "__FILE__":
                fname = path.name
                parts.append(f"./{fname}" if fname else ".")
                used_magic = True
            elif ekind == "parenthesized_expression":
                inner = [c for c in cur.children() if c.kind() not in {"(", ")"}]
                if len(inner) != 1:
                    return None, False
                stack.append(inner[0])
            elif ekind == "binary_expression":
                children = cur.children()
                if len(children) != 3 or children[1].text() != ".":
                    return None, False
                stack.append(children[2])
                stack.append(children[0])
            else:
                return None, False
        return "".join(parts), used_magic

    for node in root.find_all(any=[{"kind": k} for k in _PHP_INCLUDE_KINDS]):
        children = node.children()
        if not children:
            continue
        value, used_magic = _eval_path_expr(children[-1])
        if not value:
            continue
        if used_magic:
            norm = posixpath.normpath(value.replace("\\", "/"))
            if norm not in (".", "..") and not norm.startswith(("./", "../", "/")):
                norm = f"./{norm}"
            imports.add(norm)
        else:
            imports.add(value)

    return sorted(imports)


def _php_call_args_named(call_node: Any) -> list[tuple[str | None, Any]]:
    """Return ``(named_param_or_None, value_node)`` pairs for a PHP call expression's argument list."""
    args = call_node.field("arguments")
    if args is None:
        return []
    pairs: list[tuple[str | None, Any]] = []
    for ch in args.children():
        if ch.kind() == "argument":
            arg_children = [c for c in ch.children() if c.kind() != "comment"]
            if not arg_children:
                continue
            name_node = ch.field("name")
            param_name = name_node.text().strip().lower() if name_node is not None else None
            pairs.append((param_name, arg_children[-1]))
    return pairs


def _php_call_args(call_node: Any) -> list[Any]:
    return [val for _, val in _php_call_args_named(call_node)]


def _php_disabled_pest_call(node: Any) -> bool:
    """Return True if a Pest `test`/`it`/`describe` call chain carries an unconditional `->skip(...)` or `->todo(...)`."""
    current = node
    while current.parent() is not None and current.parent().kind() == "member_call_expression":
        current = current.parent()
        cname = _php_name(current).lower()
        if cname == "todo":
            return True
        if cname == "skip":
            named_args = _php_call_args_named(current)
            if not named_args:
                return True
            positional = [v for k, v in named_args if k is None]
            by_name = {k: v for k, v in named_args if k is not None}
            if "condition" in by_name:
                cond = by_name["condition"]
                if cond.kind() == "boolean" and cond.text().strip().lower() == "true":
                    return True
                continue
            if positional:
                first = positional[0]
                if first.kind() in {"string", "encapsed_string"}:
                    return True
                if first.kind() == "boolean" and first.text().strip().lower() == "true":
                    return True
                continue
            if "message" in by_name:
                return True
    return False


def _php_has_test_attribute(
    node: Any,
    root: Any,
    alias_table: dict[tuple[str, int, str], dict[str, str]] | None = None,
) -> bool:
    table = alias_table if alias_table is not None else _php_build_use_alias_table(root)
    for attr_list in node.children():
        if attr_list.kind() != "attribute_list":
            continue
        for attr in attr_list.find_all(kind="attribute"):
            attr_name_node = next(
                (c for c in attr.children() if c.kind() in {"name", "qualified_name", "relative_name"}),
                None,
            )
            if attr_name_node is None:
                continue
            raw_name = attr_name_node.text().strip()
            resolved = _php_resolve_name(raw_name, attr, root, "class", table).lower()
            if resolved == _PHP_TEST_ATTR_FQN:
                return True
            # Allow bare unqualified #[Test] only when not explicitly aliased to a non-PHPUnit class
            if "\\" not in raw_name and raw_name.lower() == "test":
                ns = _php_namespace(attr)
                scope_idx = _php_scope_index(attr, root)
                explicit_alias = table.get((ns, scope_idx, "class"), {}).get("test")
                if explicit_alias is None:
                    return True
    return False


def _php_is_unconditionally_skipped_method(method_node: Any) -> bool:
    body = next((c for c in method_node.children() if c.kind() == "compound_statement"), None)
    if body is None:
        return False
    for call in body.find_all(kind="member_call_expression") + body.find_all(kind="scoped_call_expression"):
        if _php_name(call).lower() not in {"marktestskipped", "marktestincomplete"}:
            continue
        guarded = False
        cur = call.parent()
        while cur is not None and cur != method_node:
            if cur.kind() in _PHP_GUARD_KINDS:
                guarded = True
                break
            cur = cur.parent()
        if not guarded:
            return True
    return False


def extract_php_test_spans(content: str) -> list[tuple[str, int, int, str]]:
    """Extract enabled, uniquely named PHPUnit (class + standalone) and Pest test spans with doc/attribute context."""
    try:
        root = _php_root(content)
    except (RuntimeError, ValueError):
        return []
    if root.find_all(kind="ERROR"):
        return []

    # (canonical_name, alias_names, node, text_slice, enabled)
    candidates: list[tuple[str, set[str], Any, str, bool]] = []
    alias_table = _php_build_use_alias_table(root)

    # 1. PHPUnit test methods inside non-abstract named classes
    for method in root.find_all(kind="method_declaration"):
        ancestors = _php_ancestors(method)
        if any(a.kind() == "anonymous_class" for a in ancestors):
            continue
        owner = next((a for a in ancestors if a.kind() == "class_declaration"), None)
        if owner is None:
            continue
        if any(c.kind() == "abstract_modifier" for c in owner.children()):
            continue
        if any(c.kind() == "abstract_modifier" for c in method.children()):
            continue
        if _php_visibility(method) != "public":
            continue
        mname = _php_name(method)
        if not mname:
            continue
        doc = _php_doc(method)
        phpdoc = _php_phpdoc_only(method) or ""
        is_test_method = (
            mname.lower().startswith("test")
            or bool(re.search(r"(?m)^\s*@test(?:\s|$)", phpdoc))
            or _php_has_test_attribute(method, root, alias_table)
        )
        if not is_test_method:
            continue
        disabled = _php_is_unconditionally_skipped_method(method)
        canonical = f"{_php_qualified(owner)}::{mname}"
        aliases = {f"{_php_name(owner)}::{mname}", mname}
        span_text = f"{doc}\n{method.text()}" if doc else method.text()
        candidates.append((canonical, aliases, method, span_text, not disabled))

    # 2. Standalone top-level PHP test functions (`function test_*()`)
    for fn in root.find_all(kind="function_definition"):
        ancestors = _php_ancestors(fn)
        if any(
            a.kind() in {"class_declaration", "method_declaration", "function_definition", "anonymous_function"}
            for a in ancestors
        ):
            continue
        fname = _php_name(fn)
        if not fname or not fname.lower().startswith("test"):
            continue
        doc = _php_doc(fn)
        canonical = _php_qualified(fn)
        aliases = {fname}
        span_text = f"{doc}\n{fn.text()}" if doc else fn.text()
        candidates.append((canonical, aliases, fn, span_text, True))

    # 3. Pest `describe` + `test`/`it` calls with static literal titles
    calls = root.find_all(kind="function_call_expression")
    suites: dict[int, tuple[str, bool]] = {}
    for call in calls:
        if _php_name(call).lower() != "describe":
            continue
        values = _php_call_args(call)
        title = _php_literal(values[0]) if values else None
        if len(values) >= 2 and title is not None and values[1].kind() in {"anonymous_function", "arrow_function"}:
            suites[values[1].range().start.index] = (title, _php_disabled_pest_call(call))

    for call in calls:
        if _php_name(call).lower() not in {"test", "it"}:
            continue
        values = _php_call_args(call)
        title = _php_literal(values[0]) if values else None
        has_closure = len(values) >= 2 and values[1].kind() in {"anonymous_function", "arrow_function"}
        is_higher_order = (
            len(values) == 1 and call.parent() is not None and call.parent().kind() == "member_call_expression"
        )
        if title is None or not (has_closure or is_higher_order):
            continue
        ancestors = _php_ancestors(call)
        scopes: list[str] = []
        disabled = _php_disabled_pest_call(call)
        eligible = True
        for anc in reversed(ancestors):
            if anc.kind() in {"anonymous_function", "arrow_function"}:
                suite = suites.get(anc.range().start.index)
                if suite is None:
                    eligible = False
                    break
                scopes.append(suite[0])
                disabled = disabled or suite[1]
            elif anc.kind() in {"method_declaration", "function_definition"}:
                eligible = False
                break
        if not eligible:
            continue
        canonical = "::".join([*scopes, title])
        stmt = call
        while stmt.parent() is not None and stmt.parent().kind() == "member_call_expression":
            stmt = stmt.parent()
        if stmt.parent() is not None and stmt.parent().kind() == "expression_statement":
            stmt = stmt.parent()
        doc = _php_doc(stmt)
        span_text = f"{doc}\n{stmt.text()}" if doc else stmt.text()
        candidates.append((canonical, {title}, stmt, span_text, not disabled))

    # Count every canonical name and alias across ALL candidates (including disabled ones) so duplicates cannot collide.
    counts: dict[str, int] = {}
    for canonical, aliases, _, _, _ in candidates:
        for name in aliases | {canonical}:
            counts[name] = counts.get(name, 0) + 1

    spans: list[tuple[str, int, int, str]] = []
    for canonical, aliases, node, text, enabled in candidates:
        if not enabled or counts[canonical] != 1:
            continue
        lstart = node.range().start.line + 1
        lend = node.range().end.line + 1
        for name in sorted(aliases | {canonical}):
            if counts[name] == 1:
                spans.append((name, lstart, lend, text))
    return spans


def extract_php_references(
    file_path: str,
    content: str,
    *,
    max_refs: int = 500,
) -> list[Any]:
    """Extract PHP call, instantiation, and inheritance symbol references via ast-grep."""
    from eidos.core.index.ast.preprocess import SymbolReference, is_valid_reference_name

    _ = file_path
    if max_refs <= 0:
        return []
    try:
        root = parse_sg_root(content, "php").root()
    except (RuntimeError, ValueError):
        return []

    def _enclosing_caller(node: Any) -> str:
        fn_name = ""
        cls_name = ""
        anc = node.parent()
        while anc is not None:
            k = anc.kind()
            if not fn_name and k in ("method_declaration", "function_definition"):
                n = anc.field("name")
                if n is not None:
                    fn_name = n.text().strip()
            elif not cls_name and k in (
                "class_declaration",
                "trait_declaration",
                "enum_declaration",
                "interface_declaration",
            ):
                n = anc.field("name")
                if n is not None:
                    cls_name = n.text().strip()
            anc = anc.parent()
        if cls_name and fn_name:
            return f"{cls_name}::{fn_name}"
        return fn_name or cls_name

    def _leaf_ident(raw: str) -> str:
        clean = raw.strip().lstrip("\\")
        if "\\" in clean:
            clean = clean.rsplit("\\", 1)[-1]
        if "::" in clean:
            clean = clean.rsplit("::", 1)[-1]
        if "->" in clean:
            clean = clean.rsplit("->", 1)[-1]
        return clean.strip()

    refs: list[SymbolReference] = []
    seen: set[tuple[str, str, str, int]] = set()

    def _add(caller: str, sym: str, ref_kind: str, line_num: int) -> bool:
        leaf = _leaf_ident(sym)
        if not is_valid_reference_name(leaf):
            return False
        key = (caller, leaf, ref_kind, line_num)
        if key in seen:
            return False
        seen.add(key)
        refs.append(SymbolReference(caller_symbol=caller, referenced_symbol=leaf, ref_kind=ref_kind, line_num=line_num))
        return len(refs) >= max_refs

    for node in root.find_all(kind="function_call_expression"):
        fn = node.field("function")
        if fn is not None and _add(_enclosing_caller(node), fn.text(), "call", node.range().start.line + 1):
            return refs
    for member_kind in ("member_call_expression", "nullsafe_member_call_expression"):
        for node in root.find_all(kind=member_kind):
            nm = node.field("name")
            if nm is not None and _add(_enclosing_caller(node), nm.text(), "call", node.range().start.line + 1):
                return refs
    for node in root.find_all(kind="scoped_call_expression"):
        nm = node.field("name")
        if nm is not None and _add(_enclosing_caller(node), nm.text(), "call", node.range().start.line + 1):
            return refs
    for node in root.find_all(kind="object_creation_expression"):
        for ch in node.children():
            if ch.kind() in ("name", "qualified_name", "relative_name"):
                if _add(_enclosing_caller(node), ch.text(), "instantiation", node.range().start.line + 1):
                    return refs
                break
    for clause_kind in ("base_clause", "class_interface_clause"):
        for clause in root.find_all(kind=clause_kind):
            caller = _enclosing_caller(clause)
            for ch in clause.children():
                if ch.kind() in ("name", "qualified_name", "relative_name") and _add(
                    caller, ch.text(), "inheritance", ch.range().start.line + 1
                ):
                    return refs
    return refs
