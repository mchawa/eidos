"""JS/TS/polyglot import-binding parsing, symbol extraction, and usage scanning for untouched consumers (CMP-DRIFT-DETECTOR)."""

from __future__ import annotations

import ast
import difflib
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.lexers import parse_sg_root
from eidos.core.index.ast.preprocess import (
    _collect_ast_non_comment_idents_optional,
    _extract_sfc_script_blocks,
    _parse_python_ast,
)
from eidos.core.index.ast.visibility import (
    _extract_ts_decl_name,
    _extract_ts_exported_names,
    _unwrap_js_parens,
)
from eidos.core.index.graph.storage import iter_sqlite_chunks
from eidos.core.workspace.project import normalize_rel_path

_MIN_SYMBOL_TOKEN_LEN = 3
_NAMESPACE_EXTS = (".cs", ".java", ".kt", ".kts")
_JS_TS_EXTS = frozenset({".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"})
_CASE_INSENSITIVE_EXTS = frozenset({".php"})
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
    "internal_module",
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
    namespace_exports: set[str] = field(default_factory=set)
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
                found_nm: str | None = None
                for ch in kids:
                    unwrapped = _unwrap_js_parens(ch) if ch.kind() == "parenthesized_expression" else ch
                    if unwrapped is None:
                        continue
                    if unwrapped.kind() in _TS_DECL_KINDS:
                        found_nm = _extract_ts_decl_name(unwrapped)
                        break
                    if unwrapped.kind() in ("identifier", "type_identifier"):
                        found_nm = unwrapped.text().strip()
                        break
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
        local_import_origin: dict[str, list[tuple[_JsTsImportBinding, str]]] = {}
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
                        local_import_origin.setdefault(local, []).append((b, "default"))
                elif ck == "namespace_import":
                    b.has_namespace = True
                    ns_id = next((c for c in ch.children() if c.kind() in ("identifier", "type_identifier")), None)
                    if ns_id is not None and (ns_local := ns_id.text().strip()):
                        local_import_origin.setdefault(ns_local, []).append((b, "*"))
                elif ck == "named_imports":
                    for sp in ch.find_all(kind="import_specifier"):
                        imp_name, loc_name = _ts_specifier_names(sp)
                        if not imp_name:
                            continue
                        if imp_name == "default":
                            b.has_default = True
                            if loc_name:
                                b.default_locals.add(loc_name)
                            local_key = loc_name or "default"
                            b.named.setdefault("default", set()).add(local_key)
                            local_import_origin.setdefault(local_key, []).append((b, "default"))
                        else:
                            local_key = loc_name or imp_name
                            b.named.setdefault(imp_name, set()).add(local_key)
                            local_import_origin.setdefault(local_key, []).append((b, imp_name))
        for stmt in ts_root.find_all(kind="export_statement"):
            src = stmt.field("source")
            if src is not None and (spec := _unquote_js_string(src.text())):
                b = by_spec.setdefault(spec, _JsTsImportBinding())
                b.has_any_matched_stmt = True
                for ch in stmt.children():
                    ck = ch.kind()
                    if ck == "*":
                        b.has_namespace = True
                        b.has_wildcard_reexport = True
                    elif ck == "namespace_export":
                        b.has_namespace = True
                        for id_node in ch.children():
                            if id_node.kind() in ("identifier", "type_identifier", "string"):
                                ns_name = _unquote_js_string(id_node.text())
                                if ns_name:
                                    b.namespace_exports.add(ns_name)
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
                continue
            if not local_import_origin:
                continue
            stmt_kids = list(stmt.children())
            if any(c.kind() == "default" for c in stmt_kids):
                for ch in stmt_kids:
                    unwrapped = _unwrap_js_parens(ch) if ch.kind() == "parenthesized_expression" else ch
                    if unwrapped is not None and unwrapped.kind() in ("identifier", "type_identifier"):
                        loc_txt = unwrapped.text().strip()
                        for tb, orig_imp in local_import_origin.get(loc_txt, ()):
                            if orig_imp == "*":
                                tb.namespace_exports.add("default")
                            else:
                                tb.reexported.setdefault(orig_imp, set()).add("default")
                        break
                continue
            for ch in stmt_kids:
                ck = ch.kind()
                if ck == "export_clause":
                    for sp in ch.find_all(kind="export_specifier"):
                        loc_txt, alias_txt = _ts_specifier_names(sp)
                        pub = alias_txt or loc_txt
                        if not loc_txt or not pub:
                            continue
                        for tb, orig_imp in local_import_origin.get(loc_txt, ()):
                            if orig_imp == "*":
                                tb.namespace_exports.add(pub)
                            else:
                                tb.reexported.setdefault(orig_imp, set()).add(pub)
                elif ck in ("lexical_declaration", "variable_declaration"):
                    for vd in ch.find_all(kind="variable_declarator"):
                        lhs = vd.field("name")
                        rhs = _unwrap_js_parens(vd.field("value"))
                        if (
                            lhs is not None
                            and lhs.kind() == "identifier"
                            and rhs is not None
                            and rhs.kind() == "identifier"
                        ):
                            pub = lhs.text().strip()
                            loc_txt = rhs.text().strip()
                            if pub and loc_txt:
                                for tb, orig_imp in local_import_origin.get(loc_txt, ()):
                                    if orig_imp == "*":
                                        tb.namespace_exports.add(pub)
                                    else:
                                        tb.reexported.setdefault(orig_imp, set()).add(pub)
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
        merged.namespace_exports.update(b.namespace_exports)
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


