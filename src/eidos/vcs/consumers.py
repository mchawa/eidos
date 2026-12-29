"""Deterministic untouched sibling consumer detection for diff review (CMP-DRIFT-DETECTOR).

Intersects modified, removed, and body-changed AST symbols in a Git diff with
SQLite-indexed polyglot reverse imports (`code_symbols`) and file token tables
(`file_tokens_fts`), surfacing non-blocking advisory consumers outside the diff.
"""

from __future__ import annotations

import ast
import contextlib
import difflib
import posixpath
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import AstGrepIndexer, get_ast_indexer
from eidos.core.index.ast.preprocess import (
    _collect_ast_non_comment_idents_optional,
    _extract_sfc_script_blocks,
    _parse_python_ast,
    parse_sg_root,
)
from eidos.core.index.ast.visibility import (
    _extract_ts_decl_name,
    _extract_ts_exported_names,
    _is_public_symbol,
    _unwrap_js_parens,
)
from eidos.core.index.ast_diff import AST_DIFF_EXTS
from eidos.core.index.graph.storage import iter_sqlite_chunks
from eidos.core.index.sync.code_graph import (
    build_polyglot_import_context,
    resolve_import_target_files,
)
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.core.workspace.project import is_generated_or_vendored, normalize_rel_path
from eidos.vcs.structural import (
    _boundary_removed_keys,
    _clean_symbol_name,
    _covered_by_reexports,
    _expand_wildcard_reexports,
)

_MIN_SYMBOL_TOKEN_LEN = 3
_NAMESPACE_EXTS = (".cs", ".java", ".kt", ".kts")
_JS_TS_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"})
_CASE_INSENSITIVE_EXTS = frozenset({".php"})
_BARREL_FILENAMES = frozenset(
    {
        "__init__.py",
        "index.ts",
        "index.tsx",
        "index.mts",
        "index.cts",
        "index.js",
        "index.jsx",
        "index.mjs",
        "index.cjs",
        "mod.rs",
        "lib.rs",
    }
)
_WILDCARD_REEXPORT_RE = re.compile(r"(?:export\s+\*\s+from\b|import\s+\*|::\s*\*)")
_CHANGE_KIND_SEVERITY: dict[str, int] = {
    "file_deleted": 0,
    "symbol_removed": 1,
    "signature_changed": 2,
    "body_changed": 3,
    "symbol_added": 4,
}
_TOP_LEVEL_ASSIGN_RE = re.compile(
    r"^\s*(?:export\s+(?:const|let|var)\s+|pub(?:\([^)]*\))?\s+(?:const|static)\s+|const\s+|let\s+|var\s+|final\s+)?"
    r"([A-Za-z_][A-Za-z0-9_]{2,})\s*(?::[^=\n]+)?=(?!=)"
)
_TOP_LEVEL_SKIP_NAMES = frozenset({"return", "yield", "raise", "assert", "import", "from", "elif", "while", "if"})
_TS_DECL_KINDS = (
    "function_declaration",
    "function_signature",
    "generator_function_declaration",
    "class_declaration",
    "abstract_class_declaration",
    "interface_declaration",
    "type_alias_declaration",
    "enum_declaration",
)


@dataclass
class _FileChangeSummary:
    """Extracted symbol-level change metadata for a single modified code file."""

    is_deleted: bool = False
    deleted_namespaces: list[str] = field(default_factory=list)
    symbol_kinds: dict[str, set[str]] = field(default_factory=dict)
    symbol_tokens: dict[str, str] = field(default_factory=dict)
    symbol_exact_tokens: dict[str, str] = field(default_factory=dict)
    default_export_removed: bool = False
    default_export_symbol: str = ""
    default_export_symbols: set[str] = field(default_factory=set)

    def add_symbol(self, display_name: str, token: str, kind: str) -> None:
        if not display_name or len(token) < _MIN_SYMBOL_TOKEN_LEN:
            return
        self.symbol_tokens.setdefault(display_name, token.lower())
        self.symbol_exact_tokens.setdefault(display_name, token)
        self.symbol_kinds.setdefault(display_name, set()).add(kind)


@dataclass
class _JsTsImportBinding:
    """Aggregated JS/TS import/re-export bindings from one consumer file targeting a resolved module."""

    named: dict[str, set[str]] = field(default_factory=dict)
    reexported: dict[str, set[str]] = field(default_factory=dict)
    has_default: bool = False
    default_locals: set[str] = field(default_factory=set)
    default_props: set[str] = field(default_factory=set)
    default_prop_lines: dict[str, list[int]] = field(default_factory=dict)
    has_namespace: bool = False
    has_wildcard_reexport: bool = False
    has_dynamic_or_cjs: bool = False
    has_any_matched_stmt: bool = False

    @property
    def is_explicit_esm(self) -> bool:
        return self.has_any_matched_stmt and not self.has_namespace and not self.has_dynamic_or_cjs


def _ts_sg_lang_for_suffix(suffix: str) -> str:
    if suffix in (".tsx", ".jsx", ".vue", ".svelte"):
        return "tsx"
    if suffix in (".ts", ".mts", ".cts"):
        return "typescript"
    return "javascript"


def _unquote_js_string(raw: str) -> str:
    txt = raw.strip()
    if len(txt) >= 2 and txt[0] in ("'", '"', "`") and txt[-1] == txt[0]:
        return txt[1:-1].strip()
    return txt.strip("'\"`")


def _extract_js_ts_exported_names(content: str, suffix: str) -> set[str]:
    """Return exported local and public names for a JS/TS/SFC source via Tree-sitter."""
    if not content or "export" not in content:
        return set()
    ts_lang = _ts_sg_lang_for_suffix(suffix)
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    exports: set[str] = set()
    for block_text, _ in blocks:
        if "export" in block_text:
            exports.update(_extract_ts_exported_names(block_text, lang=ts_lang, include_local_names=True))
    return exports


def _ts_specifier_names(spec: Any) -> tuple[str, str]:
    """Return ``(imported_or_local_name, alias_or_same)`` for a JS/TS ``import_specifier`` or ``export_specifier``."""
    name_node = spec.field("name")
    alias_node = spec.field("alias")
    imp_name = _unquote_js_string(name_node.text()) if name_node is not None else ""
    alias_name = _unquote_js_string(alias_node.text()) if alias_node is not None else imp_name
    return imp_name, alias_name


