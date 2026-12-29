"""JavaScript / TypeScript / Vue / Svelte LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from typing import Any

from eidos.core.index.ast.lexers import _extract_sfc_script_blocks, non_comment_named_children
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.ast.visibility import (
    _evaluate_ts_namespace_visibility,
    _extract_ast_node_modifiers,
    _extract_ts_exported_names,
    _ts_enclosing_namespace_name,
)
from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    has_ancestor_kind,
    is_in_function_scope,
    parse_tree_root,
)

JS_TS_EXTENSIONS: frozenset[str] = frozenset(
    {".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"}
)
TS_STRUCTURAL_MEMBER_EXTS: frozenset[str] = frozenset({".ts", ".tsx", ".mts", ".cts", ".vue", ".svelte"})
JS_TS_BARREL_FILENAMES: frozenset[str] = frozenset(
    {
        "index.ts",
        "index.tsx",
        "index.mts",
        "index.cts",
        "index.js",
        "index.jsx",
        "index.mjs",
        "index.cjs",
    }
)
JS_TS_MANIFEST_FILENAMES: frozenset[str] = frozenset({"package.json", "tsconfig.json", "jsconfig.json"})

_JS_TS_STDLIB_PREFIXES: tuple[str, ...] = ("node:", "bun:", "deno:")
_JS_TS_VIRTUAL_PREFIXES: tuple[str, ...] = ("virtual:", "astro:", "$app/", "$env/", "~icons/", "#build/", "#app/")
_JS_TS_VIRTUAL_EXACT: frozenset[str] = frozenset({"$service-worker", "#imports", "#components", "#app"})
_JS_TS_EXTERNAL_PREFIXES: tuple[str, ...] = ("http://", "https://", "data:")
_JS_TS_ALIAS_PREFIXES: tuple[str, ...] = ("@/", "~/", "@@/", "~~/", "$/")
_TS_ENCLOSING_CLASS_KINDS: frozenset[str] = frozenset(
    {"class_declaration", "abstract_class_declaration", "class", "class_body"}
)


def _is_exported_ts_structural_decl(decl: Any, name: str, ts_exports: set[str], suffix: str) -> bool:
    if is_in_function_scope(decl) or has_ancestor_kind(decl, _TS_ENCLOSING_CLASS_KINDS):
        return False
    mods = _extract_ast_node_modifiers(decl, suffix)
    ns_vis = _evaluate_ts_namespace_visibility(decl, name, ts_exports, mods, is_class_member=False)
    if ns_vis is not None:
        return ns_vis
    return "export" in mods or name in ts_exports


def extract_js_ts_structural_members(content: str, suffix: str = ".ts") -> dict[tuple[str, str, str], str]:
    """Extract normalized exported TS/TSX/Vue/Svelte enum members and public class fields."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix not in TS_STRUCTURAL_MEMBER_EXTS:
        return summaries
    ts_lang = "tsx" if suffix in (".tsx", ".vue", ".svelte") else "typescript"
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    for blk, _ in blocks:
        root = parse_tree_root(blk, ts_lang)
        if root is None:
            continue
        ts_exports = _extract_ts_exported_names(blk, ts_root=root, lang=ts_lang, include_local_names=True)
        for edecl in root.find_all(kind="enum_declaration"):
            ename = _extract_sg_node_name(edecl, ts_lang)
            body = edecl.field("body") or next((c for c in edecl.children() if c.kind() == "enum_body"), None)
            if not ename or body is None or not _is_exported_ts_structural_decl(edecl, ename, ts_exports, suffix):
                continue
            members = [
                cleaned
                for ch in non_comment_named_children(body)
                if ch.kind() in ("property_identifier", "enum_assignment", "string")
                and (cleaned := clean_member_text(ch.text(), ".ts").rstrip(",").strip())
            ]
            if members:
                summaries[("enum", _ts_enclosing_namespace_name(edecl) or "", ename)] = "; ".join(members)
        for ck in ("class_declaration", "abstract_class_declaration"):
            for cdecl in root.find_all(kind=ck):
                cname = _extract_sg_node_name(cdecl, ts_lang)
                body = cdecl.field("body") or next((c for c in cdecl.children() if c.kind() == "class_body"), None)
                if not cname or body is None or not _is_exported_ts_structural_decl(cdecl, cname, ts_exports, suffix):
                    continue
                fields: list[str] = []
                for ch in non_comment_named_children(body):
                    if ch.kind() != "public_field_definition" or any(
                        gc.kind() == "private_property_identifier"
                        or (gc.kind() == "accessibility_modifier" and gc.text().strip() in ("private", "protected"))
                        for gc in ch.children()
                    ):
                        continue
                    fname_n = ch.field("name") or next(
                        (
                            gc
                            for gc in ch.children()
                            if gc.kind() in ("property_identifier", "string", "number", "computed_property_name")
                        ),
                        None,
                    )
                    if fname_n is None or fname_n.text().strip().startswith(("_", "#")):
                        continue
                    val_n = ch.field("value")
                    raw_fld = (
                        ch.text()[: max(0, val_n.range().start.index - ch.range().start.index)]
                        .rstrip()
                        .rstrip("=")
                        .rstrip()
                        if val_n is not None
                        else ch.text().rstrip(";").strip()
                    )
                    if cleaned := clean_member_text(raw_fld, ".ts").rstrip(";").strip():
                        fields.append(cleaned)
                if fields:
                    summaries[("class", _ts_enclosing_namespace_name(cdecl) or "", cname)] = "; ".join(fields)
    return summaries