def _innermost_overlapping_symbols(
    symbols: list[Any], start: int, end: int, *, allow_namespace: bool = False
) -> list[Any]:
    """Return overlapping non-import symbols, preferring innermost nested definitions over enclosing classes."""
    excluded_kinds = ("import",) if allow_namespace else ("import", "namespace")
    hits = [
        sym for sym in symbols if sym.kind not in excluded_kinds and sym.line_start <= end and sym.line_end >= start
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


def _is_wildcard_reexport_key(clean_key: str) -> bool:
    return clean_key.startswith("*") or clean_key.endswith("::*")


def _extract_python_top_level_assigns(source: str) -> list[tuple[str, int, int]] | None:
    """Return ``[(name, line_start, line_end), ...]`` for Python module-scope assignments via ``_parse_python_ast``."""
    try:
        tree = _parse_python_ast(source)
    except (SyntaxError, ValueError):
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


def _load_symbol_references(
    conn: Any, candidate_token_files: Iterable[str]
) -> tuple[dict[str, dict[str, list[int]]], dict[str, dict[str, list[int]]]]:
    """Load exact-case and lowercased ``symbol_references`` line maps for candidate consumer files."""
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
        return {}, {}
    return refs_by_file_exact, refs_by_file_lower


class _ConsumerSymbolMatcher:
    """Cached AST identifier, JS/TS import binding, and reference matcher for untouched consumer scanning."""

    def __init__(
        self,
        *,
        idx_root: Path | None,
        import_specs_by_edge: dict[tuple[str, str], set[str]],
        refs_by_file_exact: dict[str, dict[str, list[int]]],
        refs_by_file_lower: dict[str, dict[str, list[int]]],
    ) -> None:
        self._idx_root = idx_root
        self._import_specs_by_edge = import_specs_by_edge
        self._refs_by_file_exact = refs_by_file_exact
        self._refs_by_file_lower = refs_by_file_lower
        self._ast_ident_cache: dict[str, tuple[set[str], set[str]] | None] = {}
        self._js_ts_file_imports_cache: dict[str, dict[str, _JsTsImportBinding] | None] = {}

    def collect_ast_non_comment_idents(self, src_file: str) -> tuple[set[str], set[str]] | None:
        """Return ``(idents, idents_lower)`` outside comments/strings using Tree-sitter (None if unreadable/unsupported)."""
        if src_file in self._ast_ident_cache:
            return self._ast_ident_cache[src_file]
        if self._idx_root is None:
            self._ast_ident_cache[src_file] = None
            return None
        full_path = self._idx_root / src_file
        if full_path.suffix.lower() not in AstGrepIndexer.LANGUAGE_MAP:
            self._ast_ident_cache[src_file] = None
            return None
        try:
            raw_text = full_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            self._ast_ident_cache[src_file] = None
            return None
        idents = _collect_ast_non_comment_idents_optional(raw_text, full_path.suffix)
        if idents is None:
            self._ast_ident_cache[src_file] = None
            return None
        pair = (idents, {ident.lower() for ident in idents})
        self._ast_ident_cache[src_file] = pair
        return pair

    def get_js_ts_import_binding(self, src_file: str, dst_file: str) -> _JsTsImportBinding | None:
        """Return merged JS/TS import bindings from ``src_file`` targeting ``dst_file``, or None on fallback."""
        src_suffix = Path(src_file).suffix.lower()
        if src_suffix not in _JS_TS_EXTS or self._idx_root is None:
            return None
        matched_specs = self._import_specs_by_edge.get((src_file, dst_file))
        if not matched_specs:
            return None
        if src_file not in self._js_ts_file_imports_cache:
            full_path = self._idx_root / src_file
            try:
                raw_text = full_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                self._js_ts_file_imports_cache[src_file] = None
            else:
                self._js_ts_file_imports_cache[src_file] = _parse_js_ts_file_imports(raw_text, src_suffix)
        spec_map = self._js_ts_file_imports_cache.get(src_file)
        if not spec_map:
            return None
        matched = [spec_map[sp] for sp in matched_specs if sp in spec_map]
        return _merge_js_ts_bindings(matched) if matched else None

    def has_non_comment_ident(self, src_file: str, sym_name: str, sym_tok: str, sym_exact: str = "") -> bool:
        """Return True if ``sym_name`` leaf or resolved token appears as a real AST identifier outside comments/strings."""
        leaf = sym_name.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
        if not leaf:
            return False
        cached_idents = self.collect_ast_non_comment_idents(src_file)
        if cached_idents is None:
            return True  # Fallback safely when unreadable or unsupported extension
        idents, idents_lower = cached_idents
        if Path(src_file).suffix.lower() in _CASE_INSENSITIVE_EXTS:
            return (sym_tok in idents_lower) if sym_tok else (leaf in idents)
        return (sym_exact or leaf) in idents

    def match_symbol_in_file(
        self, src_file: str, sym_name: str, sym_tok: str, src_tokens: set[str], sym_exact: str = ""
    ) -> tuple[bool, list[int]]:
        """Check ``symbol_references`` first for exact call lines; fall back safely to non-comment tokens."""
        leaf = sym_name.rsplit("::", 1)[-1].rsplit(".", 1)[-1]
        is_ci = Path(src_file).suffix.lower() in _CASE_INSENSITIVE_EXTS
        file_refs = (self._refs_by_file_lower if is_ci else self._refs_by_file_exact).get(src_file, {})
        lookup_key = (sym_tok or leaf.lower()) if is_ci else (sym_exact or leaf)
        ref_lines = sorted(set(file_refs.get(lookup_key, ())))
        if ref_lines:
            return True, ref_lines
        if sym_tok not in src_tokens:
            return False, []
        # Suppress comment/string-only token false positives while preserving constants, constructors, and bare callbacks
        if not self.has_non_comment_ident(src_file, sym_name, sym_tok, sym_exact):
            return False, []
        return True, []

    def match_symbol_for_edge(
        self,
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
                    file_refs = self._refs_by_file_exact.get(src_file, {})
                    lines = [ln for cand in cands for ln in file_refs.get(cand, ())]
                    return True, sorted(set(lines))
                return self.match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)
            if binding.has_default and root_name in binding.default_props:
                if not is_member or (sym_exact or "") == root_name:
                    return True, sorted(set(binding.default_prop_lines.get(root_name, ())))
                return self.match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)
            return False, []
        return self.match_symbol_in_file(src_file, sym_name, sym_tok, src_tokens, sym_exact)

    def append_default_removal(
        self,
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
        file_refs = self._refs_by_file_exact.get(src_file, {})
        for d_local in binding.default_locals:
            matched_lines.extend(file_refs.get(d_local, ()))
