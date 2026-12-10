"""Canonical polyglot visibility, Rust module scoping, C# xUnit Skip, and TS/JS export analyzer (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from eidos.core.index.ast.lexers import _sg_parse_root_safe

_RUST_CFG_TEST_SIMPLE_RE = re.compile(r"\bcfg\s*\(\s*(?:test|all\s*\([^)]*\btest\b[^)]*\))\s*\)")
_RUST_SELF_VIS_RE = re.compile(r"^pub\s*\(\s*(?:in\s+)?self\s*\)$")

_BOUNDARY_ENTRYPOINT_NAMES = frozenset(
    {
        "__init__.py",
        "main.py",
        "cli.py",
        "index.ts",
        "index.tsx",
        "index.mts",
        "index.cts",
        "index.js",
        "index.jsx",
        "index.mjs",
        "index.cjs",
        "mod.rs",
        "lib.rs",
        "main.rs",
        "main.go",
    }
)
_JS_TS_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"})
_C_CPP_EXTS = frozenset({".c", ".cpp", ".h", ".hpp"})
_JAVA_KT_EXTS = frozenset({".java", ".kt", ".kts"})
_CS_XUNIT_ATTR_NAMES = frozenset({"fact", "factattribute", "theory", "theoryattribute"})
_MODIFIER_KEYWORDS = frozenset({"public", "private", "protected", "internal", "fileprivate", "static", "export", "pub"})


def _extract_ts_decl_name(node: Any) -> str | None:
    name_field = node.field("name")
    if name_field is not None:
        return name_field.text()
    for child in node.children():
        if child.kind() in ("type_identifier", "simple_identifier", "identifier", "property_identifier", "name"):
            return child.text()
    return None


def _unwrap_js_parens(val_node: Any) -> Any:
    """Unwrap nested Tree-sitter parenthesized_expression wrappers around a JS/TS expression."""
    while val_node is not None and val_node.kind() == "parenthesized_expression":
        val_node = next(
            (child for child in val_node.children() if child.kind() not in ("(", ")", "comment")),
            None,
        )
    return val_node


def _collect_ts_pattern_names(pat: Any, out: list[str]) -> None:
    """Recursively collect bound local identifier names from a JS/TS binding pattern AST node."""
    if pat is None:
        return
    kind = pat.kind()
    if kind in ("identifier", "shorthand_property_identifier_pattern"):
        txt = pat.text().strip()
        if txt:
            out.append(txt)
        return
    if kind in ("assignment_pattern", "object_assignment_pattern"):
        _collect_ts_pattern_names(pat.field("left"), out)
        return
    if kind == "pair_pattern":
        _collect_ts_pattern_names(pat.field("value"), out)
        return
    if kind in ("object_pattern", "array_pattern", "rest_pattern"):
        for child in pat.children():
            if child.kind() not in ("{", "}", "[", "]", ",", "...", "comment"):
                _collect_ts_pattern_names(child, out)


def _ts_variable_binding_names(declarator: Any) -> list[str]:
    """Extract bound local identifier names from a JS/TS variable_declarator (including nested/defaulted/rest destructuring)."""
    names: list[str] = []
    _collect_ts_pattern_names(declarator.field("name"), names)
    return list(dict.fromkeys(names))


def _ts_export_spec_text(node: Any, *, allow_string: bool = False, allow_default: bool = False) -> str:
    """Extract identifier (or optional unquoted ES2022 string / ``default``) text from an ``export_specifier`` node."""
    if node is None:
        return ""
    kind = node.kind()
    if kind in ("identifier", "type_identifier", "property_identifier"):
        txt = node.text().strip()
        return txt if (allow_default or txt != "default") else ""
    if allow_default and kind == "default":
        return "default"
    if allow_string and kind == "string":
        raw = node.text().strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
            return raw[1:-1].strip()
    return ""


def _extract_ts_exported_names(
    content: str,
    ts_root: Any = None,
    lang: str = "tsx",
    *,
    include_local_names: bool = True,
) -> set[str]:
    """Return exported names via ESM export declarations/lists or CommonJS exports via SgRoot."""
    if ts_root is None:
        if "export" not in content:
            return set()
        ts_root = _sg_parse_root_safe(content, lang)
        if ts_root is None:
            return set()
    exports: set[str] = set()
    decl_kinds = (
        "function_declaration",
        "function_signature",
        "generator_function_declaration",
        "class_declaration",
        "abstract_class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
    )
    for exp in ts_root.find_all(kind="export_statement"):
        has_source = exp.field("source") is not None or any(c.kind() == "from" for c in exp.children())
        for ch in exp.children():
            ck = ch.kind()
            if ck in decl_kinds:
                n = _extract_ts_decl_name(ch)
                if n:
                    exports.add(n)
            elif ck == "ambient_declaration":
                for amb_ch in ch.children():
                    ack = amb_ch.kind()
                    if ack in decl_kinds:
                        n = _extract_ts_decl_name(amb_ch)
                        if n:
                            exports.add(n)
                    elif ack in ("lexical_declaration", "variable_declaration"):
                        for vd in amb_ch.children():
                            if vd.kind() == "variable_declarator":
                                exports.update(_ts_variable_binding_names(vd))
            elif ck in ("lexical_declaration", "variable_declaration"):
                for vd in ch.children():
                    if vd.kind() == "variable_declarator":
                        exports.update(_ts_variable_binding_names(vd))
            elif ck == "export_clause":
                for spec in ch.find_all(kind="export_specifier"):
                    name_node = spec.field("name")
                    alias_node = spec.field("alias")
                    if name_node is None and alias_node is None:
                        spec_nodes = [
                            n_ch
                            for n_ch in spec.children()
                            if n_ch.kind()
                            in ("identifier", "type_identifier", "property_identifier", "default", "string")
                        ]
                        if spec_nodes:
                            name_node = spec_nodes[0]
                            alias_node = spec_nodes[-1] if len(spec_nodes) > 1 else None
                    if not include_local_names:
                        pub_txt = _ts_export_spec_text(
                            alias_node if alias_node is not None else name_node,
                            allow_string=True,
                            allow_default=True,
                        )
                        if pub_txt:
                            exports.add(pub_txt)
                    elif has_source:
                        reexp_txt = _ts_export_spec_text(
                            alias_node if alias_node is not None else name_node,
                            allow_string=False,
                            allow_default=False,
                        )
                        if reexp_txt:
                            exports.add(reexp_txt)
                    else:
                        local_txt = _ts_export_spec_text(name_node, allow_string=False, allow_default=False)
                        if local_txt:
                            exports.add(local_txt)
                        alias_txt = _ts_export_spec_text(alias_node, allow_string=False, allow_default=False)
                        if alias_txt:
                            exports.add(alias_txt)
            elif ck == "namespace_export":
                for id_node in ch.children():
                    if id_node.kind() in ("identifier", "type_identifier"):
                        exports.add(id_node.text().strip())
            elif ck in ("identifier", "type_identifier"):
                exports.add(ch.text().strip())

    for stmt in ts_root.children():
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
        if left_text == "module.exports":
            rhs = _unwrap_js_parens(right)
            if rhs is None:
                continue
            if rhs.kind() == "identifier":
                exports.add(rhs.text().strip())
            elif rhs.kind() == "object":
                for prop in rhs.children():
                    pk = prop.kind()
                    if pk == "shorthand_property_identifier":
                        exports.add(prop.text().strip())
                    elif pk == "pair":
                        key = prop.field("key")
                        if key is not None and key.kind() in ("property_identifier", "identifier"):
                            exports.add(key.text().strip())
                    elif pk == "method_definition":
                        mname = _extract_ts_decl_name(prop)
                        if mname:
                            exports.add(mname)
        else:
            obj = left.field("object")
            prop = left.field("property")
            if (
                obj is not None
                and prop is not None
                and obj.text().strip() in ("exports", "module.exports")
                and prop.kind() == "property_identifier"
            ):
                exports.add(prop.text().strip())
    return exports


extract_ts_exported_bindings = _extract_ts_exported_names


def _is_ts_enclosing_object_exported(m_node: Any, ts_exports: set[str] | None) -> bool:
    """Return True if a top-level JS/TS object-literal or anonymous-class method belongs to an exported binding."""
    anc = m_node.parent()
    while anc is not None:
        ak = anc.kind()
        if ak == "export_statement":
            return True
        if ak == "variable_declarator":
            bnames = _ts_variable_binding_names(anc)
            if ts_exports and any(bn in ts_exports for bn in bnames):
                return True
            decl = anc.parent()
            return bool(decl is not None and decl.parent() is not None and decl.parent().kind() == "export_statement")
        if ak == "assignment_expression":
            left = anc.field("left")
            if left is not None and left.kind() == "member_expression":
                if left.text().strip() == "module.exports":
                    return True
                obj = left.field("object")
                if obj is not None and obj.text().strip() in ("exports", "module.exports"):
                    return True
            return False
        if ak in ("program", "statement_block", "arrow_function", "function_expression", "function_declaration"):
            return False
        anc = anc.parent()
    return False


def _normalize_rust_visibility_text(vis_text: str) -> str:
    """Strip comments and normalize whitespace inside a Rust ``visibility_modifier`` snippet."""
    cleaned = re.sub(r"/\*.*?\*/|//[^\r\n]*", " ", vis_text, flags=re.DOTALL)
    return re.sub(r"\s+", " ", cleaned).strip()


def classify_rust_visibility(vis_node_or_text: Any) -> str:
    """Classify a Rust ``visibility_modifier`` AST node or text snippet into ``'pub'``, ``'private'``, ``'restricted'``, or ``'none'``."""
    raw = (
        vis_node_or_text
        if isinstance(vis_node_or_text, str)
        else (vis_node_or_text.text() if vis_node_or_text is not None else "")
    )
    norm = _normalize_rust_visibility_text(raw)
    if not norm:
        return "none"
    if norm == "pub":
        return "pub"
    if _RUST_SELF_VIS_RE.match(norm):
        return "private"
    if norm.startswith("pub"):
        return "restricted"
    return "none"


def _is_rust_private_visibility_node(vis_node: Any) -> bool:
    """Return True if a Rust ``visibility_modifier`` AST node is module-private (``pub(self)`` / ``pub(in self)``)."""
    return classify_rust_visibility(vis_node) == "private"


def _is_rust_plain_pub_visibility_node(vis_node: Any) -> bool:
    """Return True if a Rust ``visibility_modifier`` AST node is unrestricted plain ``pub``."""
    return classify_rust_visibility(vis_node) == "pub"


def _is_rust_cfg_test_attr_text(attr_text: str) -> bool:
    """Return True if a Rust attribute snippet enables ``cfg(test)`` (excluding ``not(test)``)."""
    scrubbed = re.sub(r'r(#*)".*?"\1|"(?:[^"\\]|\\.)*"|/\*.*?\*/|//[^\r\n]*', '""', attr_text, flags=re.DOTALL)
    if "cfg" not in scrubbed or "test" not in scrubbed:
        return False
    cleaned = re.sub(r"\bnot\s*\([^()]*\)", "", scrubbed)
    return bool(_RUST_CFG_TEST_SIMPLE_RE.search(cleaned))


def _has_rust_cfg_test_attr(target: Any) -> bool:
    """Return True if ``target`` has a preceding ``#[cfg(test)]`` attribute item."""
    sib = target.prev()
    while sib is not None:
        sk = sib.kind()
        if sk in ("line_comment", "block_comment"):
            sib = sib.prev()
            continue
        if sk == "attribute_item":
            if _is_rust_cfg_test_attr_text(sib.text()):
                return True
            sib = sib.prev()
            continue
        break
    return False