def _inspect_js_ts_default_and_aliases(
    content: str, suffix: str
) -> tuple[bool, str | None, bool, dict[str, set[str]], bool]:
    """Return ``(has_default, default_name, default_is_also_named, local_aliases, has_default_reexport)``."""
    if not content or "export" not in content:
        return False, None, False, {}, False
    ts_lang = _ts_sg_lang_for_suffix(suffix)
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    has_default = False
    has_default_reexport = False
    default_name: str | None = None
    non_default_names: set[str] = set()
    local_aliases: dict[str, set[str]] = {}
    for block_text, _ in blocks:
        if "export" not in block_text:
            continue
        try:
            ts_root = parse_sg_root(block_text, ts_lang).root()
        except (RuntimeError, ValueError):
            continue
        for exp in ts_root.find_all(kind="export_statement"):
            kids = list(exp.children())
            has_source = exp.field("source") is not None or any(c.kind() == "from" for c in kids)
            if any(c.kind() == "default" for c in kids):
                has_default = True
                found_nm = next(
                    (
                        _extract_ts_decl_name(ch) if ch.kind() in _TS_DECL_KINDS else ch.text().strip()
                        for ch in kids
                        if ch.kind() in _TS_DECL_KINDS or ch.kind() in ("identifier", "type_identifier")
                    ),
                    None,
                )
                default_name = found_nm or "default"
                continue
            non_default_names.update(
                _extract_ts_exported_names(exp.text(), ts_root=exp, lang=ts_lang, include_local_names=False)
                - {"default"}
            )
            for ch in kids:
                if ch.kind() == "export_clause":
                    for spec in ch.find_all(kind="export_specifier"):
                        loc_txt, pub_txt = _ts_specifier_names(spec)
                        if pub_txt == "default":
                            has_default = True
                            if has_source:
                                has_default_reexport = True
                                default_name = default_name or "default"
                            else:
                                default_name = loc_txt or default_name or "default"
                        elif not has_source and loc_txt and pub_txt and loc_txt != pub_txt:
                            local_aliases.setdefault(loc_txt, set()).add(pub_txt)
        for stmt in ts_root.children():
            if stmt.kind() != "expression_statement":
                continue
            assign = next((c for c in stmt.children() if c.kind() == "assignment_expression"), None)
            left = assign.field("left") if assign is not None else None
            right = assign.field("right") if assign is not None else None
            if (
                left is not None
                and right is not None
                and left.kind() == "member_expression"
                and left.text().strip() == "module.exports"
            ):
                has_default = True
                rhs = _unwrap_js_parens(right)
                default_name = (
                    (rhs.text().strip() or "default")
                    if (rhs is not None and rhs.kind() == "identifier")
                    else (default_name or "default")
                )
                non_default_names.update(
                    _extract_ts_exported_names(block_text, ts_root=ts_root, lang=ts_lang, include_local_names=False)
                    - {"default"}
                )
    default_is_also_named = bool(default_name and default_name in non_default_names)
    filtered_aliases = {loc: pubs for loc, pubs in local_aliases.items() if loc not in non_default_names}
    return has_default, default_name, default_is_also_named, filtered_aliases, has_default_reexport


def _parse_js_ts_file_imports(content: str, suffix: str) -> dict[str, _JsTsImportBinding] | None:
    """Parse JS/TS/SFC import/re-export/require statements keyed by raw module specifier."""
    ts_lang = _ts_sg_lang_for_suffix(suffix)
    blocks = _extract_sfc_script_blocks(content) if suffix in (".vue", ".svelte") else [(content, 0)]
    by_spec: dict[str, _JsTsImportBinding] = {}
    parsed_any = False
    for block_text, line_offset in blocks:
        try:
            ts_root = parse_sg_root(block_text, ts_lang).root()
        except (RuntimeError, ValueError):
            continue
        parsed_any = True
        block_bindings: list[_JsTsImportBinding] = []
        for stmt in ts_root.find_all(kind="import_statement"):
            req_clause = next((ch for ch in stmt.children() if ch.kind() == "import_require_clause"), None)
            if req_clause is not None:
                req_src = req_clause.field("source") or next(
                    (ch for ch in req_clause.children() if ch.kind() == "string"), None
                )
                if req_src is not None and (spec := _unquote_js_string(req_src.text())):
                    b = by_spec.setdefault(spec, _JsTsImportBinding())
                    b.has_any_matched_stmt = True
                    b.has_dynamic_or_cjs = True
                continue
            src = stmt.field("source")
            if src is None or not (spec := _unquote_js_string(src.text())):
                continue
            b = by_spec.setdefault(spec, _JsTsImportBinding())
            b.has_any_matched_stmt = True
            block_bindings.append(b)
            clause = next((ch for ch in stmt.children() if ch.kind() == "import_clause"), None)
            if clause is None:
                continue
            for ch in clause.children():
                ck = ch.kind()
                if ck in ("identifier", "type_identifier"):
                    b.has_default = True
                    if local := ch.text().strip():
                        b.default_locals.add(local)
                elif ck == "namespace_import":
                    b.has_namespace = True
                elif ck == "named_imports":
                    for sp in ch.find_all(kind="import_specifier"):
                        imp_name, loc_name = _ts_specifier_names(sp)
                        if not imp_name:
                            continue
                        if imp_name == "default":
                            b.has_default = True
                            if loc_name:
                                b.default_locals.add(loc_name)
                            b.named.setdefault("default", set()).add(loc_name or "default")
                        else:
                            b.named.setdefault(imp_name, set()).add(loc_name or imp_name)
        for stmt in ts_root.find_all(kind="export_statement"):
            src = stmt.field("source")
            if src is None or not (spec := _unquote_js_string(src.text())):
                continue
            b = by_spec.setdefault(spec, _JsTsImportBinding())
            b.has_any_matched_stmt = True
            for ch in stmt.children():
                ck = ch.kind()
                if ck in ("*", "namespace_export"):
                    b.has_namespace = True
                    if ck == "*":
                        b.has_wildcard_reexport = True
                elif ck == "export_clause":
                    for sp in ch.find_all(kind="export_specifier"):
                        imp_name, alias_txt = _ts_specifier_names(sp)
                        if not imp_name:
                            continue
                        if imp_name == "default":
                            b.has_default = True
                            pub = alias_txt or "default"
                            b.named.setdefault("default", set()).add(pub)
                            b.reexported.setdefault("default", set()).add(pub)
                        else:
                            pub = alias_txt or imp_name
                            b.named.setdefault(imp_name, set()).add(pub)
                            b.reexported.setdefault(imp_name, set()).add(pub)
        for call in ts_root.find_all(kind="call_expression"):
            fn = call.field("function")
            fn_txt = fn.text().strip() if fn is not None else ""
            if fn_txt in ("require", "import") or any(ch.kind() == "import" for ch in call.children()):
                args = call.field("arguments")
                if args is None:
                    continue
                first_arg = next(
                    (
                        ch
                        for ch in args.children()
                        if ch.kind() not in ("comment", "line_comment", "block_comment")
                        and ch.text() not in ("(", ")", ",")
                    ),
                    None,
                )
                if first_arg is not None and first_arg.kind() in ("string", "template_string"):
                    raw = first_arg.text().strip()
                    if (
                        len(raw) >= 2
                        and raw[0] in ("'", '"', "`")
                        and raw[-1] == raw[0]
                        and not (first_arg.kind() == "template_string" and "${" in raw)
                        and (spec := raw[1:-1].strip())
                    ):
                        b = by_spec.setdefault(spec, _JsTsImportBinding())
                        b.has_any_matched_stmt = True
                        b.has_dynamic_or_cjs = True
        local_to_bindings: dict[str, list[_JsTsImportBinding]] = {}
        for b in block_bindings:
            for d_local in b.default_locals:
                local_to_bindings.setdefault(d_local, []).append(b)
        if local_to_bindings:
            for me in ts_root.find_all(kind="member_expression"):
                obj = me.field("object")
                prop = me.field("property")
                if (
                    obj is not None
                    and obj.kind() == "identifier"
                    and (targets := local_to_bindings.get(obj.text().strip()))
                    and prop is not None
                    and prop.kind() == "property_identifier"
                ):
                    pname = prop.text().strip()
                    lno = me.range().start.line + 1 + line_offset
                    for tb in targets:
                        tb.default_props.add(pname)
                        tb.default_prop_lines.setdefault(pname, []).append(lno)
    return None if (blocks and not parsed_any) else by_spec


