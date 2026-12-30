"""Code ownership resolution, AST symbol persistence, and polyglot import graph derivation (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import os
import posixpath
import re
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import (
    IAC_CONFIG_EXTS,
    STRUCTURAL_CONFIG_EXTS,
    YAML_CONFIG_EXTS,
    _is_leaf_config_source_pattern,
    extract_iac_config_symbols,
)
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.graph.storage import (
    is_active_entity_status,
    json_dumps,
    parse_json_dict,
    resolve_repo_root_from_conn,
    upsert_edge,
)
from eidos.core.index.http.linker import _derive_http_request_edges
from eidos.core.index.sync.polyglot_imports import (
    _CODE_EXTS as _CODE_EXTS,
)
from eidos.core.index.sync.polyglot_imports import (
    _GOVERNED_NON_CODE_EXTS as _GOVERNED_NON_CODE_EXTS,
)
from eidos.core.index.sync.polyglot_imports import (
    _KNOWN_FILE_EXTS as _KNOWN_FILE_EXTS,
)
from eidos.core.index.sync.polyglot_imports import (
    _NAMESPACE_EXTS as _NAMESPACE_EXTS,
)
from eidos.core.index.sync.polyglot_imports import (
    PolyglotImportContext as PolyglotImportContext,
)
from eidos.core.index.sync.polyglot_imports import (
    UnresolvedJsTsImportsSummary as UnresolvedJsTsImportsSummary,
)
from eidos.core.index.sync.polyglot_imports import (
    _discover_rust_crate_map as _discover_rust_crate_map,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_go_import_files as _resolve_go_import_files,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_local_php_rel as _resolve_local_php_rel,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_php_import_files as _resolve_php_import_files,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_rust_import_file as _resolve_rust_import_file,
)
from eidos.core.index.sync.polyglot_imports import (
    _resolve_rust_module_in_dir as _resolve_rust_module_in_dir,
)
from eidos.core.index.sync.polyglot_imports import (
    _rust_crate_root_for as _rust_crate_root_for,
)
from eidos.core.index.sync.polyglot_imports import (
    build_module_to_file_map as build_module_to_file_map,
)
from eidos.core.index.sync.polyglot_imports import (
    build_polyglot_import_context as build_polyglot_import_context,
)
from eidos.core.index.sync.polyglot_imports import (
    build_reverse_test_import_map as build_reverse_test_import_map,
)
from eidos.core.index.sync.polyglot_imports import (
    collect_unresolved_js_ts_imports as collect_unresolved_js_ts_imports,
)
from eidos.core.index.sync.polyglot_imports import (
    load_component_to_container_map as load_component_to_container_map,
)
from eidos.core.index.sync.polyglot_imports import (
    resolve_import_target_file as resolve_import_target_file,
)
from eidos.core.index.sync.polyglot_imports import (
    resolve_import_target_files as resolve_import_target_files,
)
from eidos.core.index.sync.polyglot_imports import (
    resolve_unindexed_file_owners as resolve_unindexed_file_owners,
)
from eidos.core.index.sync.polyglot_manifests import (
    _GO_MOD_MODULE_RE as _GO_MOD_MODULE_RE,
)
from eidos.core.index.sync.polyglot_manifests import (
    _RUST_STDLIB_CRATES as _RUST_STDLIB_CRATES,
)
from eidos.core.index.sync.polyglot_manifests import (
    TsConfig as TsConfig,
)
from eidos.core.index.sync.polyglot_manifests import (
    TsConfigContext as TsConfigContext,
)
from eidos.core.index.sync.polyglot_manifests import (
    TsPathRule as TsPathRule,
)
from eidos.core.index.sync.polyglot_manifests import (
    _check_php_composer_dirty as _check_php_composer_dirty,
)
from eidos.core.index.sync.polyglot_manifests import (
    _check_polyglot_manifests_dirty as _check_polyglot_manifests_dirty,
)
from eidos.core.index.sync.polyglot_manifests import (
    _compute_php_composer_manifests_sha256 as _compute_php_composer_manifests_sha256,
)
from eidos.core.index.sync.polyglot_manifests import (
    _normalize_rel_path as _normalize_rel_path,
)
from eidos.core.index.sync.polyglot_manifests import (
    build_php_composer_context_from_db as build_php_composer_context_from_db,
)
from eidos.core.index.sync.polyglot_manifests import (
    discover_go_module_roots as discover_go_module_roots,
)
from eidos.core.index.sync.polyglot_manifests import (
    discover_package_json_dependencies as discover_package_json_dependencies,
)
from eidos.core.index.sync.polyglot_manifests import (
    discover_php_composer_context as discover_php_composer_context,
)
from eidos.core.index.sync.polyglot_manifests import (
    discover_rust_crate_map as discover_rust_crate_map,
)
from eidos.core.index.sync.polyglot_manifests import (
    discover_ts_config_context as discover_ts_config_context,
)
from eidos.core.index.sync.polyglot_manifests import (
    parse_jsonc as parse_jsonc,
)
from eidos.core.index.sync.polyglot_manifests import (
    resolve_tsconfig_graph as resolve_tsconfig_graph,
)
from eidos.core.workspace.config import _is_symlink_or_junction
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_test_dir_segment,
    discover_nested_subproject_roots,
    expand_brace_globs,
    extract_entity_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    match_path_pattern,
)

_FILE_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{3,}")
_BINARY_OR_ARCHIVE_EXTS: frozenset[str] = frozenset(
    {
        ".pyc",
        ".db",
        ".sqlite",
        ".sqlite3",
        ".lock",
        ".png",
        ".jpg",
        ".jpeg",
        ".ico",
        ".wasm",
        ".gz",
        ".tar",
        ".zip",
        ".tgz",
    }
)

_json_dumps = json_dumps


def _upsert_file_tokens_fts(conn: sqlite3.Connection, rel_path: str, doc_type: str, text: str) -> None:
    """Replace the FTS5 token row for ``rel_path`` with deduplicated identifier/entity tokens."""
    conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (rel_path,))
    if not text:
        return
    unique_tokens = dict.fromkeys(_FILE_TOKEN_RE.findall(text.lower()))
    if unique_tokens:
        conn.execute(
            "INSERT INTO file_tokens_fts (rel_path, doc_type, tokens) VALUES (?, ?, ?);",
            (rel_path, doc_type, " ".join(unique_tokens)),
        )


class _CodeOwnershipResolver:
    """Deterministic, spec-order-independent attribution of source files to owning components/containers.

    Built once per sync from the persisted specification state, so every file resolves identically no matter
    which spec was processed first. Precedence (DLT-2026-034, DLT-2026-112):

    1. exact literal ``source_path`` declared by a ``tech/component`` (lowest component id wins; every other declaring
       entity is kept as a secondary owner, see ``owners()``);
    2. highest-scoring ``owned_path`` pattern (``match_path_pattern``), prioritizing ``tech/component`` over ``tech/container``;
    3. longest ``package_path`` prefix (path-boundary aware) across all entries of all components and containers.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._active_component_sources: dict[str, str] = {}
        self._active_component_patterns: list[tuple[str, str]] = []
        self._active_owned: list[tuple[str, str]] = []
        self._active_packages: list[tuple[str, str]] = []
        self._active_declared_by: dict[str, set[str]] = {}

        self._inactive_component_sources: dict[str, str] = {}
        self._inactive_component_patterns: list[tuple[str, str]] = []
        self._inactive_owned: list[tuple[str, str]] = []
        self._inactive_packages: list[tuple[str, str]] = []
        self._inactive_declared_by: dict[str, set[str]] = {}

        self._declared_by: dict[str, set[str]] = {}
        self._scan_dirs: set[str] = set()
        self._root_globs: set[str] = set()
        for row in conn.execute(
            """
            SELECT id, status, data_json FROM entities
            WHERE type = 'tech/component'
            ORDER BY
                CASE WHEN LOWER(COALESCE(status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                id;
            """
        ):
            fm = parse_json_dict(row["data_json"])
            if not fm:
                continue
            is_active = is_active_entity_status(row["status"]) and is_active_entity_status(fm.get("status"))
            comp_sources = self._active_component_sources if is_active else self._inactive_component_sources
            comp_patterns = self._active_component_patterns if is_active else self._inactive_component_patterns
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            raw = fm.get("source_path")
            paths = raw if isinstance(raw, list) else ([raw] if raw else [])
            cid = str(row["id"] or "")
            for raw_sp in paths:
                for sp in expand_brace_globs(str(raw_sp)):
                    norm = _normalize_rel_path(str(sp))
                    if not norm:
                        continue
                    has_star_q = any(ch in norm for ch in "*?")
                    has_bracket = "[" in norm
                    self._record_glob_scan_target(norm, has_star_q=has_star_q, has_bracket=has_bracket)
                    if has_star_q:
                        if cid:
                            comp_patterns.append((norm, cid))
                        continue
                    last_seg = norm.rsplit("/", 1)[-1]
                    seg_ext = posixpath.splitext(last_seg)[1].lower()
                    if cid and (has_bracket or not seg_ext or seg_ext not in _KNOWN_FILE_EXTS):
                        comp_patterns.append((norm, cid))
                    if seg_ext:
                        comp_sources.setdefault(norm, cid)
                        declared_tier.setdefault(norm, set()).add(cid)
                        self._declared_by.setdefault(norm, set()).add(cid)

        raw_owned: list[tuple[str, str, Any]] = [
            (r["symbol"], r["entity_id"], r["status"])
            for r in conn.execute(
                """
                SELECT s.symbol, s.entity_id, e.status
                FROM symbol_mappings s
                LEFT JOIN entities e ON e.id = s.entity_id
                WHERE s.kind = 'owned_path'
                ORDER BY
                    CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                    CASE WHEN e.type = 'tech/component' THEN 0 ELSE 1 END,
                    s.entity_id,
                    s.symbol;
                """
            )
        ]
        for raw_sym, ent_id, ent_status in raw_owned:
            is_active = is_active_entity_status(ent_status)
            owned_bucket = self._active_owned if is_active else self._inactive_owned
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            for sym in expand_brace_globs(str(raw_sym)):
                norm = _normalize_rel_path(sym)
                if not norm:
                    continue
                owned_bucket.append((norm, ent_id))
                has_star_q = any(ch in norm for ch in "*?")
                has_bracket = "[" in norm
                self._record_glob_scan_target(norm, has_star_q=has_star_q, has_bracket=has_bracket)
                if not has_star_q:
                    self._scan_dirs.add(norm)
                    if "." in norm.rsplit("/", 1)[-1]:
                        declared_tier.setdefault(norm, set()).add(ent_id)
                        self._declared_by.setdefault(norm, set()).add(ent_id)
        for r in conn.execute(
            """
            SELECT s.symbol, s.entity_id, e.status
            FROM symbol_mappings s
            LEFT JOIN entities e ON e.id = s.entity_id
            WHERE s.kind = 'package_path'
            ORDER BY
                CASE WHEN LOWER(COALESCE(e.status, 'active')) IN ('deprecated', 'archived', 'rejected', 'superseded', 'retired') THEN 1 ELSE 0 END,
                CASE WHEN e.type = 'tech/component' THEN 0 ELSE 1 END,
                s.entity_id,
                s.symbol;
            """
        ):
            is_active = is_active_entity_status(r["status"])
            pkg_bucket = self._active_packages if is_active else self._inactive_packages
            declared_tier = self._active_declared_by if is_active else self._inactive_declared_by
            for exp_pkg in expand_brace_globs(str(r["symbol"])):
                norm = _normalize_rel_path(exp_pkg)
                if not norm:
                    continue
                has_star_q = any(ch in norm for ch in "*?")
                has_bracket = "[" in norm
                self._record_glob_scan_target(norm, has_star_q=has_star_q, has_bracket=has_bracket)
                if has_star_q:
                    continue
                pkg_bucket.append((norm, r["entity_id"]))
                self._scan_dirs.add(norm)
                if "." in norm.rsplit("/", 1)[-1]:  # literal file declared as package_path
                    declared_tier.setdefault(norm, set()).add(r["entity_id"])
                    self._declared_by.setdefault(norm, set()).add(r["entity_id"])

    def _record_glob_scan_target(self, norm: str, *, has_star_q: bool, has_bracket: bool) -> None:
        """Record static scan directory prefixes and root-level (empty-prefix) globs for ``norm``."""
        if not (has_star_q or has_bracket):
            return
        prefix_parts: list[str] = []
        for part in norm.split("/"):
            if any(ch in part for ch in "*?["):
                break
            prefix_parts.append(part)
        if prefix_parts:
            self._scan_dirs.add("/".join(prefix_parts))
        else:
            self._root_globs.add(norm)
        if has_star_q and has_bracket:
            lit_parts: list[str] = []
            for part in norm.split("/"):
                if any(ch in part for ch in "*?"):
                    break
                lit_parts.append(part)
            if lit_parts:
                self._scan_dirs.add("/".join(lit_parts))

    def root_globs(self) -> tuple[str, ...]:
        """Sorted glob patterns whose static prefix before ``*?[`` is empty (requiring repo-root scanning)."""
        return tuple(sorted(self._root_globs))

    def package_dirs(self) -> set[str]:
        """All literal ``package_path`` entries and non-glob ``owned_path`` prefixes (callers filter for existing directories)."""
        return (
            set(self._scan_dirs) | {pp for pp, _ in self._active_packages} | {pp for pp, _ in self._inactive_packages}
        )

    def declared_owners(self, rel_path: str) -> set[str]:
        """Entities that explicitly declare ``rel_path`` as a source/package file."""
        return self._declared_by.get(_normalize_rel_path(rel_path), set())

    def declared_files(self) -> set[str]:
        """Every literal source file explicitly declared by any entity."""
        return set(self._declared_by)

    @staticmethod
    def _resolve_in_tier(
        rel: str,
        comp_sources: dict[str, str],
        comp_patterns: list[tuple[str, str]],
        owned: list[tuple[str, str]],
        packages: list[tuple[str, str]],
    ) -> str | None:
        hit = comp_sources.get(rel)
        if hit:
            return hit

        best_score = 0
        owner: str | None = None
        for pattern, entity_id in comp_patterns:
            score = match_path_pattern(rel, pattern)
            if score > best_score:
                best_score, owner = score, entity_id
        if owner:
            return owner

        for pattern, entity_id in owned:
            score = match_path_pattern(rel, pattern)
            if score > best_score:
                best_score, owner = score, entity_id
        if owner:
            return owner

        best_len = -1
        for pkg, entity_id in packages:
            if (rel == pkg or rel.startswith(pkg + "/")) and len(pkg) > best_len:
                best_len, owner = len(pkg), entity_id
        return owner

    def owners(self, rel_path: str) -> list[str]:
        """Entity IDs owning a file: the resolved primary owner first, then every other entity
        that explicitly declares the file (sorted by id). Active entities always supersede
        deprecated/retired/archived/rejected/superseded entities. Empty when unowned."""
        rel = _normalize_rel_path(rel_path)
        active_primary = self._resolve_in_tier(
            rel,
            self._active_component_sources,
            self._active_component_patterns,
            self._active_owned,
            self._active_packages,
        )
        if active_primary:
            result = [active_primary]
            for entity_id in sorted(self._active_declared_by.get(rel, set()) - {active_primary}):
                result.append(entity_id)
            return result
        inactive_primary = self._resolve_in_tier(
            rel,
            self._inactive_component_sources,
            self._inactive_component_patterns,
            self._inactive_owned,
            self._inactive_packages,
        )
        if not inactive_primary:
            return []
        result = [inactive_primary]
        for entity_id in sorted(self._inactive_declared_by.get(rel, set()) - {inactive_primary}):
            result.append(entity_id)
        return result

    def resolve(self, rel_path: str) -> str | None:
        """Return owning entity id or None for a repo-relative source path (active entities beat inactive)."""
        rel = _normalize_rel_path(rel_path)
        active_hit = self._resolve_in_tier(
            rel,
            self._active_component_sources,
            self._active_component_patterns,
            self._active_owned,
            self._active_packages,
        )
        if active_hit:
            return active_hit
        return self._resolve_in_tier(
            rel,
            self._inactive_component_sources,
            self._inactive_component_patterns,
            self._inactive_owned,
            self._inactive_packages,
        )

    def has_leaf_yaml_claim(self, rel_path: str) -> bool:
        """Return True when an active spec explicitly claims ``rel_path`` via a leaf ``.yaml``/``.yml`` pattern."""
        rel = _normalize_rel_path(rel_path)
        if posixpath.splitext(rel)[1].lower() not in YAML_CONFIG_EXTS:
            return False
        if rel in self._active_declared_by:
            return True
        for pat, _eid in (*self._active_component_patterns, *self._active_owned):
            if _is_leaf_config_source_pattern(pat, YAML_CONFIG_EXTS) and match_path_pattern(rel, pat) > 0:
                return True
        return False