def _is_rust_test_or_private_mod_item(target: Any) -> bool:
    """Return True if a Rust AST item is ``#[cfg(test)]``-gated, ``pub(self)``-private, or inside a private/test ``mod_item``."""
    if _has_rust_cfg_test_attr(target):
        return True
    if any(c.kind() == "visibility_modifier" and _is_rust_private_visibility_node(c) for c in target.children()):
        return True
    anc = target.parent()
    while anc is not None:
        ak = anc.kind()
        if ak == "mod_item":
            if _has_rust_cfg_test_attr(anc):
                return True
            vis_nodes = [c for c in anc.children() if c.kind() == "visibility_modifier"]
            if not vis_nodes or all(_is_rust_private_visibility_node(v) for v in vis_nodes):
                return True
            body = anc.field("body")
            if body is not None and any(
                c.kind() == "inner_attribute_item" and _is_rust_cfg_test_attr_text(c.text()) for c in body.children()
            ):
                return True
        elif (ak in ("impl_item", "trait_item") and _has_rust_cfg_test_attr(anc)) or (
            ak == "source_file"
            and any(
                c.kind() == "inner_attribute_item" and _is_rust_cfg_test_attr_text(c.text()) for c in anc.children()
            )
        ):
            return True
        anc = anc.parent()
    return False


