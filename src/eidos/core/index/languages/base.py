"""Polyglot LanguageAdapter protocol, capability tiers, and shared leaf helpers (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from eidos.core.index.ast.lexers import blank_comments_outside_strings, parse_sg_root

FUNCTION_SCOPE_NODE_KINDS: frozenset[str] = frozenset(
    {
        "function_definition",
        "function_declaration",
        "function_signature",
        "function_expression",
        "arrow_function",
        "generator_function",
        "generator_function_declaration",
        "func_literal",
        "closure_expression",
        "lambda_expression",
        "anonymous_method_expression",
        "method_definition",
        "method_signature",
        "abstract_method_signature",
        "protocol_function_declaration",
        "function_item",
        "function_signature_item",
        "method_declaration",
        "method_elem",
        "method_spec",
        "method",
        "singleton_method",
        "local_function_statement",
        "constructor_declaration",
        "static_initializer",
        "instance_initializer",
    }
)


class CapabilityTier(StrEnum):
    """Analysis depth tier for a registered language ecosystem."""

    TIER_1_SEMANTIC = "tier1_semantic"
    TIER_2_SYNTACTIC = "tier2_syntactic"


class ImportKind(StrEnum):
    """Normalized classification of a raw import/use/include specifier."""

    RELATIVE = "relative"
    ALIAS = "alias"
    PACKAGE = "package"
    STDLIB = "stdlib"
    VIRTUAL = "virtual"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class LanguageCapabilities:
    """Explicit capability flags describing static analysis depth for an ecosystem."""

    ast_symbols: bool = False
    visibility: bool = False
    structural_members: bool = False
    import_resolution: bool = False
    barrel_consumers: bool = False
    same_package_consumers: bool = False
    test_spans: bool = False
    public_surface: bool = False
    http_topology: bool = False
    unresolved_import_diagnostics: bool = False

    def to_dict(self) -> dict[str, bool]:
        """Return a deterministic JSON-serializable mapping of capability flags."""
        return {
            "ast_symbols": self.ast_symbols,
            "visibility": self.visibility,
            "structural_members": self.structural_members,
            "import_resolution": self.import_resolution,
            "barrel_consumers": self.barrel_consumers,
            "same_package_consumers": self.same_package_consumers,
            "test_spans": self.test_spans,
            "public_surface": self.public_surface,
            "http_topology": self.http_topology,
            "unresolved_import_diagnostics": self.unresolved_import_diagnostics,
        }

    def enabled_names(self) -> tuple[str, ...]:
        """Return capability field names enabled on this ecosystem in canonical order."""
        return tuple(name for name, enabled in self.to_dict().items() if enabled)


StructuralMemberExtractor = Callable[[str, str], dict[tuple[str, str, str], str]]
ImportClassifier = Callable[[str, str], ImportKind]


def normalize_extension(path_or_ext: str | Path, *, allow_bare_ext: bool = True) -> str:
    """Normalize a file path or extension token to a lowercase leading-dot extension.

    When ``allow_bare_ext=True``, bare extension tokens such as ``".py"`` or ``"TSX"``
    normalize to ``".py"`` / ``".tsx"``. When ``allow_bare_ext=False``, inputs are treated
    strictly as file paths so extensionless files (e.g. ``"go"``) and hidden dotfiles
    without a suffix (e.g. ``".gitignore"``, ``".py"``) return ``""``.
    """
    raw = str(path_or_ext).strip().replace("\\", "/")
    if not raw:
        return ""
    if not allow_bare_ext or "/" in raw:
        leaf = raw.rsplit("/", 1)[-1]
        return Path(leaf).suffix.lower()
    if raw.startswith("."):
        if raw.count(".") == 1:
            return raw.lower() if len(raw) > 1 else ""
        return Path(raw).suffix.lower()
    if "." in raw:
        return Path(raw).suffix.lower()
    return f".{raw.lower()}"


def clean_member_text(raw: str, ext: str) -> str:
    """Strip inline/block comments outside strings and normalize whitespace in member signatures."""
    txt = raw or ""
    if "//" in txt or "/*" in txt or (ext == ".py" and "#" in txt):
        txt = blank_comments_outside_strings(txt, ext)
    return re.sub(r"\s+", " ", txt).strip()


def parse_tree_root(content: str, lang: str) -> Any | None:
    """Parse ``content`` through the single ``parse_sg_root`` chokepoint, returning ``None`` on parse errors."""
    try:
        return parse_sg_root(content, lang).root()
    except (RuntimeError, ValueError):
        return None


def has_ancestor_kind(node: Any, kinds: frozenset[str]) -> bool:
    """Return True if any strict ancestor of ``node`` has a Tree-sitter node kind in ``kinds``."""
    cur = node.parent() if node is not None else None
    while cur is not None:
        if cur.kind() in kinds:
            return True
        cur = cur.parent()
    return False


def is_in_function_scope(node: Any) -> bool:
    """Return True if ``node`` is declared inside a function, method, constructor, or closure body."""
    return has_ancestor_kind(node, FUNCTION_SCOPE_NODE_KINDS)


@runtime_checkable
class LanguageAdapter(Protocol):
    """Protocol implemented by every registered language ecosystem adapter."""

    @property
    def name(self) -> str: ...

    @property
    def display_name(self) -> str: ...

    @property
    def tier(self) -> CapabilityTier: ...

    @property
    def extensions(self) -> frozenset[str]: ...

    @property
    def capabilities(self) -> LanguageCapabilities: ...

    def extract_structural_members(self, content: str, suffix: str) -> dict[tuple[str, str, str], str]: ...

    def classify_import_specifier(self, specifier: str, *, source_rel_path: str = "") -> ImportKind: ...

    def is_barrel_file(self, path_or_name: str | Path) -> bool: ...


@dataclass(frozen=True)
class LanguageAdapterSpec:
    """Immutable descriptor and hook container for one language ecosystem."""

    name: str
    display_name: str
    tier: CapabilityTier
    extensions: frozenset[str]
    capabilities: LanguageCapabilities
    barrel_filenames: frozenset[str] = frozenset()
    manifest_filenames: frozenset[str] = frozenset()
    tree_sitter_languages: tuple[str, ...] = ()
    structural_member_extractor: StructuralMemberExtractor | None = None
    structural_member_extensions: frozenset[str] | None = None
    import_classifier: ImportClassifier | None = None

    def effective_capabilities(self, extensions: Iterable[str | Path] | None = None) -> LanguageCapabilities:
        """Return effective capabilities scoped to ``extensions`` (reconciling per-extension structural member depth)."""
        caps = self.capabilities
        if caps.structural_members:
            if self.structural_member_extractor is None:
                return replace(caps, structural_members=False)
            if extensions is not None and self.structural_member_extensions is not None:
                norm_exts = {normalize_extension(e) for e in extensions if e}
                if norm_exts and not (norm_exts & self.structural_member_extensions):
                    return replace(caps, structural_members=False)
        return caps

    def extract_structural_members(self, content: str, suffix: str) -> dict[tuple[str, str, str], str]:
        """Extract normalized enum/struct/class structural member summaries via the ecosystem hook."""
        if self.structural_member_extractor is None or not content:
            return {}
        return self.structural_member_extractor(content, normalize_extension(suffix))

    def classify_import_specifier(self, specifier: str, *, source_rel_path: str = "") -> ImportKind:
        """Classify a raw import/use/include specifier using the ecosystem hook."""
        cleaned = (specifier or "").strip()
        if not cleaned or self.import_classifier is None:
            return ImportKind.UNKNOWN
        return self.import_classifier(cleaned, source_rel_path)

    def is_barrel_file(self, path_or_name: str | Path) -> bool:
        """Return True when ``path_or_name`` names a barrel/re-export entrypoint for this ecosystem."""
        if not self.barrel_filenames:
            return False
        raw = str(path_or_name).strip().replace("\\", "/")
        if not raw:
            return False
        return raw.rsplit("/", 1)[-1].lower() in self.barrel_filenames

    def matches_extension(self, path_or_ext: str | Path, *, allow_bare_ext: bool = True) -> bool:
        """Return True when ``path_or_ext`` resolves to an extension owned by this ecosystem."""
        ext = normalize_extension(path_or_ext, allow_bare_ext=allow_bare_ext)
        return bool(ext) and ext in self.extensions