def _is_structural_config_eligible(
    rel_path: str,
    resolver: _CodeOwnershipResolver,
    repo_config: Any = None,
) -> bool:
    """Return True when ``rel_path`` is eligible for HCL/YAML structural symbol extraction during index sync."""
    rel = _normalize_rel_path(rel_path)
    suffix = posixpath.splitext(rel)[1].lower()
    if suffix in IAC_CONFIG_EXTS:
        return True
    if suffix not in YAML_CONFIG_EXTS:
        return False
    structural_globs = tuple(getattr(getattr(repo_config, "drift", None), "structural_globs", ()) or ())
    if structural_globs and is_excluded_by_config(rel, structural_globs):
        return True
    return resolver.has_leaf_yaml_claim(rel)


def _extract_explicit_dot_dirs(patterns: Sequence[str] | set[str] | tuple[str, ...]) -> set[str]:
    """Extract non-excluded dot-directory segment names explicitly referenced in ``patterns`` (e.g. ``.gitlab``)."""
    dot_dirs: set[str] = set()
    for raw_pat in patterns:
        for exp_pat in expand_brace_globs(str(raw_pat or "").replace("\\", "/")):
            parts = [pt for pt in exp_pat.strip().split("/") if pt and pt != "."]
            for seg in parts[:-1]:
                if seg.startswith(".") and seg not in STANDARD_EXCLUDED_DIRS and not any(ch in seg for ch in "*?["):
                    dot_dirs.add(seg)
    return dot_dirs