def _merge_js_ts_bindings(bindings: Iterable[_JsTsImportBinding]) -> _JsTsImportBinding:
    merged = _JsTsImportBinding()
    for b in bindings:
        merged.has_any_matched_stmt |= b.has_any_matched_stmt
        merged.has_default |= b.has_default
        merged.has_namespace |= b.has_namespace
        merged.has_wildcard_reexport |= b.has_wildcard_reexport
        merged.has_dynamic_or_cjs |= b.has_dynamic_or_cjs
        merged.default_locals.update(b.default_locals)
        merged.default_props.update(b.default_props)
        for pname, lines in b.default_prop_lines.items():
            merged.default_prop_lines.setdefault(pname, []).extend(lines)
        for exp_name, locals_set in b.named.items():
            merged.named.setdefault(exp_name, set()).update(locals_set)
        for exp_name, reexp_set in b.reexported.items():
            merged.reexported.setdefault(exp_name, set()).update(reexp_set)
    return merged


def _norm_path(path: str) -> str:
    return normalize_rel_path(path, strip_leading_slash=False, strip_trailing_slash=True)


def _exact_token_for_symbol(parent: str, name: str) -> tuple[str, str]:
    """Return ``(display_name, exact_lookup_token)`` resolving dunders/constructors/short methods to innermost parent."""
    raw_parent = (parent or "").strip()
    clean_parent = raw_parent.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
    clean_name = (name or "").strip()
    display = f"{raw_parent}.{clean_name}" if raw_parent and clean_name else (clean_name or raw_parent)
    is_dunder = clean_name.startswith("__") and clean_name.endswith("__") and len(clean_name) >= 4
    if is_dunder or clean_name in ("constructor", "new") or len(clean_name) < _MIN_SYMBOL_TOKEN_LEN:
        token = clean_parent if len(clean_parent) >= _MIN_SYMBOL_TOKEN_LEN else ""
    else:
        token = clean_name
    return display, token


def _token_for_symbol(parent: str, name: str) -> tuple[str, str]:
    """Return ``(display_name, lookup_token)`` resolving dunders/constructors/short methods to innermost parent class."""
    display, token = _exact_token_for_symbol(parent, name)
    return display, token.lower()


def _barrel_reexport_tokens(sym_name: str, sym_tok: str) -> set[str]:
    """Return candidate tokens a named re-export barrel may mention for ``sym_name`` (leaf + enclosing type names)."""
    tokens: set[str] = set()
    if sym_tok:
        tokens.add(sym_tok)
    parent_part = ""
    if "." in sym_name:
        parent_part = sym_name.rsplit(".", 1)[0].strip()
    elif "::" in sym_name:
        parent_part = sym_name.rsplit("::", 1)[0].strip()
    if parent_part:
        for seg in re.split(r"::|\.", parent_part):
            clean_seg = seg.strip().lower()
            if len(clean_seg) >= _MIN_SYMBOL_TOKEN_LEN:
                tokens.add(clean_seg)
    return tokens


def _changed_line_ranges(old_text: str, new_text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Return 1-based inclusive changed line ranges ``(old_ranges, new_ranges)`` via difflib."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    old_ranges: list[tuple[int, int]] = []
    new_ranges: list[tuple[int, int]] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        if i2 > i1:
            old_ranges.append((i1 + 1, i2))
        if j2 > j1:
            new_ranges.append((j1 + 1, j2))
    return old_ranges, new_ranges


def _innermost_overlapping_symbols(symbols: list[Any], start: int, end: int) -> list[Any]:
    """Return overlapping non-import symbols, preferring innermost nested definitions over enclosing classes."""
    hits = [
        sym
        for sym in symbols
        if sym.kind not in ("import", "namespace") and sym.line_start <= end and sym.line_end >= start
    ]
    if len(hits) <= 1:
        return hits
    innermost = [
        cand
        for cand in hits
        if not any(
            other is not cand
            and other.line_start >= cand.line_start
            and other.line_end <= cand.line_end
            and (other.line_start > cand.line_start or other.line_end < cand.line_end)
            for other in hits
        )
    ]
    return innermost or hits


def _is_python_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__") and len(name) >= 4


def _extract_python_top_level_assigns(source: str) -> list[tuple[str, int, int]] | None:
    """Return ``[(name, line_start, line_end), ...]`` for Python module-scope assignments via ``_parse_python_ast``."""
    tree = _parse_python_ast(source)
    if tree is None:
        return None
    assigns: list[tuple[str, int, int]] = []
    for node in tree.body:
        start = getattr(node, "lineno", 0)
        end = getattr(node, "end_lineno", start) or start
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and len(tgt.id) >= _MIN_SYMBOL_TOKEN_LEN and not _is_python_dunder(tgt.id):
                    assigns.append((tgt.id, start, end))
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and len(node.target.id) >= _MIN_SYMBOL_TOKEN_LEN
            and not _is_python_dunder(node.target.id)
        ):
            assigns.append((node.target.id, start, end))
    return assigns


def _extract_top_level_identifiers(lines: list[str], start: int, end: int) -> list[str]:
    """Extract non-Python module-scope constant/variable names modified outside any function or class body."""
    names: list[str] = []
    for line_no in range(max(1, start), min(len(lines), end) + 1):
        raw = lines[line_no - 1]
        if raw != raw.lstrip(" \t"):
            continue
        m = _TOP_LEVEL_ASSIGN_RE.match(raw)
        if m:
            ident = m.group(1)
            if ident.lower() not in _TOP_LEVEL_SKIP_NAMES and not _is_python_dunder(ident) and ident not in names:
                names.append(ident)
    return names


