"""C# / .NET ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from typing import Any

from eidos.core.index.ast.lexers import non_comment_named_children
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.ast.visibility import _extract_ast_node_modifiers
from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    is_in_function_scope,
    parse_tree_root,
)

DOTNET_EXTENSIONS: frozenset[str] = frozenset({".cs"})
DOTNET_MANIFEST_FILENAMES: frozenset[str] = frozenset(
    {"global.json", "directory.build.props", "directory.packages.props"}
)

_DOTNET_IDENT_RE = re.compile(r"^[A-Za-z_@][A-Za-z0-9_]*$")
_DOTNET_ENCLOSING_TYPE_KINDS: frozenset[str] = frozenset(
    {"class_declaration", "struct_declaration", "interface_declaration", "record_declaration"}
)
_DOTNET_NON_PUBLIC_MODS: frozenset[str] = frozenset({"private", "internal", "protected"})


def _csharp_enum_visibility(edecl: Any) -> tuple[bool, bool]:
    """Return ``(is_public, is_nested)`` for a C# ``enum_declaration``."""
    if is_in_function_scope(edecl):
        return False, False
    mods = _extract_ast_node_modifiers(edecl, ".cs")
    if "public" not in mods or (mods & _DOTNET_NON_PUBLIC_MODS):
        return False, False
    is_nested = False
    anc = edecl.parent()
    while anc is not None:
        if anc.kind() in _DOTNET_ENCLOSING_TYPE_KINDS:
            is_nested = True
            anc_mods = _extract_ast_node_modifiers(anc, ".cs")
            if "public" not in anc_mods or (anc_mods & _DOTNET_NON_PUBLIC_MODS):
                return False, True
        anc = anc.parent()
    return True, is_nested


def extract_dotnet_structural_members(content: str, suffix: str = ".cs") -> dict[tuple[str, str, str], str]:
    """Extract normalized public C# enum member declarations."""
    summaries: dict[tuple[str, str, str], str] = {}
    top_level_keys: set[tuple[str, str, str]] = set()
    if suffix not in DOTNET_EXTENSIONS:
        return summaries
    root = parse_tree_root(content, "csharp")
    if root is None:
        return summaries
    for edecl in root.find_all(kind="enum_declaration"):
        is_pub, is_nested = _csharp_enum_visibility(edecl)
        if not is_pub:
            continue
        ename = _extract_sg_node_name(edecl, "csharp")
        ebody = edecl.field("body") or next(
            (c for c in edecl.children() if c.kind() == "enum_member_declaration_list"), None
        )
        if not ename or ebody is None:
            continue
        key = ("enum", "", ename)
        if is_nested and key in top_level_keys:
            continue
        members = [
            cleaned
            for em in non_comment_named_children(ebody)
            if em.kind() == "enum_member_declaration"
            and (cleaned := clean_member_text(em.text(), ".cs").rstrip(",").strip())
        ]
        if members:
            summaries[key] = "; ".join(members)
            if not is_nested:
                top_level_keys.add(key)
    return summaries


def classify_dotnet_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a C# ``using`` namespace specifier into stdlib, package, or unknown."""
    spec = specifier.strip()
    if spec.startswith("global::"):
        spec = spec[8:].strip()
    if spec == "static":
        return ImportKind.UNKNOWN
    if spec.startswith("static "):
        spec = spec[7:].strip()
    if not spec:
        return ImportKind.UNKNOWN
    if (
        spec == "System"
        or spec.startswith("System.")
        or spec == "Microsoft.CSharp"
        or spec.startswith("Microsoft.CSharp.")
    ):
        return ImportKind.STDLIB
    first_seg = spec.split(".", 1)[0]
    if _DOTNET_IDENT_RE.match(first_seg):
        return ImportKind.PACKAGE
    return ImportKind.UNKNOWN


ADAPTER = LanguageAdapterSpec(
    name="dotnet",
    display_name="C# / .NET",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=DOTNET_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=True,
        import_resolution=True,
        barrel_consumers=False,
        same_package_consumers=True,
        test_spans=True,
        public_surface=True,
        http_topology=True,
        unresolved_import_diagnostics=True,
    ),
    manifest_filenames=DOTNET_MANIFEST_FILENAMES,
    tree_sitter_languages=("csharp",),
    structural_member_extractor=extract_dotnet_structural_members,
    import_classifier=classify_dotnet_import_specifier,
)
