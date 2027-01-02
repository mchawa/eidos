"""Tiered context compressor graph assembly and public facade."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from eidos.core.index.context.expand import (
    _attach_component_decisions_and_design as _attach_component_decisions_and_design,
)
from eidos.core.index.context.expand import (
    _expand_1hop_dependencies as _expand_1hop_dependencies,
)
from eidos.core.index.context.expand import (
    _expand_contracts_and_capabilities as _expand_contracts_and_capabilities,
)
from eidos.core.index.context.expand import (
    _expand_invariants_and_policies as _expand_invariants_and_policies,
)
from eidos.core.index.context.globs import (
    _expand_context_file_pattern as _expand_context_file_pattern,
)
from eidos.core.index.context.globs import (
    _has_glob_magic as _has_glob_magic,
)
from eidos.core.index.context.globs import (
    _has_wildcard_glob as _has_wildcard_glob,
)
from eidos.core.index.context.globs import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.index.context.globs import (
    split_brace_aware_csv as split_brace_aware_csv,
)
from eidos.core.index.context.memories import (
    DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD as DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD,
)
from eidos.core.index.context.memories import (
    attach_context_memories as attach_context_memories,
)
from eidos.core.index.context.memories import (
    evaluate_memory_freshness as evaluate_memory_freshness,
)
from eidos.core.index.context.memories import (
    extract_memory_sections as extract_memory_sections,
)
from eidos.core.index.context.memories import (
    resolve_memory_freshness_batch as resolve_memory_freshness_batch,
)
from eidos.core.index.context.models import (
    COCHANGE_TIER_CAPS as COCHANGE_TIER_CAPS,
)
from eidos.core.index.context.models import (
    STOP_WORDS as STOP_WORDS,
)
from eidos.core.index.context.models import (
    TIER_TOKEN_BUDGETS as TIER_TOKEN_BUDGETS,
)
from eidos.core.index.context.models import (
    ArchitecturalContextSlice as ArchitecturalContextSlice,
)
from eidos.core.index.context.models import (
    TieredContextSlice as TieredContextSlice,
)
from eidos.core.index.context.models import (
    collect_component_decisions as collect_component_decisions,
)
from eidos.core.index.context.models import (
    format_decisions_markdown as format_decisions_markdown,
)
from eidos.core.index.context.rank import (
    _assemble_and_rank_context_slice as _assemble_and_rank_context_slice,
)
from eidos.core.index.context.rank import (
    _rank_and_order_invariants as _rank_and_order_invariants,
)
from eidos.core.index.context.rank import (
    _sort_primary_entities as _sort_primary_entities,
)
from eidos.core.index.context.resolve import (
    _TASK_COMPOUND_IDENT_RE as _TASK_COMPOUND_IDENT_RE,
)
from eidos.core.index.context.resolve import (
    _TASK_PATH_EXTS as _TASK_PATH_EXTS,
)
from eidos.core.index.context.resolve import (
    _TASK_PATH_TOKEN_RE as _TASK_PATH_TOKEN_RE,
)
from eidos.core.index.context.resolve import (
    _TASK_PHP_FQCN_RE as _TASK_PHP_FQCN_RE,
)
from eidos.core.index.context.resolve import (
    _expand_direct_invariant_owners_and_parents as _expand_direct_invariant_owners_and_parents,
)
from eidos.core.index.context.resolve import (
    _fetch_task_entity_hit as _fetch_task_entity_hit,
)
from eidos.core.index.context.resolve import (
    _matches_path_segment_boundary as _matches_path_segment_boundary,
)
from eidos.core.index.context.resolve import (
    _resolve_component_seeds as _resolve_component_seeds,
)
from eidos.core.index.context.resolve import (
    _resolve_file_seeds as _resolve_file_seeds,
)
from eidos.core.index.context.resolve import (
    _resolve_task_seeds as _resolve_task_seeds,
)
from eidos.core.index.context.resolve import (
    _resolve_task_symbol_and_path_components as _resolve_task_symbol_and_path_components,
)
from eidos.core.index.context.resolve import (
    _resolve_task_symbol_path_and_ref_hits as _resolve_task_symbol_path_and_ref_hits,
)
from eidos.core.index.context.resolve import (
    _SliceBuildState as _SliceBuildState,
)
from eidos.core.index.context.security import (
    SecurityEnvelopeSlice as SecurityEnvelopeSlice,
)
from eidos.core.index.context.security import (
    attach_security_context as attach_security_context,
)
from eidos.core.index.context.security import (
    build_security_envelope_slice as build_security_envelope_slice,
)
from eidos.core.index.context.security import (
    expand_security_scope_targets as expand_security_scope_targets,
)
from eidos.core.index.context.security import (
    match_security_boundaries as match_security_boundaries,
)
from eidos.core.index.context.security import (
    render_security_envelope_markdown as render_security_envelope_markdown,
)
from eidos.core.index.graph.storage import (
    build_spec_path_resolver,
    escape_sql_like,
    is_conn_read_only,
)
from eidos.core.workspace.config import load_repo_config_with_errors

_escape_sql_like = escape_sql_like
_is_conn_read_only = is_conn_read_only


def get_context_slice(
    files: list[str] | str | None = None,
    component: str | None = None,
    task: str | None = None,
    eidos_dir: Path | None = None,
    repo_root: Path | None = None,
    tier: str | None = None,
    include_cochange: bool | None = None,
) -> ArchitecturalContextSlice:
    """Extract an architectural subgraph context slice tailored for an AI agent's current task."""
    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.workspace.project import resolve_workspace_context

    ws = resolve_workspace_context(eidos_dir=eidos_dir, repo_root=repo_root)
    if ws.is_symlink_or_escape:
        raise ValueError(
            ws.containment_error or f"Specifications directory '{ws.raw_eidos_dir}' traverses a symbolic link."
        )
    repo_cfg = ws.repo_config
    effective_tier = tier if tier is not None else repo_cfg.context.default_tier
    index = get_architectural_index(eidos_dir=ws.resolved_eidos_dir, repo_root=ws.resolved_repo_root)
    return index.get_tiered_context_slice(
        files=files,
        component=component,
        task=task,
        tier=effective_tier,
        use_semantic=repo_cfg.context.semantic.enabled,
        include_cochange=include_cochange,
    )