def _extract_file_change_summary(
    cf: str,
    old_c: str | None,
    new_c: str | None,
    *,
    smap: Any,
    symbol_diff: Any,
    repo_root: Path | None = None,
) -> _FileChangeSummary:
    """Summarize deleted, signature-changed, body-changed, and added symbols for one modified code file."""
    summary = _FileChangeSummary()
    indexer = get_ast_indexer()
    suffix = Path(cf).suffix.lower()
    is_js_ts = suffix in _JS_TS_EXTS

    if old_c is not None and new_c is None:
        summary.is_deleted = True
        if cf.endswith(_NAMESPACE_EXTS):
            summary.deleted_namespaces = indexer.extract_declared_namespaces(cf, old_c)
        if cf.endswith((*_NAMESPACE_EXTS, ".go")):
            for s in indexer.extract_symbols(cf, old_c):
                display, tok = _exact_token_for_symbol(s.parent_symbol or "", s.name)
                summary.add_symbol(display, tok, "file_deleted")
            if cf.endswith(".go"):
                old_lines = old_c.splitlines()
                for ident in _extract_top_level_identifiers(old_lines, 1, len(old_lines)):
                    if ident not in summary.symbol_kinds:
                        summary.add_symbol(ident, ident, "file_deleted")
        return summary

    if old_c is None and new_c is not None:
        if smap.supports(cf):
            for key in smap.get(cf, 1):
                parent = str(key[1]) if len(key) >= 3 and key[1] else ""
                base = (
                    _clean_symbol_name(None, (key[0], "", key[2])) if len(key) >= 3 else _clean_symbol_name(None, key)
                )
                display, tok = _exact_token_for_symbol(parent, base)
                summary.add_symbol(display, tok, "symbol_added")
            if hasattr(smap, "get_boundary"):
                for key in smap.get_boundary(cf, 1):
                    parent = str(key[1]) if len(key) >= 3 and key[1] else ""
                    base = (
                        _clean_symbol_name(None, (key[0], "", key[2]))
                        if len(key) >= 3
                        else _clean_symbol_name(None, key)
                    )
                    if base.startswith("*"):
                        continue
                    display, tok = _exact_token_for_symbol(parent, base)
                    if display not in summary.symbol_kinds:
                        summary.add_symbol(display, tok, "symbol_added")
        return summary

    if old_c is None or new_c is None:
        return summary

    still_present_boundary: set[str] = set()
    still_present_reexports: set[str] = set()
    old_boundary_names: set[str] = set()
    old_reexports: set[str] = set()
    if smap is not None and hasattr(smap, "get_boundary") and smap.supports(cf):
        for bk in smap.get_boundary(cf, 1):
            clean_new = _clean_symbol_name(symbol_diff, bk)
            still_present_boundary.add(clean_new)
            if bk and bk[0] == "export":
                still_present_reexports.add(clean_new)
        for bk in smap.get_boundary(cf, 0):
            clean_old = _clean_symbol_name(symbol_diff, bk)
            old_boundary_names.add(clean_old)
            if bk and bk[0] == "export":
                old_reexports.add(clean_old)
        still_present_reexports = _expand_wildcard_reexports(cf, still_present_reexports, smap, 1, repo_root=repo_root)
        old_reexports = _expand_wildcard_reexports(cf, old_reexports, smap, 0, repo_root=repo_root)

    old_local_aliases: dict[str, set[str]] = {}
    new_local_aliases: dict[str, set[str]] = {}
    if is_js_ts:
        old_has_def, old_def_name, old_def_is_named, old_local_aliases, _old_def_reexp = (
            _inspect_js_ts_default_and_aliases(old_c, suffix)
        )
        new_has_def, new_def_name, _new_def_is_named, new_local_aliases, new_has_def_reexp = (
            _inspect_js_ts_default_and_aliases(new_c, suffix)
        )
        if old_has_def:
            old_reexports.add("default")
            summary.default_export_symbols.add("default")
            if old_def_name:
                summary.default_export_symbols.add(old_def_name)
        if new_has_def:
            still_present_reexports.add("default")
            summary.default_export_symbols.add("default")
            if new_def_name:
                summary.default_export_symbols.add(new_def_name)
        if old_has_def and not new_has_def:
            summary.default_export_removed = True
            summary.default_export_symbol = old_def_name or "default"
        elif old_has_def and new_has_def_reexp and old_def_name and old_def_name != "default" and not old_def_is_named:
            still_present_reexports.add(old_def_name)

    def _add_with_aliases(
        parent: str,
        base_name: str,
        kind_label: str,
        *,
        aliases_map: dict[str, set[str]],
        skip_if_present: bool = False,
        only_if_new: bool = False,
    ) -> None:
        if is_js_ts and not parent and base_name in aliases_map:
            targets = [
                (pub, pub)
                for pub in sorted(aliases_map[base_name])
                if not (
                    kind_label == "symbol_removed"
                    and (pub in still_present_boundary or _covered_by_reexports(pub, still_present_reexports))
                )
                and not (kind_label == "symbol_added" and _covered_by_reexports(pub, old_reexports))
            ]
        else:
            targets = [_exact_token_for_symbol(parent, base_name)]
        for display, tok in targets:
            if only_if_new and display in summary.symbol_kinds:
                continue
            if skip_if_present:
                existing = summary.symbol_kinds.get(display)
                if existing and (existing & {"symbol_removed", "signature_changed", "symbol_added"}):
                    continue
            summary.add_symbol(display, tok, kind_label)

    if symbol_diff is not None:
        for attr, kind_label in (
            ("removed", "symbol_removed"),
            ("changed", "signature_changed"),
            ("added", "symbol_added"),
        ):
            aliases_for_attr = old_local_aliases if kind_label == "symbol_removed" else new_local_aliases
            for key in getattr(symbol_diff, attr, ()) or ():
                clean_key = _clean_symbol_name(symbol_diff, key)
                if kind_label == "symbol_removed" and _covered_by_reexports(clean_key, still_present_reexports):
                    continue
                if kind_label == "symbol_added" and _covered_by_reexports(clean_key, old_reexports):
                    continue
                parent = str(key[1]) if len(key) >= 3 and key[1] else ""
                base_clean = (
                    _clean_symbol_name(symbol_diff, (key[0], "", key[2]))
                    if len(key) >= 3
                    else _clean_symbol_name(symbol_diff, key)
                )
                _add_with_aliases(parent, base_clean, kind_label, aliases_map=aliases_for_attr)
        boundary_removed = _boundary_removed_keys(symbol_diff, smap, cf)
        boundary_added = list(getattr(symbol_diff, "boundary_added", ()) or ())
        for keys, kind_label in (
            (boundary_removed, "symbol_removed"),
            (boundary_added, "symbol_added"),
        ):
            aliases_for_bnd = old_local_aliases if kind_label == "symbol_removed" else new_local_aliases
            for key in keys:
                clean_key = _clean_symbol_name(symbol_diff, key)
                if clean_key.startswith("*"):
                    continue
                if kind_label == "symbol_removed" and (
                    clean_key in still_present_boundary or _covered_by_reexports(clean_key, still_present_reexports)
                ):
                    continue
                if kind_label == "symbol_added" and (
                    (key and key[0] == "export" and clean_key in old_boundary_names)
                    or _covered_by_reexports(clean_key, old_reexports)
                ):
                    continue
                parent = str(key[1]) if len(key) >= 3 and key[1] else ""
                base_clean = (
                    _clean_symbol_name(symbol_diff, (key[0], "", key[2]))
                    if len(key) >= 3
                    else _clean_symbol_name(symbol_diff, key)
                )
                use_aliases = {} if (key and key[0] == "export") else aliases_for_bnd
                _add_with_aliases(parent, base_clean, kind_label, aliases_map=use_aliases, only_if_new=True)

    if suffix not in AST_DIFF_EXTS:
        return summary

    old_ranges, new_ranges = _changed_line_ranges(old_c, new_c)
    if not old_ranges and not new_ranges:
        return summary

    if hasattr(smap, "get_raw_symbols") and smap.versions_of(cf) == (old_c, new_c):
        new_symbols = smap.get_raw_symbols(cf, 1)
        old_symbols = smap.get_raw_symbols(cf, 0)
    else:
        new_symbols = indexer.extract_symbols(cf, new_c)
        old_symbols = indexer.extract_symbols(cf, old_c)
    new_symbol_keys = {(s.parent_symbol or "", s.name) for s in new_symbols}
    old_lines = old_c.splitlines()
    new_lines = new_c.splitlines()

    # Detect removed private/internal symbols not present in public symbol_diff
    # (skipped for JS/TS where unexported declarations cannot be imported externally).
    for s in old_symbols:
        if is_js_ts and not _is_public_symbol(s):
            continue
        if (s.parent_symbol or "", s.name) not in new_symbol_keys:
            display, _ = _exact_token_for_symbol(s.parent_symbol or "", s.name)
            if _covered_by_reexports(display, still_present_reexports):
                continue
            _add_with_aliases(
                s.parent_symbol or "",
                s.name,
                "symbol_removed",
                aliases_map=old_local_aliases,
                only_if_new=True,
            )

    # Python AST module-level assignments handle multi-line constants accurately and ignore multiline strings.
    # Skip AST parsing when every changed hunk sits strictly inside a function/method/class/interface span.
    is_py = suffix == ".py"
    if is_py:
        _non_var_kinds = ("function", "method", "class", "interface")
        non_var_new = [s for s in new_symbols if s.kind in _non_var_kinds]
        non_var_old = [s for s in old_symbols if s.kind in _non_var_kinds]
        has_top_level_hunk = any(
            not any(s.line_start <= rs and re_ <= s.line_end for s in non_var_new) for rs, re_ in new_ranges
        ) or any(not any(s.line_start <= rs and re_ <= s.line_end for s in non_var_old) for rs, re_ in old_ranges)
    else:
        has_top_level_hunk = False
    py_old_assigns = _extract_python_top_level_assigns(old_c) if has_top_level_hunk else None
    py_new_assigns = _extract_python_top_level_assigns(new_c) if has_top_level_hunk else None
    py_assigns_ready = (is_py and not has_top_level_hunk) or (py_old_assigns is not None and py_new_assigns is not None)
    if py_assigns_ready:
        new_assign_names = {name for name, _, _ in py_new_assigns or ()}
        for name, a_start, a_end in py_new_assigns or ():
            if any(a_start <= r_end and a_end >= r_start for r_start, r_end in new_ranges) and (
                name not in summary.symbol_kinds
            ):
                summary.add_symbol(name, name, "body_changed")
        for name, a_start, a_end in py_old_assigns or ():
            if any(a_start <= r_end and a_end >= r_start for r_start, r_end in old_ranges) and (
                name not in summary.symbol_kinds
            ):
                if name not in new_assign_names and name in still_present_reexports:
                    continue
                kind = "body_changed" if name in new_assign_names else "symbol_removed"
                summary.add_symbol(name, name, kind)

    old_ts_exports: set[str] | None = None
    new_ts_exports: set[str] | None = None

    # Map changed line ranges in new_c to enclosing AST symbols (and regex fallback for non-Python constants).
    for r_start, r_end in new_ranges:
        hits = _innermost_overlapping_symbols(new_symbols, r_start, r_end)
        if hits:
            for sym in hits:
                if is_js_ts and not _is_public_symbol(sym):
                    continue
                _add_with_aliases(
                    sym.parent_symbol or "",
                    sym.name,
                    "body_changed",
                    aliases_map=new_local_aliases,
                    skip_if_present=True,
                )
        elif not py_assigns_ready:
            for ident in _extract_top_level_identifiers(new_lines, r_start, r_end):
                if is_js_ts:
                    if new_ts_exports is None:
                        new_ts_exports = _extract_js_ts_exported_names(new_c, suffix)
                    if ident not in new_ts_exports:
                        continue
                if ident not in summary.symbol_kinds:
                    _add_with_aliases("", ident, "body_changed", aliases_map=new_local_aliases, only_if_new=True)

    # Map old-side changed/deleted ranges to surviving enclosing symbols or deleted non-Python constants.
    new_top_idents = (
        set(_extract_top_level_identifiers(new_lines, 1, len(new_lines))) if not py_assigns_ready else set()
    )
    for r_start, r_end in old_ranges:
        old_hits = _innermost_overlapping_symbols(old_symbols, r_start, r_end)
        if old_hits:
            for sym in old_hits:
                if is_js_ts and not _is_public_symbol(sym):
                    continue
                if (sym.parent_symbol or "", sym.name) not in new_symbol_keys:
                    continue
                _add_with_aliases(
                    sym.parent_symbol or "",
                    sym.name,
                    "body_changed",
                    aliases_map=new_local_aliases or old_local_aliases,
                    skip_if_present=True,
                )
        elif not py_assigns_ready:
            for ident in _extract_top_level_identifiers(old_lines, r_start, r_end):
                if is_js_ts:
                    if old_ts_exports is None:
                        old_ts_exports = _extract_js_ts_exported_names(old_c, suffix)
                    if ident not in old_ts_exports:
                        continue
                if ident not in summary.symbol_kinds:
                    if ident not in new_top_idents and ident in still_present_reexports:
                        continue
                    kind = "body_changed" if ident in new_top_idents else "symbol_removed"
                    _add_with_aliases(
                        "",
                        ident,
                        kind,
                        aliases_map=old_local_aliases if kind == "symbol_removed" else new_local_aliases,
                        only_if_new=True,
                    )

    return summary


