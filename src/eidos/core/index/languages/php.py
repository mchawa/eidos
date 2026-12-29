"""PHP ecosystem LanguageAdapter and import classifier (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re

from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapterSpec,
    LanguageCapabilities,
)

PHP_EXTENSIONS: frozenset[str] = frozenset({".php"})
PHP_MANIFEST_FILENAMES: frozenset[str] = frozenset({"composer.json"})

_PHP_BUILTIN_SYMBOLS: frozenset[str] = frozenset(
    {
        "arrayaccess",
        "arrayobject",
        "closure",
        "countable",
        "dateinterval",
        "datetime",
        "datetimeimmutable",
        "datetimeinterface",
        "datetimezone",
        "error",
        "exception",
        "generator",
        "invalidargumentexception",
        "iterator",
        "iteratoraggregate",
        "jsonserializable",
        "logicexception",
        "pdo",
        "pdoexception",
        "runtimeexception",
        "splfileinfo",
        "splobjectstorage",
        "stdclass",
        "stringable",
        "throwable",
        "traversable",
    }
)
_PHP_IDENT_RE = re.compile(r"^[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*$")


def classify_php_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a PHP ``use`` namespace or ``require``/``include`` path specifier."""
    spec = specifier.strip().strip("'\"")
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith(("./", "../", "/", "__DIR__")) or spec.lower().endswith(".php"):
        return ImportKind.RELATIVE
    normalized = spec.lstrip("\\")
    if not normalized:
        return ImportKind.UNKNOWN
    if "\\" not in normalized and normalized.lower() in _PHP_BUILTIN_SYMBOLS:
        return ImportKind.STDLIB
    first_seg = normalized.split("\\", 1)[0]
    if _PHP_IDENT_RE.match(first_seg):
        return ImportKind.PACKAGE
    return ImportKind.UNKNOWN


ADAPTER = LanguageAdapterSpec(
    name="php",
    display_name="PHP",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=PHP_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=False,
        import_resolution=True,
        barrel_consumers=False,
        same_package_consumers=True,
        test_spans=True,
        public_surface=True,
        http_topology=False,
        unresolved_import_diagnostics=True,
    ),
    manifest_filenames=PHP_MANIFEST_FILENAMES,
    tree_sitter_languages=("php",),
    structural_member_extractor=None,
    import_classifier=classify_php_import_specifier,
)
