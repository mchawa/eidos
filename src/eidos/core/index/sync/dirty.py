"""Dirty detection, ownership reconciliation, sibling test-dir discovery, and Composer manifest digests (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.index.ast.iac import _EXCLUDED_CONFIG_FILENAMES as _EXCLUDED_FILENAMES
from eidos.core.index.ast.iac import YAML_CONFIG_EXTS
from eidos.core.index.graph.storage import (
    _advisory_db_lock,
    _immediate_write_transaction,
    _resolve_conn_db_path,
    json_dumps,
)
from eidos.core.index.sync.cochange import _get_index_cochange_git_source, is_cochange_dirty
from eidos.core.index.sync.code_graph import (
    _BINARY_OR_ARCHIVE_EXTS,
    _CODE_EXTS,
    _check_polyglot_manifests_dirty,
    _CodeOwnershipResolver,
    _extract_explicit_dot_dirs,
    _is_structural_config_eligible,
    _normalize_rel_path,
    index_source_file,
    store_code_symbols,
)
from eidos.core.index.sync.code_graph import (
    _check_php_composer_dirty as _check_php_composer_dirty,
)
from eidos.core.index.sync.code_graph import (
    _compute_php_composer_manifests_sha256 as _compute_php_composer_manifests_sha256,
)
from eidos.core.index.sync.spec_edges import (
    _declared_invariant_test_binding_files as _declared_invariant_test_binding_files,
)
from eidos.core.index.sync.spec_edges import (
    _delete_test_binding_artifacts as _delete_test_binding_artifacts,
)
from eidos.core.index.sync.spec_edges import (
    _is_absolute_or_drive_path,
    _is_under_nested_prefixes,
    _iter_contained_eidos_spec_entries,
    _nested_prefixes_from_dir_strs,
    _read_file_stat_bytes,
    _resolve_contained_code_file,
    _resolve_test_include_target,
    delete_spec_fts_rows,
    index_test_bindings,
)
from eidos.core.workspace.config import (
    EidosConfig,
    _is_symlink_or_junction,
    _is_symlink_or_junction_entry,
    find_config_file,
    load_repo_config_with_errors,
)
from eidos.core.workspace.project import (
    _PLACEHOLDER_PATHS,
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    _is_test_dir_segment,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
    expand_brace_globs,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    match_path_pattern,
)
from eidos.core.workspace.project_paths import _iter_root_glob_files

_GOVERNED_TEXT_EXTS = _CODE_EXTS | frozenset({".md", ".toml", ".json", ".yaml", ".yml", ".tf", ".tofu", ".hcl"})


_json_dumps = json_dumps


def _compute_repo_config_sha256(eidos_dir: Path, repo_root: Path) -> str:
    """Return SHA-256 hex digest of optional <eidos_dir>/eidos.yaml, or empty string when absent."""
    cfg_path = find_config_file(eidos_dir=eidos_dir, repo_root=repo_root)
    if cfg_path is None:
        return ""
    try:
        return hashlib.sha256(cfg_path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _evict_spec_entity_cascade(
    conn: sqlite3.Connection,
    doc_id: str,
    rel_path: str,
    *,
    evict_code_and_edges: bool = False,
) -> bool:
    """Evict a spec entity and its file-scoped child invariants (returning True when ``rel_path`` was sole owner)."""
    other_owner = (
        conn.execute(
            "SELECT 1 FROM entities WHERE id = ? AND file_path != ?;",
            (doc_id, rel_path),
        ).fetchone()
        if doc_id
        else True
    )
    if other_owner is None:
        delete_spec_fts_rows(conn, doc_id, rel_path)
        if evict_code_and_edges:
            conn.execute(
                "DELETE FROM edges WHERE source_id = ? OR target_id = ? "
                "OR source_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
                "OR (target_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
                "    AND source_id IN (SELECT id FROM entities));",
                (doc_id, doc_id, rel_path, rel_path),
            )
            # Clear cached code/source ownership attribution on files whose code_symbols /
            # symbol_references are evicted so reconcile_code_ownership deterministically re-indexes
            # them even when a renamed or surviving-duplicate spec reclaims the same entity_id.
            conn.execute(
                """
                UPDATE indexed_files
                SET doc_id = ''
                WHERE doc_type = 'code/source'
                  AND (
                      doc_id = ?
                      OR rel_path IN (SELECT DISTINCT file_path FROM code_symbols WHERE entity_id = ? AND is_test = 0)
                      OR rel_path IN (SELECT DISTINCT source_file FROM symbol_references WHERE entity_id = ? AND is_test = 0)
                  );
                """,
                (doc_id, doc_id, doc_id),
            )
            conn.execute("DELETE FROM code_symbols WHERE entity_id = ?;", (doc_id,))
            conn.execute("DELETE FROM symbol_references WHERE entity_id = ?;", (doc_id,))
        conn.execute(
            "DELETE FROM symbol_mappings WHERE entity_id = ? OR entity_id IN "
            "(SELECT id FROM entities WHERE file_path = ? AND type = 'invariant');",
            (doc_id, rel_path),
        )
        conn.execute(
            "DELETE FROM entities WHERE id = ? OR (file_path = ? AND type = 'invariant');",
            (doc_id, rel_path),
        )
        conn.execute("DELETE FROM memory_freshness_cache WHERE memory_id = ?;", (doc_id,))
        return True

    conn.execute(
        "DELETE FROM specs_fts WHERE entity_id IN (SELECT id FROM entities WHERE file_path = ?);",
        (rel_path,),
    )
    conn.execute(
        "DELETE FROM edges WHERE source_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
        "OR (target_id IN (SELECT id FROM entities WHERE file_path = ? AND type = 'invariant') "
        "    AND source_id IN (SELECT id FROM entities));",
        (rel_path, rel_path),
    )
    conn.execute(
        "DELETE FROM symbol_mappings WHERE entity_id IN "
        "(SELECT id FROM entities WHERE file_path = ? AND type = 'invariant');",
        (rel_path,),
    )
    conn.execute("DELETE FROM entities WHERE file_path = ?;", (rel_path,))
    return False


def _glob_static_prefix(pat: str, magic: str = "*?[") -> str:
    """Return the static POSIX directory prefix of ``pat`` before the first segment containing any char in ``magic``."""
    parts: list[str] = []
    for part in pat.split("/"):
        if any(ch in part for ch in magic):
            break
        if part:
            parts.append(part)
    return "/".join(parts)


def _extract_test_include_targets(
    root: Path,
    patterns: tuple[str, ...],
    nested_dir_strs: set[str],
    ws_exclude: tuple[str, ...],
    *,
    nested_prefixes: tuple[str, ...] | None = None,
) -> tuple[list[str], list[str]]:
    """Resolve root directories and files referenced by workspace.tests.include globs (including braces & leading wildcards)."""
    dirs: list[str] = []
    seen_dirs: set[str] = set()
    files: list[str] = []
    seen_files: set[str] = set()
    leading_wildcard_pats: list[str] = []
    root_res = root.resolve()
    root_str = str(root_res)
    eff_nested_prefixes = (
        nested_prefixes if nested_prefixes is not None else _nested_prefixes_from_dir_strs(nested_dir_strs, root_res)
    )

    def _record_target(res_full: str, is_dir: bool) -> None:
        if is_dir:
            if res_full not in seen_dirs:
                seen_dirs.add(res_full)
                dirs.append(res_full)
        elif res_full not in seen_files:
            seen_files.add(res_full)
            files.append(res_full)

    for raw_pat in patterns:
        for expanded in expand_brace_globs(raw_pat):
            raw_norm = expanded.strip().replace("\\", "/")
            has_trailing_slash = raw_norm.endswith("/")
            while raw_norm.startswith("./"):
                raw_norm = raw_norm[2:]
            pat = raw_norm.strip("/")
            if not pat or any(seg == ".." for seg in pat.split("/")):
                continue
            has_star_q = any(ch in pat for ch in "*?")
            has_bracket = "[" in pat
            if not has_star_q and has_bracket:
                lit_full = os.path.normpath(os.path.join(root_str, pat))
                if os.path.lexists(lit_full):
                    target = _resolve_test_include_target(
                        pat, root_res, nested_dir_strs, eff_nested_prefixes, ws_exclude, allow_file=True
                    )
                    if target is not None:
                        _record_target(*target)
                    continue
            if has_star_q or has_bracket:
                if has_star_q and has_bracket:
                    lit_prefix = _glob_static_prefix(pat, "*?")
                    if lit_prefix and "[" in lit_prefix and os.path.lexists(os.path.join(root_str, lit_prefix)):
                        target = _resolve_test_include_target(
                            lit_prefix, root_res, nested_dir_strs, eff_nested_prefixes, ws_exclude, allow_file=False
                        )
                        if target is not None:
                            _record_target(*target)
                        continue
                prefix = _glob_static_prefix(pat)
                if not prefix:
                    leading_wildcard_pats.append(f"{pat}/" if has_trailing_slash else pat)
                    continue
                target = _resolve_test_include_target(
                    prefix, root_res, nested_dir_strs, eff_nested_prefixes, ws_exclude, allow_file=False
                )
                if target is not None:
                    _record_target(*target)
            else:
                target = _resolve_test_include_target(
                    pat, root_res, nested_dir_strs, eff_nested_prefixes, ws_exclude, allow_file=True
                )
                if target is not None:
                    _record_target(*target)

    if leading_wildcard_pats and root_res.is_dir():
        for dirpath, dirnames, filenames in os.walk(root_str):
            next_dirs: list[str] = []
            for d in dirnames:
                if d in STANDARD_EXCLUDED_DIRS or d.startswith("."):
                    continue
                child_str = os.path.normpath(os.path.join(dirpath, d))
                child_p = Path(child_str)
                if _is_symlink_or_junction(child_p) or child_str in nested_dir_strs or is_dotnet_bin_dir(child_p):
                    continue
                rel_d = os.path.relpath(child_str, root_str).replace("\\", "/")
                if _is_under_nested_prefixes(rel_d, eff_nested_prefixes):
                    continue
                if ws_exclude and _is_dir_excluded_by_patterns(rel_d, ws_exclude):
                    continue
                next_dirs.append(d)
            dirnames[:] = next_dirs
            for fn in filenames:
                if Path(fn).suffix.lower() not in _CODE_EXTS:
                    continue
                full_f = os.path.normpath(os.path.join(dirpath, fn))
                if full_f in seen_files:
                    continue
                p_full = Path(full_f)
                if p_full.is_symlink():
                    continue
                resolved_full = _safe_resolve_or_none(p_full)
                if resolved_full is None or not resolved_full.is_relative_to(root_res):
                    continue
                rel_f = os.path.relpath(full_f, root_str).replace("\\", "/")
                if _is_under_nested_prefixes(rel_f, eff_nested_prefixes):
                    continue
                if ws_exclude and is_excluded_by_config(rel_f, ws_exclude):
                    continue
                if is_excluded_by_config(rel_f, leading_wildcard_pats):
                    seen_files.add(full_f)
                    files.append(full_f)

    return dirs, files


def _is_governed_source_file(path_str: str, *, allow_dotfile: bool = False) -> bool:
    """Return True if ``path_str`` has a governed source/text extension and is not a lockfile or archive."""
    slash = path_str.rfind("/")
    if "\\" in path_str:
        slash = max(slash, path_str.rfind("\\"))
    base = path_str[slash + 1 :] if slash >= 0 else path_str
    if not base or (base[0] == "." and not allow_dotfile) or base.lower() in _EXCLUDED_FILENAMES:
        return False
    check_base = base[1:] if base[0] == "." else base
    dot = check_base.rfind(".")
    if dot <= 0:
        return False
    ext = check_base[dot:].lower()
    if ext not in _GOVERNED_TEXT_EXTS:
        return False
    if check_base.find(".") == dot:
        return True
    parts = check_base.lower().split(".")[1:-1]
    return not any(f".{p}" in _BINARY_OR_ARCHIVE_EXTS for p in parts)


@dataclass
class IndexSyncStats:
    """Statistics from an incremental index sync pass."""

    total_specs_scanned: int = 0
    indexed_new: int = 0
    updated_modified: int = 0
    pruned_deleted: int = 0
    duration_ms: float = 0.0
    was_clean: bool = True
    duplicate_id_collisions: list[str] = field(default_factory=list)


def reconcile_code_ownership(
    index: Any,
    conn: sqlite3.Connection,
    ast_idx: Any,
    resolver: _CodeOwnershipResolver,
    processed: set[str],
    *,
    repo_config: EidosConfig | None = None,
) -> set[str]:
    """Recursively index every container package directory and re-attribute files whose owners changed.

    Returns the set of entity IDs whose code-symbol ownership changed during reconciliation.
    """
    changed_owner_ids: set[str] = set()

    def _record_owner(eid: Any) -> None:
        s = str(eid or "").strip()
        if s and s not in ("source", "tests"):
            changed_owner_ids.add(s)

    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)[0]
    )
    root_res = index.root.resolve()
    ws_exclude = cfg.workspace.exclude
    structural_globs = cfg.drift.structural_globs
    nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
    nested_prefixes = discover_nested_subproject_prefixes(index.root, repo_config=cfg)
    candidates: dict[str, Path] = {}
    pkg_dirs = resolver.package_dirs()
    allowed_dot_dirs = _extract_explicit_dot_dirs((*pkg_dirs, *resolver.declared_files(), *structural_globs))
    extra_scan_dirs: set[str] = set(pkg_dirs)
    extra_declared_files: set[str] = set()
    root_globs: set[str] = set(resolver.root_globs())
    for raw_sg in structural_globs:
        for exp_sg in expand_brace_globs(raw_sg.replace("\\", "/")):
            clean_sg = _normalize_rel_path(exp_sg)
            if not clean_sg or _is_absolute_or_drive_path(clean_sg):
                continue
            if any(ch in clean_sg for ch in "*?["):
                lit = _glob_static_prefix(clean_sg)
                if lit:
                    extra_scan_dirs.add(lit)
                else:
                    root_globs.add(clean_sg)
            else:
                extra_declared_files.add(clean_sg)
    for pkg in sorted(extra_scan_dirs):
        if _is_absolute_or_drive_path(pkg) or pkg.upper() in _PLACEHOLDER_PATHS:
            continue
        abs_pkg = _safe_resolve_or_none(root_res / pkg)
        if abs_pkg is None or not abs_pkg.is_relative_to(root_res) or abs_pkg == root_res:
            continue
        rel_pkg = abs_pkg.relative_to(root_res).as_posix()
        if not _safe_is_dir(abs_pkg) or abs_pkg in nested_roots or _is_under_nested_prefixes(rel_pkg, nested_prefixes):
            continue
        if ws_exclude and _is_dir_excluded_by_patterns(rel_pkg, ws_exclude):
            continue
        for dirpath, dirnames, filenames in os.walk(str(abs_pkg)):
            next_dirs: list[str] = []
            for d in sorted(dirnames):
                child = Path(dirpath) / d
                if (
                    d in STANDARD_EXCLUDED_DIRS
                    or (d.startswith(".") and d not in allowed_dot_dirs)
                    or _is_symlink_or_junction(child)
                    or (res_child := _safe_resolve_or_none(child)) is None
                    or res_child in nested_roots
                    or is_dotnet_bin_dir(child)
                ):
                    continue
                if ws_exclude:
                    try:
                        rel_dir = child.relative_to(root_res).as_posix()
                    except ValueError:
                        rel_dir = d
                    if _is_dir_excluded_by_patterns(rel_dir, ws_exclude):
                        continue
                next_dirs.append(d)
            dirnames[:] = next_dirs
            in_allowed_dot = bool(allowed_dot_dirs) and any(seg in allowed_dot_dirs for seg in Path(dirpath).parts)
            for fn in sorted(filenames):
                p_file = Path(dirpath) / fn
                if not _is_governed_source_file(fn, allow_dotfile=in_allowed_dot):
                    continue
                if (
                    _resolve_contained_code_file(
                        p_file, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
                    )
                    is None
                ):
                    continue
                with contextlib.suppress(ValueError):
                    candidates.setdefault(p_file.relative_to(root_res).as_posix(), p_file)

    if root_globs:
        eidos_res = _safe_resolve_or_none(index.eidos_dir)
        for rel_rg, p_rg in _iter_root_glob_files(
            root_res,
            root_globs,
            eidos_res=eidos_res,
            nested_roots=nested_roots,
            nested_prefixes=nested_prefixes,
            ws_exclude=ws_exclude,
            allowed_dot_dirs=allowed_dot_dirs,
        ):
            if _is_governed_source_file(p_rg.name, allow_dotfile=True) and (
                _resolve_contained_code_file(p_rg, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes)
                is not None
            ):
                candidates.setdefault(rel_rg, p_rg)

    manifest = {
        r["rel_path"]: r["doc_id"]
        for r in conn.execute("SELECT rel_path, doc_id FROM indexed_files WHERE doc_type = 'code/source';")
    }
    spec_files = {
        _normalize_rel_path(exp_s)
        for r in conn.execute("SELECT DISTINCT symbol FROM symbol_mappings WHERE kind = 'specification_file';")
        if r[0]
        for exp_s in expand_brace_globs(str(r[0]))
        if not any(ch in exp_s for ch in "*?")
    }
    declared_and_spec = resolver.declared_files() | spec_files | extra_declared_files
    for rel_code in sorted(set(manifest) | declared_and_spec):
        if not rel_code or rel_code.upper() in _PLACEHOLDER_PATHS or _is_absolute_or_drive_path(rel_code):
            continue
        if (
            rel_code in manifest
            and rel_code not in candidates
            and rel_code not in declared_and_spec
            and not rel_code.startswith("src/")
            and not resolver.owners(rel_code)
        ):
            _record_owner(manifest[rel_code])
            store_code_symbols(conn, rel_code, [], [])
            conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (rel_code,))
            conn.execute(
                "DELETE FROM symbol_mappings WHERE symbol = ? AND kind IN ('source_path', 'inferred_path');",
                (rel_code,),
            )
            conn.execute("DELETE FROM indexed_files WHERE rel_path = ?;", (rel_code,))
            continue
        p_known = root_res / rel_code
        resolved_known = _resolve_contained_code_file(
            p_known, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
        )
        if resolved_known is None:
            continue
        abs_known, norm_rel = resolved_known
        if p_known.is_symlink() and ".." not in Path(rel_code).parts:
            cand_rel, cand_path = _normalize_rel_path(rel_code), p_known
        else:
            cand_rel, cand_path = norm_rel, abs_known
        if cand_rel not in candidates and _is_governed_source_file(
            cand_path.name, allow_dotfile=(rel_code in declared_and_spec or bool(structural_globs))
        ):
            candidates[cand_rel] = cand_path

    # Bidirectional reclassification: demote code/test rows back to code/source when workspace.tests config excludes them,
    # while preserving files explicitly targeted by active spec invariant test_binding declarations.
    explicit_test_bindings = _declared_invariant_test_binding_files(
        conn, index.root, eidos_dir=index.eidos_dir, repo_config=cfg, nested_prefixes=nested_prefixes
    )
    existing_tests = [
        r["rel_path"]
        for r in conn.execute("SELECT rel_path FROM indexed_files WHERE doc_type = 'code/test';").fetchall()
    ]
    existing_tests_set = set(existing_tests)
    for rel_test in existing_tests:
        if rel_test in processed:
            continue
        if nested_prefixes and rel_test.startswith(nested_prefixes):
            continue
        if ws_exclude and is_excluded_by_config(rel_test, ws_exclude):
            continue
        is_explicit_tb = rel_test in explicit_test_bindings and not (
            cfg.workspace.tests.exclude and is_excluded_by_config(rel_test, cfg.workspace.tests.exclude)
        )
        if not is_explicit_tb and not is_polyglot_test_file(
            rel_test,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=pkg_dirs,
            repo_config=cfg,
        ):
            store_code_symbols(conn, rel_test, [], [])
            _delete_test_binding_artifacts(conn, rel_test)
            abs_test = _safe_resolve_or_none(root_res / rel_test) if not _is_absolute_or_drive_path(rel_test) else None
            if (
                abs_test is not None
                and abs_test.is_relative_to(root_res)
                and _safe_is_file(abs_test)
                and _is_governed_source_file(abs_test.name)
                and (rel_test in candidates or bool(resolver.owners(rel_test)))
                and (loaded_demote := _read_file_stat_bytes(abs_test)) is not None
            ):
                stat, raw_bytes = loaded_demote
                index_source_file(
                    conn,
                    ast_idx,
                    abs_test,
                    rel_test,
                    stat.st_mtime,
                    hashlib.sha256(raw_bytes).hexdigest(),
                    resolver,
                    raw_bytes=raw_bytes,
                    repo_config=cfg,
                )
                for owner_id in resolver.owners(rel_test):
                    _record_owner(owner_id)
                processed.add(rel_test)
            else:
                conn.execute("DELETE FROM indexed_files WHERE rel_path = ?;", (rel_test,))
                conn.execute("DELETE FROM file_tokens_fts WHERE rel_path = ?;", (rel_test,))

    for rel_code, p_file in sorted(candidates.items()):
        if rel_code in processed:
            continue
        is_explicit_tb = rel_code in explicit_test_bindings and not (
            cfg.workspace.tests.exclude and is_excluded_by_config(rel_code, cfg.workspace.tests.exclude)
        )
        if is_explicit_tb or is_polyglot_test_file(
            rel_code,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=pkg_dirs,
            repo_config=cfg,
        ):
            if rel_code in manifest or (is_explicit_tb and rel_code not in existing_tests_set):
                if rel_code in manifest:
                    _record_owner(manifest[rel_code])
                    for (prev_eid,) in conn.execute(
                        "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;",
                        (rel_code,),
                    ).fetchall():
                        _record_owner(prev_eid)
                    store_code_symbols(conn, rel_code, [], [])
                    conn.execute("DELETE FROM symbol_mappings WHERE symbol = ? AND kind = 'source_path';", (rel_code,))
                loaded_t = _read_file_stat_bytes(p_file)
                if loaded_t is None:
                    continue
                stat, raw_bytes = loaded_t
                t_sha = hashlib.sha256(raw_bytes).hexdigest()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO indexed_files (rel_path, mtime, sha256, doc_id, doc_type)
                    VALUES (?, ?, ?, 'tests', 'code/test');
                    """,
                    (rel_code, stat.st_mtime, t_sha),
                )
                index_test_bindings(
                    conn, ast_idx, p_file, rel_code, sha=t_sha, raw_bytes=raw_bytes, mtime_ns=stat.st_mtime_ns
                )
                processed.add(rel_code)
            continue
        owners = resolver.owners(rel_code)
        stored: set[str] | None = None
        is_yaml_cfg = os.path.splitext(rel_code)[1].lower() in YAML_CONFIG_EXTS
        cfg_eligible = _is_structural_config_eligible(rel_code, resolver, repo_config=cfg)
        if rel_code in manifest and manifest[rel_code] == (owners[0] if owners else "source"):
            stored = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;", (rel_code,)
                )
            }
            if (stored == set(owners) and not (is_yaml_cfg and stored and not cfg_eligible)) or (
                not stored and not (owners and cfg_eligible)
            ):
                continue
        if stored is None:
            stored = {
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT entity_id FROM code_symbols WHERE file_path = ? AND is_test = 0;", (rel_code,)
                )
            }
        if rel_code in manifest:
            _record_owner(manifest[rel_code])
        for prev_eid in stored:
            _record_owner(prev_eid)
        for new_eid in owners:
            _record_owner(new_eid)
        loaded_s = _read_file_stat_bytes(p_file)
        if loaded_s is None:
            continue
        stat, raw_bytes = loaded_s
        index_source_file(
            conn,
            ast_idx,
            p_file,
            rel_code,
            stat.st_mtime,
            hashlib.sha256(raw_bytes).hexdigest(),
            resolver,
            raw_bytes=raw_bytes,
            repo_config=cfg,
        )
    return changed_owner_ids