def store_code_symbols(
    conn: sqlite3.Connection,
    rel_path: str,
    owners: list[str],
    symbols: list[Any],
    imports: Sequence[str | tuple[str, int]] | None = None,
    *,
    is_test: bool = False,
    references: Sequence[Any] | None = None,
) -> None:
    """Replace all persisted symbols and symbol references of one source or test file (delete-then-insert)."""
    conn.execute("DELETE FROM code_symbols WHERE file_path = ?;", (rel_path,))
    conn.execute("DELETE FROM symbol_references WHERE source_file = ?;", (rel_path,))
    is_test_int = 1 if is_test else 0

    for position, entity_id in enumerate(owners):
        is_prim = 1 if position == 0 else 0
        for sym in symbols:
            parent = sym.parent_symbol or ""
            conn.execute(
                """
                INSERT OR IGNORE INTO code_symbols
                (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    rel_path,
                    sym.name,
                    sym.kind,
                    parent,
                    sym.line_start,
                    sym.line_end,
                    sym.signature or "",
                    entity_id,
                    is_prim,
                    is_test_int,
                ),
            )
        for imp_entry in imports or ():
            if isinstance(imp_entry, tuple):
                imp, imp_line = imp_entry
            else:
                imp, imp_line = imp_entry, 0
            if imp:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO code_symbols
                    (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_primary, is_test)
                    VALUES (?, ?, 'import', '', ?, ?, '', ?, ?, ?);
                    """,
                    (rel_path, imp, imp_line, imp_line, entity_id, is_prim, is_test_int),
                )
    if references and owners:
        primary_entity = owners[0]
        conn.executemany(
            """
            INSERT INTO symbol_references
            (source_file, entity_id, caller_symbol, referenced_symbol, ref_kind, line_num, is_test)
            VALUES (?, ?, ?, ?, ?, ?, ?);
            """,
            [
                (
                    rel_path,
                    primary_entity,
                    str(getattr(ref, "caller_symbol", "") or ""),
                    str(getattr(ref, "referenced_symbol", "") or ""),
                    str(getattr(ref, "ref_kind", "call") or "call"),
                    int(getattr(ref, "line_num", 0) or 0),
                    is_test_int,
                )
                for ref in references
                if getattr(ref, "referenced_symbol", "")
            ],
        )


