"""Eidos core parsing, validation, graph modeling, and context slicing."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from eidos.core.index.context import ArchitecturalContextSlice, get_context_slice
    from eidos.core.spec.models import SpecDocument, ValidationReport
    from eidos.core.spec.parser import parse_spec_file
    from eidos.core.spec.validator import SpecValidator

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ArchitecturalContextSlice": ("eidos.core.index.context", "ArchitecturalContextSlice"),
    "SpecDocument": ("eidos.core.spec.models", "SpecDocument"),
    "SpecValidator": ("eidos.core.spec.validator", "SpecValidator"),
    "ValidationReport": ("eidos.core.spec.models", "ValidationReport"),
    "get_context_slice": ("eidos.core.index.context", "get_context_slice"),
    "parse_spec_file": ("eidos.core.spec.parser", "parse_spec_file"),
}

# Clear cached re-exports on importlib.reload so PEP 562 __getattr__ always re-resolves fresh classes/functions.
for _export_name in _LAZY_EXPORTS:
    globals().pop(_export_name, None)


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_path, attr_name = target
    value = getattr(importlib.import_module(mod_path), attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "ArchitecturalContextSlice",
    "SpecDocument",
    "SpecValidator",
    "ValidationReport",
    "get_context_slice",
    "parse_spec_file",
]