is_rust_test_or_private_mod_item = _is_rust_test_or_private_mod_item


def _has_csharp_xunit_skip_attr(dec: str) -> bool:
    """Return True if a C# attribute list contains a ``Fact``/``Theory`` attribute with a top-level ``Skip =`` argument via ``SgRoot``."""
    if not dec or "skip" not in dec.lower():
        return False
    root = _sg_parse_root_safe(f"{dec}\nvoid __m() {{}}", "csharp")
    if root is None:
        return False
    for attr in root.find_all(kind="attribute"):
        name_n = attr.field("name") or next(
            (c for c in attr.children() if c.kind() in ("identifier", "qualified_name", "alias_qualified_name")),
            None,
        )
        if name_n is None:
            continue
        leaf = name_n.text().strip().rsplit(".", 1)[-1].rsplit("::", 1)[-1].lower()
        if leaf not in _CS_XUNIT_ATTR_NAMES:
            continue
        arg_list = next((c for c in attr.children() if c.kind() == "attribute_argument_list"), None)
        if arg_list is None:
            continue
        for arg in arg_list.children():
            if arg.kind() != "attribute_argument":
                continue
            has_eq = any(not c.is_named() and c.text() == "=" for c in arg.children())
            if not has_eq:
                continue
            first_named = next((c for c in arg.children() if c.is_named()), None)
            if first_named is not None and first_named.text().strip().lower() == "skip":
                return True
    return False