def restore_code_mappings(conn: sqlite3.Connection, entity_id: str) -> None:
    """Re-create ``source_path`` rows in ``symbol_mappings`` for an entity from persisted code state."""
    ent_row = conn.execute("SELECT data_json FROM entities WHERE id = ?;", (entity_id,)).fetchone()
    patterns: list[str] = []
    if ent_row and ent_row["data_json"]:
        fm = parse_json_dict(ent_row["data_json"])
        if fm:
            patterns = [exp_pat for raw_pat in extract_entity_paths(fm) for exp_pat in expand_brace_globs(str(raw_pat))]

    sym_files = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT file_path FROM code_symbols WHERE entity_id = ? AND is_test = 0;", (entity_id,)
        ).fetchall()
        if r[0]
    }
    indexed_files = {
        r[0]
        for r in conn.execute(
            "SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source' AND doc_id = ?;", (entity_id,)
        ).fetchall()
        if r[0]
    }
    leaf_yaml_pats = [pat for pat in patterns if _is_leaf_config_source_pattern(pat, YAML_CONFIG_EXTS)]
    for fp in sorted(sym_files | indexed_files):
        sfx = os.path.splitext(fp)[1].lower()
        if sfx in _CODE_EXTS or sfx in IAC_CONFIG_EXTS:
            matched = any(match_path_pattern(fp, pat) > 0 for pat in patterns)
        elif sfx in YAML_CONFIG_EXTS:
            matched = (fp in sym_files and any(match_path_pattern(fp, pat) > 0 for pat in patterns)) or any(
                match_path_pattern(fp, pat) > 0 for pat in leaf_yaml_pats
            )
        else:
            matched = False
        if matched:
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, 'source_path');",
                (fp, entity_id),
            )


_SOURCE_AST_MEM_CACHE: dict[tuple[Any, ...], tuple[list[Any], list[tuple[str, int]], list[Any]]] = {}
_TEST_BINDING_MEM_CACHE: dict[tuple[type[Any], str, str], tuple[dict[str, list[str]], str, str]] = {}


def _can_use_ast_mem_cache(ast_idx: Any) -> bool:
    cls = type(ast_idx)
    inst_dict = getattr(ast_idx, "__dict__", {})
    return (
        cls.__module__.startswith("eidos.")
        and "extract_symbols" not in inst_dict
        and "extract_imports" not in inst_dict
        and "extract_references" not in inst_dict
        and "extract_declared_namespaces" not in inst_dict
        and "extract_http_endpoints" not in inst_dict
        and "extract_http_requests" not in inst_dict
        and "extract_test_bindings" not in inst_dict
        and "list_test_functions" not in inst_dict
    )