def _load_file_tokens(conn: Any, file_paths: Iterable[str]) -> dict[str, set[str]]:
    """Load lowercased identifier token sets from ``file_tokens_fts`` for the requested files."""
    target_set = {_norm_path(p) for p in file_paths if p}
    if not target_set:
        return {}
    tokens_by_file: dict[str, set[str]] = {}
    for chunk in iter_sqlite_chunks(sorted(target_set)):
        placeholders = ",".join("?" for _ in chunk)
        rows = conn.execute(
            f"SELECT rel_path, tokens FROM file_tokens_fts WHERE rel_path IN ({placeholders});",
            tuple(chunk),
        ).fetchall()
        for row in rows:
            rel = _norm_path(str(row["rel_path"] or ""))
            if rel not in target_set:
                continue
            raw_tokens = str(row["tokens"] or "")
            if raw_tokens:
                tokens_by_file[rel] = set(raw_tokens.split())
    return tokens_by_file


def _is_facade_candidate(mid_file: str, mid_owner: str, target_file: str, target_owner: str) -> bool:
    """True when ``mid_file`` is an eligible 1-hop re-export barrel or same-package/component facade."""
    if posixpath.basename(mid_file).lower() in _BARREL_FILENAMES:
        return True
    if mid_owner and target_owner and mid_owner == target_owner:
        return True
    return posixpath.dirname(mid_file) == posixpath.dirname(target_file)


def _is_wildcard_barrel(idx: Any, mid_file: str) -> bool:
    """True when a barrel file contains wildcard re-export syntax (``export * from``, ``import *``, ``::*``)."""
    if posixpath.basename(mid_file).lower() not in _BARREL_FILENAMES:
        return False
    root = getattr(idx, "root", None)
    if root is None:
        return False
    barrel_path = Path(root) / mid_file
    if not barrel_path.is_file():
        return False
    with contextlib.suppress(OSError):
        return bool(_WILDCARD_REEXPORT_RE.search(barrel_path.read_text(encoding="utf-8", errors="replace")))
    return False