def _discover_sibling_test_dirs(
    root: Path,
    candidate_dirs: list[Path],
    nested_dir_strs: set[str],
    *,
    ws_exclude: tuple[str, ...] = (),
) -> list[str]:
    """Discover root and sibling test directories (e.g. ``*.Tests``, ``*.UnitTests``) near tracked package roots."""
    resolved_root = root.resolve()
    parent_dirs: list[Path] = [resolved_root]
    seen_parents: set[Path] = {resolved_root}
    for cand in candidate_dirs:
        parent = cand.resolve().parent
        if parent not in seen_parents and (parent == resolved_root or parent.is_relative_to(resolved_root)):
            seen_parents.add(parent)
            parent_dirs.append(parent)

    discovered: list[str] = []
    seen_dirs: set[str] = set()
    for pdir in parent_dirs:
        if not pdir.is_dir():
            continue
        with contextlib.suppress(OSError), os.scandir(pdir) as it:
            for entry in it:
                if entry.name.startswith(".") or entry.name in STANDARD_EXCLUDED_DIRS:
                    continue
                try:
                    if _is_symlink_or_junction_entry(entry) or not entry.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                norm_dir = os.path.normpath(entry.path)
                if norm_dir in nested_dir_strs or norm_dir in seen_dirs:
                    continue
                if ws_exclude:
                    try:
                        rel_entry = Path(norm_dir).resolve().relative_to(resolved_root).as_posix()
                    except ValueError:
                        rel_entry = entry.name
                    if _is_dir_excluded_by_patterns(rel_entry, ws_exclude):
                        continue
                if _is_test_dir_segment(entry.name, allow_root_names=True):
                    seen_dirs.add(norm_dir)
                    discovered.append(norm_dir)
    return discovered


