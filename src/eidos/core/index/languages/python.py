"""Python ecosystem LanguageAdapter and structural member extractor (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
import sys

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

PYTHON_EXTENSIONS: frozenset[str] = frozenset({".py", ".pyi"})
PYTHON_BARREL_FILENAMES: frozenset[str] = frozenset({"__init__.py"})
PYTHON_MANIFEST_FILENAMES: frozenset[str] = frozenset({"pyproject.toml", "setup.py", "setup.cfg"})

PY_ENUM_BASE_NAMES: frozenset[str] = frozenset({"Enum", "IntEnum", "StrEnum", "Flag", "IntFlag", "ReprEnum"})
PY_FIELD_BASE_NAMES: frozenset[str] = frozenset({"TypedDict", "NamedTuple"})
PY_DATACLASS_DECO_RE = re.compile(r"@(?:[\w.]+\.)?dataclass\b")
_PY_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def extract_python_structural_members(content: str, suffix: str = ".py") -> dict[tuple[str, str, str], str]:
    """Extract normalized Enum, TypedDict, NamedTuple, and @dataclass field summaries from Python source."""
    summaries: dict[tuple[str, str, str], str] = {}
    if suffix not in PYTHON_EXTENSIONS:
        return summaries
    root = parse_tree_root(content, "python")
    if root is None:
        return summaries
    for cls in root.find_all(kind="class_definition"):
        cur = cls.parent()
        nested = False
        while cur is not None:
            if cur.kind() in ("function_definition", "class_definition"):
                nested = True
                break
            cur = cur.parent()
        cname = _extract_sg_node_name(cls, "python") if not nested else None
        body = cls.field("body") if cname else None
        if not cname or body is None:
            continue
        supers = cls.field("superclasses") or next((c for c in cls.children() if c.kind() == "argument_list"), None)
        base_leaves = {
            btxt.rsplit(".", 1)[-1].strip()
            for b in (non_comment_named_children(supers) if supers is not None else ())
            if b.kind() != "keyword_argument" and (btxt := b.text().split("[", 1)[0].strip())
        }
        is_enum = bool(base_leaves & PY_ENUM_BASE_NAMES)
        is_typed_fields = bool(base_leaves & PY_FIELD_BASE_NAMES)
        parent_n = cls.parent()
        is_dataclass = bool(
            parent_n is not None
            and parent_n.kind() == "decorated_definition"
            and any(ch.kind() == "decorator" and PY_DATACLASS_DECO_RE.search(ch.text()) for ch in parent_n.children())
        )
        if not (is_enum or is_typed_fields or is_dataclass):
            continue
        members: list[str] = []
        for stmt in non_comment_named_children(body):
            assign = (
                next((c for c in stmt.children() if c.kind() == "assignment"), None)
                if stmt.kind() == "expression_statement"
                else None
            )
            left = assign.field("left") if assign is not None else None
            if (
                assign is None
                or left is None
                or left.kind() != "identifier"
                or not (lname := left.text().strip())
                or lname.startswith("_")
                or (not is_enum and assign.field("type") is None)
            ):
                continue
            if cleaned := clean_member_text(assign.text(), ".py"):
                members.append(cleaned)
        if members:
            summaries[("class", "", cname)] = "; ".join(members)
    return summaries


def classify_python_import_specifier(specifier: str, _source_rel_path: str = "") -> ImportKind:
    """Classify a Python module import specifier into relative, stdlib, package, or unknown."""
    spec = specifier.strip()
    if not spec:
        return ImportKind.UNKNOWN
    if spec.startswith("."):
        return ImportKind.RELATIVE
    top_level = spec.split(".", 1)[0]
    if not _PY_IDENT_RE.match(top_level):
        return ImportKind.UNKNOWN
    if top_level in sys.stdlib_module_names:
        return ImportKind.STDLIB
    return ImportKind.PACKAGE


ADAPTER = LanguageAdapterSpec(
    name="python",
    display_name="Python",
    tier=CapabilityTier.TIER_1_SEMANTIC,
    extensions=PYTHON_EXTENSIONS,
    capabilities=LanguageCapabilities(
        ast_symbols=True,
        visibility=True,
        structural_members=True,
        import_resolution=True,
        barrel_consumers=True,
        same_package_consumers=False,
        test_spans=True,
        public_surface=True,
        http_topology=True,
        unresolved_import_diagnostics=True,
    ),
    barrel_filenames=PYTHON_BARREL_FILENAMES,
    manifest_filenames=PYTHON_MANIFEST_FILENAMES,
    tree_sitter_languages=("python",),
    structural_member_extractor=extract_python_structural_members,
    import_classifier=classify_python_import_specifier,
)