def _extract_ast_node_modifiers(ast_node: Any, suffix: str) -> set[str]:
    """Read modifier/visibility tokens directly from parsed ``SgNode`` children across polyglot grammars."""
    mods: set[str] = set()
    if ast_node is None:
        return mods
    if suffix == ".rs":
        vis = next((c for c in ast_node.children() if c.kind() == "visibility_modifier"), None)
        cls = classify_rust_visibility(vis)
        if cls in ("pub", "restricted"):
            mods.add("pub")
        elif cls == "private":
            mods.add("private")
        return mods

    if suffix == ".cs":
        target = ast_node
        if target.kind() == "variable_declarator" and target.parent() is not None:
            gp = target.parent().parent()
            if gp is not None:
                target = gp
        for ch in target.children():
            if ch.kind() == "modifier":
                mods.add(ch.text().strip())
        return mods

    if suffix in _JS_TS_EXTS:
        for ch in ast_node.children():
            ck = ch.kind()
            if ck == "accessibility_modifier":
                mods.add(ch.text().strip())
            elif ck == "private_property_identifier":
                mods.add("private")
        anc = ast_node.parent()
        if anc is not None and anc.kind() == "ambient_declaration":
            anc = anc.parent()
        if anc is not None and anc.kind() == "export_statement":
            mods.add("export")
        if ast_node.kind() == "export_statement":
            mods.add("export")
        return mods

    if suffix == ".java":
        mod_node = next((c for c in ast_node.children() if c.kind() == "modifiers"), None)
        if mod_node is not None:
            for ch in mod_node.children():
                if not ch.is_named():
                    tok = ch.text().strip()
                    if tok in _MODIFIER_KEYWORDS:
                        mods.add(tok)
        return mods

    if suffix in (".kt", ".kts"):
        mod_node = next((c for c in ast_node.children() if c.kind() == "modifiers"), None)
        if mod_node is not None:
            for v in mod_node.find_all(kind="visibility_modifier"):
                mods.add(v.text().strip())
        return mods

    if suffix in _C_CPP_EXTS:
        for ch in ast_node.children():
            if ch.kind() == "storage_class_specifier":
                mods.add(ch.text().strip())
        return mods

    if suffix == ".php":
        for ch in ast_node.children():
            if ch.kind() == "visibility_modifier":
                mods.add(ch.text().strip())
        return mods

    if suffix == ".swift":
        mod_node = next((c for c in ast_node.children() if c.kind() == "modifiers"), None)
        if mod_node is not None:
            for v in mod_node.find_all(kind="visibility_modifier"):
                mods.add(v.text().strip())
        return mods

    return mods


