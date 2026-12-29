"""Deterministic untouched sibling consumer detection for diff review (CMP-DRIFT-DETECTOR).

Intersects modified, removed, and body-changed AST symbols in a Git diff with
SQLite-indexed polyglot reverse imports (`code_symbols`) and file token tables
(`file_tokens_fts`), surfacing non-blocking advisory consumers outside the diff.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.visibility import _is_public_symbol
from eidos.core.index.ast_diff import AST_DIFF_EXTS
from eidos.core.index.sync.code_graph import (
    build_polyglot_import_context,
    resolve_import_target_files,
)
from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project_paths import RepoFileFilter
from eidos.vcs.consumers_barrels import (
    _BARREL_FILENAMES as _BARREL_FILENAMES,
)
from eidos.vcs.consumers_barrels import (
    _WILDCARD_REEXPORT_RE as _WILDCARD_REEXPORT_RE,
)
from eidos.vcs.consumers_barrels import (
    _add_same_package_and_namespace_edges,
    _collect_facade_candidates,
    _expand_polyglot_wildcard_reexports,
    _has_surviving_pkg_or_namespace_sibling,
    _resolve_barrel_propagated_symbols,
)
from eidos.vcs.consumers_barrels import (
    _barrel_reexport_tokens as _barrel_reexport_tokens,
)
from eidos.vcs.consumers_barrels import (
    _extract_py_rs_reexport_aliases as _extract_py_rs_reexport_aliases,
)
from eidos.vcs.consumers_barrels import (
    _is_facade_candidate as _is_facade_candidate,
)
from eidos.vcs.consumers_barrels import (
    _is_wildcard_barrel as _is_wildcard_barrel,
)
from eidos.vcs.consumers_symbols import (
    _CASE_INSENSITIVE_EXTS as _CASE_INSENSITIVE_EXTS,
)
from eidos.vcs.consumers_symbols import (
    _CHANGE_KIND_SEVERITY,
    _JS_TS_EXTS,
    _NAMESPACE_EXTS,
    _changed_line_ranges,
    _ConsumerSymbolMatcher,
    _exact_token_for_symbol,
    _extract_js_ts_exported_names,
    _extract_python_top_level_assigns,
    _extract_top_level_identifiers,
    _FileChangeSummary,
    _innermost_overlapping_symbols,
    _inspect_js_ts_default_and_aliases,
    _is_wildcard_reexport_key,
    _load_file_tokens,
    _load_symbol_references,
    _norm_path,
)
from eidos.vcs.consumers_symbols import (
    _MIN_SYMBOL_TOKEN_LEN as _MIN_SYMBOL_TOKEN_LEN,
)
from eidos.vcs.consumers_symbols import (
    _TOP_LEVEL_ASSIGN_RE as _TOP_LEVEL_ASSIGN_RE,
)
from eidos.vcs.consumers_symbols import (
    _TOP_LEVEL_SKIP_NAMES as _TOP_LEVEL_SKIP_NAMES,
)
from eidos.vcs.consumers_symbols import (
    _TS_DECL_KINDS as _TS_DECL_KINDS,
)
from eidos.vcs.consumers_symbols import (
    _is_python_dunder as _is_python_dunder,
)
from eidos.vcs.consumers_symbols import (
    _JsTsImportBinding as _JsTsImportBinding,
)
from eidos.vcs.consumers_symbols import (
    _merge_js_ts_bindings as _merge_js_ts_bindings,
)
from eidos.vcs.consumers_symbols import (
    _parse_js_ts_file_imports as _parse_js_ts_file_imports,
)
from eidos.vcs.consumers_symbols import (
    _token_for_symbol as _token_for_symbol,
)
from eidos.vcs.consumers_symbols import (
    _ts_sg_lang_for_suffix as _ts_sg_lang_for_suffix,
)
from eidos.vcs.consumers_symbols import (
    _ts_specifier_names as _ts_specifier_names,
)
from eidos.vcs.consumers_symbols import (
    _unquote_js_string as _unquote_js_string,
)
from eidos.vcs.structural import (
    _boundary_removed_keys,
    _clean_symbol_name,
)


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
                    if _is_wildcard_reexport_key(base):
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
    old_wc_by_key: dict[str, set[str]] = {}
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
        still_present_reexports = _expand_polyglot_wildcard_reexports(
            cf, still_present_reexports, smap, 1, repo_root=repo_root
        )
        old_reexports = _expand_polyglot_wildcard_reexports(
            cf, old_reexports, smap, 0, repo_root=repo_root, by_key=old_wc_by_key
        )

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

    new_defined_roots: set[str] = set()
    old_defined_roots: set[str] = set()
    if smap is not None and smap.supports(cf):
        for k in smap.get(cf, 1):
            if len(k) >= 3:
                root_n = str(k[1]).split(".", 1)[0] if k[1] else _clean_symbol_name(symbol_diff, k)
                if root_n:
                    new_defined_roots.add(root_n)
        for k in smap.get(cf, 0):
            if len(k) >= 3:
                root_n = str(k[1]).split(".", 1)[0] if k[1] else _clean_symbol_name(symbol_diff, k)
                if root_n:
                    old_defined_roots.add(root_n)

    new_local_alias_pubs = {pub for pubs in new_local_aliases.values() for pub in pubs}
    old_local_alias_pubs = {pub for pubs in old_local_aliases.values() for pub in pubs}

    def _is_covered_for_removal(clean_name: str) -> bool:
        if clean_name in still_present_reexports:
            return True
        if "." in clean_name:
            root_part = clean_name.split(".", 1)[0]
            return (
                root_part in still_present_reexports
                and root_part not in new_defined_roots
                and root_part not in new_local_alias_pubs
            )
        return False

    def _is_covered_for_addition(clean_name: str) -> bool:
        if clean_name in old_reexports:
            return True
        if "." in clean_name:
            root_part = clean_name.split(".", 1)[0]
            return (
                root_part in old_reexports
                and root_part not in old_defined_roots
                and root_part not in old_local_alias_pubs
            )
        return False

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
                    kind_label == "symbol_removed" and (pub in still_present_boundary or _is_covered_for_removal(pub))
                )
                and not (kind_label == "symbol_added" and _is_covered_for_addition(pub))
            ]
        elif is_js_ts and parent and parent in aliases_map:
            targets = [
                _exact_token_for_symbol(pub, base_name)
                for pub in sorted(aliases_map[parent])
                if not (
                    kind_label == "symbol_removed"
                    and (
                        f"{pub}.{base_name}" in still_present_boundary or _is_covered_for_removal(f"{pub}.{base_name}")
                    )
                )
                and not (kind_label == "symbol_added" and _is_covered_for_addition(f"{pub}.{base_name}"))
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
                if kind_label == "symbol_removed" and _is_covered_for_removal(clean_key):
                    continue
                if kind_label == "symbol_added" and _is_covered_for_addition(clean_key):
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
                if _is_wildcard_reexport_key(clean_key):
                    if kind_label == "symbol_removed":
                        for w_sym in sorted(old_wc_by_key.get(clean_key, ())):
                            if w_sym in still_present_boundary or _is_covered_for_removal(w_sym):
                                continue
                            _add_with_aliases("", w_sym, "symbol_removed", aliases_map={}, only_if_new=True)
                    continue
                if kind_label == "symbol_removed" and (
                    clean_key in still_present_boundary or _is_covered_for_removal(clean_key)
                ):
                    continue
                if kind_label == "symbol_added" and (
                    (key and key[0] == "export" and clean_key in old_boundary_names)
                    or _is_covered_for_addition(clean_key)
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
            if _is_covered_for_removal(display):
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
        hits = _innermost_overlapping_symbols(new_symbols, r_start, r_end, allow_namespace=is_js_ts)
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
        old_hits = _innermost_overlapping_symbols(old_symbols, r_start, r_end, allow_namespace=is_js_ts)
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


@dataclass
class _ReverseImportGraph:
    """Polyglot reverse-import adjacency, ownership, namespace, and config context loaded from SQLite."""

    file_owner: dict[str, str]
    eff_cfg: Any
    go_files_by_dir: dict[str, Any]
    ns_to_files: dict[str, set[str]]
    file_declared_ns: dict[str, set[str]]
    importers_by_target: dict[str, dict[str, tuple[int, str, bool]]]
    import_specs_by_edge: dict[tuple[str, str], set[str]]


def _build_reverse_import_graph(
    *,
    conn: Any,
    summaries: dict[str, _FileChangeSummary],
    deleted_files: set[str],
    idx_root: Path | None,
    idx_eidos: Path | None,
    repo_config: Any,
) -> _ReverseImportGraph:
    """Build SQLite-backed polyglot reverse import adjacency and namespace maps."""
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

    return _ReverseImportGraph(
        file_owner=file_owner,
        eff_cfg=eff_cfg,
        go_files_by_dir=go_files_by_dir,
        ns_to_files=ns_to_files,
        file_declared_ns=file_declared_ns,
        importers_by_target=importers_by_target,
        import_specs_by_edge=import_specs_by_edge,
    )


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

    idx_eidos_raw = getattr(idx, "eidos_dir", None)
    idx_eidos = (
        Path(idx_eidos_raw) if idx_eidos_raw is not None else (idx_root / "eidos" if idx_root is not None else None)
    )
    graph = _build_reverse_import_graph(
        conn=conn,
        summaries=summaries,
        deleted_files=deleted_files,
        idx_root=idx_root,
        idx_eidos=idx_eidos,
        repo_config=repo_config,
    )
    same_pkg_edges = _add_same_package_and_namespace_edges(
        summaries=summaries,
        versions=versions,
        idx_root=idx_root,
        go_files_by_dir=graph.go_files_by_dir,
        ns_to_files=graph.ns_to_files,
        file_declared_ns=graph.file_declared_ns,
        file_owner=graph.file_owner,
        importers_by_target=graph.importers_by_target,
    )

    candidate_token_files, facade_candidates = _collect_facade_candidates(
        summaries=summaries,
        importers_by_target=graph.importers_by_target,
        file_owner=graph.file_owner,
        same_pkg_edges=same_pkg_edges,
        excluded_diff_files=excluded_diff_files,
    )
    if not candidate_token_files:
        return []

    generated_consumers: set[str] = set()
    if idx_root is not None:
        check_cands = sorted(f for f in candidate_token_files if f not in excluded_diff_files)
        if check_cands:
            file_filter = RepoFileFilter.for_repo(
                idx_root,
                eidos_dir=idx_eidos,
                git_repo_root=git_repo_root,
                source_ref=source_ref,
                repo_config=graph.eff_cfg if isinstance(graph.eff_cfg, EidosConfig) else None,
            )
            generated_consumers = {_norm_path(p) for p in file_filter.excluded_paths(check_cands)}
    excluded_consumer_files = excluded_diff_files | generated_consumers
    if not (candidate_token_files - excluded_consumer_files):
        return []

    tokens_by_file = _load_file_tokens(conn, candidate_token_files)
    refs_by_file_exact, refs_by_file_lower = _load_symbol_references(conn, candidate_token_files)
    matcher = _ConsumerSymbolMatcher(
        idx_root=idx_root,
        import_specs_by_edge=graph.import_specs_by_edge,
        refs_by_file_exact=refs_by_file_exact,
        refs_by_file_lower=refs_by_file_lower,
    )
    py_rs_alias_cache: dict[str, tuple[dict[str, set[str]], set[str]]] = {}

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
        direct_importers = graph.importers_by_target.get(target_file, {})
        for src_file, (line_no, src_ent, is_ns) in direct_importers.items():
            if src_file in excluded_consumer_files:
                continue
            src_tokens = tokens_by_file.get(src_file, set())
            if summary.is_deleted:
                if is_ns:
                    if summary.symbol_tokens:
                        matched_del: list[str] = []
                        matched_del_lines: list[int] = []
                        for name, tok in summary.symbol_tokens.items():
                            is_del_hit, del_lines = matcher.match_symbol_in_file(
                                src_file,
                                name,
                                tok,
                                src_tokens,
                                summary.symbol_exact_tokens.get(name, ""),
                            )
                            if is_del_hit:
                                matched_del.append(name)
                                matched_del_lines.extend(del_lines)
                        if matched_del:
                            _record_consumer(
                                src_file,
                                line_no,
                                src_ent,
                                target_file,
                                matched_del,
                                {"file_deleted"},
                                None,
                                sorted(set(matched_del_lines)) if matched_del_lines else None,
                            )
                    elif not _has_surviving_pkg_or_namespace_sibling(
                        target_file, summary, deleted_files, graph.go_files_by_dir, graph.ns_to_files
                    ):
                        # Avoid blasting all package/namespace importers when a deleted doc-only Go/C# file has
                        # surviving sibling files in the same package/namespace.
                        _record_consumer(src_file, line_no, src_ent, target_file, [], {"file_deleted"}, None)
                else:
                    _record_consumer(src_file, line_no, src_ent, target_file, [], {"file_deleted"}, None)
                continue
            binding = matcher.get_js_ts_import_binding(src_file, target_file)
            matched_syms: list[str] = []
            matched_kinds: set[str] = set()
            matched_lines: list[int] = []
            for sym_name, sym_tok in summary.symbol_tokens.items():
                sym_exact = summary.symbol_exact_tokens.get(sym_name, "")
                is_hit, ref_lines = matcher.match_symbol_for_edge(
                    src_file,
                    sym_name,
                    sym_tok,
                    sym_exact,
                    src_tokens,
                    binding,
                    default_symbols=summary.default_export_symbols,
                )
                if (
                    not is_hit
                    and binding is not None
                    and binding.namespace_exports
                    and (summary.symbol_kinds[sym_name] & {"symbol_removed", "signature_changed"})
                ):
                    is_hit = True
                if is_hit:
                    matched_syms.append(sym_name)
                    matched_kinds.update(summary.symbol_kinds[sym_name])
                    matched_lines.extend(ref_lines)
            if summary.default_export_removed:
                matcher.append_default_removal(src_file, summary, binding, matched_syms, matched_kinds, matched_lines)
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

        # Follow 1-hop re-export barrels / same-package facades (including wildcard barrels, namespace exports, and aliases).
        for mid_file, _mid_line, _mid_ent in facade_candidates.get(target_file, ()):
            mid_binding = matcher.get_js_ts_import_binding(mid_file, target_file)
            propagated = _resolve_barrel_propagated_symbols(
                idx=idx,
                idx_root=idx_root,
                mid_file=mid_file,
                summary=summary,
                mid_binding=mid_binding,
                tokens_by_file=tokens_by_file,
                excluded_diff_files=excluded_diff_files,
                smap=smap,
                py_rs_alias_cache=py_rs_alias_cache,
            )
            if not propagated:
                continue
            for hop2_file, (hop2_line, hop2_ent, _hop2_ns) in graph.importers_by_target.get(mid_file, {}).items():
                if hop2_file in excluded_consumer_files or hop2_file == target_file or hop2_file in direct_importers:
                    continue
                hop2_tokens = tokens_by_file.get(hop2_file, set())
                hop2_binding = matcher.get_js_ts_import_binding(hop2_file, mid_file)
                matched_syms = []
                matched_kinds = set()
                matched_hop2_lines: list[int] = []
                for orig_sym, exp_sym, exp_tok, exp_exact, orig_kinds in propagated:
                    is_hit, ref_lines = matcher.match_symbol_for_edge(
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