def build_tiered_context_slice(
    index: Any,
    files: list[str] | str | None = None,
    component: str | None = None,
    task: str | None = None,
    tier: str | None = None,
    use_semantic: bool | None = None,
    include_cochange: bool | None = None,
    *,
    query_embedding: Any | None = None,
    persist_memory_freshness: bool = True,
    conn: sqlite3.Connection | None = None,
    freshness_cache: dict[str, tuple[str, str]] | None = None,
) -> TieredContextSlice:
    """Extract a token-budgeted architectural context slice using hybrid indexed retrieval."""
    t0 = time.perf_counter()
    if conn is None:
        index._ensure_synced()

    repo_cfg, _ = load_repo_config_with_errors(
        eidos_dir=getattr(index, "eidos_dir", None),
        repo_root=getattr(index, "root", None),
    )
    eff_tier = tier if tier is not None else repo_cfg.context.default_tier
    eff_use_semantic = use_semantic if use_semantic is not None else repo_cfg.context.semantic.enabled

    if conn is None:
        conn = index._get_connection()
    allow_cache_writes = bool(persist_memory_freshness) and not _is_conn_read_only(conn)

    state = _SliceBuildState(
        index=index,
        conn=conn,
        cursor=conn.cursor(),
        repo_cfg=repo_cfg,
        tier=eff_tier,
        use_semantic=eff_use_semantic,
        allow_cache_writes=allow_cache_writes,
        query_embedding=query_embedding,
        resolve_spec_ref=build_spec_path_resolver(conn),
    )

    _resolve_component_seeds(state, component)
    _resolve_file_seeds(state, files)
    _resolve_task_seeds(state, component, task)
    _expand_direct_invariant_owners_and_parents(state, component, task)
    _expand_1hop_dependencies(state)
    _expand_contracts_and_capabilities(state)
    _expand_invariants_and_policies(state)
    _attach_component_decisions_and_design(state)
    return _assemble_and_rank_context_slice(
        state,
        component=component,
        task=task,
        include_cochange=include_cochange,
        freshness_cache=freshness_cache,
        t0=t0,
    )