def _unwrap_probe_decl(root: Any, *, wrapped_in_class: bool) -> Any | None:
    """Return the direct target declaration node from a synthetic signature probe AST without descending into params/members."""
    top = next(
        (c for c in root.children() if c.is_named() and "comment" not in c.kind() and c.kind() != "php_tag"),
        None,
    )
    if top is None:
        return None
    if wrapped_in_class:
        body = top.field("body") or next(
            (c for c in top.children() if c.kind() in ("declaration_list", "class_body")),
            None,
        )
        if body is None:
            return None
        return next((c for c in body.children() if c.is_named() and "comment" not in c.kind()), None)
    if top.kind() == "global_statement":
        inner = next((c for c in top.children() if c.is_named() and "comment" not in c.kind()), None)
        return inner if inner is not None else top
    if top.kind() == "export_statement":
        inner = next((c for c in top.children() if c.is_named() and "comment" not in c.kind()), None)
        if inner is not None and inner.kind() == "ambient_declaration":
            amb = next((c for c in inner.children() if c.is_named() and "comment" not in c.kind()), None)
            if amb is not None:
                return amb
        return inner if inner is not None else top
    if top.kind() == "ambient_declaration":
        inner = next((c for c in top.children() if c.is_named() and "comment" not in c.kind()), None)
        return inner if inner is not None else top
    return top


def _extract_signature_modifiers_ast(sig: str, suffix: str) -> set[str]:
    """Derive visibility modifiers from a signature string via ``SgRoot`` when ``ast_node`` is absent (e.g. cached symbols)."""
    if not sig:
        return set()
    clean_sig = sig.strip()
    probes: list[tuple[str, str, bool]] = []
    if suffix == ".cs":
        if clean_sig.endswith(("}", ";")):
            probes.append((clean_sig, "csharp", False))
        probes.extend(
            [
                (f"{clean_sig} {{}}", "csharp", False),
                (f"class _C {{ {clean_sig} {{}} }}", "csharp", True),
                (f"class _C {{ {clean_sig}; }}", "csharp", True),
            ]
        )
    elif suffix == ".rs":
        if clean_sig.endswith(("}", ";")):
            probes.append((clean_sig, "rust", False))
        probes.extend([(f"{clean_sig} {{}}", "rust", False), (f"{clean_sig};", "rust", False)])
    elif suffix in _JAVA_KT_EXTS:
        lang = "java" if suffix == ".java" else "kotlin"
        if clean_sig.endswith(("}", ";")):
            probes.append((clean_sig, lang, False))
        probes.extend([(f"{clean_sig} {{}}", lang, False), (f"class _C {{\n{clean_sig} {{}}\n}}", lang, True)])
    elif suffix in _JS_TS_EXTS:
        if clean_sig.startswith("#"):
            return {"private"}
        probes.extend(
            [
                (f"class _C {{ {clean_sig} {{}} }}", "typescript", True),
                (f"{clean_sig} {{}}", "typescript", False),
                (clean_sig, "typescript", False),
            ]
        )
    elif suffix == ".php":
        probes.extend(
            [
                (f"<?php class _C {{ {clean_sig} {{}} }}", "php", True),
                (f"<?php {clean_sig} {{}}", "php", False),
            ]
        )
    elif suffix == ".swift":
        if clean_sig.endswith("}"):
            probes.append((clean_sig, "swift", False))
        probes.extend([(f"{clean_sig} {{}}", "swift", False), (f"class _C {{ {clean_sig} {{}} }}", "swift", True)])
    elif suffix in _C_CPP_EXTS:
        lang = "c" if suffix == ".c" else "cpp"
        probes.extend([(f"{clean_sig} {{}}", lang, False), (f"{clean_sig};", lang, False)])

    for probe, lang, wrapped in probes:
        root = _sg_parse_root_safe(probe, lang)
        if root is None or root.find(kind="ERROR") is not None:
            continue
        decl = _unwrap_probe_decl(root, wrapped_in_class=wrapped)
        if decl is not None:
            return _extract_ast_node_modifiers(decl, suffix)

    # Minimal token fallback for partial/non-compilable synthetic signatures in unit tests
    head = re.split(r"[([={]|=>", clean_sig, maxsplit=1)[0]
    tokens = set(re.findall(r"\b[a-z]+\b", head))
    if suffix == ".rs" and re.search(r"\bpub\s*\(\s*(?:in\s+)?self\s*\)", clean_sig):
        tokens.discard("pub")
        tokens.add("private")
    return tokens & _MODIFIER_KEYWORDS


