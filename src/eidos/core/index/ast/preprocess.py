"""AST data models, language map, leaf reference/test utilities, and decomposed preprocessing facade (CMP-AST-SYMBOL-INDEXER)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from eidos.core.index.ast.lexers import (
    _BLOCK_COMMENT_CODE_RE as _BLOCK_COMMENT_CODE_RE,
)
from eidos.core.index.ast.lexers import (
    _BLOCK_COMMENT_EXTS as _BLOCK_COMMENT_EXTS,
)
from eidos.core.index.ast.lexers import (
    _HASH_COMMENT_EXTS as _HASH_COMMENT_EXTS,
)
from eidos.core.index.ast.lexers import (
    _LINE_COMMENT_CODE_RE as _LINE_COMMENT_CODE_RE,
)
from eidos.core.index.ast.lexers import (
    _PREPROC_IF_EXTS as _PREPROC_IF_EXTS,
)
from eidos.core.index.ast.lexers import (
    _RUST_LIFETIME_AT_START_RE as _RUST_LIFETIME_AT_START_RE,
)
from eidos.core.index.ast.lexers import (
    _RUST_TEST_ATTR_RE as _RUST_TEST_ATTR_RE,
)
from eidos.core.index.ast.lexers import (
    _SCRIPT_BLOCK_RE as _SCRIPT_BLOCK_RE,
)
from eidos.core.index.ast.lexers import (
    _blank_cpp_export_macros as _blank_cpp_export_macros,
)
from eidos.core.index.ast.lexers import (
    _blank_disabled_preproc_blocks as _blank_disabled_preproc_blocks,
)
from eidos.core.index.ast.lexers import (
    _blank_preserving_newlines as _blank_preserving_newlines,
)
from eidos.core.index.ast.lexers import (
    _blank_span_preserving_newlines as _blank_span_preserving_newlines,
)
from eidos.core.index.ast.lexers import (
    _extract_sfc_script_blocks as _extract_sfc_script_blocks,
)
from eidos.core.index.ast.lexers import (
    _looks_like_commented_out_code_block as _looks_like_commented_out_code_block,
)
from eidos.core.index.ast.lexers import (
    _looks_like_commented_out_code_line as _looks_like_commented_out_code_line,
)
from eidos.core.index.ast.lexers import (
    _normalize_ext as _normalize_ext,
)
from eidos.core.index.ast.lexers import (
    _strip_commented_out_code_blocks as _strip_commented_out_code_blocks,
)
from eidos.core.index.ast.lexers import (
    blank_comments_outside_strings as blank_comments_outside_strings,
)
from eidos.core.index.ast.lexers import (
    is_comment_node as is_comment_node,
)
from eidos.core.index.ast.lexers import (
    is_rust_cfg_test_attr as is_rust_cfg_test_attr,
)
from eidos.core.index.ast.lexers import (
    non_comment_named_children as non_comment_named_children,
)
from eidos.core.index.ast.lexers import (
    parse_sg_root as parse_sg_root,
)
from eidos.core.index.ast.signatures import (
    _C_CONTROL_KEYWORDS as _C_CONTROL_KEYWORDS,
)
from eidos.core.index.ast.signatures import (
    _extract_c_declarator_name as _extract_c_declarator_name,
)
from eidos.core.index.ast.signatures import (
    _extract_header_signature as _extract_header_signature,
)
from eidos.core.index.ast.signatures import (
    _extract_interface_member_summary as _extract_interface_member_summary,
)
from eidos.core.index.ast.signatures import (
    _extract_node_header_signature as _extract_node_header_signature,
)
from eidos.core.index.ast.signatures import (
    _extract_python_docstring as _extract_python_docstring,
)
from eidos.core.index.ast.signatures import (
    _extract_python_dunder_all_from_source as _extract_python_dunder_all_from_source,
)
from eidos.core.index.ast.signatures import (
    _extract_sg_node_name as _extract_sg_node_name,
)
from eidos.core.index.ast.signatures import (
    _extract_static_str_collection as _extract_static_str_collection,
)
from eidos.core.index.ast.signatures import (
    _is_nested_callable_node as _is_nested_callable_node,
)
from eidos.core.index.ast.signatures import (
    _parse_python_ast as _parse_python_ast,
)
from eidos.core.index.ast.signatures import (
    _strip_leading_decorators_from_signature as _strip_leading_decorators_from_signature,
)
from eidos.core.index.ast.signatures import (
    _strip_nested_angle_brackets as _strip_nested_angle_brackets,
)
from eidos.core.index.ast.signatures import (
    _strip_nested_square_brackets as _strip_nested_square_brackets,
)
from eidos.core.index.ast.signatures import (
    classify_python_module_constant_or_type as classify_python_module_constant_or_type,
)
from eidos.core.index.ast.visibility import (
    _BOUNDARY_ENTRYPOINT_NAMES as _BOUNDARY_ENTRYPOINT_NAMES,
)
from eidos.core.index.ast.visibility import (
    _RUST_CFG_TEST_SIMPLE_RE as _RUST_CFG_TEST_SIMPLE_RE,
)
from eidos.core.index.ast.visibility import (
    _RUST_SELF_VIS_RE as _RUST_SELF_VIS_RE,
)
from eidos.core.index.ast.visibility import (
    _collect_ts_pattern_names as _collect_ts_pattern_names,
)
from eidos.core.index.ast.visibility import (
    _evaluate_boundary_export as _evaluate_boundary_export,
)
from eidos.core.index.ast.visibility import (
    _evaluate_symbol_visibility as _evaluate_symbol_visibility,
)
from eidos.core.index.ast.visibility import (
    _extract_ts_exported_names as _extract_ts_exported_names,
)
from eidos.core.index.ast.visibility import (
    _has_csharp_xunit_skip_attr as _has_csharp_xunit_skip_attr,
)
from eidos.core.index.ast.visibility import (
    _has_rust_cfg_test_attr as _has_rust_cfg_test_attr,
)
from eidos.core.index.ast.visibility import (
    _is_boundary_export_symbol as _is_boundary_export_symbol,
)
from eidos.core.index.ast.visibility import (
    _is_component_surface_symbol as _is_component_surface_symbol,
)
from eidos.core.index.ast.visibility import (
    _is_public_symbol as _is_public_symbol,
)
from eidos.core.index.ast.visibility import (
    _is_rust_cfg_test_attr_text as _is_rust_cfg_test_attr_text,
)
from eidos.core.index.ast.visibility import (
    _is_rust_plain_pub_visibility_node as _is_rust_plain_pub_visibility_node,
)
from eidos.core.index.ast.visibility import (
    _is_rust_private_visibility_node as _is_rust_private_visibility_node,
)
from eidos.core.index.ast.visibility import (
    _is_rust_test_or_private_mod_item as _is_rust_test_or_private_mod_item,
)
from eidos.core.index.ast.visibility import (
    _is_ts_enclosing_object_exported as _is_ts_enclosing_object_exported,
)
from eidos.core.index.ast.visibility import (
    _normalize_rust_visibility_text as _normalize_rust_visibility_text,
)
from eidos.core.index.ast.visibility import (
    _ts_export_spec_text as _ts_export_spec_text,
)
from eidos.core.index.ast.visibility import (
    _ts_variable_binding_names as _ts_variable_binding_names,
)
from eidos.core.index.ast.visibility import (
    _unwrap_js_parens as _unwrap_js_parens,
)
from eidos.core.index.ast.visibility import (
    classify_rust_visibility as classify_rust_visibility,
)
from eidos.core.index.ast.visibility import (
    extract_ts_exported_bindings as extract_ts_exported_bindings,
)
from eidos.core.index.ast.visibility import (
    is_rust_test_or_private_mod_item as is_rust_test_or_private_mod_item,
)

INVARIANT_PATTERN = re.compile(r"(?<![A-Z0-9_-])(INV-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
POLICY_PATTERN = re.compile(r"(?<![A-Z0-9_-])(POL-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")
INV_OR_POL_TOKEN_RE = re.compile(r"(?<![A-Z0-9_-])((?:INV|POL)-[A-Z0-9]+(?:-[A-Z0-9]+)*)(?![A-Z0-9_]|-[A-Z0-9])")

AST_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".rs": "rust",
    ".go": "go",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".vue": "vue",
    ".svelte": "svelte",
}

_IDENT_NODE_KINDS = (
    "identifier",
    "simple_identifier",
    "property_identifier",
    "field_identifier",
    "type_identifier",
    "shorthand_property_identifier",
    "constant",
    "name",
)
_SKIP_SUBTREE_KINDS = frozenset(
    {
        "comment",
        "line_comment",
        "block_comment",
        "string",
        "string_literal",
        "line_string_literal",
        "multi_line_string_literal",
        "template_string",
        "interpreted_string_literal",
        "raw_string_literal",
        "verbatim_string_literal",
        "concatenated_string",
    }
)

MAX_REFS_PER_FILE = 500
_REF_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_NOISY_REFERENCE_BUILTINS: frozenset[str] = frozenset(
    {
        "len",
        "str",
        "int",
        "float",
        "bool",
        "dict",
        "list",
        "set",
        "tuple",
        "bytes",
        "get",
        "items",
        "keys",
        "values",
        "append",
        "extend",
        "update",
        "pop",
        "clear",
        "copy",
        "add",
        "remove",
        "discard",
        "push",
        "shift",
        "unshift",
        "slice",
        "splice",
        "concat",
        "map",
        "filter",
        "reduce",
        "forEach",
        "find",
        "some",
        "every",
        "includes",
        "indexOf",
        "toString",
        "valueOf",
        "print",
        "printf",
        "println",
        "format",
        "join",
        "split",
        "strip",
        "lstrip",
        "rstrip",
        "trim",
        "replace",
        "lower",
        "upper",
        "startswith",
        "endswith",
        "isinstance",
        "issubclass",
        "hasattr",
        "getattr",
        "setattr",
        "delattr",
        "super",
        "type",
        "range",
        "enumerate",
        "zip",
        "sorted",
        "reversed",
        "any",
        "all",
        "min",
        "max",
        "sum",
        "abs",
        "round",
        "open",
        "close",
        "read",
        "write",
        "next",
        "iter",
        "repr",
        "hash",
        "dir",
        "vars",
        "object",
        "Exception",
        "BaseException",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "OSError",
        "AttributeError",
        "NotImplementedError",
        "AssertionError",
        "Error",
        "Promise",
        "Array",
        "Object",
        "String",
        "Number",
        "Boolean",
        "Math",
        "JSON",
        "Date",
        "RegExp",
        "log",
        "warn",
        "error",
        "info",
        "debug",
        "assert",
        "expect",
        "describe",
        "test",
        "unwrap",
        "clone",
        "default",
        "from",
        "into",
        "new",
        "self",
        "this",
        "cls",
        "true",
        "false",
        "null",
        "none",
        "None",
        "True",
        "False",
        "undefined",
    }
)


@dataclass
class CodeSymbol:
    """A granular syntax-level code symbol (class, function, method, interface, variable, constant, type)."""

    name: str
    kind: str
    file_path: str
    line_start: int
    line_end: int
    docstring: str | None = None
    parent_symbol: str | None = None
    signature: str | None = None
    is_public: bool | None = None
    is_boundary_export: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "docstring": self.docstring,
            "parent_symbol": self.parent_symbol,
            "signature": self.signature,
            "is_boundary_export": self.is_boundary_export,
        }


@dataclass
class TestFunctionBinding:
    """An automated test function and its bound living specification invariants and policies."""

    test_file: str
    test_name: str
    line_start: int
    line_end: int
    invariants: list[str] = field(default_factory=list)
    policies: list[str] = field(default_factory=list)

    @property
    def identifier(self) -> str:
        return f"{self.test_file}::{self.test_name}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "identifier": self.identifier,
            "test_file": self.test_file,
            "test_name": self.test_name,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "invariants": self.invariants,
            "policies": self.policies,
        }


@dataclass
class SymbolReference:
    """AST-extracted symbol call, instantiation, or inheritance/type reference site."""

    caller_symbol: str
    referenced_symbol: str
    ref_kind: str
    line_num: int


def is_valid_reference_name(name: str) -> bool:
    """Return True if ``name`` is a non-noisy identifier eligible for ``symbol_references``."""
    if not name or len(name) < 3 or name in _NOISY_REFERENCE_BUILTINS:
        return False
    return bool(_REF_IDENT_RE.match(name))


def matches_bound_test_symbol(candidate_name: str, bound_func_part: str, rel_file: str) -> bool:
    """Return True when ``candidate_name`` matches ``bound_func_part`` (exact or non-PHP ``::``/``.`` suffix)."""
    cand = (candidate_name or "").strip()
    bound = (bound_func_part or "").strip()
    if not cand or not bound:
        return False
    ext = _normalize_ext(rel_file)
    if ext == ".py" and bound.endswith("]") and "[" in bound:
        bracket_idx = bound.find("[")
        if bracket_idx > 0:
            bound = bound[:bracket_idx]
    if cand == bound:
        return True
    if ext == ".php":
        return False
    if "::" not in bound and ("." not in bound or " " in bound):
        if " " in cand:
            return cand.endswith(f"::{bound}")
        return cand.endswith((f"::{bound}", f".{bound}"))
    if " " in cand or " " in bound:
        return cand.endswith(f"::{bound}")
    norm_cand = cand.replace(".", "::")
    norm_bound = bound.replace(".", "::")
    return norm_cand == norm_bound or norm_cand.endswith(f"::{norm_bound}")


def _collect_ast_non_comment_idents_optional(content: str, ext: str) -> set[str] | None:
    """Return AST identifier tokens outside comments/strings, or ``None`` if unsupported or every block failed ``SgRoot``."""
    lang = AST_LANGUAGE_MAP.get(_normalize_ext(ext))
    if not lang:
        return None
    if not content:
        return set()
    sg_lang = "tsx" if lang in ("vue", "svelte") else lang
    blocks = [b for b, _ in _extract_sfc_script_blocks(content)] if lang in ("vue", "svelte") else [content]
    idents: set[str] = set()
    parsed_any = False
    for blk in blocks:
        try:
            root_node = parse_sg_root(blk, sg_lang).root()
        except (RuntimeError, ValueError):
            continue
        parsed_any = True
        for ik in _IDENT_NODE_KINDS:
            try:
                found = root_node.find_all(kind=ik)
            except RuntimeError:
                continue
            for nd in found:
                in_skipped = False
                anc = nd.parent()
                while anc is not None:
                    ak = anc.kind()
                    if ak in ("interpolation", "template_substitution", "interpolated_expression"):
                        break
                    if ak in _SKIP_SUBTREE_KINDS or (ak == "import_statement" and sg_lang == "python"):
                        in_skipped = True
                        break
                    anc = anc.parent()
                if not in_skipped:
                    txt = nd.text().strip()
                    if txt:
                        idents.add(txt)
    if blocks and not parsed_any:
        return None
    return idents


def collect_ast_non_comment_idents(content: str, ext: str) -> set[str]:
    """Collect AST identifier tokens outside comments, string literals, and Python module-only ``import`` paths."""
    res = _collect_ast_non_comment_idents_optional(content, ext)
    return res if res is not None else set()


def _extract_preceding_context(lines: list[str], start_line_1based: int) -> str:
    """Collect decorators, attributes, and comments immediately preceding a function definition."""
    collected: list[str] = []
    idx = start_line_1based - 2
    in_block_comment = False
    while idx >= 0:
        stripped = lines[idx].strip()
        if in_block_comment:
            collected.append(stripped)
            if "/*" in stripped:
                in_block_comment = False
            idx -= 1
            continue
        if stripped.endswith("*/") and ("/*" not in stripped or stripped.rfind("/*") > stripped.rfind("*/")):
            collected.append(stripped)
            in_block_comment = True
            idx -= 1
            continue
        if stripped.startswith(("#", "//", "/*", "*", "*/", "@", "#[")) or (
            stripped == "" and collected and collected[-1].startswith(("@", "#["))
        ):
            collected.append(stripped)
            idx -= 1
        else:
            break
    collected.reverse()
    return "\n".join(collected)
