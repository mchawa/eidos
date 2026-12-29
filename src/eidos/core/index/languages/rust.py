"""Rust ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re

from eidos.core.index.ast.lexers import non_comment_named_children
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.ast.visibility import classify_rust_visibility
from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    parse_tree_root,
)

RUST_EXTENSIONS: frozenset[str] = frozenset({".rs"})
RUST_BARREL_FILENAMES: frozenset[str] = frozenset({"mod.rs", "lib.rs"})
RUST_MANIFEST_FILENAMES: frozenset[str] = frozenset({"cargo.toml"})

_RUST_RELATIVE_ROOTS: frozenset[str] = frozenset({"crate", "self", "super"})
_RUST_STDLIB_ROOTS: frozenset[str] = frozenset({"std", "core", "alloc", "proc_macro", "test"})
_RUST_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def extract_rust_structural_members(content: str, suffix: str = ".rs") -> dict[tuple[str, str, str], str]:
    """Extract normalized Rust enum variants and public named/tuple struct fields."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix not in RUST_EXTENSIONS:
        return summaries
    root = parse_tree_root(content, "rust")
    if root is None:
        return summaries
    for item in root.find_all(kind="enum_item"):
        ename = _extract_sg_node_name(item, "rust")
        vlist = item.field("body") or next((c for c in item.children() if c.kind() == "enum_variant_list"), None)
        if not ename or vlist is None:
            continue
        variants = [
            cleaned
            for v in non_comment_named_children(vlist)
            if v.kind() == "enum_variant" and (cleaned := clean_member_text(v.text(), ".rs").rstrip(",").strip())
        ]
        if variants:
            summaries[("enum", "", ename)] = "; ".join(variants)
    for item in root.find_all(kind="struct_item"):
        sname = _extract_sg_node_name(item, "rust")
        body = item.field("body") or next(
            (c for c in item.children() if c.kind() in ("field_declaration_list", "ordered_field_declaration_list")),
            None,
        )
        if not sname or body is None:
            continue
        fields: list[str] = []
        if body.kind() == "field_declaration_list":
            for fld in non_comment_named_children(body):
                if fld.kind() != "field_declaration":
                    continue
                vis = next((c for c in fld.children() if c.kind() == "visibility_modifier"), None)
                if classify_rust_visibility(vis) in ("pub", "restricted") and (
                    cleaned := clean_member_text(fld.text(), ".rs").rstrip(",").strip()
                ):
                    fields.append(cleaned)
        else:
            cur_vis: str | None = None
            f_idx = 0
            for ch in body.children():
                ck = ch.kind()
                if ck == "visibility_modifier":
                    cur_vis = classify_rust_visibility(ch)
                elif ck == ",":
                    cur_vis = None
                elif ch.is_named() and "comment" not in ck and ck != "attribute_item":
                    if cur_vis in ("pub", "restricted") and (cleaned := clean_member_text(ch.text(), ".rs")):
                        fields.append(f"{f_idx}: {cleaned}")
                    f_idx += 1
                    cur_vis = None
        if fields:
            summaries[("struct", "", sname)] = "; ".join(fields)
    return summaries


def classify_rust_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Rust ``use`` path into relative (crate/self/super), stdlib, package, or unknown."""
    spec = specifier.strip().lstrip(":")
    if not spec:
        return ImportKind.UNKNOWN
    root_seg = spec.split("::", 1)[0].strip()
    if root_seg in _RUST_RELATIVE_ROOTS:
        return ImportKind.RELATIVE
    if root_seg in _RUST_STDLIB_ROOTS:
        return ImportKind.STDLIB
    if _RUST_IDENT_RE.match(root_seg):
        return ImportKind.PACKAGE
    return ImportKind.UNKNOWN


ADAPTER = LanguageAdapterSpec(
    name="rust",
    display_name="Rust",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=RUST_EXTENSIONS,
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
    barrel_filenames=RUST_BARREL_FILENAMES,
    manifest_filenames=RUST_MANIFEST_FILENAMES,
    tree_sitter_languages=("rust",),
    structural_member_extractor=extract_rust_structural_members,
    import_classifier=classify_rust_import_specifier,
)