def _evaluate_symbol_visibility(
    sym: Any,
    *,
    ast_node: Any = None,
    py_dunder_all: set[str] | None = None,
    ts_exports: set[str] | None = None,
    class_is_public: dict[str, bool] | None = None,
    cpp_member_is_private: bool = False,
    parent_is_interface_or_trait: bool = False,
    rust_is_trait_impl: bool = False,
    ts_method_enclosing_exported: bool | None = None,
) -> bool:
    """Evaluate language-native public boundary visibility from ``SgNode`` modifier children (with signature fallback)."""
    suffix = Path(sym.file_path).suffix.lower()
    raw_sig = (sym.signature or "").strip()

    if suffix == ".go":
        if sym.parent_symbol and (not sym.parent_symbol or not sym.parent_symbol[0].isupper()):
            return False
        return bool(sym.name and sym.name[0].isupper())

    if suffix == ".rs":
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
            return False
        if parent_is_interface_or_trait or rust_is_trait_impl:
            return True
        if ast_node is not None:
            return "pub" in _extract_ast_node_modifiers(ast_node, ".rs")
        if raw_sig:
            mods = _extract_signature_modifiers_ast(raw_sig, ".rs")
            return "pub" in mods and "private" not in mods
        return not sym.name.startswith("_")

    if suffix in _JS_TS_EXTS:
        mods = (
            _extract_ast_node_modifiers(ast_node, suffix)
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, suffix)
        )
        if sym.kind == "method":
            if sym.name.startswith(("_", "#")) or (mods & {"private", "protected"}):
                return False
            if sym.parent_symbol:
                if class_is_public is not None and not class_is_public.get(sym.parent_symbol, False):
                    return False
                return not sym.parent_symbol.startswith(("_", "#"))
            if ts_method_enclosing_exported is not None:
                return ts_method_enclosing_exported
            if "export" in mods or raw_sig.startswith("export "):
                return True
            return bool(ts_exports is not None and sym.name in ts_exports)
        if "export" in mods or raw_sig.startswith("export ") or sym.name == "defineProps":
            return True
        return bool(ts_exports is not None and sym.name in ts_exports)

    if suffix in _JAVA_KT_EXTS:
        if sym.name.startswith("_"):
            return False
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
            return False
        mods = (
            _extract_ast_node_modifiers(ast_node, suffix)
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, suffix)
        )
        return not bool(mods & {"private", "internal"})

    if suffix in _C_CPP_EXTS:
        if sym.name.startswith("_"):
            return False
        if sym.kind == "method" or sym.parent_symbol:
            if cpp_member_is_private:
                return False
            if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
                return False
            mods = (
                _extract_ast_node_modifiers(ast_node, suffix)
                if ast_node is not None
                else _extract_signature_modifiers_ast(raw_sig, suffix)
            )
            return not bool(mods & {"private", "protected"})
        mods = (
            _extract_ast_node_modifiers(ast_node, suffix)
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, suffix)
        )
        return "static" not in mods

    if suffix == ".cs":
        if sym.name.startswith("_"):
            return False
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, False):
            return False
        mods = (
            _extract_ast_node_modifiers(ast_node, ".cs")
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, ".cs")
        )
        if mods & {"private", "internal", "protected"}:
            return False
        if parent_is_interface_or_trait:
            return bool(
                sym.parent_symbol is None or class_is_public is None or class_is_public.get(sym.parent_symbol, False)
            )
        return "public" in mods

    if suffix == ".rb":
        if sym.name.startswith("_"):
            return False
        return not raw_sig.startswith(("private ", "protected "))

    if suffix == ".php":
        if sym.name.startswith("_"):
            return False
        mods = (
            _extract_ast_node_modifiers(ast_node, ".php")
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, ".php")
        )
        return not bool(mods & {"private", "protected"})

    if suffix == ".swift":
        if sym.name.startswith("_"):
            return False
        if sym.parent_symbol and class_is_public is not None and not class_is_public.get(sym.parent_symbol, True):
            return False
        mods = (
            _extract_ast_node_modifiers(ast_node, ".swift")
            if ast_node is not None
            else _extract_signature_modifiers_ast(raw_sig, ".swift")
        )
        return not bool(mods & {"private", "fileprivate", "internal"})

    if py_dunder_all is not None:
        if sym.kind == "method":
            if sym.parent_symbol not in py_dunder_all:
                return False
            return not sym.name.startswith("_") or sym.name in ("__init__", "__call__")
        return sym.name in py_dunder_all

    if sym.parent_symbol and sym.parent_symbol.startswith("_"):
        return False
    if sym.kind == "method":
        return not sym.name.startswith("_") or sym.name in ("__init__", "__call__")
    return not sym.name.startswith("_")