def _find_import_line(content: str | None, imp: str) -> int:
    """Locate 1-based line number of an import target in source text (defaults to 1)."""
    if not content or not imp:
        return 1
    clean = imp.lstrip(".")
    base_name = clean.rsplit("/", 1)[-1]
    stem, ext = posixpath.splitext(base_name)
    if ext.lower() in _KNOWN_FILE_EXTS and stem:
        leaf = stem
    else:
        leaf = base_name.rsplit(".", 1)[-1].rsplit("::", 1)[-1].rstrip("*")
    for idx, line in enumerate(content.splitlines(), start=1):
        s = line.strip()
        if not s or s.startswith(("//", "/*", "*")) or (s.startswith("#") and not s[1:].lstrip().startswith("include")):
            continue
        if (clean and clean in s) or (
            leaf
            and leaf in s
            and (
                any(kw in s for kw in ("import", "from", "using", "use ", "mod ", "require", "#include"))
                or (s.startswith("#") and s[1:].lstrip().startswith("include"))
            )
        ):
            return idx
    return 1


def index_source_file(
    conn: sqlite3.Connection,
    ast_idx: Any,
    path: Path,
    rel_path: str,
    mtime: float,
    sha: str,
    resolver: _CodeOwnershipResolver,
    raw_bytes: bytes | None = None,
    *,
    repo_config: Any = None,
) -> None:
    """Index one non-test source or governed text/IaC file for all its resolved owners (one AST parse)."""
    owners = resolver.owners(rel_path)
    owner_ids = set(owners)
    suffix = path.suffix.lower()
    is_ast_code = suffix in _CODE_EXTS
    is_iac_config = suffix in STRUCTURAL_CONFIG_EXTS and _is_structural_config_eligible(
        rel_path, resolver, repo_config=repo_config
    )
    is_symbol_source = is_ast_code or is_iac_config
    keep = (resolver.declared_owners(rel_path) | owner_ids) if is_symbol_source else resolver.declared_owners(rel_path)
    for stale in conn.execute(
        "SELECT entity_id FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_path,)
    ).fetchall():
        if stale["entity_id"] not in keep:
            conn.execute(
                "DELETE FROM symbol_mappings WHERE symbol = ? AND entity_id = ? AND kind = 'source_path';",
                (rel_path, stale["entity_id"]),
            )
    if is_symbol_source:
        for entity_id in sorted(owner_ids):
            conn.execute(
                "INSERT OR IGNORE INTO symbol_mappings (symbol, entity_id, kind) VALUES (?, ?, 'source_path');",
                (rel_path, entity_id),
            )

    if raw_bytes is not None:
        content: str | None = raw_bytes.decode("utf-8", errors="replace")
    else:
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = None

    if owners and is_ast_code:
        use_cache = bool(sha) and _can_use_ast_mem_cache(ast_idx)
        cache_key = (type(ast_idx), str(path.resolve()), sha) if use_cache else None
        cached = _SOURCE_AST_MEM_CACHE.get(cache_key) if cache_key is not None else None
        if cached is not None:
            symbols, imports, references = cached
        else:
            symbols = list(ast_idx.extract_symbols(path, content))
            if path.suffix.lower() in (".cs", ".java", ".kt", ".kts") and hasattr(
                ast_idx, "extract_declared_namespaces"
            ):
                for ns in ast_idx.extract_declared_namespaces(path, content):
                    symbols.append(
                        CodeSymbol(
                            name=ns,
                            kind="namespace",
                            file_path=rel_path,
                            line_start=1,
                            line_end=1,
                        )
                    )
            base_symbols = list(symbols)
            if hasattr(ast_idx, "extract_http_endpoints"):
                ep_fn = ast_idx.extract_http_endpoints
                ep_syms = (
                    ep_fn(path, content, _symbols=base_symbols)
                    if type(ast_idx) is AstGrepIndexer
                    and "extract_http_endpoints" not in getattr(ast_idx, "__dict__", {})
                    else ep_fn(path, content)
                )
                for ep in ep_syms:
                    ep.file_path = rel_path
                    symbols.append(ep)
            if hasattr(ast_idx, "extract_http_requests"):
                rq_fn = ast_idx.extract_http_requests
                rq_syms = (
                    rq_fn(path, content, _symbols=base_symbols)
                    if type(ast_idx) is AstGrepIndexer
                    and "extract_http_requests" not in getattr(ast_idx, "__dict__", {})
                    else rq_fn(path, content)
                )
                for rq in rq_syms:
                    rq.file_path = rel_path
                    symbols.append(rq)
            raw_imports = ast_idx.extract_imports(path, content) if hasattr(ast_idx, "extract_imports") else []
            imports: list[tuple[str, int]] = [(imp, _find_import_line(content, imp)) for imp in raw_imports]
            references = (
                list(ast_idx.extract_references(path, content)) if hasattr(ast_idx, "extract_references") else []
            )
            if cache_key is not None:
                _SOURCE_AST_MEM_CACHE[cache_key] = (symbols, imports, references)
    elif owners and is_iac_config:
        symbols = extract_iac_config_symbols(path, content)
        for sym in symbols:
            sym.file_path = rel_path
        imports = []
        references = []
    else:
        symbols = []
        imports = []
        references = []
    store_code_symbols(conn, rel_path, owners, symbols, imports=imports, references=references)
    conn.execute(
        """
        INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
        VALUES (?, ?, ?, ?, 'code/source');
        """,
        (rel_path, mtime, sha, owners[0] if owners else "source"),
    )
    _upsert_file_tokens_fts(conn, rel_path, "code/source", content or "")


