"""C# / .NET ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re

from eidos.core.index.ast.lexers import non_comment_named_children
from eidos.core.index.ast.signatures import _extract_sg_node_name
from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    parse_tree_root,
)

DOTNET_EXTENSIONS: frozenset[str] = frozenset({".cs", ".csx"})
DOTNET_MANIFEST_FILENAMES: frozenset[str] = frozenset(
    {"global.json", "directory.build.props", "directory.packages.props"}
)

_DOTNET_IDENT_RE = re.compile(r"^[A-Za-z_@][A-Za-z0-9_]*$")


def extract_dotnet_structural_members(content: str, suffix: str = ".cs") -> dict[tuple[str, str, str], str]:
    """Extract normalized C# enum member declarations."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix not in DOTNET_EXTENSIONS:
        return summaries
    root = parse_tree_root(content, "csharp")
    if root is None:
        return summaries
    for edecl in root.find_all(kind="enum_declaration"):
        ename = _extract_sg_node_name(edecl, "csharp")
        ebody = edecl.field("body") or next(
            (c for c in edecl.children() if c.kind() == "enum_member_declaration_list"), None
        )
        if not ename or ebody is None:
            continue
        members = [
            cleaned
            for em in non_comment_named_children(ebody)
            if em.kind() == "enum_member_declaration"
            and (cleaned := clean_member_text(em.text(), ".cs").rstrip(",").strip())
        ]
        if members:
            summaries[("enum", "", ename)] = "; ".join(members)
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