def _is_public_symbol(sym: Any) -> bool:
    """Return True if a code symbol represents a public contract/surface across supported languages."""
    if sym.is_public is not None:
        return sym.is_public
    return _evaluate_symbol_visibility(sym)


def _is_component_surface_symbol(
    sym: Any,
    *,
    interface_names: set[str] | frozenset[str] = frozenset(),
    hidden_classes: set[str] | frozenset[str] = frozenset(),
) -> bool:
    """Return True if a symbol belongs on a C4 CMP-* surface (public plus internal/package-scoped; rejects private/protected/_)."""
    if sym.parent_symbol:
        p_leaf = sym.parent_symbol.split("<", 1)[0].split("[", 1)[0].split("::")[-1].split(".")[-1].strip()
        if sym.parent_symbol in hidden_classes or (p_leaf and p_leaf in hidden_classes):
            return False
    if _is_public_symbol(sym):
        return True
    if sym.parent_symbol and sym.parent_symbol.startswith(("_", "#")):
        return False
    if sym.name.startswith(("_", "#")):
        return sym.kind == "method" and sym.name in ("__init__", "__call__")

    suffix = Path(sym.file_path).suffix.lower()
    raw_sig = (sym.signature or "").strip()

    if suffix == ".cs":
        mods = _extract_signature_modifiers_ast(raw_sig, ".cs")
        if "private" in mods:
            return False
        if "protected" in mods and "internal" not in mods:
            return False
        if sym.parent_symbol:
            if sym.parent_symbol in interface_names:
                return True
            return bool(mods & {"public", "internal"})
        return True

    if suffix in _JAVA_KT_EXTS:
        mods = _extract_signature_modifiers_ast(raw_sig, suffix)
        return not bool(mods & {"private", "protected"})

    if suffix in _JS_TS_EXTS:
        mods = _extract_signature_modifiers_ast(raw_sig, suffix)
        return not bool(mods & {"private", "protected"})

    if suffix in _C_CPP_EXTS:
        if sym.parent_symbol or sym.kind == "method":
            return _is_public_symbol(sym)
        return True

    if suffix == ".rb":
        return not raw_sig.startswith(("private ", "protected "))

    if suffix in (".php", ".swift"):
        mods = _extract_signature_modifiers_ast(raw_sig, suffix)
        return not bool(mods & {"private", "protected", "fileprivate"})

    return True


def _evaluate_boundary_export(
    sym: Any,
    *,
    py_dunder_all: set[str] | None = None,
) -> bool:
    """Distinguish package/contract boundary exports from module-internal helper functions (DLT-2026-081)."""
    if not _is_public_symbol(sym):
        return False
    p = Path(sym.file_path)
    suffix = p.suffix.lower()
    fname = p.name.lower()
    if fname in _BOUNDARY_ENTRYPOINT_NAMES:
        return True
    if py_dunder_all is not None:
        if sym.kind == "method":
            return bool(sym.parent_symbol and sym.parent_symbol in py_dunder_all)
        return sym.name in py_dunder_all
    if sym.kind in ("class", "interface", "struct", "enum", "type", "method"):
        return True
    return not (suffix == ".py" and sym.kind in ("function", "constant"))


def _is_boundary_export_symbol(
    sym: Any,
    *,
    py_dunder_all: set[str] | None = None,
) -> bool:
    """Return True if a public symbol is a package/contract boundary export rather than a module-internal helper."""
    if sym.is_boundary_export is not None:
        return sym.is_boundary_export
    return _evaluate_boundary_export(sym, py_dunder_all=py_dunder_all)