def check_index_dirty(index: Any) -> tuple[bool, list[Path], list[Path]]:
    """Perform sub-5ms dirty checking comparing filesystem mtime with indexed state."""
    conn = index._get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT rel_path, mtime, sha256, doc_type FROM indexed_files;")
    db_files: dict[str, tuple[float, str]] = {}
    db_doc_types: dict[str, str] = {}
    for row in cursor.fetchall():
        rp = row["rel_path"]
        db_files[rp] = (row["mtime"], row["sha256"])
        db_doc_types[rp] = str(row["doc_type"] or "")

    disk_files: set[str] = set()
    to_update: list[Path] = []
    mtime_refreshes: list[tuple[float, str]] = []

    if not index.eidos_dir.exists():
        deleted = [Path(rel) for rel in db_files]
        return len(deleted) > 0, [], deleted

    cfg, _ = load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)
    ws_exclude = cfg.workspace.exclude

    root_res = index.root.resolve()
    root_str = str(root_res)
    root_prefix = root_str if root_str.endswith(("/", "\\")) else root_str + os.sep
    root_prefix_cmp = os.path.normcase(root_prefix)
    root_len = len(root_prefix)
    nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
    nested_dir_strs = {os.path.normpath(str(nr)) for nr in nested_roots}
    nested_prefixes = _nested_prefixes_from_dir_strs(nested_dir_strs, root_res)

    def _rel_path(full_str: str) -> str:
        if os.path.normcase(full_str).startswith(root_prefix_cmp):
            return full_str[root_len:].replace("\\", "/")
        try:
            return os.path.relpath(full_str, root_str).replace("\\", "/")
        except ValueError:
            return full_str.replace("\\", "/")

    def _check_file_str(full_str: str, rel_key: str, st_mtime: float, *, is_symlink: bool = False) -> None:
        cached = db_files.get(rel_key)
        if not cached:
            to_update.append(Path(full_str))
        elif is_symlink or abs(st_mtime - cached[0]) > 1e-7:
            try:
                with open(full_str, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
            except OSError:
                return
            if digest != cached[1]:
                to_update.append(Path(full_str))
            elif abs(st_mtime - cached[0]) > 1e-7:
                mtime_refreshes.append((st_mtime, rel_key))
                db_files[rel_key] = (st_mtime, cached[1])

    # 1. Living specifications in eidos/ (.md)
    spec_disk_files: set[str] = set()
    for full_path, st_mtime in _iter_contained_eidos_spec_entries(index.eidos_dir, root_res):
        rel_p = _rel_path(full_path)
        disk_files.add(rel_p)
        spec_disk_files.add(rel_p)
        _check_file_str(full_path, rel_p, st_mtime, is_symlink=os.path.islink(full_path))

    # 2. Tracked code, test, and governed text files
    excluded_dirs = STANDARD_EXCLUDED_DIRS
    tracked_code_dirs: set[str] = set()
    test_only_dirs: set[str] = set()
    explicit_code_files: list[str] = []

    for std_dir, is_test_dir in (("src", False), ("tests", True), ("test", True)):
        res_std = _safe_resolve_or_none(root_res / std_dir)
        if (
            res_std is None
            or res_std == root_res
            or not os.path.normcase(str(res_std)).startswith(root_prefix_cmp)
            or not _safe_is_dir(res_std)
        ):
            continue
        cand = os.path.normpath(str(res_std))
        rel_std = _rel_path(cand)
        if cand in nested_dir_strs or (
            ws_exclude
            and (_is_dir_excluded_by_patterns(std_dir, ws_exclude) or _is_dir_excluded_by_patterns(rel_std, ws_exclude))
        ):
            continue
        (test_only_dirs if is_test_dir else tracked_code_dirs).add(cand)

    inc_dirs, inc_files = _extract_test_include_targets(
        index.root,
        cfg.workspace.tests.include,
        nested_dir_strs,
        ws_exclude,
        nested_prefixes=nested_prefixes,
    )
    for inc_dir in inc_dirs:
        test_only_dirs.add(inc_dir)

    source_mapping_paths: set[str] = set()
    test_binding_paths: set[str] = set()
    cursor.execute(
        "SELECT DISTINCT symbol, kind FROM symbol_mappings WHERE kind IN ('package_path', 'source_path', 'owned_path', 'test_binding', 'specification_file');"
    )
    for sym_val, sm_kind in cursor.fetchall():
        cleaned_sym = str(sym_val or "").strip()
        if not cleaned_sym or cleaned_sym.upper() in _PLACEHOLDER_PATHS or _is_absolute_or_drive_path(cleaned_sym):
            continue
        if sm_kind == "test_binding":
            test_binding_paths.add(cleaned_sym)
        else:
            source_mapping_paths.add(cleaned_sym)
    for raw_sg in cfg.drift.structural_globs:
        cleaned_sg = str(raw_sg or "").strip()
        if cleaned_sg and not _is_absolute_or_drive_path(cleaned_sg):
            source_mapping_paths.add(cleaned_sg)
    allowed_dot_dirs = _extract_explicit_dot_dirs(source_mapping_paths)

    root_glob_patterns: list[str] = []
    for raw_pp in sorted(source_mapping_paths):
        for exp_pp in expand_brace_globs(raw_pp.replace("\\", "/")):
            pp = _normalize_rel_path(exp_pp)
            if not pp or pp.upper() in _PLACEHOLDER_PATHS or _is_absolute_or_drive_path(pp):
                continue
            if any(ch in pp for ch in "*?["):
                candidates_pp: list[str] = []
                if not any(ch in pp for ch in "*?"):
                    lit_full = os.path.normpath(os.path.join(root_str, pp))
                    if not any(seg == ".." for seg in pp.split("/")) and os.path.exists(lit_full):
                        candidates_pp.append(pp)
                else:
                    lit_pp = _glob_static_prefix(pp, "*?")
                    if (
                        lit_pp
                        and "[" in lit_pp
                        and not any(seg == ".." for seg in lit_pp.split("/"))
                        and os.path.isdir(os.path.normpath(os.path.join(root_str, lit_pp)))
                    ):
                        candidates_pp.append(lit_pp)
                if not candidates_pp:
                    pref = _glob_static_prefix(pp)
                    if pref:
                        candidates_pp.append(pref)
                    else:
                        root_glob_patterns.append(pp)
            else:
                candidates_pp = [pp]
            for cand_pp in candidates_pp:
                if _is_absolute_or_drive_path(cand_pp):
                    continue
                if ".." not in cand_pp.replace("\\", "/").split("/"):
                    cand_full = os.path.normpath(os.path.join(root_str, cand_pp))
                    if (
                        not os.path.islink(cand_full)
                        and os.path.isfile(cand_full)
                        and os.path.normcase(cand_full).startswith(root_prefix_cmp)
                    ):
                        explicit_code_files.append(cand_full)
                        continue
                cand_path = root_res / cand_pp
                resolved_cand = _safe_resolve_or_none(cand_path)
                if (
                    resolved_cand is None
                    or not os.path.normcase(str(resolved_cand)).startswith(root_prefix_cmp)
                    or resolved_cand == root_res
                ):
                    continue
                full_pp = os.path.normpath(str(resolved_cand))
                if full_pp in nested_dir_strs:
                    continue
                rel_cand = _rel_path(full_pp)
                if nested_prefixes and (
                    rel_cand.startswith(nested_prefixes) or f"{rel_cand}/".startswith(nested_prefixes)
                ):
                    continue
                if os.path.isdir(full_pp):
                    if ws_exclude and _is_dir_excluded_by_patterns(rel_cand, ws_exclude):
                        continue
                    tracked_code_dirs.add(full_pp)
                else:
                    use_sym = cand_path.is_symlink() and ".." not in Path(cand_pp).parts
                    explicit_code_files.append(os.path.normpath(str(cand_path)) if use_sym else full_pp)

    for sibling_test_dir in _discover_sibling_test_dirs(
        index.root,
        [Path(d) for d in sorted(tracked_code_dirs)],
        nested_dir_strs,
        ws_exclude=ws_exclude,
    ):
        test_only_dirs.add(sibling_test_dir)

    def _dir_prefix(p_str: str) -> str:
        return p_str if p_str.endswith(("/", "\\")) else p_str + os.sep

    def _dedupe_dirs(dirs: set[str], *, skip_under: tuple[str, ...] | list[str] = ()) -> list[str]:
        out: list[str] = []
        for d in sorted(dirs, key=os.path.normcase):
            d_cmp = os.path.normcase(d)
            if any(d_cmp == (p := os.path.normcase(par)) or d_cmp.startswith(_dir_prefix(p)) for par in skip_under):
                continue
            if not any(d_cmp == (p := os.path.normcase(par)) or d_cmp.startswith(_dir_prefix(p)) for par in out):
                out.append(d)
        return out

    # Deduplicate child directories whose parent directory is already in tracked_code_dirs
    top_code_dirs = _dedupe_dirs(tracked_code_dirs)
    rel_pkg_dirs = {_rel_path(d) for d in tracked_code_dirs if _rel_path(d) not in ("", ".")}
    top_code_prefixes = tuple(
        (pref, os.path.normcase(pref)) for d in top_code_dirs if os.path.isdir(d) for pref in (_dir_prefix(d),)
    )

    def _is_test_rel(rel_p: str, *, skip_fs_resolve: bool) -> bool:
        return is_polyglot_test_file(
            rel_p,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=rel_pkg_dirs,
            repo_config=cfg,
            _resolved_root=root_res,
            _skip_fs_resolve=skip_fs_resolve,
        )

    def _is_covered_by_top_code_dirs(abs_path: str) -> bool:
        if not _is_governed_source_file(abs_path):
            return False
        abs_cmp = os.path.normcase(abs_path)
        for pref, pref_cmp in top_code_prefixes:
            if abs_cmp.startswith(pref_cmp):
                sub_parts = abs_path[len(pref) :].split(os.sep)[:-1]
                if not any(
                    part in excluded_dirs or (part.startswith(".") and part not in allowed_dot_dirs)
                    for part in sub_parts
                ):
                    return True
        return False

    def _scan_code_dir(dir_path: str, *, test_only: bool = False) -> None:
        norm_dir = os.path.normpath(dir_path)
        if norm_dir in nested_dir_strs or _is_symlink_or_junction(Path(norm_dir)):
            return
        rel_d = _rel_path(norm_dir)
        if _is_under_nested_prefixes(rel_d, nested_prefixes):
            return
        if ws_exclude and rel_d and rel_d != "." and _is_dir_excluded_by_patterns(rel_d, ws_exclude):
            return
        in_allowed_dot = bool(allowed_dot_dirs) and any(seg in allowed_dot_dirs for seg in Path(rel_d).parts)
        try:
            with os.scandir(norm_dir) as it:
                for entry in it:
                    name = entry.name
                    if name in excluded_dirs:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if (
                                (name.startswith(".") and name not in allowed_dot_dirs)
                                or _is_symlink_or_junction_entry(entry)
                                or os.path.normpath(entry.path) in nested_dir_strs
                                or is_dotnet_bin_dir(Path(entry.path))
                            ):
                                continue
                            if ws_exclude and _is_dir_excluded_by_patterns(_rel_path(entry.path), ws_exclude):
                                continue
                            _scan_code_dir(entry.path, test_only=test_only)
                            continue
                    except OSError:
                        continue
                    if not _is_governed_source_file(name, allow_dotfile=in_allowed_dot):
                        continue
                    full_file = entry.path
                    try:
                        is_sym = entry.is_symlink()
                        is_reg = False if is_sym else entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_sym:
                        if (
                            _resolve_contained_code_file(
                                Path(full_file), root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
                            )
                            is None
                        ):
                            continue
                    elif not is_reg:
                        continue
                    rel_code = _rel_path(full_file)
                    if nested_prefixes and rel_code.startswith(nested_prefixes):
                        continue
                    if ws_exclude and is_excluded_by_config(rel_code, ws_exclude):
                        continue
                    if test_only and not _is_test_rel(rel_code, skip_fs_resolve=not is_sym):
                        continue
                    if rel_code in disk_files:
                        continue
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    disk_files.add(rel_code)
                    _check_file_str(full_file, rel_code, st.st_mtime, is_symlink=is_sym)
        except OSError:
            return

    for code_dir in top_code_dirs:
        if os.path.isdir(code_dir):
            _scan_code_dir(code_dir)

    for t_dir in _dedupe_dirs(test_only_dirs, skip_under=top_code_dirs):
        if os.path.isdir(t_dir):
            _scan_code_dir(t_dir, test_only=True)

    for raw_tb in sorted(test_binding_paths):
        norm_tb = raw_tb.replace("\\", "/")
        while norm_tb.startswith("./"):
            norm_tb = norm_tb[2:]
        if norm_tb in disk_files:
            continue
        resolved_tb = _resolve_contained_code_file(
            root_res / norm_tb, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
        )
        if resolved_tb is None:
            continue
        abs_tb, rel_tb = resolved_tb
        if cfg.workspace.tests.exclude and is_excluded_by_config(rel_tb, cfg.workspace.tests.exclude):
            continue
        explicit_code_files.append(os.path.normpath(str(abs_tb)))

    for inc_f in inc_files:
        inc_rel_quick = _rel_path(os.path.normpath(inc_f))
        if inc_rel_quick in disk_files:
            continue
        resolved_inc = _resolve_contained_code_file(
            Path(inc_f), root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
        )
        if resolved_inc is None:
            continue
        res_inc, rel_inc = resolved_inc
        if is_polyglot_test_file(
            rel_inc,
            repo_root=index.root,
            eidos_dir=index.eidos_dir,
            package_paths=rel_pkg_dirs,
            repo_config=cfg,
            _resolved_root=root_res,
            _skip_fs_resolve=True,
        ):
            explicit_code_files.append(os.path.normpath(str(res_inc)))

    if root_glob_patterns:
        eidos_res = _safe_resolve_or_none(index.eidos_dir)
        for _rel_rg, p_rg in _iter_root_glob_files(
            root_res,
            root_glob_patterns,
            eidos_res=eidos_res,
            nested_roots=nested_roots,
            nested_prefixes=nested_prefixes,
            ws_exclude=ws_exclude,
            allowed_dot_dirs=allowed_dot_dirs,
        ):
            explicit_code_files.append(os.path.normpath(str(p_rg)))

    for full_pp in explicit_code_files:
        quick_rel = _rel_path(full_pp)
        if quick_rel in disk_files:
            continue
        p_full = Path(full_pp)
        resolved_f = _resolve_contained_code_file(
            p_full, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
        )
        if resolved_f is None:
            continue
        res_f, norm_rel = resolved_f
        use_sym = p_full.is_symlink() and ".." not in p_full.parts
        rel_code = quick_rel if use_sym else norm_rel
        if rel_code in disk_files:
            continue
        norm_full = os.path.normpath(full_pp if use_sym else str(res_f))
        if (
            not _is_covered_by_top_code_dirs(norm_full)
            and _is_governed_source_file(norm_full, allow_dotfile=True)
            and os.path.isfile(norm_full)
        ):
            try:
                stat = os.stat(norm_full)
            except OSError:
                continue
            disk_files.add(rel_code)
            _check_file_str(norm_full, rel_code, stat.st_mtime, is_symlink=use_sym)

    for rel_tracked in db_files:
        if nested_prefixes and rel_tracked.startswith(nested_prefixes):
            continue
        if db_doc_types.get(rel_tracked) in ("code/source", "code/test") and rel_tracked not in disk_files:
            if _is_absolute_or_drive_path(rel_tracked) or rel_tracked.upper() in _PLACEHOLDER_PATHS:
                continue
            if ws_exclude and is_excluded_by_config(rel_tracked, ws_exclude):
                continue
            if (
                db_doc_types.get(rel_tracked) == "code/test"
                and cfg.workspace.tests.exclude
                and is_excluded_by_config(rel_tracked, cfg.workspace.tests.exclude)
            ):
                continue
            orig_tracked_p = root_res / rel_tracked
            is_tracked_sym = orig_tracked_p.is_symlink()
            # Only retain non-src db_files still matched by an active root-level glob pattern, tracked symlink,
            # or test_binding; moved/removed non-src package_path files are pruned to match sync(force=True).
            if db_doc_types.get(rel_tracked) == "code/source" and not (
                rel_tracked.startswith("src/")
                or is_tracked_sym
                or any(match_path_pattern(rel_tracked, pat) for pat in root_glob_patterns)
            ):
                continue
            if (
                _resolve_contained_code_file(
                    orig_tracked_p, root_res, ws_exclude=ws_exclude, nested_prefixes=nested_prefixes
                )
                is None
            ):
                continue
            orig_tracked = os.path.normpath(str(orig_tracked_p))
            if _is_covered_by_top_code_dirs(orig_tracked):
                continue
            if os.path.isfile(orig_tracked):
                try:
                    stat = os.stat(orig_tracked)
                except OSError:
                    continue
                disk_files.add(rel_tracked)
                _check_file_str(orig_tracked, rel_tracked, stat.st_mtime, is_symlink=is_tracked_sym)

    if mtime_refreshes:
        lock_db = _resolve_conn_db_path(conn, getattr(index, "db_path", None))
        with _advisory_db_lock(lock_db, non_blocking=True) as acquired:
            if acquired:
                with contextlib.suppress(sqlite3.OperationalError), _immediate_write_transaction(conn):
                    conn.executemany(
                        "UPDATE indexed_files SET mtime = ? WHERE rel_path = ?;",
                        mtime_refreshes,
                    )

    to_update.sort()
    deleted = sorted(Path(rel) for rel in db_files.keys() - disk_files)
    needs_test_imports = False
    needs_ast_fts_enrichment = False
    needs_ast_constants_backfill = False
    if not to_update and not deleted and db_files:
        ti_row = cursor.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
        if ti_row is None or ti_row[0] != "1":
            has_tests = cursor.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/test' LIMIT 1;").fetchone()
            needs_test_imports = has_tests is not None
        fts_row = cursor.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
        if fts_row is None or fts_row[0] != "1":
            has_code = cursor.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;").fetchone()
            needs_ast_fts_enrichment = has_code is not None
        const_row = cursor.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
        iac_row = cursor.execute("SELECT value FROM metadata WHERE key = 'ast_iac_config_indexed';").fetchone()
        if iac_row is None or iac_row[0] != "1":
            needs_ast_constants_backfill = True
        elif const_row is None or const_row[0] != "1":
            has_code_c = cursor.execute(
                "SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;"
            ).fetchone()
            needs_ast_constants_backfill = has_code_c is not None

    current_cfg_sha = _compute_repo_config_sha256(index.eidos_dir, index.root)
    cfg_meta_row = cursor.execute("SELECT value FROM metadata WHERE key = 'repo_config_sha256';").fetchone()
    stored_cfg_sha = str(cfg_meta_row[0]) if cfg_meta_row is not None else None
    config_changed = (stored_cfg_sha is None and current_cfg_sha != "") or (
        stored_cfg_sha is not None and stored_cfg_sha != current_cfg_sha
    )
    composer_changed, _ = _check_php_composer_dirty(
        conn,
        index.root,
        ws_exclude,
        php_rel_paths=(p for p in disk_files if p.lower().endswith(".php")),
        nested_dir_strs=nested_dir_strs,
    )
    manifests_changed, _ = _check_polyglot_manifests_dirty(
        conn,
        root_res,
        ws_exclude,
        source_rel_paths=(p for p in disk_files if p not in spec_disk_files),
        nested_dir_strs=nested_dir_strs,
    )
    cc_cfg = cfg.context.cochange
    cc_git_root, cc_head_ref = _get_index_cochange_git_source(index)
    cochange_dirty = is_cochange_dirty(
        conn,
        index.root,
        enabled=cc_cfg.enabled,
        window_commits=cc_cfg.window_commits,
        max_files_per_commit=cc_cfg.max_files_per_commit,
        half_life_days=cc_cfg.half_life_days,
        git_repo_root=cc_git_root,
        head_ref=cc_head_ref,
    )
    is_dirty = (
        len(to_update) > 0
        or len(deleted) > 0
        or needs_test_imports
        or needs_ast_fts_enrichment
        or needs_ast_constants_backfill
        or config_changed
        or composer_changed
        or manifests_changed
        or cochange_dirty
    )
    return is_dirty, to_update, deleted