def find_untouched_consumers(
    *,
    idx: Any,
    code_files: list[str],
    versions: dict[str, tuple[str | None, str | None]],
    smap: Any,
    symbol_diffs: dict[str, Any],
    all_changed_files: Iterable[str] = (),
    repo_config: Any = None,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> list[dict[str, Any]]:
    """Find untouched governed source files outside the diff importing and referencing modified symbols.

    Returns a deterministic, severity-sorted advisory list of dicts:
    ``{file, line, owner, target_file, symbols, change_kinds, via}``.
    """
    if idx is None or not code_files:
        return []

    idx_root = Path(idx.root) if getattr(idx, "root", None) is not None else None
    excluded_diff_files = {_norm_path(f) for f in (*code_files, *all_changed_files) if f}
    summaries: dict[str, _FileChangeSummary] = {}
    deleted_files: set[str] = set()
    for cf in code_files:
        norm_cf = _norm_path(cf)
        if not norm_cf:
            continue
        old_c, new_c = versions.get(cf, (None, None))
        summary = _extract_file_change_summary(
            cf,
            old_c,
            new_c,
            smap=smap,
            symbol_diff=symbol_diffs.get(cf),
            repo_root=idx_root,
        )
        if summary.is_deleted or summary.symbol_kinds or summary.default_export_removed:
            summaries[norm_cf] = summary
            if summary.is_deleted:
                deleted_files.add(norm_cf)

    if not summaries:
        return []

    idx._ensure_synced()
    conn = idx._get_connection()

    known_files: set[str] = set(summaries.keys()) | deleted_files
    file_owner: dict[str, str] = {}
    for row in conn.execute(
        "SELECT DISTINCT file_path, entity_id FROM code_symbols WHERE is_primary = 1 AND is_test = 0;"
    ).fetchall():
        fp = _norm_path(str(row["file_path"] or ""))
        if fp:
            known_files.add(fp)
            ent = str(row["entity_id"] or "")
            if ent and fp not in file_owner:
                file_owner[fp] = ent
    for row in conn.execute("SELECT rel_path, doc_id FROM indexed_files WHERE doc_type = 'code/source';").fetchall():
        norm_fp = _norm_path(str(row["rel_path"] or ""))
        if norm_fp:
            known_files.add(norm_fp)
            doc_id = str(row["doc_id"] or "").strip()
            if doc_id and doc_id != "source" and norm_fp not in file_owner:
                file_owner[norm_fp] = doc_id

    idx_eidos_raw = getattr(idx, "eidos_dir", None)
    idx_eidos = (
        Path(idx_eidos_raw) if idx_eidos_raw is not None else (idx_root / "eidos" if idx_root is not None else None)
    )
    eff_cfg = (
        repo_config
        if repo_config is not None
        else (
            load_repo_config_with_errors(eidos_dir=idx_eidos, repo_root=idx_root)[0] if idx_root is not None else None
        )
    )
    poly_ctx = build_polyglot_import_context(conn, repo_root=idx_root, repo_config=eff_cfg, known_files=known_files)
    go_files_by_dir = poly_ctx.go_files_by_dir

    # Namespace index for C#, Java, and Kotlin files (including namespaces extracted from deleted files).
    ns_to_files: dict[str, set[str]] = {k: set(v) for k, v in poly_ctx.ns_to_files.items()}
    file_declared_ns: dict[str, set[str]] = {k: set(v) for k, v in poly_ctx.file_declared_ns.items()}
    for norm_cf, summary in summaries.items():
        for ns_name in summary.deleted_namespaces:
            ns_to_files.setdefault(ns_name, set()).add(norm_cf)
            file_declared_ns.setdefault(norm_cf, set()).add(ns_name)

    # Build reverse import adjacency: target_file -> {src_file: (earliest_line, owner_id, via_namespace)}.
    importers_by_target: dict[str, dict[str, tuple[int, str, bool]]] = {}
    import_specs_by_edge: dict[tuple[str, str], set[str]] = {}
    import_resolve_cache: dict[tuple[str, str, str], list[str]] = {}
    for row in conn.execute(
        """
        SELECT file_path, symbol, entity_id, line_start
        FROM code_symbols
        WHERE kind = 'import' AND is_primary = 1 AND is_test = 0
        ORDER BY file_path, line_start, symbol;
        """
    ).fetchall():
        src_file = _norm_path(str(row["file_path"] or ""))
        imp = str(row["symbol"] or "").strip()
        line_no = max(1, int(row["line_start"] or 1))
        src_ent = str(row["entity_id"] or "") or file_owner.get(src_file, "")
        if not src_file or not imp:
            continue

        resolved_targets: list[tuple[str, bool]] = []
        src_ext = posixpath.splitext(src_file)[1].lower()
        if src_ext in (".rs", ".php"):
            cache_scope = src_file
        elif src_ext in (".py", ".pyi") and not imp.startswith("."):
            cache_scope = ""
        else:
            cache_scope = posixpath.dirname(src_file)
        imp_cache_key = (cache_scope, src_ext, imp)
        dst_files = import_resolve_cache.get(imp_cache_key)
        if dst_files is None:
            dst_files = resolve_import_target_files(
                src_file,
                imp,
                poly_ctx.known_files,
                poly_ctx.module_to_file,
                repo_root=poly_ctx.repo_root,
                go_modules=poly_ctx.go_modules,
                go_files_by_dir=go_files_by_dir,
                rust_crates=poly_ctx.rust_crates,
                php_context=poly_ctx.php_context,
                ts_context=getattr(poly_ctx, "ts_context", None),
            )
            import_resolve_cache[imp_cache_key] = dst_files
        if dst_files:
            is_pkg_import = src_file.endswith(".go")
            resolved_targets.extend((_norm_path(d), is_pkg_import) for d in dst_files)
        elif src_file.endswith(_NAMESPACE_EXTS):
            probe = imp[:-2] if imp.endswith(".*") else imp
            matched_ns = ""
            while probe:
                if probe in ns_to_files:
                    matched_ns = probe
                    break
                if "." not in probe:
                    break
                probe = probe.rsplit(".", 1)[0]
            if matched_ns and matched_ns not in file_declared_ns.get(src_file, ()):
                resolved_targets.extend((t, True) for t in sorted(ns_to_files[matched_ns]))

        for dst, is_ns in resolved_targets:
            if not dst or dst == src_file:
                continue
            bucket = importers_by_target.setdefault(dst, {})
            prev = bucket.get(src_file)
            if prev is None or line_no < prev[0]:
                bucket[src_file] = (line_no, src_ent, is_ns)
            import_specs_by_edge.setdefault((src_file, dst), set()).add(imp)

    # Collect candidate files (1-hop direct importers + 2-hop barrel/facade importers) for one batched token query.
    candidate_token_files: set[str] = set()
    facade_candidates: dict[str, list[tuple[str, int, str]]] = {}
    for target_file, summary in summaries.items():
        direct_importers = importers_by_target.get(target_file, {})
        target_owner = file_owner.get(target_file, "")
        for src_file, (line_no, src_ent, _is_ns) in direct_importers.items():
            candidate_token_files.add(src_file)
            if (
                not summary.is_deleted
                and _is_facade_candidate(src_file, src_ent, target_file, target_owner)
                and src_file in importers_by_target
            ):
                facade_candidates.setdefault(target_file, []).append((src_file, line_no, src_ent))
                for hop2_file in importers_by_target[src_file]:
                    if hop2_file not in excluded_diff_files and hop2_file != target_file:
                        candidate_token_files.add(hop2_file)

    if not candidate_token_files:
        return []

    generated_consumers: set[str] = set()
    if idx_root is not None:
        check_cands = sorted(f for f in candidate_token_files if f not in excluded_diff_files)
        if check_cands:
            generated_consumers = {
                _norm_path(p)
                for p in is_generated_or_vendored(
                    idx_root,
                    check_cands,
                    git_repo_root=git_repo_root,
                    source_ref=source_ref,
                )
            }
    excluded_consumer_files = excluded_diff_files | generated_consumers
    if not (candidate_token_files - excluded_consumer_files):
        return []

    tokens_by_file = _load_file_tokens(conn, candidate_token_files)
    refs_by_file_exact: dict[str, dict[str, list[int]]] = {}
    refs_by_file_lower: dict[str, dict[str, list[int]]] = {}
    try:
        for batch in iter_sqlite_chunks(sorted(candidate_token_files)):
            ph = ",".join("?" for _ in batch)
            for row in conn.execute(
                f"""
                SELECT source_file, referenced_symbol, line_num
                FROM symbol_references
                WHERE source_file IN ({ph}) AND is_test = 0;
                """,
                tuple(batch),
            ).fetchall():
                sf = str(row["source_file"])
                raw_rsym = str(row["referenced_symbol"] or "").strip()
                lno = int(row["line_num"] or 0)
                if lno > 0 and raw_rsym:
                    refs_by_file_exact.setdefault(sf, {}).setdefault(raw_rsym, []).append(lno)
                    refs_by_file_lower.setdefault(sf, {}).setdefault(raw_rsym.lower(), []).append(lno)
    except sqlite3.OperationalError:
        refs_by_file_exact = {}
        refs_by_file_lower = {}

    _ast_ident_cache: dict[str, tuple[set[str], set[str]] | None] = {}
    _js_ts_file_imports_cache: dict[str, dict[str, _JsTsImportBinding] | None] = {}

    def _collect_ast_non_comment_idents(src_file: str) -> tuple[set[str], set[str]] | None:
        """Return ``(idents, idents_lower)`` outside comments/strings using Tree-sitter (None if unreadable/unsupported)."""
        if src_file in _ast_ident_cache:
            return _ast_ident_cache[src_file]
        if idx_root is None:
            _ast_ident_cache[src_file] = None
            return None
        full_path = idx_root / src_file
        if full_path.suffix.lower() not in AstGrepIndexer.LANGUAGE_MAP:
            _ast_ident_cache[src_file] = None
            return None
        try:
            raw_text = full_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            _ast_ident_cache[src_file] = None
            return None
        idents = _collect_ast_non_comment_idents_optional(raw_text, full_path.suffix)
        if idents is None:
            _ast_ident_cache[src_file] = None
            return None
        pair = (idents, {ident.lower() for ident in idents})
        _ast_ident_cache[src_file] = pair
        return pair

    def _get_js_ts_import_binding(src_file: str, dst_file: str) -> _JsTsImportBinding | None:
        """Return merged JS/TS import bindings from ``src_file`` targeting ``dst_file``, or None on fallback."""
        src_suffix = Path(src_file).suffix.lower()
        if src_suffix not in _JS_TS_EXTS or idx_root is None:
            return None
        matched_specs = import_specs_by_edge.get((src_file, dst_file))
        if not matched_specs:
            return None
        if src_file not in _js_ts_file_imports_cache:
            full_path = idx_root / src_file
            try:
                raw_text = full_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                _js_ts_file_imports_cache[src_file] = None
            else:
                _js_ts_file_imports_cache[src_file] = _parse_js_ts_file_imports(raw_text, src_suffix)
        spec_map = _js_ts_file_imports_cache.get(src_file)
        if not spec_map:
            return None
        matched = [spec_map[sp] for sp in matched_specs if sp in spec_map]
        return _merge_js_ts_bindings(matched) if matched else None

    def _has_non_comment_ident(src_file: str, sym_name: str, sym_tok: str, sym_exact: str = "") -> bool:
        """Return True if ``sym_name`` leaf or resolved token appears as a real AST identifier outside comments/strings."""
        leaf = sym_name.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
        if not leaf:
            return False
        cached_idents = _collect_ast_non_comment_idents(src_file)
        if cached_idents is None:
            return True  # Fallback safely when unreadable or unsupported extension
        idents, idents_lower = cached_idents
        if Path(src_file).suffix.lower() in _CASE_INSENSITIVE_EXTS:
            return (sym_tok in idents_lower) if sym_tok else (leaf in idents)
        return (sym_exact or leaf) in idents

    def _match_symbol_in_file(
        src_file: str, sym_name: str, sym_tok: str, src_tokens: set[str], sym_exact: str = ""
    ) -> tuple[bool, list[int]]:
        """Check ``symbol_references`` first for exact call lines; fall back safely to non-comment tokens."""
        leaf = sym_name.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
        is_ci = Path(src_file).suffix.lower() in _CASE_INSENSITIVE_EXTS
        file_refs = (refs_by_file_lower if is_ci else refs_by_file_exact).get(src_file, {})
        lookup_key = (sym_tok or leaf.lower()) if is_ci else (sym_exact or leaf)
        ref_lines = sorted(set(file_refs.get(lookup_key, ())))
        if ref_lines:
            return True, ref_lines
        if sym_tok not in src_tokens:
            return False, []
        # Suppress comment/string-only token false positives while preserving constants, constructors, and bare callbacks
        if not _has_non_comment_ident(src_file, sym_name, sym_tok, sym_exact):
            return False, []
        return True, []

    def _match_symbol_for_edge(
        src_file: str,
        sym_name: str,
        sym_tok: str,
        sym_exact: str,
        src_tokens: set[str],
        binding: _JsTsImportBinding | None,
        *,
        default_symbols: set[str] | frozenset[str] = frozenset(),
    ) -> tuple[bool, list[int]]:
        """Enforce explicit JS/TS ESM import precision (named, default, and mixed default+named)."""
        if binding is not None and binding.is_explicit_esm:
            is_member = "." in sym_name or "::" in sym_name
            root_name = sym_name.split(".", 1)[0] if is_member else sym_name
            local_aliases = binding.named.get(root_name)
            via_default = bool(binding.has_default and (root_name == "default" or root_name in default_symbols))
            if local_aliases or via_default:
                if not is_member or (sym_exact or "") == root_name:
                    cands = set(local_aliases or ())
                    if via_default:
                        cands.update(binding.default_locals)
                    if sym_exact and sym_exact != "default":
                        cands.add(sym_exact)
                    elif not is_member and root_name != "default":
                        cands.add(root_name)
                    file_refs = refs_by_file_exact.get(src_file, {})
                    lines = [ln for cand in cands for ln in file_refs.get(cand, ())]
                    return True, sorted(set(lines))
                return _match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)
            if binding.has_default and root_name in binding.default_props:
                if not is_member or (sym_exact or "") == root_name:
                    return True, sorted(set(binding.default_prop_lines.get(root_name, ())))
                return _match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)
            return False, []
        return _match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)

    def _append_default_removal(
        src_file: str,
        summary: _FileChangeSummary,
        binding: _JsTsImportBinding | None,
        matched_syms: list[str],
        matched_kinds: set[str],
        matched_lines: list[int],
    ) -> None:
        if binding is None or not binding.has_default:
            return
        def_sym = summary.default_export_symbol or "default"
        if def_sym not in matched_syms:
            matched_syms.append(def_sym)
            matched_kinds.add("symbol_removed")
        file_refs = refs_by_file_exact.get(src_file, {})
        for d_local in binding.default_locals:
            matched_lines.extend(file_refs.get(d_local, ()))

    # Accumulate unique (consumer_file, target_file) records.
    results_map: dict[tuple[str, str], dict[str, Any]] = {}

    def _record_consumer(
        consumer_file: str,
        line_no: int,
        owner: str,
        target_file: str,
        matched_syms: list[str],
        change_kinds: set[str],
        via: str | None,
        ref_line_nums: list[int] | None = None,
    ) -> None:
        key = (consumer_file, target_file)
        existing = results_map.get(key)
        effective_line = ref_line_nums[0] if ref_line_nums else line_no
        if existing is None:
            results_map[key] = {
                "file": consumer_file,
                "line": effective_line,
                "line_nums": set(ref_line_nums or ()),
                "owner": owner,
                "target_file": target_file,
                "symbols": set(matched_syms),
                "change_kinds": set(change_kinds),
                "via": via,
            }
            return
        existing["symbols"].update(matched_syms)
        existing["change_kinds"].update(change_kinds)
        if ref_line_nums:
            existing["line_nums"].update(ref_line_nums)
            existing["line"] = min(existing["line_nums"])

    for target_file, summary in summaries.items():
        direct_importers = importers_by_target.get(target_file, {})
        for src_file, (line_no, src_ent, is_ns) in direct_importers.items():
            if src_file in excluded_consumer_files:
                continue
            src_tokens = tokens_by_file.get(src_file, set())
            if summary.is_deleted:
                if is_ns:
                    if summary.symbol_tokens:
                        matched_del = [name for name, tok in summary.symbol_tokens.items() if tok in src_tokens]
                        if matched_del:
                            _record_consumer(
                                src_file, line_no, src_ent, target_file, matched_del, {"file_deleted"}, None
                            )
                    else:
                        # Avoid blasting all package/namespace importers when a deleted doc-only Go/C# file has
                        # surviving sibling files in the same package/namespace.
                        has_surviving_sibling = False
                        if target_file.endswith(".go"):
                            sibs = go_files_by_dir.get(posixpath.dirname(target_file), ())
                            has_surviving_sibling = any(s != target_file and s not in deleted_files for s in sibs)
                        elif summary.deleted_namespaces:
                            has_surviving_sibling = any(
                                sf != target_file and sf not in deleted_files
                                for ns in summary.deleted_namespaces
                                for sf in ns_to_files.get(ns, ())
                            )
                        if not has_surviving_sibling:
                            _record_consumer(src_file, line_no, src_ent, target_file, [], {"file_deleted"}, None)
                else:
                    _record_consumer(src_file, line_no, src_ent, target_file, [], {"file_deleted"}, None)
                continue
            binding = _get_js_ts_import_binding(src_file, target_file)
            matched_syms: list[str] = []
            matched_kinds: set[str] = set()
            matched_lines: list[int] = []
            for sym_name, sym_tok in summary.symbol_tokens.items():
                sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                is_hit, ref_lines = _match_symbol_for_edge(
                    src_file,
                    sym_name,
                    sym_tok,
                    sym_exact,
                    src_tokens,
                    binding,
                    default_symbols=summary.default_export_symbols,
                )
                if is_hit:
                    matched_syms.append(sym_name)
                    matched_kinds.update(summary.symbol_kinds[sym_name])
                    matched_lines.extend(ref_lines)
            if summary.default_export_removed:
                _append_default_removal(src_file, summary, binding, matched_syms, matched_kinds, matched_lines)
            if matched_syms:
                _record_consumer(
                    src_file,
                    line_no,
                    src_ent,
                    target_file,
                    matched_syms,
                    matched_kinds,
                    None,
                    sorted(set(matched_lines)) if matched_lines else None,
                )

        # Follow 1-hop re-export barrels / same-package facades (including wildcard barrels and aliased re-exports).
        for mid_file, _mid_line, _mid_ent in facade_candidates.get(target_file, ()):
            mid_binding = _get_js_ts_import_binding(mid_file, target_file)
            # Propagated tuples: (orig_sym, exposed_sym, exposed_tok, exposed_exact, orig_kinds)
            propagated: list[tuple[str, str, str, str, set[str]]] = []
            if mid_binding is not None and mid_binding.is_explicit_esm:
                for sym_name, _sym_tok in summary.symbol_tokens.items():
                    is_member = "." in sym_name or "::" in sym_name
                    root_name = sym_name.split(".", 1)[0] if is_member else sym_name
                    suffix_part = sym_name[len(root_name) :] if is_member else ""
                    sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                    exposed_roots: set[str] = set()
                    if root_name in mid_binding.reexported:
                        exposed_roots.update(mid_binding.reexported[root_name])
                    elif root_name in mid_binding.named and not mid_binding.reexported:
                        exposed_roots.add(root_name)
                    if (
                        root_name == "default" or root_name in summary.default_export_symbols
                    ) and "default" in mid_binding.reexported:
                        exposed_roots.update(mid_binding.reexported["default"])
                    for exp_root in sorted(exposed_roots):
                        exp_sym = f"{exp_root}{suffix_part}"
                        exp_exact = exp_root if (not is_member or sym_exact == root_name) else sym_exact
                        propagated.append(
                            (sym_name, exp_sym, exp_exact.lower(), exp_exact, summary.symbol_kinds[sym_name])
                        )
                if summary.default_export_removed and "default" in mid_binding.reexported:
                    def_orig = summary.default_export_symbol or "default"
                    seen_pairs = {(o, e) for o, e, *_ in propagated}
                    for exp_root in sorted(mid_binding.reexported["default"]):
                        if (def_orig, exp_root) not in seen_pairs:
                            propagated.append((def_orig, exp_root, exp_root.lower(), exp_root, {"symbol_removed"}))
            elif (mid_binding is not None and mid_binding.has_wildcard_reexport) or _is_wildcard_barrel(idx, mid_file):
                for sym_name, sym_tok in summary.symbol_tokens.items():
                    sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                    propagated.append((sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name]))
            else:
                mid_tokens = tokens_by_file.get(mid_file, set())
                for sym_name, sym_tok in summary.symbol_tokens.items():
                    if any(tok in mid_tokens for tok in _barrel_reexport_tokens(sym_name, sym_tok)):
                        sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                        propagated.append((sym_name, sym_name, sym_tok, sym_exact, summary.symbol_kinds[sym_name]))
            if (
                propagated
                and mid_file in excluded_diff_files
                and smap is not None
                and hasattr(smap, "get_boundary")
                and smap.supports(mid_file)
            ):
                mid_old_boundary = {_clean_symbol_name(None, bk) for bk in smap.get_boundary(mid_file, 0)}
                if mid_old_boundary:
                    propagated = [
                        item
                        for item in propagated
                        if not (
                            item[4] == {"symbol_added"}
                            and (
                                _covered_by_reexports(item[0], mid_old_boundary)
                                or _covered_by_reexports(item[1], mid_old_boundary)
                            )
                        )
                    ]
            if not propagated:
                continue
            for hop2_file, (hop2_line, hop2_ent, _hop2_ns) in importers_by_target.get(mid_file, {}).items():
                if hop2_file in excluded_consumer_files or hop2_file == target_file or hop2_file in direct_importers:
                    continue
                hop2_tokens = tokens_by_file.get(hop2_file, set())
                hop2_binding = _get_js_ts_import_binding(hop2_file, mid_file)
                matched_syms = []
                matched_kinds = set()
                matched_hop2_lines: list[int] = []
                for orig_sym, exp_sym, exp_tok, exp_exact, orig_kinds in propagated:
                    is_hit, ref_lines = _match_symbol_for_edge(
                        hop2_file, exp_sym, exp_tok, exp_exact, hop2_tokens, hop2_binding
                    )
                    if is_hit:
                        matched_syms.append(orig_sym)
                        matched_kinds.update(orig_kinds)
                        matched_hop2_lines.extend(ref_lines)
                if matched_syms:
                    _record_consumer(
                        hop2_file,
                        hop2_line,
                        hop2_ent,
                        target_file,
                        matched_syms,
                        matched_kinds,
                        mid_file,
                        sorted(set(matched_hop2_lines)) if matched_hop2_lines else None,
                    )

    output: list[dict[str, Any]] = []
    for entry in results_map.values():
        sorted_kinds = sorted(entry["change_kinds"], key=lambda k: (_CHANGE_KIND_SEVERITY.get(k, 99), k))
        item: dict[str, Any] = {
            "file": entry["file"],
            "line": entry["line"],
            "owner": entry["owner"],
            "target_file": entry["target_file"],
            "symbols": sorted(entry["symbols"]),
            "change_kinds": sorted_kinds,
            "via": entry["via"],
        }
        if entry["line_nums"]:
            item["line_nums"] = sorted(entry["line_nums"])
        output.append(item)

    output.sort(
        key=lambda item: (
            min((_CHANGE_KIND_SEVERITY.get(k, 99) for k in item["change_kinds"]), default=99),
            item["target_file"],
            item["file"],
            item["line"],
        )
    )
    return output