def _strip_js_ts_query_and_hash(specifier: str) -> str:
    """Strip Vite/webpack ``?query`` and trailing ``#hash`` suffixes without corrupting leading ``#subpath`` imports."""
    q_idx = specifier.find("?")
    if q_idx != -1:
        specifier = specifier[:q_idx]
    h_idx = specifier.find("#", 1)
    if h_idx != -1:
        specifier = specifier[:h_idx]
    return specifier.strip()


def classify_js_ts_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a JS/TS/SFC import specifier into relative, alias, stdlib, virtual, external, or package."""
    spec = _strip_js_ts_query_and_hash(specifier.strip())
    if not spec:
        return ImportKind.UNKNOWN
    lower = spec.lower()
    if lower.startswith(_JS_TS_STDLIB_PREFIXES):
        return ImportKind.STDLIB
    if lower.startswith(_JS_TS_EXTERNAL_PREFIXES):
        return ImportKind.EXTERNAL
    if spec in _JS_TS_VIRTUAL_EXACT or spec.startswith(_JS_TS_VIRTUAL_PREFIXES):
        return ImportKind.VIRTUAL
    if spec in (".", "..") or spec.startswith(("./", "../")):
        return ImportKind.RELATIVE
    if spec.startswith("#") or spec.startswith(_JS_TS_ALIAS_PREFIXES):
        return ImportKind.ALIAS
    return ImportKind.PACKAGE


ADAPTER = LanguageAdapterSpec(
    name="js_ts",
    display_name="JavaScript / TypeScript",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=JS_TS_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=True,
        import_resolution=True,
        barrel_consumers=True,
        same_package_consumers=False,
        test_spans=True,
        public_surface=True,
        http_topology=True,
        unresolved_import_diagnostics=True,
    ),
    barrel_filenames=JS_TS_BARREL_FILENAMES,
    manifest_filenames=JS_TS_MANIFEST_FILENAMES,
    tree_sitter_languages=("typescript", "tsx", "javascript", "jsx"),
    structural_member_extractor=extract_js_ts_structural_members,
    structural_member_extensions=TS_STRUCTURAL_MEMBER_EXTS,
    import_classifier=classify_js_ts_import_specifier,
)
