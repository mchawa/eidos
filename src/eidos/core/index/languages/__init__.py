"""Polyglot LanguageAdapter registry and ecosystem descriptors (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from eidos.core.index.languages.base import (
    CapabilityTier,
    ImportKind,
    LanguageAdapter,
    LanguageAdapterSpec,
    LanguageCapabilities,
    clean_member_text,
    normalize_extension,
    parse_tree_root,
)
from eidos.core.index.languages.registry import (
    get_language_adapter,
    get_language_adapter_by_name,
    list_language_adapters,
    summarize_language_capabilities,
)

__all__ = [
    "CapabilityTier",
    "ImportKind",
    "LanguageAdapter",
    "LanguageAdapterSpec",
    "LanguageCapabilities",
    "clean_member_text",
    "get_language_adapter",
    "get_language_adapter_by_name",
    "list_language_adapters",
    "normalize_extension",
    "parse_tree_root",
    "summarize_language_capabilities",
]
