"""IaC & structural configuration (HCL/Terraform, YAML/K8s/OpenAPI, SQL DDL) LanguageAdapter (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
    normalize_extension,
)

IAC_HCL_EXTENSIONS: frozenset[str] = frozenset({".tf", ".tofu", ".hcl"})
IAC_YAML_EXTENSIONS: frozenset[str] = frozenset({".yaml", ".yml"})
IAC_SQL_EXTENSIONS: frozenset[str] = frozenset({".sql"})
IAC_EXTENSIONS: frozenset[str] = IAC_HCL_EXTENSIONS | IAC_YAML_EXTENSIONS | IAC_SQL_EXTENSIONS

_IAC_EXTERNAL_PREFIXES: tuple[str, ...] = (
    "git::",
    "http://",
    "https://",
    "s3::",
    "gcs::",
    "hg::",
    "registry.terraform.io/",
)


def classify_iac_file_kind(path_or_ext: str | Path) -> str:
    """Classify an IaC/config file path or extension as ``'hcl'``, ``'yaml'``, ``'sql'``, or ``'unknown'``."""
    ext = normalize_extension(path_or_ext)
    if ext in IAC_HCL_EXTENSIONS:
        return "hcl"
    if ext in IAC_YAML_EXTENSIONS:
        return "yaml"
    if ext in IAC_SQL_EXTENSIONS:
        return "sql"
    return "unknown"


def classify_iac_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Terraform/OpenTofu module source or external schema reference."""
    spec = specifier.strip().strip("'\"")
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith(("./", "../")):
        return ImportKind.RELATIVE
    lower = spec.lower()
    if lower.startswith(_IAC_EXTERNAL_PREFIXES):
        return ImportKind.EXTERNAL
    parts = [part for part in spec.split("/") if part]
    if len(parts) == 3 and "." not in parts[0] and ":" not in parts[0]:
        return ImportKind.PACKAGE
    return ImportKind.UNKNOWN


ADAPTER = LanguageAdapterSpec(
    name="iac",
    display_name="IaC & Structural Config",
    tier=CapabilityTier.TIER_2_SYNTACTIC,
    extensions=IAC_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=False,
        structural_members=True,
        import_resolution=False,
        barrel_consumers=False,
        same_package_consumers=False,
        test_spans=False,
        public_surface=False,
        http_topology=False,
        unresolved_import_diagnostics=False,
    ),
    tree_sitter_languages=("hcl", "yaml"),
    structural_member_extractor=None,
    import_classifier=classify_iac_import_specifier,
)