def _derive_ast_import_edges(
    conn: sqlite3.Connection,
    resolver: _CodeOwnershipResolver | None = None,
    repo_root: Path | None = None,
    *,
    repo_config: Any = None,
) -> None:
    """Derive component consumes_api and container depends_on edges from AST imports, namespaces, .csproj ProjectReferences, and contract links."""
    if resolver is None:
        resolver = _CodeOwnershipResolver(conn)

    conn.execute("DELETE FROM code_couplings;")
    conn.execute("DELETE FROM edges WHERE rel_type = 'consumes_api';")
    conn.execute("DELETE FROM edges WHERE rel_type = 'consumes' AND provenance = 'ast_http';")

    comp_to_cnt = load_component_to_container_map(conn)

    def _effective_cnt_and_comp(rel_path: str, ent_id: str = "") -> tuple[str, str]:
        if not ent_id:
            ent_id = resolver.resolve(rel_path) or ""
        if ent_id.startswith("CMP-"):
            return comp_to_cnt.get(ent_id, ""), ent_id
        return ent_id, ""

    def _record_coupling(
        src_cnt: str,
        src_cmp: str,
        dst_cnt: str,
        dst_cmp: str,
        provenance: str,
        src_file: str,
        line_no: int,
        target_ref: str,
    ) -> None:
        src_ent = src_cmp or src_cnt
        dst_ent = dst_cmp or dst_cnt
        if not src_ent or not dst_ent:
            return
        if src_ent == dst_ent and (not src_cnt or src_cnt == dst_cnt):
            return
        conn.execute(
            """
            INSERT OR IGNORE INTO code_couplings
            (source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (src_ent, dst_ent, src_cnt, dst_cnt, provenance, src_file, max(1, int(line_no or 1)), target_ref),
        )

    known_files: set[str] = set()
    for (fp,) in conn.execute(
        "SELECT DISTINCT file_path FROM code_symbols WHERE is_test = 0 UNION SELECT rel_path FROM indexed_files WHERE doc_type = 'code/source';"
    ):
        if fp:
            known_files.add(_normalize_rel_path(fp))
    eff_check_root = repo_root or resolve_repo_root_from_conn(conn)
    for df in resolver.declared_files():
        if "[" not in df or (eff_check_root is not None and (eff_check_root / df).is_file()):
            known_files.add(df)

    poly_ctx = build_polyglot_import_context(
        conn,
        repo_root=repo_root,
        repo_config=repo_config,
        known_files=known_files,
    )
    eff_root = poly_ctx.repo_root
    module_to_file = poly_ctx.module_to_file
    go_modules = poly_ctx.go_modules
    go_files_by_dir = poly_ctx.go_files_by_dir
    rust_crates = poly_ctx.rust_crates
    php_context = poly_ctx.php_context
    ts_context = poly_ctx.ts_context

    ns_to_owners: dict[str, set[tuple[str, str]]] = {}
    file_declared_ns: dict[str, set[str]] = {}
    ns_owner_counts: dict[str, dict[tuple[str, str], int]] = {}
    for ns_sym, ns_file, ns_ent in conn.execute(
        "SELECT symbol, file_path, entity_id FROM code_symbols WHERE kind = 'namespace' AND is_primary = 1 AND is_test = 0;"
    ).fetchall():
        ns_name = str(ns_sym or "").strip()
        if ns_name:
            norm_ns_file = _normalize_rel_path(ns_file)
            owner = _effective_cnt_and_comp(norm_ns_file, str(ns_ent or ""))
            ns_to_owners.setdefault(ns_name, set()).add(owner)
            file_declared_ns.setdefault(norm_ns_file, set()).add(ns_name)
            owner_counts = ns_owner_counts.setdefault(ns_name, {})
            owner_counts[owner] = owner_counts.get(owner, 0) + 1

    ast_cnt_deps: dict[tuple[str, str], str] = {}
    csproj_cnt_deps: set[tuple[str, str]] = set()

    if eff_root is not None and eff_root.is_dir():
        nested_roots = set(discover_nested_subproject_roots(eff_root, repo_config=repo_config))
        pkg_dirs = resolver.package_dirs()
        seen_csproj: set[Path] = set()
        csproj_files: list[Path] = []
        resolved_pkg_dirs = sorted(
            {
                cand_dir
                for pkg_dir in pkg_dirs
                if (cand_dir := (eff_root / pkg_dir).resolve()).is_dir() and cand_dir not in nested_roots
            },
            key=lambda p: os.path.normcase(str(p)),
        )
        top_pkg_dirs: list[Path] = []
        for cand_dir in resolved_pkg_dirs:
            cand_s = os.path.normcase(str(cand_dir))
            covered_by_parent = False
            for parent in top_pkg_dirs:
                parent_s = os.path.normcase(str(parent))
                if cand_s == parent_s:
                    covered_by_parent = True
                    break
                parent_prefix = parent_s if parent_s.endswith(("/", "\\")) else parent_s + os.sep
                if cand_s.startswith(parent_prefix):
                    rel_parts = cand_s[len(parent_prefix) :].split(os.sep)
                    if not any(seg.startswith(".") or seg in STANDARD_EXCLUDED_DIRS for seg in rel_parts):
                        covered_by_parent = True
                        break
            if not covered_by_parent:
                top_pkg_dirs.append(cand_dir)
        for cand_dir in top_pkg_dirs:
            for dirpath, dirnames, filenames in os.walk(str(cand_dir)):
                dirnames[:] = [
                    d
                    for d in dirnames
                    if d not in STANDARD_EXCLUDED_DIRS
                    and not d.startswith(".")
                    and not _is_symlink_or_junction(Path(dirpath) / d)
                    and (Path(dirpath) / d).resolve() not in nested_roots
                    and not is_dotnet_bin_dir(Path(dirpath) / d)
                ]
                for fn in filenames:
                    if fn.lower().endswith((".csproj", ".fsproj", ".vbproj")):
                        cp = (Path(dirpath) / fn).resolve()
                        if cp not in seen_csproj:
                            seen_csproj.add(cp)
                            csproj_files.append(cp)
        with contextlib.suppress(OSError), os.scandir(eff_root) as it:
            for entry in it:
                with contextlib.suppress(OSError):
                    if entry.name.lower().endswith((".csproj", ".fsproj", ".vbproj")) and entry.is_file():
                        cp = Path(entry.path).resolve()
                        if cp not in seen_csproj:
                            seen_csproj.add(cp)
                            csproj_files.append(cp)
                    elif (
                        entry.is_dir(follow_symlinks=False)
                        and not entry.name.startswith(".")
                        and entry.name not in STANDARD_EXCLUDED_DIRS
                    ):
                        ep = Path(entry.path).resolve()
                        if ep not in nested_roots:
                            with contextlib.suppress(OSError), os.scandir(ep) as sub_it:
                                for sub in sub_it:
                                    with contextlib.suppress(OSError):
                                        if (
                                            sub.name.lower().endswith((".csproj", ".fsproj", ".vbproj"))
                                            and sub.is_file()
                                        ):
                                            cp = Path(sub.path).resolve()
                                            if cp not in seen_csproj:
                                                seen_csproj.add(cp)
                                                csproj_files.append(cp)

        def _resolve_csproj_owner(proj_file: Path) -> tuple[str, str]:
            try:
                rel_proj = _normalize_rel_path(str(proj_file.relative_to(eff_root)))
            except ValueError:
                return "", ""
            cnt_id, cmp_id = _effective_cnt_and_comp(rel_proj)
            if cnt_id or cmp_id:
                return cnt_id, cmp_id
            rel_dir = posixpath.dirname(rel_proj)
            probe_cs = f"{rel_dir}/_.cs" if rel_dir else "_.cs"
            return _effective_cnt_and_comp(probe_cs)

        proj_ref_re = re.compile(r"""<ProjectReference\b[^>]*\bInclude\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
        for cp in sorted(csproj_files):
            try:
                rel_cp = _normalize_rel_path(str(cp.relative_to(eff_root)))
            except ValueError:
                continue
            if is_polyglot_test_file(rel_cp, repo_root=eff_root, package_paths=pkg_dirs) or _is_test_dir_segment(
                cp.parent.name, allow_root_names=True
            ):
                continue
            src_cnt, src_cmp = _resolve_csproj_owner(cp)
            if not src_cnt and not src_cmp:
                continue
            with contextlib.suppress(OSError):
                proj_text = cp.read_text(encoding="utf-8", errors="replace")
                for m_ref in proj_ref_re.finditer(proj_text):
                    inc_raw = m_ref.group(1).strip().replace("\\", "/")
                    if not inc_raw:
                        continue
                    target_cp = (cp.parent / inc_raw).resolve()
                    if not target_cp.is_relative_to(eff_root):
                        continue
                    rel_target = _normalize_rel_path(str(target_cp.relative_to(eff_root)))
                    if is_polyglot_test_file(
                        rel_target, repo_root=eff_root, package_paths=pkg_dirs
                    ) or _is_test_dir_segment(target_cp.parent.name, allow_root_names=True):
                        continue
                    dst_cnt, dst_cmp = _resolve_csproj_owner(target_cp)
                    ref_line = proj_text.count("\n", 0, m_ref.start()) + 1
                    ev = f"{rel_cp}:{ref_line} -> {rel_target}"
                    if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                        _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", rel_cp, ref_line, rel_target)
                    if src_cmp and dst_cmp and src_cmp != dst_cmp:
                        upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev)
                    if (
                        src_cnt
                        and dst_cnt
                        and src_cnt != dst_cnt
                        and src_cnt.startswith("CNT-")
                        and dst_cnt.startswith("CNT-")
                    ):
                        csproj_cnt_deps.add((src_cnt, dst_cnt))
                        ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev)

    import_rows = conn.execute(
        """
        SELECT file_path, symbol, entity_id, line_start
        FROM code_symbols
        WHERE kind = 'import' AND is_primary = 1 AND is_test = 0
        ORDER BY file_path, line_start, symbol;
        """
    ).fetchall()

    for row in import_rows:
        src_file = _normalize_rel_path(row["file_path"])
        imp = str(row["symbol"] or "").strip()
        imp_line = max(1, int(row["line_start"] or 1))
        if not src_file or not imp:
            continue

        dst_files = resolve_import_target_files(
            src_file,
            imp,
            known_files,
            module_to_file,
            repo_root=eff_root,
            go_modules=go_modules,
            go_files_by_dir=go_files_by_dir,
            rust_crates=rust_crates,
            php_context=php_context,
            ts_context=ts_context,
            _known_normalized=True,
        )

        if not dst_files:
            if src_file.endswith(_NAMESPACE_EXTS):
                probe = imp[:-2] if imp.endswith(".*") else imp
                matched_ns = ""
                while probe:
                    if probe in ns_to_owners:
                        matched_ns = probe
                        break
                    if "." not in probe:
                        break
                    probe = probe.rsplit(".", 1)[0]
                if matched_ns and matched_ns not in file_declared_ns.get(src_file, ()):
                    target_owners = ns_to_owners[matched_ns]
                    src_cnt, src_cmp = _effective_cnt_and_comp(src_file, row["entity_id"])
                    src_owner = (src_cnt, src_cmp)
                    src_in_targets = src_owner in target_owners
                    counts_for_ns = ns_owner_counts.get(matched_ns, {})
                    src_ns_count = counts_for_ns.get(src_owner, 0)
                    for dst_cnt, dst_cmp in sorted(target_owners):
                        dst_owner = (dst_cnt, dst_cmp)
                        if dst_owner == src_owner:
                            continue
                        if (dst_cnt, src_cnt) in csproj_cnt_deps:
                            continue
                        if src_in_targets and not (
                            (src_cnt, dst_cnt) in csproj_cnt_deps
                            or (src_cnt == dst_cnt and counts_for_ns.get(dst_owner, 0) > src_ns_count)
                        ):
                            continue
                        ev_ns = f"{src_file}:{imp_line} -> namespace:{matched_ns}"
                        if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                            _record_coupling(
                                src_cnt,
                                src_cmp,
                                dst_cnt,
                                dst_cmp,
                                "ast_import",
                                src_file,
                                imp_line,
                                f"namespace:{matched_ns}",
                            )
                        if src_cmp and dst_cmp and src_cmp != dst_cmp:
                            upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_ns)
                        if (
                            src_cnt
                            and dst_cnt
                            and src_cnt != dst_cnt
                            and src_cnt.startswith("CNT-")
                            and dst_cnt.startswith("CNT-")
                        ):
                            ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_ns)
            continue

        src_cnt, src_cmp = _effective_cnt_and_comp(src_file, row["entity_id"])
        seen_go_dst_owners: set[tuple[str, str]] = set()
        for dst_file in dst_files:
            if dst_file == src_file:
                continue
            dst_cnt, dst_cmp = _effective_cnt_and_comp(dst_file)
            if src_file.endswith(".go"):
                # Avoid multiplying identical Go package import couplings across every file in the same target component.
                dst_owner_key = (dst_cnt, dst_cmp)
                if dst_owner_key in seen_go_dst_owners:
                    continue
                seen_go_dst_owners.add(dst_owner_key)
                target_ref = posixpath.dirname(dst_file) or dst_file
            else:
                target_ref = dst_file
            ev_imp = f"{src_file}:{imp_line} -> {target_ref}"

            if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", src_file, imp_line, target_ref)
            if src_cmp and dst_cmp and src_cmp != dst_cmp:
                upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_imp)
            if src_cnt and dst_cnt and src_cnt != dst_cnt and src_cnt.startswith("CNT-") and dst_cnt.startswith("CNT-"):
                ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_imp)

    if php_context is not None and php_context["eager_files_by_manifest"] and eff_root is not None:
        for mdir, eager_set in sorted(php_context["eager_files_by_manifest"].items(), key=lambda kv: str(kv[0])):
            eager_targets = sorted(eager_set)
            for php_src in sorted(php_context["allowed"]):
                try:
                    if not (eff_root / php_src).resolve().is_relative_to(mdir):
                        continue
                except (OSError, RuntimeError, ValueError):
                    continue
                src_cnt, src_cmp = _effective_cnt_and_comp(php_src)
                if not src_cnt and not src_cmp:
                    continue
                for eager_dst in eager_targets:
                    if eager_dst == php_src:
                        continue
                    dst_cnt, dst_cmp = _effective_cnt_and_comp(eager_dst)
                    ev_eager = f"{php_src}:1 -> {eager_dst}"
                    if (src_cmp and dst_cmp and src_cmp != dst_cmp) or (src_cnt and dst_cnt and src_cnt != dst_cnt):
                        _record_coupling(src_cnt, src_cmp, dst_cnt, dst_cmp, "ast_import", php_src, 1, eager_dst)
                    if src_cmp and dst_cmp and src_cmp != dst_cmp:
                        upsert_edge(conn, src_cmp, dst_cmp, "consumes_api", "ast_import", ev_eager)
                    if (
                        src_cnt
                        and dst_cnt
                        and src_cnt != dst_cnt
                        and src_cnt.startswith("CNT-")
                        and dst_cnt.startswith("CNT-")
                    ):
                        ast_cnt_deps.setdefault((src_cnt, dst_cnt), ev_eager)

    conn.execute("DELETE FROM edges WHERE rel_type = 'depends_on';")

    for src_cnt, dst_cnt, ctr_ev in conn.execute(
        """
        SELECT DISTINCT
            COALESCE(p_src.target_id, c_edge.source_id) AS src_cnt,
            COALESCE(p_prov.target_id, p_edge.source_id) AS dst_cnt,
            'contract:' || c_edge.target_id AS ctr_ev
        FROM edges c_edge
        LEFT JOIN edges p_src ON p_src.source_id = c_edge.source_id AND p_src.rel_type = 'part_of'
        JOIN edges p_edge ON p_edge.target_id = c_edge.target_id AND p_edge.rel_type = 'provides'
        LEFT JOIN edges p_prov ON p_prov.source_id = p_edge.source_id AND p_prov.rel_type = 'part_of'
        WHERE c_edge.rel_type = 'consumes'
          AND c_edge.provenance = 'declared_spec'
          AND COALESCE(p_src.target_id, c_edge.source_id) LIKE 'CNT-%'
          AND COALESCE(p_prov.target_id, p_edge.source_id) LIKE 'CNT-%'
          AND COALESCE(p_src.target_id, c_edge.source_id) != COALESCE(p_prov.target_id, p_edge.source_id)
        UNION
        SELECT DISTINCT
            COALESCE(p_src.target_id, c_edge.source_id) AS src_cnt,
            c_edge.target_id AS dst_cnt,
            c_edge.evidence AS ctr_ev
        FROM edges c_edge
        LEFT JOIN edges p_src ON p_src.source_id = c_edge.source_id AND p_src.rel_type = 'part_of'
        WHERE c_edge.rel_type = 'consumes'
          AND c_edge.provenance = 'declared_spec'
          AND COALESCE(p_src.target_id, c_edge.source_id) LIKE 'CNT-%'
          AND c_edge.target_id LIKE 'CNT-%'
          AND COALESCE(p_src.target_id, c_edge.source_id) != c_edge.target_id;
        """
    ).fetchall():
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "declared_spec", ctr_ev or "")

    for (src_cnt, dst_cnt), ev_str in sorted(ast_cnt_deps.items()):
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "ast_import", ev_str)

    for src_cnt, dst_cnt, api_ev in conn.execute(
        """
        SELECT DISTINCT
            p_src.target_id AS src_cnt,
            COALESCE(p_dst.target_id, api_edge.target_id) AS dst_cnt,
            api_edge.evidence
        FROM edges api_edge
        JOIN edges p_src ON p_src.source_id = api_edge.source_id AND p_src.rel_type = 'part_of'
        LEFT JOIN edges p_dst ON p_dst.source_id = api_edge.target_id AND p_dst.rel_type = 'part_of'
        WHERE api_edge.rel_type = 'consumes_api'
          AND p_src.target_id LIKE 'CNT-%'
          AND COALESCE(p_dst.target_id, api_edge.target_id) LIKE 'CNT-%'
          AND p_src.target_id != COALESCE(p_dst.target_id, api_edge.target_id);
        """
    ).fetchall():
        upsert_edge(conn, src_cnt, dst_cnt, "depends_on", "ast_import", api_ev or "")

    _derive_http_request_edges(conn, resolver, repo_root=eff_root)
