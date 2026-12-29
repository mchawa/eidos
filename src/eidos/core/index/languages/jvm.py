"""JVM (Java / Kotlin) ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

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

JVM_EXTENSIONS: frozenset[str] = frozenset({".java", ".kt", ".kts"})
JVM_MANIFEST_FILENAMES: frozenset[str] = frozenset(
    {"pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"}
)

_JVM_STDLIB_PREFIXES: tuple[str, ...] = ("java.", "javax.", "kotlin.", "kotlinx.", "jdk.", "sun.")
_JVM_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")


def extract_jvm_structural_members(content: str, suffix: str = ".java") -> dict[tuple[str, str, str], str]:
    """Extract normalized Java enum constants and constructor argument lists."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix != ".java":
        return summaries
    root = parse_tree_root(content, "java")
    if root is None:
        return summaries
    for edecl in root.find_all(kind="enum_declaration"):
        ename = _extract_sg_node_name(edecl, "java")
        ebody = edecl.field("body") or next((c for c in edecl.children() if c.kind() == "enum_body"), None)
        if not ename or ebody is None:
            continue
        consts: list[str] = []
        for ec in non_comment_named_children(ebody):
            if ec.kind() != "enum_constant":
                continue
            cn = ec.field("name") or next((c for c in ec.children() if c.kind() == "identifier"), None)
            if cn is None:
                continue
            args_n = ec.field("arguments") or next((c for c in ec.children() if c.kind() == "argument_list"), None)
            consts.append(
                f"{cn.text().strip()}{clean_member_text(args_n.text(), '.java')}"
                if args_n is not None
                else cn.text().strip()
            )
        if consts:
            summaries[("enum", "", ename)] = "; ".join(consts)
    return summaries


def classify_jvm_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Java/Kotlin import specifier into stdlib, package, or unknown."""
    spec = specifier.strip()
    if spec == "static":
        return ImportKind.UNKNOWN
    if spec.startswith("static "):
        spec = spec[7:].strip()
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith(_JVM_STDLIB_PREFIXES):
        return ImportKind.STDLIB
    first_seg = spec.split(".", 1)[0]
    if _JVM_IDENT_RE.match(first_seg):
        return ImportKind.PACKAGE
    return ImportKind.UNKNOWN


ADAPTER = LanguageAdapterSpec(
    name="jvm",
    display_name="Java / Kotlin",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=JVM_EXTENSIONS,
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
        unresolved_import_diagnostics=False,
    ),
    manifest_filenames=JVM_MANIFEST_FILENAMES,
    tree_sitter_languages=("java", "kotlin"),
    structural_member_extractor=extract_jvm_structural_members,
    import_classifier=classify_jvm_import_specifier,
)
