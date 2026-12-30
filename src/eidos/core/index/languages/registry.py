"""Central registry and deterministic capability telemetry for LanguageAdapter ecosystems (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eidos.core.index.languages.base import (
    CapabilityTier,
    LanguageAdapterSpec,
    normalize_extension,
)
from eidos.core.index.languages.dotnet import ADAPTER as _DOTNET_ADAPTER
from eidos.core.index.languages.go import ADAPTER as _GO_ADAPTER
from eidos.core.index.languages.iac import ADAPTER as _IAC_ADAPTER
from eidos.core.index.languages.js_ts import ADAPTER as _JS_TS_ADAPTER
from eidos.core.index.languages.jvm import ADAPTER as _JVM_ADAPTER
from eidos.core.index.languages.php import ADAPTER as _PHP_ADAPTER
from eidos.core.index.languages.python import ADAPTER as _PYTHON_ADAPTER
from eidos.core.index.languages.ruby import ADAPTER as _RUBY_ADAPTER
from eidos.core.index.languages.rust import ADAPTER as _RUST_ADAPTER

_REGISTERED_ADAPTERS: tuple[LanguageAdapterSpec, ...] = tuple(
    sorted(
        (
            _PYTHON_ADAPTER,
            _JS_TS_ADAPTER,
            _GO_ADAPTER,
            _RUST_ADAPTER,
            _JVM_ADAPTER,
            _DOTNET_ADAPTER,
            _PHP_ADAPTER,
            _RUBY_ADAPTER,
            _IAC_ADAPTER,
        ),
        key=lambda adapter: adapter.name,
    )
)

_ADAPTERS_BY_NAME: dict[str, LanguageAdapterSpec] = {}
_ADAPTERS_BY_EXT: dict[str, LanguageAdapterSpec] = {}

for _adapter in _REGISTERED_ADAPTERS:
    _ADAPTERS_BY_NAME[_adapter.name] = _adapter
    for _ext in sorted(_adapter.extensions):
        _ADAPTERS_BY_EXT[_ext] = _adapter


def list_language_adapters() -> tuple[LanguageAdapterSpec, ...]:
    """Return all registered ecosystem adapters sorted deterministically by canonical name."""
    return _REGISTERED_ADAPTERS


def get_language_adapter_by_name(name: str) -> LanguageAdapterSpec | None:
    """Resolve a registered language adapter by canonical ecosystem name (case-insensitive)."""
    cleaned = (name or "").strip().lower()
    if not cleaned:
        return None
    return _ADAPTERS_BY_NAME.get(cleaned)


def get_language_adapter(path_or_ext: str | Path) -> LanguageAdapterSpec | None:
    """Resolve a registered language adapter from a file path or extension token."""
    ext = normalize_extension(path_or_ext, allow_bare_ext=True)
    if not ext:
        return None
    return _ADAPTERS_BY_EXT.get(ext)


def summarize_language_capabilities(
    rel_paths: Iterable[str | Path],
    *,
    unanalyzed_paths: Iterable[str | Path] | None = None,
) -> dict[str, Any]:
    """Summarize detected language ecosystems, capability tiers, and unmapped extensions deterministically.

    Designed for direct embedding into drift and index-health ``analysis_coverage`` telemetry.
    Files in ``unanalyzed_paths`` (such as non-opted-in YAML files) are excluded from ``covered_files``
    so capability telemetry never contradicts ``unanalyzed_owned_files``.
    """
    unanalyzed_set: set[str] = (
        {norm for raw in unanalyzed_paths if (norm := str(raw).strip().replace("\\", "/"))}
        if unanalyzed_paths is not None
        else set()
    )
    unique_paths: list[str] = []
    seen_paths: set[str] = set()
    for raw_path in rel_paths:
        norm = str(raw_path).strip().replace("\\", "/")
        if not norm or norm in seen_paths:
            continue
        seen_paths.add(norm)
        unique_paths.append(norm)

    counts_by_name: dict[str, int] = {}
    exts_by_name: dict[str, set[str]] = {}
    tier_counts: dict[str, int] = {
        CapabilityTier.TIER_1_SEMANTIC.value: 0,
        CapabilityTier.TIER_2_SYNTACTIC.value: 0,
    }
    unmapped_extensions: dict[str, int] = {}
    covered_files = 0
    unmapped_file_count = 0

    for norm_path in unique_paths:
        ext = normalize_extension(norm_path, allow_bare_ext=False)
        adapter = None if norm_path in unanalyzed_set else (_ADAPTERS_BY_EXT.get(ext) if ext else None)
        if adapter is None:
            unmapped_file_count += 1
            bucket = ext if ext else "<none>"
            unmapped_extensions[bucket] = unmapped_extensions.get(bucket, 0) + 1
            continue
        covered_files += 1
        counts_by_name[adapter.name] = counts_by_name.get(adapter.name, 0) + 1
        exts_by_name.setdefault(adapter.name, set()).add(ext)
        tier_counts[adapter.tier.value] += 1

    languages_payload = [
        {
            "name": name,
            "display_name": _ADAPTERS_BY_NAME[name].display_name,
            "tier": _ADAPTERS_BY_NAME[name].tier.value,
            "file_count": counts_by_name[name],
            "extensions": sorted(exts_by_name[name]),
            "capabilities": _ADAPTERS_BY_NAME[name].effective_capabilities(exts_by_name[name]).to_dict(),
        }
        for name in sorted(counts_by_name)
    ]

    return {
        "languages": languages_payload,
        "detected_tiers": {item["name"]: item["tier"] for item in languages_payload},
        "tier_counts": tier_counts,
        "total_files": len(unique_paths),
        "covered_files": covered_files,
        "unmapped_file_count": unmapped_file_count,
        "unmapped_extensions": dict(sorted(unmapped_extensions.items())),
    }
