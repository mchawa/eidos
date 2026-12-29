"""Ruby ecosystem LanguageAdapter and import classifier (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
)

RUBY_EXTENSIONS: frozenset[str] = frozenset({".rb"})
RUBY_MANIFEST_FILENAMES: frozenset[str] = frozenset({"gemfile", "rakefile"})

_RUBY_STDLIB_MODULES: frozenset[str] = frozenset(
    {
        "base64",
        "benchmark",
        "cgi",
        "csv",
        "date",
        "digest",
        "erb",
        "fileutils",
        "forwardable",
        "json",
        "logger",
        "net/http",
        "open3",
        "optparse",
        "ostruct",
        "pathname",
        "securerandom",
        "set",
        "singleton",
        "socket",
        "stringio",
        "strscan",
        "tempfile",
        "time",
        "uri",
        "yaml",
    }
)


def classify_ruby_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Ruby ``require`` / ``require_relative`` specifier."""
    spec = specifier.strip().strip("'\"")
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith(("./", "../", "require_relative:")):
        return ImportKind.RELATIVE
    if spec in _RUBY_STDLIB_MODULES:
        return ImportKind.STDLIB
    return ImportKind.PACKAGE


ADAPTER = LanguageAdapterSpec(
    name="ruby",
    display_name="Ruby",
    tier=CapabilityTier.TIER_2_SYNTACTIC,
    extensions=RUBY_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=False,
        import_resolution=True,
        barrel_consumers=False,
        same_package_consumers=False,
        test_spans=True,
        public_surface=True,
        http_topology=False,
        unresolved_import_diagnostics=False,
    ),
    manifest_filenames=RUBY_MANIFEST_FILENAMES,
    tree_sitter_languages=("ruby",),
    structural_member_extractor=None,
    import_classifier=classify_ruby_import_specifier,
)
