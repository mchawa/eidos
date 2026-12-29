"""JVM (Java / Kotlin) ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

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

JVM_EXTENSIONS: frozenset[str] = frozenset({".java", ".kt", ".kts"})
JVM_STRUCTURAL_MEMBER_EXTS: frozenset[str] = frozenset({".java"})
JVM_MANIFEST_FILENAMES: frozenset[str] = frozenset(
    {"pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts"}
)

_JVM_STDLIB_PREFIXES: tuple[str, ...] = ("java.", "javax.", "kotlin.", "kotlinx.", "jdk.", "sun.")
_JVM_IDENT_RE = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_JAVA_ENCLOSING_TYPE_KINDS: frozenset[str] = frozenset(
    {
        "class_declaration",
        "interface_declaration",
        "enum_declaration",
        "record_declaration",
        "annotation_type_declaration",
    }
)
_JAVA_RESTRICTED_MODS: frozenset[str] = frozenset({"private", "protected"})


def _java_enum_visibility(edecl: Any) -> tuple[bool, bool]:
    """Return ``(is_public_api, is_nested)`` for a Java ``enum_declaration``."""
    if is_in_function_scope(edecl):
        return False, False
    mods = _extract_ast_node_modifiers(edecl, ".java")
    if mods & _JAVA_RESTRICTED_MODS:
        return False, False
    enclosing: list[Any] = []
    anc = edecl.parent()
    while anc is not None:
        if anc.kind() in _JAVA_ENCLOSING_TYPE_KINDS:
            enclosing.append(anc)
        anc = anc.parent()
    if not enclosing:
        return True, False
    if "public" not in mods and enclosing[0].kind() != "interface_declaration":
        return False, True
    for owner in enclosing:
        owner_mods = _extract_ast_node_modifiers(owner, ".java")
        if "public" not in owner_mods or (owner_mods & _JAVA_RESTRICTED_MODS):
            return False, True
    return True, True


def extract_jvm_structural_members(content: str, suffix: str = ".java") -> dict[tuple[str, str, str], str]:
    """Extract normalized public Java enum constants and constructor argument lists."""
    summaries: dict[tuple[str, str, str], str] = {}
    top_level_keys: set[tuple[str, str, str]] = set()
    if suffix not in JVM_STRUCTURAL_MEMBER_EXTS:
        return summaries
    root = parse_tree_root(content, "java")
    if root is None:
        return summaries
    for edecl in root.find_all(kind="enum_declaration"):
        is_pub, is_nested = _java_enum_visibility(edecl)
        if not is_pub:
            continue
        ename = _extract_sg_node_name(edecl, "java")
        ebody = edecl.field("body") or next((c for c in edecl.children() if c.kind() == "enum_body"), None)
        if not ename or ebody is None:
            continue
        key = ("enum", "", ename)
        if is_nested and key in top_level_keys:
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
            summaries[key] = "; ".join(consts)
            if not is_nested:
                top_level_keys.add(key)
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
        unresolved_import_diagnostics=True,
    ),
    manifest_filenames=JVM_MANIFEST_FILENAMES,
    tree_sitter_languages=("java", "kotlin"),
    structural_member_extractor=extract_jvm_structural_members,
    structural_member_extensions=JVM_STRUCTURAL_MEMBER_EXTS,
    import_classifier=classify_jvm_import_specifier,
)
