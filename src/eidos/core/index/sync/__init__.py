"""Incremental sync engine and serialized WAL synchronization coordinator."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from eidos.core.index.ast.indexer import get_ast_indexer as get_ast_indexer
from eidos.core.index.graph.storage import (
    _advisory_db_lock,
    _immediate_write_transaction,
    _resolve_conn_db_path,
    json_dumps,
)
from eidos.core.index.graph.storage import (
    build_spec_path_resolver as build_spec_path_resolver,
)
from eidos.core.index.sync.cochange import (
    _bind_index_cochange_git_source,
    _get_index_cochange_git_source,
    is_cochange_dirty,
    sync_git_cochange,
)
from eidos.core.index.sync.code_graph import (
    _CODE_EXTS as _CODE_EXTS,
)
from eidos.core.index.sync.code_graph import (
    _FILE_TOKEN_RE as _FILE_TOKEN_RE,
)
from eidos.core.index.sync.code_graph import (
    _SOURCE_AST_MEM_CACHE as _SOURCE_AST_MEM_CACHE,
)
from eidos.core.index.sync.code_graph import (
    _TEST_BINDING_MEM_CACHE as _TEST_BINDING_MEM_CACHE,
)
from eidos.core.index.sync.code_graph import (
    _check_polyglot_manifests_dirty,
)
from eidos.core.index.sync.code_graph import (
    index_source_file as index_source_file,
)
from eidos.core.index.sync.code_graph import (
    restore_code_mappings as restore_code_mappings,
)
from eidos.core.index.sync.code_graph import (
    store_code_symbols as store_code_symbols,
)
from eidos.core.index.sync.dirty import (
    _BINARY_OR_ARCHIVE_EXTS as _BINARY_OR_ARCHIVE_EXTS,
)
from eidos.core.index.sync.dirty import (
    _EXCLUDED_FILENAMES as _EXCLUDED_FILENAMES,
)
from eidos.core.index.sync.dirty import (
    _GOVERNED_TEXT_EXTS as _GOVERNED_TEXT_EXTS,
)
from eidos.core.index.sync.dirty import (
    IndexSyncStats,
    _check_php_composer_dirty,
    _compute_repo_config_sha256,
    reconcile_code_ownership,
)
from eidos.core.index.sync.dirty import (
    _compute_php_composer_manifests_sha256 as _compute_php_composer_manifests_sha256,
)
from eidos.core.index.sync.dirty import (
    _discover_sibling_test_dirs as _discover_sibling_test_dirs,
)
from eidos.core.index.sync.dirty import (
    _extract_test_include_targets as _extract_test_include_targets,
)
from eidos.core.index.sync.dirty import (
    _is_governed_source_file as _is_governed_source_file,
)
from eidos.core.index.sync.dirty import (
    check_index_dirty as check_index_dirty,
)
from eidos.core.index.sync.spec_edges import (
    _project_ast_code_symbols_into_fts,
)
from eidos.core.index.sync.spec_edges import (
    delete_spec_fts_rows as delete_spec_fts_rows,
)
from eidos.core.index.sync.spec_edges import (
    index_test_bindings as index_test_bindings,
)
from eidos.core.index.sync.spec_edges import (
    prune_stale_test_binding_edges as prune_stale_test_binding_edges,
)
from eidos.core.index.sync.spec_edges import (
    rebuild_spec_edges as rebuild_spec_edges,
)
from eidos.core.index.sync.write_phases import (
    _collect_and_evict_spec_updates,
    _discover_and_sync_test_files,
    _finalize_sync_metadata_and_cochange,
    _index_code_and_test_updates,
    _prune_deleted_entries,
    _rebuild_graphs_and_fts_projection,
    _SyncWriteContext,
    _upsert_parsed_specs_and_invariants,
)
from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    discover_nested_subproject_roots,
)

_json_dumps = json_dumps
_FORCE_RESET_TABLES: tuple[str, ...] = (
    "indexed_files",
    "entities",
    "edges",
    "code_couplings",
    "symbol_mappings",
    "code_symbols",
    "symbol_references",
    "specs_fts",
    "file_tokens_fts",
    "memory_freshness_cache",
    "git_cochange_state",
    "git_file_commits",
    "git_cochange_pairs",
)


def sync_index(
    index: Any,
    force: bool = False,
    dirty_state: tuple[bool, list[Path], list[Path]] | None = None,
    strict: bool = False,
    *,
    _pre_data_version: int | None = None,
    git_repo_root: Path | None = None,
    head_ref: str | None = None,
) -> IndexSyncStats:
    """Incrementally synchronize the index with specifications and code on disk."""
    t0 = time.perf_counter()
    stats = IndexSyncStats()
    conn = index._get_connection()
    lock_db = _resolve_conn_db_path(conn, getattr(index, "db_path", None))
    cfg, _ = load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)

    bound_git_root, bound_head_ref = _get_index_cochange_git_source(index)
    eff_git_root = git_repo_root if git_repo_root is not None else bound_git_root
    eff_head_ref = head_ref if head_ref is not None else bound_head_ref
    override_binding = git_repo_root is not None or head_ref is not None
    if override_binding:
        _bind_index_cochange_git_source(index, git_repo_root=eff_git_root, head_ref=eff_head_ref)

    try:
        with _advisory_db_lock(lock_db, non_blocking=True) as got_immediate_lock:
            contended = not got_immediate_lock
            with _advisory_db_lock(lock_db, non_blocking=False, notify_wait=contended):
                _sync_index_locked(
                    index,
                    conn,
                    stats,
                    force=force,
                    dirty_state=dirty_state,
                    strict=strict,
                    contended=contended,
                    _pre_data_version=_pre_data_version,
                    repo_config=cfg,
                    git_repo_root=eff_git_root,
                    head_ref=eff_head_ref,
                )
    finally:
        if override_binding:
            _bind_index_cochange_git_source(index, git_repo_root=bound_git_root, head_ref=bound_head_ref)

    stats.duration_ms = (time.perf_counter() - t0) * 1000
    index._last_synced_check = time.monotonic()
    return stats


def _sync_index_locked(
    index: Any,
    conn: sqlite3.Connection,
    stats: IndexSyncStats,
    *,
    force: bool = False,
    dirty_state: tuple[bool, list[Path], list[Path]] | None = None,
    strict: bool = False,
    contended: bool = False,
    _pre_data_version: int | None = None,
    repo_config: EidosConfig | None = None,
    git_repo_root: Path | None = None,
    head_ref: str | None = None,
) -> None:
    """Execute one serialized sync pass while holding ``index.db.lock``."""
    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=index.eidos_dir, repo_root=index.root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    current_cfg_sha = _compute_repo_config_sha256(index.eidos_dir, index.root)
    cfg_meta_row = conn.execute("SELECT value FROM metadata WHERE key = 'repo_config_sha256';").fetchone()
    stored_cfg_sha = str(cfg_meta_row[0]) if cfg_meta_row is not None else None
    config_changed = (
        force
        or (stored_cfg_sha is None and current_cfg_sha != "")
        or (stored_cfg_sha is not None and stored_cfg_sha != current_cfg_sha)
    )

    with contextlib.ExitStack() as force_tx:
        if force:
            # Keep wipe + dirty scan + full rebuild inside ONE atomic BEGIN IMMEDIATE transaction so
            # WAL readers never observe an empty DB and strict=True errors roll back preserving prior state.
            force_tx.enter_context(_immediate_write_transaction(conn))
            for table_name in _FORCE_RESET_TABLES:
                conn.execute(f"DELETE FROM {table_name};")
            # Content-addressed caches (spec_validation_cache, test_binding_cache, spec_embeddings)
            # are intentionally preserved across force rebuilds; orphaned spec_embeddings rows are
            # pruned after entity reconciliation.

        if force or dirty_state is None or contended:
            dirty, to_update, deleted = index.is_dirty()
        elif _pre_data_version is not None:
            post_dv_row = conn.execute("PRAGMA data_version;").fetchone()
            post_dv = int(post_dv_row[0]) if post_dv_row else _pre_data_version
            if post_dv != _pre_data_version:
                dirty, to_update, deleted = index.is_dirty()
            else:
                dirty, to_update, deleted = dirty_state
        else:
            dirty, to_update, deleted = dirty_state
        if not dirty and not force:
            stats.was_clean = True
            return

        stats.was_clean = False

        if not force and not to_update and not deleted and not config_changed:
            ti_row = conn.execute("SELECT value FROM metadata WHERE key = 'test_imports_indexed';").fetchone()
            needs_ti = (ti_row is None or ti_row[0] != "1") and conn.execute(
                "SELECT 1 FROM indexed_files WHERE doc_type = 'code/test' LIMIT 1;"
            ).fetchone() is not None
            fts_fast_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_fts_symbols_enriched';").fetchone()
            needs_fts_fast = (fts_fast_row is None or fts_fast_row[0] != "1") and conn.execute(
                "SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;"
            ).fetchone() is not None
            const_fast_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_constants_indexed';").fetchone()
            iac_fast_row = conn.execute("SELECT value FROM metadata WHERE key = 'ast_iac_config_indexed';").fetchone()
            needs_const_fast = (iac_fast_row is None or iac_fast_row[0] != "1") or (
                (const_fast_row is None or const_fast_row[0] != "1")
                and conn.execute("SELECT 1 FROM indexed_files WHERE doc_type = 'code/source' LIMIT 1;").fetchone()
                is not None
            )
            composer_dirty, _ = _check_php_composer_dirty(conn, index.root, ws_exclude, repo_config=cfg)
            manifests_dirty, _ = _check_polyglot_manifests_dirty(
                conn, index.root.resolve(), ws_exclude, repo_config=cfg
            )
            cc_cfg = cfg.context.cochange
            if (
                not needs_ti
                and not needs_fts_fast
                and not needs_const_fast
                and not composer_dirty
                and not manifests_dirty
            ):
                if is_cochange_dirty(
                    conn,
                    index.root,
                    enabled=cc_cfg.enabled,
                    window_commits=cc_cfg.window_commits,
                    max_files_per_commit=cc_cfg.max_files_per_commit,
                    half_life_days=cc_cfg.half_life_days,
                    git_repo_root=git_repo_root,
                    head_ref=head_ref,
                ):
                    with _immediate_write_transaction(conn):
                        sync_git_cochange(
                            conn,
                            index.root,
                            eidos_dir=index.eidos_dir,
                            enabled=cc_cfg.enabled,
                            window_commits=cc_cfg.window_commits,
                            max_files_per_commit=cc_cfg.max_files_per_commit,
                            half_life_days=cc_cfg.half_life_days,
                            ws_exclude=ws_exclude,
                            repo_config=cfg,
                            git_repo_root=git_repo_root,
                            head_ref=head_ref,
                        )
                    return
                if git_repo_root is not None or head_ref is not None:
                    stats.was_clean = True
                    return

        _apply_sync_write_transaction(
            index,
            conn,
            stats,
            cfg=cfg,
            ws_exclude=ws_exclude,
            current_cfg_sha=current_cfg_sha,
            config_changed=config_changed,
            to_update=to_update,
            deleted=deleted,
            force=force,
            strict=strict,
        )


def _apply_sync_write_transaction(
    index: Any,
    conn: sqlite3.Connection,
    stats: IndexSyncStats,
    *,
    cfg: EidosConfig,
    ws_exclude: tuple[str, ...],
    current_cfg_sha: str,
    config_changed: bool,
    to_update: list[Path],
    deleted: list[Path],
    force: bool,
    strict: bool,
) -> None:
    """Apply all deletions, spec updates, code/test indexing, edges, and co-change inside one write transaction."""
    nested_roots = set(discover_nested_subproject_roots(index.root, repo_config=cfg))
    ctx = _SyncWriteContext(
        index=index,
        conn=conn,
        stats=stats,
        cfg=cfg,
        ws_exclude=ws_exclude,
        current_cfg_sha=current_cfg_sha,
        config_changed=config_changed,
        to_update=to_update,
        deleted=deleted,
        force=force,
        strict=strict,
        root_res=index.root.resolve(),
        eidos_res=_safe_resolve_or_none(index.eidos_dir),
        nested_roots=nested_roots,
        nested_dir_strs={os.path.normpath(str(nr)) for nr in nested_roots},
        nested_prefixes=discover_nested_subproject_prefixes(index.root, repo_config=cfg),
        deleted_rel_paths={str(d).replace("\\", "/") for d in deleted},
        reconcile_code_ownership_fn=reconcile_code_ownership,
        project_ast_code_symbols_into_fts_fn=_project_ast_code_symbols_into_fts,
    )

    with contextlib.nullcontext() if force else _immediate_write_transaction(conn):
        _prune_deleted_entries(ctx)
        _collect_and_evict_spec_updates(ctx)
        _upsert_parsed_specs_and_invariants(ctx)
        _index_code_and_test_updates(ctx)
        _rebuild_graphs_and_fts_projection(ctx)
        _discover_and_sync_test_files(ctx)
        _finalize_sync_metadata_and_cochange(ctx)
