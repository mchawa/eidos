"""Facade re-export parity, acyclic import DAG, LOC cap, and boundary tests for decomposed core pipelines (DLT-2026-211)."""

from __future__ import annotations

import ast
import importlib
import inspect
from pathlib import Path

import pytest

from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.parser import parse_spec_file

MAX_DECOMPOSED_LOC = 1200

DECOMPOSED_FACADE_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "CMP-INCREMENTAL-SYNC-ENGINE",
        "eidos.core.index.sync",
        (
            "eidos.core.index.sync.dirty",
            "eidos.core.index.sync.write_phases",
        ),
    ),
    (
        "CMP-TIERED-CONTEXT-COMPRESSOR",
        "eidos.core.index.context",
        (
            "eidos.core.index.context.resolve",
            "eidos.core.index.context.expand",
            "eidos.core.index.context.rank",
        ),
    ),
    (
        "CMP-DRIFT-DETECTOR",
        "eidos.vcs.drift",
        (
            "eidos.vcs.drift_stages",
            "eidos.vcs.snapshot",
            "eidos.vcs.structural",
        ),
    ),
    (
        "CMP-MEMORY-ENGINE",
        "eidos.core.lifecycle.memory",
        (
            "eidos.core.lifecycle.memory.format",
            "eidos.core.lifecycle.memory.overlaps",
        ),
    ),
    (
        "CMP-HTTP-TOPOLOGY-LINKER",
        "eidos.core.index.http.ast_http",
        (
            "eidos.core.index.http.expr",
            "eidos.core.index.http.frameworks",
        ),
    ),
    (
        "CMP-AST-SYMBOL-INDEXER",
        "eidos.core.index.ast.indexer",
        (
            "eidos.core.index.ast.constants",
            "eidos.core.index.ast.references",
            "eidos.core.index.ast.test_spans",
        ),
    ),
    (
        "CMP-AST-SYMBOL-INDEXER",
        "eidos.core.index.ast.preprocess",
        (
            "eidos.core.index.ast.lexers",
            "eidos.core.index.ast.signatures",
            "eidos.core.index.ast.visibility",
        ),
    ),
    (
        "CMP-SEMANTIC-EMBEDDING-ENGINE",
        "eidos.core.index.semantic",
        (
            "eidos.core.index.semantic.model",
            "eidos.core.index.semantic.sync",
        ),
    ),
    (
        "CMP-PROJECT-RESOLVER",
        "eidos.core.workspace.project",
        (
            "eidos.core.workspace.project_git",
            "eidos.core.workspace.project_globs",
            "eidos.core.workspace.project_paths",
            "eidos.core.workspace.safe_fs",
            "eidos.core.workspace.workspace_context",
        ),
    ),
    (
        "CMP-CONTRACT-PARITY-VALIDATOR",
        "eidos.core.spec.contracts.source_parity",
        (
            "eidos.core.spec.contracts.source_rpc",
            "eidos.core.spec.contracts.source_cli",
        ),
    ),
    (
        "CMP-CONTRACT-PARITY-VALIDATOR",
        "eidos.core.spec.contracts.cli",
        (
            "eidos.core.spec.contracts.cli_lazy",
            "eidos.core.spec.contracts.cli_python",
        ),
    ),
    (
        "CMP-SPEC-VALIDATOR",
        "eidos.core.spec.validator",
        (
            "eidos.core.spec.references",
            "eidos.core.spec.test_bindings",
        ),
    ),
    (
        "CMP-LIFECYCLE-SCAFFOLDER",
        "eidos.core.lifecycle.scaffolder",
        (
            "eidos.core.lifecycle.spec_schema_info",
            "eidos.core.lifecycle.blueprint_discovery",
        ),
    ),
    (
        "CMP-PORTAL-GENERATOR",
        "eidos.portal.generator",
        (
            "eidos.portal.explorations",
            "eidos.portal.design_payload",
        ),
    ),
    (
        "CMP-REPO-CONFIG",
        "eidos.core.workspace.config",
        (
            "eidos.core.workspace.config_models",
            "eidos.core.workspace.config_validation",
        ),
    ),
    (
        "CMP-DELTA-ENGINE",
        "eidos.core.lifecycle.delta_verifier",
        (
            "eidos.core.lifecycle.delta_baseline",
            "eidos.core.lifecycle.delta_expectations",
        ),
    ),
    (
        "CMP-INCREMENTAL-SYNC-ENGINE",
        "eidos.core.index.sync.code_graph",
        (
            "eidos.core.index.sync.ts_config",
            "eidos.core.index.sync.polyglot_manifests",
            "eidos.core.index.sync.polyglot_imports",
        ),
    ),
    (
        "CMP-ARCHITECTURE-BOUNDARY-VALIDATOR",
        "eidos.core.spec.surface_validator",
        (
            "eidos.core.spec.surface_extract",
            "eidos.core.spec.surface_ast",
        ),
    ),
    (
        "CMP-DRIFT-DETECTOR",
        "eidos.vcs.consumers",
        (
            "eidos.vcs.consumers_barrels",
            "eidos.vcs.consumers_symbols",
        ),
    ),
    (
        "CMP-AST-DIFF-CLASSIFIER",
        "eidos.core.index.ast_diff",
        ("eidos.core.index.ast_diff_members",),
    ),
    (
        "CMP-GRAPH-TRAVERSAL-ENGINE",
        "eidos.core.index.graph.traversal",
        (
            "eidos.core.index.graph.traversal_impact",
            "eidos.core.index.graph.traversal_resolve",
        ),
    ),
    (
        "CMP-INCREMENTAL-SYNC-ENGINE",
        "eidos.core.index.sync.spec_edges",
        ("eidos.core.index.sync.test_bindings_index",),
    ),
    (
        "CMP-TIERED-CONTEXT-COMPRESSOR",
        "eidos.core.index.context.models",
        ("eidos.core.index.context.render",),
    ),
)

DECOMPOSED_GROUPS: dict[str, tuple[str, tuple[str, ...]]] = {
    cmp_id: (facade_mod, submods) for cmp_id, facade_mod, submods in DECOMPOSED_FACADE_GROUPS
}

# Canonical facade exports that must remain importable on the primary facade module.
FACADE_EXPORT_CONTRACTS: dict[str, dict[str, tuple[str, ...]]] = {
    "eidos.core.index.sync": {
        "eidos.core.index.sync.dirty": (
            "IndexSyncStats",
            "check_index_dirty",
            "reconcile_code_ownership",
            "_extract_test_include_targets",
            "_discover_sibling_test_dirs",
            "_compute_php_composer_manifests_sha256",
            "_check_php_composer_dirty",
        ),
        "eidos.core.index.sync.write_phases": (
            "_SyncWriteContext",
            "_prune_deleted_entries",
            "_collect_and_evict_spec_updates",
            "_upsert_parsed_specs_and_invariants",
            "_index_code_and_test_updates",
            "_rebuild_graphs_and_fts_projection",
            "_discover_and_sync_test_files",
            "_finalize_sync_metadata_and_cochange",
        ),
    },
    "eidos.core.index.context": {
        "eidos.core.index.context.resolve": (
            "_SliceBuildState",
            "_resolve_file_seeds",
            "_resolve_component_seeds",
            "_resolve_task_seeds",
            "_expand_direct_invariant_owners_and_parents",
            "_resolve_task_symbol_and_path_components",
            "_resolve_task_symbol_path_and_ref_hits",
        ),
        "eidos.core.index.context.expand": (
            "_expand_1hop_dependencies",
            "_expand_contracts_and_capabilities",
            "_expand_invariants_and_policies",
            "_attach_component_decisions_and_design",
        ),
        "eidos.core.index.context.rank": (
            "_sort_primary_entities",
            "_rank_and_order_invariants",
            "_assemble_and_rank_context_slice",
        ),
    },
    "eidos.vcs.drift": {
        "eidos.vcs.drift_stages": (
            "_classify_structural_and_design_code_files",
            "_collect_active_delta_targets",
            "_evaluate_spec_code_coverage",
            "_run_validation_applied_deltas_and_onboarding",
            "_run_invariant_traceability",
        ),
        "eidos.vcs.snapshot": (
            "DriftEvalContext",
            "_materialize_head_snapshot",
            "_load_head_commit_config",
            "_remap_snapshot_str",
            "_has_eidos_onboarding",
        ),
        "eidos.vcs.structural": (
            "SYSTEM_LEVEL_SPEC_PATHS",
            "get_system_level_spec_paths",
            "_path_in",
        ),
    },
    "eidos.core.lifecycle.memory": {
        "eidos.core.lifecycle.memory.format": (
            "VALID_MEMORY_CATEGORIES",
            "VALID_MEMORY_STATUSES",
            "VALID_MEMORY_PROMOTE_KINDS",
            "generate_memory_id",
            "sanitize_memory_markdown_body",
            "_derive_memory_summary",
            "_extract_raw_memory_sections",
        ),
        "eidos.core.lifecycle.memory.overlaps": (
            "DUP_MEMORY_BM25_THRESHOLD",
            "SPEC_OVERLAP_BM25_THRESHOLD",
            "DUP_MEMORY_SEMANTIC_THRESHOLD",
            "SPEC_OVERLAP_SEMANTIC_THRESHOLD",
            "detect_memory_overlaps",
            "_audit_overlaps_for_active_memories",
        ),
    },
    "eidos.core.index.http.ast_http": {
        "eidos.core.index.http.expr": (
            "normalize_http_route_path",
            "HttpEndpointMeta",
            "_eval_url_expr",
            "_join_http_paths",
        ),
        "eidos.core.index.http.frameworks": (
            "collect_aspnet_core_controller_bases",
            "_extract_aspnet_core_endpoints",
            "_enrich_fastapi_endpoint_auth",
            "_enrich_nestjs_endpoint_auth",
            "_enrich_spring_endpoint_auth",
        ),
    },
    "eidos.core.index.ast.indexer": {
        "eidos.core.index.ast.constants": (
            "extract_polyglot_constants_and_types",
            "_compact_variable_signature",
        ),
        "eidos.core.index.ast.references": (
            "extract_polyglot_references",
            "extract_sg_references_from_block",
        ),
        "eidos.core.index.ast.test_spans": (
            "extract_test_file_cache_payload",
            "iter_test_function_spans",
        ),
    },
    "eidos.core.index.semantic": {
        "eidos.core.index.semantic.model": (
            "HARRIER_MODEL_ID",
            "HARRIER_HF_REVISION",
            "HARRIER_ARTIFACT_MANIFEST",
            "HARRIER_EMBEDDING_DIM",
            "HYBRID_RRF_K0",
            "HYBRID_RRF_W_LEX",
            "HYBRID_RRF_W_SEM",
            "HYBRID_RRF_TAU_MIN",
            "SemanticEmbeddingEngine",
            "format_harrier_query",
            "format_spec_embedding_document",
            "compute_spec_embedding_sha256",
            "pack_embedding_f32",
            "unpack_embedding_f32",
            "resolve_semantic_model_dir",
            "is_semantic_runtime_available",
            "get_semantic_engine",
            "encode_semantic_query",
            "setup_semantic_model",
            "_SESSION_CACHE",
            "_CUSTOM_ENCODE_FNS",
        ),
        "eidos.core.index.semantic.sync": (
            "is_semantic_index_complete",
            "get_semantic_index_status",
            "sync_spec_embeddings",
            "_is_semantic_sync_locked_by_other",
            "_refresh_stale_embeddings_for_query",
        ),
    },
    "eidos.core.workspace.project": {
        "eidos.core.workspace.project_git": (
            "find_git_root",
            "is_safe_git_ref",
            "resolve_git_dirs",
            "read_git_head_sha",
            "is_shallow_git_repository",
            "discover_nested_subproject_roots",
            "discover_nested_subproject_prefixes",
            "scope_git_paths_to_subproject",
            "discover_polyglot_test_files",
            "is_generated_or_vendored",
            "get_tracked_files",
            "_SUBPROJECT_ROOTS_CACHE",
        ),
        "eidos.core.workspace.project_globs": (
            "normalize_rel_path",
            "match_path_pattern",
            "expand_brace_globs",
            "has_brace_glob",
            "parse_first_brace_group",
            "has_glob_magic",
            "has_wildcard_glob",
            "split_brace_aware_csv",
            "normalize_glob_char_class_negation",
            "has_char_class_range",
            "is_char_class_bracket_segment",
            "escape_bracket_glob",
            "escape_literal_bracket_segments",
            "segment_matches_with_literal_brackets",
            "segment_aware_bracket_escape",
            "glob_with_literal_brackets",
            "matches_owned_paths",
            "match_pattern_with_literal_brackets",
        ),
        "eidos.core.workspace.project_paths": (
            "extract_entity_paths",
            "is_excluded_by_config",
            "is_polyglot_test_file",
            "discover_container_package_paths",
            "parse_test_binding",
            "is_test_binding_path_allowed",
            "is_dotnet_bin_dir",
            "normalize_repo_rel_path",
        ),
        "eidos.core.workspace.safe_fs": (
            "atomic_write_bytes",
            "safe_mkdir",
            "safe_rmtree",
            "safe_write_bytes",
            "safe_write_text",
            "safe_unlink",
        ),
        "eidos.core.workspace.workspace_context": (
            "WorkspaceContext",
            "resolve_workspace_context",
            "validate_contained_path",
            "find_symlink_ancestor",
            "check_not_symlink",
            "find_repo_root",
            "resolve_spec_and_repo_roots",
        ),
    },
    "eidos.core.spec.contracts.source_parity": {
        "eidos.core.spec.contracts.source_rpc": (
            "verify_trpc_contract",
            "verify_mcp_contract",
            "extract_mcp_symbols_from_text",
            "extract_json_rpc_methods_from_text",
            "_extract_trpc_procedures_with_paths",
            "_extract_trpc_procedures_from_chunk",
        ),
        "eidos.core.spec.contracts.source_cli": (
            "verify_polyglot_cli_contract",
            "_extract_rust_clap_arg_flags",
        ),
    },
    "eidos.core.spec.contracts.cli": {
        "eidos.core.spec.contracts.cli_lazy": (
            "_collect_lazy_cli_group_context",
            "_extract_lazy_cli_registry_entries",
            "_is_typer_registrar_function",
            "_extract_dotted_module_attr",
            "_extract_add_command_explicit_name",
            "_extract_click_sibling_details",
            "_extract_click_sibling_model",
        ),
        "eidos.core.spec.contracts.cli_python": (
            "_PythonCliExtractor",
            "_extract_python_cli_model",
        ),
    },
    "eidos.core.index.ast.preprocess": {
        "eidos.core.index.ast.lexers": (
            "blank_comments_outside_strings",
            "parse_sg_root",
            "is_comment_node",
            "non_comment_named_children",
            "is_rust_cfg_test_attr",
            "_blank_cpp_export_macros",
            "_blank_disabled_preproc_blocks",
            "_extract_sfc_script_blocks",
            "_strip_commented_out_code_blocks",
            "_normalize_ext",
        ),
        "eidos.core.index.ast.signatures": (
            "classify_python_module_constant_or_type",
            "_extract_node_header_signature",
            "_extract_header_signature",
            "_parse_python_ast",
            "_extract_python_dunder_all_from_source",
            "_extract_python_docstring",
            "_extract_static_str_collection",
            "_extract_c_declarator_name",
            "_extract_sg_node_name",
            "_is_nested_callable_node",
            "_strip_leading_decorators_from_signature",
            "_extract_interface_member_summary",
            "_C_CONTROL_KEYWORDS",
        ),
        "eidos.core.index.ast.visibility": (
            "classify_rust_visibility",
            "extract_ts_exported_bindings",
            "is_rust_test_or_private_mod_item",
            "_evaluate_symbol_visibility",
            "_evaluate_boundary_export",
            "_is_public_symbol",
            "_is_component_surface_symbol",
            "_is_boundary_export_symbol",
            "_has_csharp_xunit_skip_attr",
        ),
    },
    "eidos.core.spec.validator": {
        "eidos.core.spec.references": (
            "is_entity_id",
            "_DYNAMIC_ENTITY_ID_PREFIXES",
            "_ENTITY_ID_TOKEN_RE",
            "_ID_PATTERN_PREFIX_RE",
        ),
        "eidos.core.spec.test_bindings": ("TEST_SYMBOL_CACHE",),
    },
    "eidos.core.lifecycle.scaffolder": {
        "eidos.core.lifecycle.spec_schema_info": (
            "get_spec_schema_info",
            "_extract_id_prefix",
            "_example_id_for_prefix",
        ),
        "eidos.core.lifecycle.blueprint_discovery": (
            "discover_repository_blueprint",
            "_scan_live_specs_by_id",
            "_detect_contract_protocol",
        ),
    },
    "eidos.portal.generator": {
        "eidos.portal.explorations": (
            "_resolve_portal_roots",
            "_extract_exploration_summary",
            "_extract_exploration_fields",
            "_parse_exit_criteria_section",
        ),
        "eidos.portal.design_payload": ("_extract_design_systems",),
    },
    "eidos.core.workspace.config": {
        "eidos.core.workspace.config_models": (
            "CONFIG_FILENAME",
            "CONFIG_SCHEMA_VERSION",
            "DEFAULT_CONFIG",
            "STARTER_CONFIG_YAML",
            "EidosConfig",
            "ConfigValidationError",
        ),
        "eidos.core.workspace.config_validation": (
            "find_config_file",
            "parse_first_brace_group",
            "has_brace_glob",
            "expand_brace_globs",
            "validate_config_data",
            "validate_config_file",
            "get_config_schema_info",
            "_read_and_validate_config_file",
        ),
    },
    "eidos.core.lifecycle.delta_verifier": {
        "eidos.core.lifecycle.delta_baseline": (
            "MutationVerificationItem",
            "DeltaVerificationReport",
            "normalize_delta_mutation",
            "resolve_delta_target_path",
            "_resolve_git_baseline_sha",
            "_resolve_target_path_and_id",
        ),
        "eidos.core.lifecycle.delta_expectations": (
            "_resolve_frontmatter_path",
            "_evaluate_declarative_postcondition",
            "_verify_modify_target_digest",
        ),
    },
    "eidos.core.index.sync.code_graph": {
        "eidos.core.index.sync.ts_config": (
            "parse_jsonc",
            "TsPathRule",
            "TsConfig",
            "TsConfigContext",
            "UnresolvedJsTsImportsSummary",
            "discover_ts_config_context",
            "discover_package_json_dependencies",
        ),
        "eidos.core.index.sync.polyglot_manifests": (
            "discover_go_module_roots",
            "discover_rust_crate_map",
            "discover_php_composer_context",
            "build_php_composer_context_from_db",
            "_compute_php_composer_manifests_sha256",
            "_check_polyglot_manifests_dirty",
            "_check_php_composer_dirty",
        ),
        "eidos.core.index.sync.polyglot_imports": (
            "PolyglotImportContext",
            "build_module_to_file_map",
            "build_polyglot_import_context",
            "build_reverse_test_import_map",
            "load_component_to_container_map",
            "resolve_unindexed_file_owners",
            "resolve_import_target_file",
            "resolve_import_target_files",
            "collect_unresolved_js_ts_imports",
        ),
    },
    "eidos.core.spec.surface_validator": {
        "eidos.core.spec.surface_extract": (
            "resolve_all_source_paths",
            "resolve_source_path",
            "_iter_public_surface_code_files",
            "_iter_public_surface_candidate_spans",
        ),
        "eidos.core.spec.surface_ast": (
            "extract_polyglot_base_classes",
            "extract_polyglot_reexport_names",
            "extract_polyglot_reexport_names_by_scope",
        ),
    },
    "eidos.vcs.consumers": {
        "eidos.vcs.consumers_barrels": (
            "_BARREL_FILENAMES",
            "_WILDCARD_REEXPORT_RE",
            "_is_facade_candidate",
            "_is_wildcard_barrel",
            "_barrel_reexport_tokens",
            "_extract_py_rs_reexport_aliases",
            "_expand_polyglot_wildcard_reexports",
            "_collect_facade_candidates",
            "_resolve_barrel_propagated_symbols",
            "_has_surviving_pkg_or_namespace_sibling",
            "_add_same_package_and_namespace_edges",
        ),
        "eidos.vcs.consumers_symbols": (
            "_CHANGE_KIND_SEVERITY",
            "_JS_TS_EXTS",
            "_NAMESPACE_EXTS",
            "_CASE_INSENSITIVE_EXTS",
            "_MIN_SYMBOL_TOKEN_LEN",
            "_TOP_LEVEL_ASSIGN_RE",
            "_TOP_LEVEL_SKIP_NAMES",
            "_TS_DECL_KINDS",
            "_FileChangeSummary",
            "_ConsumerSymbolMatcher",
            "_JsTsImportBinding",
            "_norm_path",
            "_exact_token_for_symbol",
            "_token_for_symbol",
            "_changed_line_ranges",
            "_innermost_overlapping_symbols",
            "_extract_top_level_identifiers",
            "_extract_python_top_level_assigns",
            "_extract_js_ts_exported_names",
            "_inspect_js_ts_default_and_aliases",
            "_parse_js_ts_file_imports",
            "_load_file_tokens",
            "_load_symbol_references",
        ),
    },
    "eidos.core.index.ast_diff": {
        "eidos.core.index.ast_diff_members": (
            "STYLE_EXTS",
            "UI_COMPONENT_EXTS",
            "DESIGN_EXTS",
            "classify_design_changes",
            "_extract_structural_member_summaries",
            "_extract_style_tokens",
            "_extract_ui_contract",
            "_extract_vue_define_props",
            "_clean_member_text",
        ),
    },
    "eidos.core.index.graph.traversal": {
        "eidos.core.index.graph.traversal_impact": (
            "execute_k_hop_traversal",
            "query_spec_catalog_in_db",
            "compute_delta_impact_in_db",
            "_extract_symbol_query_targets",
            "_project_symbol_reference_callers",
            "_WALK_CERTAINTY_RANK",
        ),
        "eidos.core.index.graph.traversal_resolve": (
            "resolve_blast_radius_targets",
            "execute_incoming_references",
            "resolve_symbol_or_path_in_db",
            "_resolve_php_fqcn_query",
            "_php_namespace_suffixes",
            "_alternate_qualified_symbol",
        ),
    },
    "eidos.core.index.sync.spec_edges": {
        "eidos.core.index.sync.test_bindings_index": (
            "index_test_bindings",
            "prune_stale_test_binding_edges",
            "_reconcile_invariant_coverage",
            "_declared_invariant_test_binding_files",
            "_validate_contained_spec_path",
            "_resolve_test_include_target",
        ),
    },
    "eidos.core.index.context.models": {
        "eidos.core.index.context.render": (
            "TIER_TOKEN_BUDGETS",
            "COCHANGE_TIER_CAPS",
            "collect_component_decisions",
            "format_decisions_markdown",
            "estimate_text_tokens",
            "project_query",
            "prune_matched_reasons",
            "render_slice_markdown",
            "project_tiered_slice_dict",
            "enforce_token_budget",
        ),
    },
}

# Facade functions that intentionally wrap submodules to forward module-level monkeypatch hooks.
WRAPPED_FACADE_HOOKS: dict[tuple[str, str], str] = {
    ("eidos.core.index.semantic", "get_semantic_engine"): "eidos.core.index.semantic.model",
    ("eidos.core.index.semantic", "encode_semantic_query"): "eidos.core.index.semantic.model",
    ("eidos.core.index.semantic", "setup_semantic_model"): "eidos.core.index.semantic.model",
    ("eidos.core.index.semantic", "get_semantic_index_status"): "eidos.core.index.semantic.sync",
    ("eidos.core.index.semantic", "sync_spec_embeddings"): "eidos.core.index.semantic.sync",
    ("eidos.core.index.semantic", "_refresh_stale_embeddings_for_query"): "eidos.core.index.semantic.sync",
    ("eidos.core.index.ast.indexer", "extract_test_file_cache_payload"): "eidos.core.index.ast.test_spans",
}

# Primary facade-owned public callables/classes that must remain available directly on each facade module.
FACADE_PRIMARY_SURFACE: dict[str, tuple[str, ...]] = {
    "eidos.core.index.sync": ("sync_index", "check_index_dirty"),
    "eidos.core.index.context": (
        "build_tiered_context_slice",
        "get_context_slice",
        "ArchitecturalContextSlice",
        "TieredContextSlice",
        "split_brace_aware_csv",
    ),
    "eidos.vcs.drift": (
        "detect_drift",
        "DriftCheckResult",
        "DriftEvalContext",
        "find_affected_memories",
        "generate_remediation_prompt",
    ),
    "eidos.core.spec.contracts.cli": (
        "verify_cli_contract_commands",
        "verify_cli_contract_commands_multi",
        "_extract_python_cli_model",
    ),
    "eidos.core.lifecycle.memory": (
        "add_memory",
        "update_memory",
        "list_memories",
        "search_memories",
        "show_memory",
        "verify_memory",
        "archive_memory",
        "promote_memory",
        "audit_memories",
        "infer_memory_entities_for_paths",
        "find_memory_by_id_or_path",
        "resolve_promotion_target",
    ),
    "eidos.core.index.http.ast_http": (
        "extract_http_endpoints_with_metadata",
        "_extract_polyglot_http_endpoints",
        "_extract_polyglot_http_requests",
        "normalize_http_route_path",
        "HttpEndpointMeta",
        "collect_aspnet_core_controller_bases",
    ),
    "eidos.core.index.ast.indexer": (
        "AstGrepIndexer",
        "get_ast_indexer",
        "extract_test_file_cache_payload",
    ),
    "eidos.core.index.semantic": (
        "query_semantic_embeddings",
        "fuse_hybrid_rrf",
        "_semantic_cli_progress",
    ),
    "eidos.core.workspace.project": (
        "ProjectConfig",
        "find_repo_root",
        "resolve_spec_and_repo_roots",
        "load_project",
        "check_not_symlink",
        "atomic_write_bytes",
        "safe_mkdir",
        "safe_write_bytes",
        "safe_write_text",
        "safe_unlink",
        "normalize_repo_rel_path",
    ),
    "eidos.core.spec.contracts.source_parity": (
        "verify_code_interface_contract",
        "verify_websocket_contract",
        "find_auth_contradictions",
        "verify_trpc_contract",
        "verify_mcp_contract",
        "extract_mcp_symbols_from_text",
        "extract_json_rpc_methods_from_text",
        "verify_polyglot_cli_contract",
    ),
    "eidos.core.index.ast.preprocess": (
        "AST_LANGUAGE_MAP",
        "CodeSymbol",
        "TestFunctionBinding",
        "SymbolReference",
        "MAX_REFS_PER_FILE",
        "blank_comments_outside_strings",
        "parse_sg_root",
        "is_comment_node",
        "non_comment_named_children",
        "is_rust_cfg_test_attr",
        "matches_bound_test_symbol",
        "collect_ast_non_comment_idents",
        "is_valid_reference_name",
        "classify_python_module_constant_or_type",
        "classify_rust_visibility",
        "extract_ts_exported_bindings",
        "is_rust_test_or_private_mod_item",
    ),
    "eidos.core.spec.validator": (
        "SpecValidator",
        "evaluate_import_boundaries",
        "is_entity_id",
        "_extract_prefixes_from_schema",
        "_DYNAMIC_ENTITY_ID_PREFIXES",
    ),
    "eidos.core.lifecycle.scaffolder": (
        "create_spec",
        "get_spec_schema_info",
        "discover_repository_blueprint",
    ),
    "eidos.portal.generator": (
        "get_portal_data",
        "build_validation_summary",
    ),
    "eidos.core.workspace.config": (
        "load_repo_config",
        "load_repo_config_with_errors",
        "load_repo_config_with_sources",
        "init_config_file",
        "get_config_schema_info",
        "find_config_file",
    ),
    "eidos.core.lifecycle.delta_verifier": (
        "verify_delta_mutations",
        "is_delta_ready_to_apply",
        "detect_delta_conflicts",
        "resolve_delta_target_path",
    ),
    "eidos.core.index.sync.code_graph": (
        "load_component_to_container_map",
        "resolve_unindexed_file_owners",
        "index_source_file",
        "_derive_ast_import_edges",
    ),
    "eidos.core.spec.surface_validator": (
        "PublicSurfaceValidator",
        "PUBLIC_SURFACE_EXTRACTOR_VERSION",
        "resolve_all_source_paths",
        "resolve_source_path",
    ),
    "eidos.vcs.consumers": ("find_untouched_consumers",),
    "eidos.core.index.ast_diff": (
        "AST_DIFF_EXTS",
        "DESIGN_EXTS",
        "STYLE_EXTS",
        "UI_COMPONENT_EXTS",
        "PublicSymbolDiff",
        "public_symbol_map",
        "boundary_symbol_map",
        "diff_symbol_maps",
        "diff_public_symbols",
        "has_structural_changes",
        "classify_design_changes",
    ),
    "eidos.core.index.graph.traversal": (
        "compute_governance_health",
        "execute_k_hop_traversal",
        "query_spec_catalog_in_db",
        "compute_delta_impact_in_db",
        "resolve_blast_radius_targets",
        "execute_incoming_references",
        "resolve_symbol_or_path_in_db",
    ),
    "eidos.core.index.sync.spec_edges": (
        "rebuild_spec_edges",
        "delete_spec_fts_rows",
        "index_test_bindings",
        "prune_stale_test_binding_edges",
    ),
    "eidos.core.index.context.models": (
        "STOP_WORDS",
        "TIER_TOKEN_BUDGETS",
        "COCHANGE_TIER_CAPS",
        "ArchitecturalContextSlice",
        "TieredContextSlice",
        "collect_component_decisions",
        "format_decisions_markdown",
        "render_slice_markdown",
        "enforce_token_budget",
    ),
}


def _resolve_module_source_path(repo_root: Path, mod_name: str) -> Path:
    """Resolve a dotted module path to its ``.py`` file or package ``__init__.py``."""
    rel_base = repo_root / "src" / mod_name.replace(".", "/")
    py_file = rel_base.with_suffix(".py")
    if py_file.is_file():
        return py_file
    init_file = rel_base / "__init__.py"
    if init_file.is_file():
        return init_file
    return py_file


def _collect_all_eidos_imports(file_path: Path, current_module: str, *, include_local: bool = True) -> set[str]:
    """Collect ``eidos.*`` imports (including ``importlib.import_module`` targets when ``include_local=True``)."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    pkg_parts = current_module.split(".") if file_path.name == "__init__.py" else current_module.split(".")[:-1]
    nodes = ast.walk(tree) if include_local else tree.body
    imported: set[str] = set()
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("eidos."):
                    imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: len(pkg_parts) - (node.level - 1)]
                mod_name = ".".join([*base, node.module]) if node.module else ".".join(base)
            else:
                mod_name = node.module or ""
            if mod_name.startswith("eidos."):
                imported.add(mod_name)
                for alias in node.names:
                    if alias.name != "*":
                        imported.add(f"{mod_name}.{alias.name}")
        elif (
            include_local
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "import_module"
            and node.args
        ):
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and arg0.value.startswith("eidos."):
                imported.add(arg0.value)
    return imported


def _collect_public_top_level_defs(file_path: Path) -> set[str]:
    """Return every non-``_`` top-level function, class, or constant defined in ``file_path``."""
    tree = ast.parse(file_path.read_text(encoding="utf-8"))
    public_defs: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                public_defs.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and not target.id.startswith("_"):
                    public_defs.add(target.id)
        elif (
            isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and not node.target.id.startswith("_")
        ):
            public_defs.add(node.target.id)
    return public_defs


def _find_cycle(adj: dict[str, set[str]]) -> list[str] | None:
    """Return a directed cycle path if ``adj`` is cyclic, else ``None``."""
    state: dict[str, int] = {}
    stack: list[str] = []

    def _dfs(node: str) -> list[str] | None:
        state[node] = 1
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in adj:
                continue
            st = state.get(nxt, 0)
            if st == 1:
                return [*stack[stack.index(nxt) :], nxt]
            if st == 0:
                cyc = _dfs(nxt)
                if cyc is not None:
                    return cyc
        stack.pop()
        state[node] = 2
        return None

    for n in sorted(adj):
        if state.get(n, 0) == 0:
            cyc = _dfs(n)
            if cyc is not None:
                return cyc
    return None


def test_decomposed_core_pipeline_facades_and_acyclic_imports() -> None:
    """Verify INV-DECOMPOSED-CORE-PIPELINE-FACADES: facade parity, shared caches, <1,200 LOC, acyclic imports, and zero boundary violations."""
    repo_root = Path(__file__).resolve().parent.parent
    eidos_dir = repo_root / "eidos"

    all_decomposed_modules: list[str] = []
    for _cmp_id, facade_mod, submods in DECOMPOSED_FACADE_GROUPS:
        all_decomposed_modules.append(facade_mod)
        all_decomposed_modules.extend(submods)
    all_decomposed_modules = list(dict.fromkeys(all_decomposed_modules))

    # 1. Every decomposed facade and internal submodule exists on disk and stays strictly below 1,200 LOC.
    for mod_name in all_decomposed_modules:
        py_path = _resolve_module_source_path(repo_root, mod_name)
        assert py_path.is_file(), f"Missing decomposed module file: {py_path}"
        line_count = len(py_path.read_text(encoding="utf-8").splitlines())
        assert line_count < MAX_DECOMPOSED_LOC, (
            f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: {py_path.relative_to(repo_root)} has {line_count} LOC "
            f"(must be < {MAX_DECOMPOSED_LOC})"
        )

    # 2. Every owning CMP-* spec registers its decomposed submodules in source_path.
    comp_specs: dict[str, set[str]] = {}
    for spec_path in sorted((eidos_dir / "architecture" / "components").glob("*.md")):
        doc = parse_spec_file(spec_path)
        cid = str(doc.frontmatter.get("id", "")).strip()
        sp = doc.frontmatter.get("source_path")
        entries = [sp] if isinstance(sp, str) else list(sp or [])
        comp_specs[cid] = {str(e).replace("\\", "/").strip("/") for e in entries}

    for cmp_id, facade_mod, submods in DECOMPOSED_FACADE_GROUPS:
        declared_paths = comp_specs.get(cmp_id, set())
        for mod_name in (facade_mod, *submods):
            expected_rel = _resolve_module_source_path(repo_root, mod_name).relative_to(repo_root).as_posix()
            assert expected_rel in declared_paths, (
                f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: {cmp_id} missing {expected_rel} in source_path"
            )

    # 3. Primary facade modules preserve 100% backwards-compatible re-exports (dynamic + explicit) without private __all__ leakage.
    for _cmp_id, facade_name, submods in DECOMPOSED_FACADE_GROUPS:
        facade_mod = importlib.import_module(facade_name)
        facade_all = getattr(facade_mod, "__all__", None)
        if facade_all is not None:
            leaked_private = [s for s in facade_all if str(s).startswith("_")]
            assert not leaked_private, (
                f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: {facade_name}.__all__ leaks private symbols: {leaked_private}"
            )
        for submod_name in submods:
            submod = importlib.import_module(submod_name)
            sub_py = _resolve_module_source_path(repo_root, submod_name)
            dynamic_public = _collect_public_top_level_defs(sub_py)
            contract_syms = set(FACADE_EXPORT_CONTRACTS.get(facade_name, {}).get(submod_name, ()))
            for sym in sorted(dynamic_public | contract_syms):
                assert hasattr(submod, sym), f"Submodule {submod_name} missing expected symbol {sym}"
                if (facade_name, sym) in WRAPPED_FACADE_HOOKS:
                    assert hasattr(facade_mod, sym), f"Facade {facade_name} missing wrapped symbol {sym}"
                    f_fn = getattr(facade_mod, sym)
                    s_fn = getattr(submod, sym)
                    assert callable(f_fn) and callable(s_fn)
                    f_params = list(inspect.signature(f_fn).parameters.values())
                    s_params = [
                        p
                        for p in inspect.signature(s_fn).parameters.values()
                        if not (
                            p.kind == inspect.Parameter.KEYWORD_ONLY
                            and (p.name.startswith("_") or p.name == "default_indexer_factory")
                            and p.name not in inspect.signature(f_fn).parameters
                        )
                    ]
                    assert [(p.name, p.default) for p in f_params] == [(p.name, p.default) for p in s_params], (
                        f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: Signature mismatch on wrapped hook {facade_name}.{sym}"
                    )
                else:
                    assert hasattr(facade_mod, sym), f"Facade {facade_name} missing re-exported symbol {sym}"
                    f_val = getattr(facade_mod, sym)
                    s_val = getattr(submod, sym)
                    assert f_val is s_val, (
                        f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: {facade_name}.{sym} must reference the exact "
                        f"object from {submod_name}.{sym} (no split state or drifted copies)"
                    )

    for (facade_name, sym), submod_name in WRAPPED_FACADE_HOOKS.items():
        facade_mod = importlib.import_module(facade_name)
        submod = importlib.import_module(submod_name)
        assert callable(getattr(facade_mod, sym)) and callable(getattr(submod, sym))

    for facade_name, primary_syms in FACADE_PRIMARY_SURFACE.items():
        facade_mod = importlib.import_module(facade_name)
        for sym in primary_syms:
            assert hasattr(facade_mod, sym), f"Facade {facade_name} missing primary symbol {sym}"

    ast_idx_cls = importlib.import_module("eidos.core.index.ast.indexer").AstGrepIndexer
    for method_name in ("extract_symbols", "extract_references", "list_test_functions", "extract_imports"):
        assert callable(getattr(ast_idx_cls, method_name))

    # Verify ALL shared mutable caches/locks preserve exact object identity across facades and submodules.
    sem_facade = importlib.import_module("eidos.core.index.semantic")
    sem_model = importlib.import_module("eidos.core.index.semantic.model")
    sem_sync = importlib.import_module("eidos.core.index.semantic.sync")
    assert sem_facade._SESSION_CACHE is sem_model._SESSION_CACHE
    assert sem_facade._CUSTOM_ENCODE_FNS is sem_model._CUSTOM_ENCODE_FNS
    assert sem_facade._CUSTOM_ENCODE_FNS is sem_sync._CUSTOM_ENCODE_FNS

    proj_facade = importlib.import_module("eidos.core.workspace.project")
    proj_git = importlib.import_module("eidos.core.workspace.project_git")
    assert proj_facade._SUBPROJECT_ROOTS_CACHE is proj_git._SUBPROJECT_ROOTS_CACHE
    assert proj_facade._SUBPROJECT_ROOTS_LOCK is proj_git._SUBPROJECT_ROOTS_LOCK

    sync_facade = importlib.import_module("eidos.core.index.sync")
    code_graph = importlib.import_module("eidos.core.index.sync.code_graph")
    spec_edges = importlib.import_module("eidos.core.index.sync.spec_edges")
    test_bindings_index = importlib.import_module("eidos.core.index.sync.test_bindings_index")
    assert sync_facade._SOURCE_AST_MEM_CACHE is code_graph._SOURCE_AST_MEM_CACHE
    assert sync_facade._TEST_BINDING_MEM_CACHE is code_graph._TEST_BINDING_MEM_CACHE
    assert spec_edges._SOURCE_AST_MEM_CACHE is code_graph._SOURCE_AST_MEM_CACHE
    assert spec_edges._TEST_BINDING_MEM_CACHE is code_graph._TEST_BINDING_MEM_CACHE
    assert test_bindings_index._SOURCE_AST_MEM_CACHE is code_graph._SOURCE_AST_MEM_CACHE
    assert test_bindings_index._TEST_BINDING_MEM_CACHE is code_graph._TEST_BINDING_MEM_CACHE

    # 4a. Acyclic top-level import DAG across the entire src/eidos/ package tree (catches transitive cycles too).
    src_root = repo_root / "src"
    all_src_mods: dict[str, Path] = {}
    for py_file in sorted((src_root / "eidos").rglob("*.py")):
        rel_parts = list(py_file.relative_to(src_root).with_suffix("").parts)
        if rel_parts[-1] == "__init__":
            rel_parts = rel_parts[:-1]
        all_src_mods[".".join(rel_parts)] = py_file
    full_top_adj: dict[str, set[str]] = {m: set() for m in all_src_mods}
    for mod_name, py_file in all_src_mods.items():
        for imp in _collect_all_eidos_imports(py_file, mod_name, include_local=False):
            if imp in full_top_adj and imp != mod_name:
                full_top_adj[mod_name].add(imp)
    top_cycle = _find_cycle(full_top_adj)
    assert top_cycle is None, (
        f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: Top-level circular import detected: {' -> '.join(top_cycle)}"
    )

    # 4b. Acyclic import DAG across all decomposed modules (including function-local & importlib imports,
    # excluding the single documented DEC-ARCH-MODULAR-COMPONENT-COHESION PEP 562 __getattr__ compat shim).
    pep562_compat_edges = {
        ("eidos.core.index.ast.indexer", "eidos.core.index.ast_diff"),
    }
    decomposed_set = set(all_decomposed_modules)
    adj: dict[str, set[str]] = {m: set() for m in all_decomposed_modules}
    for mod_name in all_decomposed_modules:
        py_path = _resolve_module_source_path(repo_root, mod_name)
        for imp in _collect_all_eidos_imports(py_path, mod_name, include_local=True):
            if imp in decomposed_set and imp != mod_name and (mod_name, imp) not in pep562_compat_edges:
                adj[mod_name].add(imp)
    cycle = _find_cycle(adj)
    assert cycle is None, f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: Circular import detected: {' -> '.join(cycle)}"

    # Submodules must never import back from their primary facade module.
    for _cmp_id, facade_mod, submods in DECOMPOSED_FACADE_GROUPS:
        for submod in submods:
            assert facade_mod not in adj[submod], (
                f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: Submodule {submod} imports back from facade {facade_mod}"
            )

    # 5. Zero import_boundaries violations on the live repository.
    boundary_errors, _ = evaluate_import_boundaries(eidos_dir, repo_root=repo_root)
    assert not boundary_errors, (
        f"INV-DECOMPOSED-CORE-PIPELINE-FACADES: import_boundaries violations found: {boundary_errors}"
    )


def test_facade_monkeypatch_propagation_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify monkeypatching primary facade attributes propagates cleanly into extracted submodules."""

    import eidos.core.index.ast.indexer as ast_idx_mod
    import eidos.core.index.semantic as sem_mod

    # 1. semantic.py -> semantic_model.py / semantic_sync.py forwarding hooks
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / ".cache").mkdir(parents=True)

    custom_model_dir = tmp_path / "custom_model"
    monkeypatch.setattr(
        sem_mod,
        "is_semantic_runtime_available",
        lambda: {"onnxruntime": True, "tokenizers": True, "numpy": True, "available": True},
    )
    monkeypatch.setattr(sem_mod, "resolve_semantic_model_dir", lambda _d: custom_model_dir)
    st = sem_mod.get_semantic_index_status(None, eidos_dir)
    assert st["model_dir"] == str(custom_model_dir)
    assert st["state"] == "not_provisioned"
    assert st["max_inline_refresh"] == 10

    # 2. ast_indexer.py -> ast_test_spans.py default indexer forwarding
    called: list[bool] = []
    real_factory = ast_idx_mod.get_ast_indexer

    def _tracked_factory():
        called.append(True)
        return real_factory()

    monkeypatch.setattr(ast_idx_mod, "get_ast_indexer", _tracked_factory)
    inv_map, _imports, _digest, _raw = ast_idx_mod.extract_test_file_cache_payload(
        "tests/test_sample.py",
        "def test_ok():\n    assert True\n",
    )
    assert called == [True]
    assert inv_map == {}


def test_memory_overlaps_edge_cases_and_fallback(tmp_path: Path, monkeypatch) -> None:
    """Exercise defensive guards and BM25/semantic fallback paths in memory_overlaps.py."""
    import sqlite3
    import struct

    import eidos.core.index.semantic as sem_mod
    from eidos.core.index.graph.storage import ensure_cache_schema
    from eidos.core.lifecycle.memory import overlaps as ov_mod

    # Empty active_entries short-circuits cleanly.
    assert ov_mod._audit_overlaps_for_active_memories(None, []) == ([], [])

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_cache_schema(conn)

    # Punctuation-only query short-circuits BM25 scan cleanly.
    assert ov_mod._scan_bm25_overlaps(conn, "!!!") == {"duplicate_memories": [], "spec_overlaps": []}

    # SQLite errors in BM25 scan degrade gracefully to empty results.
    class _BrokenConn:
        def execute(self, *_a, **_kw):
            raise sqlite3.OperationalError("forced error")

    assert ov_mod._scan_bm25_overlaps(_BrokenConn(), "billing payment") == {
        "duplicate_memories": [],
        "spec_overlaps": [],
    }

    # Seed two active memories (MEM-A and MEM-B) into entities + specs_fts.
    for mid, title in (("MEM-A", "Alpha Note"), ("MEM-B", "Beta Note")):
        conn.execute(
            "INSERT INTO entities (id, type, title, status, file_path, data_json) VALUES (?, 'agent/memory', ?, 'active', ?, '{}');",
            (mid, title, f"eidos/memory/{mid.lower()}.md"),
        )
        conn.execute(
            "INSERT INTO specs_fts (entity_id, title, jtbd_or_rule, body_text, symbols) VALUES (?, ?, ?, ?, '');",
            (mid, title, title, title),
        )
    conn.commit()

    # Partial embeddings (< expected_count) cause _load_normalized_spec_embeddings to return None.
    vec4 = struct.pack("<2f", 1.0, 0.0)
    conn.execute(
        "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES ('MEM-A', 's1', 'm', ?);",
        (vec4,),
    )
    conn.commit()
    monkeypatch.setattr(sem_mod, "is_semantic_index_complete", lambda _c: True)
    assert ov_mod._load_normalized_spec_embeddings(conn) is None

    # Corrupted (non-4-byte-aligned) embedding blob returns None.
    conn.execute(
        "INSERT INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES ('MEM-B', 's2', 'm', ?);",
        (b"\x01\x02\x03",),
    )
    conn.commit()
    assert ov_mod._load_normalized_spec_embeddings(conn) is None

    # Mismatched expected_blob_len returns None.
    conn.execute("UPDATE spec_embeddings SET embedding = ? WHERE entity_id = 'MEM-B';", (vec4,))
    conn.commit()
    assert ov_mod._load_normalized_spec_embeddings(conn, expected_blob_len=16) is None

    # Mixed embedding dimensions across rows returns None.
    vec3 = struct.pack("<3f", 1.0, 0.0, 0.0)
    conn.execute("UPDATE spec_embeddings SET embedding = ? WHERE entity_id = 'MEM-B';", (vec3,))
    conn.commit()
    assert ov_mod._load_normalized_spec_embeddings(conn) is None

    # Zero-norm query vector in _scan_precomputed_semantic_overlaps returns None.
    class _ZeroEngine:
        def encode_texts(self, _texts, is_query: bool = False):
            return [struct.pack("<2f", 0.0, 0.0)]

    monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: _ZeroEngine())
    assert ov_mod._scan_precomputed_semantic_overlaps(conn, tmp_path, "alpha") is None

    # Valid query vector with inconsistent stored embeddings returns None cleanly.
    class _UnitEngine:
        def encode_texts(self, _texts, is_query: bool = False):
            return [vec4]

    monkeypatch.setattr(sem_mod, "get_semantic_engine", lambda _d: _UnitEngine())
    assert ov_mod._scan_precomputed_semantic_overlaps(conn, tmp_path, "alpha") is None

    # Audit fallback handles semantic loader errors and blank title/summary entries cleanly.
    monkeypatch.setattr(
        ov_mod,
        "_load_normalized_spec_embeddings",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("forced semantic loader error")),
    )
    dups, ovs = ov_mod._audit_overlaps_for_active_memories(
        conn,
        [{"id": "MEM-BLANK", "title": "", "summary": ""}],
        use_semantic=True,
    )
    assert dups == [] and ovs == []
    conn.close()


def test_ast_indexer_delegation_shims() -> None:
    """Exercise AstGrepIndexer static/class delegation shims to ast_references and ast_test_spans."""
    from ast_grep_py import SgRoot

    from eidos.core.index.ast.indexer import AstGrepIndexer

    indexer = AstGrepIndexer()

    py_root = SgRoot("class Billing:\n    def charge(self):\n        return run_worker()\n", "python").root()
    fn_node = py_root.find(kind="function_definition")
    assert fn_node is not None
    assert AstGrepIndexer._enclosing_class_name(fn_node, "python") == "Billing"
    call_node = py_root.find(kind="call")
    assert call_node is not None
    assert AstGrepIndexer._enclosing_caller_symbol(call_node, "python") == "Billing.charge"
    callee = call_node.field("function")
    assert callee is not None
    assert AstGrepIndexer._resolve_callee_node_name(callee) == "run_worker"

    refs = indexer._extract_sg_references_from_block("def caller():\n    helper_fn()\n", "python")
    assert any(r.referenced_symbol == "helper_fn" for r in refs)

    ts_root = SgRoot("it('handles refunds', () => { expect(1).toBe(1); });\n", "typescript").root()
    ts_call = ts_root.find(kind="call_expression")
    assert ts_call is not None
    assert AstGrepIndexer._extract_ts_test_call_title(ts_call) == "handles refunds"

    go_src = 'package p\nfunc TestCalc(t *testing.T) {\n\tt.Run("sub", func(t *testing.T) {})\n}\n'
    go_root = SgRoot(go_src, "go").root()
    go_fn = go_root.find(kind="function_declaration")
    assert go_fn is not None
    subtests = AstGrepIndexer._extract_go_subtests(go_fn, go_src.splitlines())
    assert any(name == "sub" for name, *_ in subtests)


def test_inv_spec_validator_modular_decomposition() -> None:
    """INV-SPEC-VALIDATOR-MODULAR-DECOMPOSITION: acyclic SpecValidator modules (< 1,200 LOC) and < 500 LOC core functions."""
    from eidos.core.spec import references, test_bindings, validator

    assert validator.is_entity_id is references.is_entity_id
    assert validator._extract_prefixes_from_schema is references.extract_prefixes_from_schema
    assert validator._DYNAMIC_ENTITY_ID_PREFIXES is references._DYNAMIC_ENTITY_ID_PREFIXES
    assert validator.SpecValidator._TEST_SYMBOL_CACHE is test_bindings.TEST_SYMBOL_CACHE

    repo_root = Path(__file__).resolve().parents[1]
    validator_files = (
        repo_root / "src" / "eidos" / "core" / "spec" / "validator.py",
        repo_root / "src" / "eidos" / "core" / "spec" / "references.py",
        repo_root / "src" / "eidos" / "core" / "spec" / "test_bindings.py",
    )
    for mod_path in validator_files:
        loc = len(mod_path.read_text(encoding="utf-8").splitlines())
        assert loc < MAX_DECOMPOSED_LOC, f"{mod_path.name} exceeded {MAX_DECOMPOSED_LOC} LOC: {loc}"

    for leaf_path in validator_files[1:]:
        tree = ast.parse(leaf_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "eidos.core.spec.validator", f"Reverse import in {leaf_path.name}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "eidos.core.spec.validator", f"Reverse import in {leaf_path.name}"

    function_capped_files = (
        *validator_files,
        repo_root / "src" / "eidos" / "core" / "index" / "ast" / "indexer.py",
        repo_root / "src" / "eidos" / "portal" / "generator.py",
        repo_root / "src" / "eidos" / "core" / "index" / "http" / "ast_http.py",
    )
    for mod_path in function_capped_files:
        tree = ast.parse(mod_path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                fn_loc = (node.end_lineno or node.lineno) - node.lineno + 1
                assert fn_loc < 500, f"{mod_path.name}::{node.name} exceeded 500 LOC ({fn_loc})"


def test_decomposed_backend_submodule_edge_cases(tmp_path: Path) -> None:
    """Exercise edge-case branches in newly decomposed delta_verifier, surface_extract, and explorations submodules."""
    import os

    from eidos.core.lifecycle.delta_verifier import (
        detect_delta_conflicts,
        is_delta_ready_to_apply,
        verify_delta_mutations,
    )
    from eidos.core.spec.surface_extract import (
        _iter_public_surface_code_files,
        _strip_public_surface_generics,
    )
    from eidos.portal.explorations import (
        _extract_subsection_summary,
        _first_subsection_paragraph,
        _scan_any_heading_sections,
    )

    # 1. surface_extract: Rust turbofish `::<Nested<T>>`, spaced/nested `[...]`, and code walker defaults/symlinks.
    assert _strip_public_surface_generics("Vec::<Option<Vec<u8>>>::new") == "Vec::new"
    assert _strip_public_surface_generics("Map[ Key[Val] ]") == "Map"
    assert _strip_public_surface_generics("Array[0]") == "Array[0]"

    walk_root = tmp_path / "surface_walk"
    walk_root.mkdir()
    outside = tmp_path / "outside_escape.py"
    outside.write_text("def escaped(): pass\n", encoding="utf-8")
    (walk_root / "ok.py").write_text("def ok(): pass\n", encoding="utf-8")
    try:
        os.symlink(outside, walk_root / "escape.py")
        os.symlink(tmp_path / "nonexistent_target.py", walk_root / "broken.py")
    except OSError:
        pass
    walked = _iter_public_surface_code_files(walk_root, allowed_roots=None)
    assert [p.name for p in walked] == ["ok.py"]

    # 2. explorations: empty bodies, leading/trailing AsciiDoc tables, attribute/comment lines, and nested headings.
    assert _scan_any_heading_sections("") == []
    assert _extract_subsection_summary("", "Hypothesis") == ""
    assert _first_subsection_paragraph("| A | B |\n| --- | --- |\n") == ""
    assert (
        _first_subsection_paragraph(
            "| Col |\n| --- |\n\n<!-- skipped comment -->\n### Sub\nFirst paragraph line.\n\nSecond ignored.\n"
        )
        == "First paragraph line."
    )
    assert _first_subsection_paragraph("Lead line.\n| Cell |\n| --- |\n") == "Lead line."
    assert _first_subsection_paragraph("Lead line.\n### Next\nTrailing.\n") == "Lead line."

    # 3. delta_verifier: remove on capability/policy (active, deprecated, failing expect), is_delta_ready_to_apply
    #    error-path matching & live schema rejection, and detect_delta_conflicts malformed-doc resilience.
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "business" / "capabilities").mkdir(parents=True)
    (eidos_dir / "deltas").mkdir(parents=True)

    active_cap = eidos_dir / "business" / "capabilities" / "active.md"
    active_cap.write_text(
        "---\ntype: business/capability\nid: CAP-ACTIVE\ntitle: Active Cap\nstatus: active\n---\n# Active\n",
        encoding="utf-8",
    )
    dep_cap = eidos_dir / "business" / "capabilities" / "deprecated.md"
    dep_cap.write_text(
        "---\ntype: business/capability\nid: CAP-DEP\ntitle: Dep Cap\nstatus: deprecated\n---\n# Dep\n",
        encoding="utf-8",
    )

    dlt_remove = eidos_dir / "deltas" / "dlt-2026-901-remove-caps.md"
    dlt_remove.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-901-REMOVE-CAPS\n"
        "title: Remove Capabilities Edge Cases\n"
        "status: proposed\n"
        "kind: deprecation\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: eidos/business/capabilities/active.md\n"
        "  - operation: remove\n"
        "    target: eidos/business/capabilities/deprecated.md\n"
        "  - operation: remove\n"
        "    target: eidos/business/capabilities/deprecated.md\n"
        "    expect:\n"
        "      frontmatter:\n"
        "        status: retired\n"
        "  - operation: remove\n"
        "    target: CAP-MISSING\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['never-there']\n"
        "  - operation: remove\n"
        "    target: eidos/architecture/components/missing.md\n"
        "    expect:\n"
        "      body:\n"
        "        contains: ['never-there']\n"
        "---\n"
        "# SpecDelta\n",
        encoding="utf-8",
    )
    ok_rm, _, rep_rm = verify_delta_mutations(eidos_dir, dlt_remove.as_posix())
    assert ok_rm is False and rep_rm is not None
    statuses = [item.status for item in rep_rm.mutations]
    assert statuses == ["ACTIVE_NOT_DEPRECATED", "DEPRECATED", "UNMODIFIED", "UNMODIFIED", "UNMODIFIED"]

    # is_delta_ready_to_apply: schema_error_paths absolute & relative match, plus schema_error_paths=None invalid doc.
    dlt_ready = eidos_dir / "deltas" / "dlt-2026-902-ready.md"
    dlt_ready.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-902-READY\n"
        "title: Ready Delta\n"
        "status: proposed\n"
        "kind: deprecation\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: eidos/business/capabilities/deprecated.md\n"
        "---\n"
        "# Ready\n",
        encoding="utf-8",
    )
    assert (
        is_delta_ready_to_apply(
            eidos_dir,
            "DLT-2026-902-READY",
            schema_error_paths=[str(dlt_ready.resolve())],
        )
        is None
    )
    assert (
        is_delta_ready_to_apply(
            eidos_dir,
            "DLT-2026-902-READY",
            schema_error_paths=["eidos/deltas/dlt-2026-902-ready.md"],
        )
        is None
    )

    dlt_invalid = eidos_dir / "deltas" / "dlt-2026-903-invalid.md"
    dlt_invalid.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-903-INVALID\n"
        "title: Invalid Kind Delta\n"
        "status: proposed\n"
        "kind: totally-bogus-kind\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: eidos/business/capabilities/deprecated.md\n"
        "---\n"
        "# Invalid\n",
        encoding="utf-8",
    )
    assert is_delta_ready_to_apply(eidos_dir, "DLT-2026-903-INVALID", schema_error_paths=None) is None

    # detect_delta_conflicts: skips README.md, non-delta docs, non-list mutations, non-dict items, and empty targets.
    (eidos_dir / "deltas" / "README.md").write_text("# Readme\n", encoding="utf-8")
    (eidos_dir / "deltas" / "not-a-delta.md").write_text(
        "---\ntype: business/capability\nid: CAP-STRAY\ntitle: Stray\nstatus: active\n---\n# Stray\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-904-bad-muts.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-904-BAD-MUTS\n"
        "title: Bad Mutations\n"
        "status: proposed\n"
        "mutations: not-a-list\n"
        "---\n"
        "# Bad\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "dlt-2026-905-mixed-muts.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-905-MIXED-MUTS\n"
        "title: Mixed Mutations\n"
        "status: proposed\n"
        "mutations:\n"
        "  - just-a-string\n"
        "  - operation: modify\n"
        "    target: ''\n"
        "---\n"
        "# Mixed\n",
        encoding="utf-8",
    )
    conflicts = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
    assert isinstance(conflicts, dict) and conflicts["has_direct_conflicts"] is True
    assert conflicts["direct_target_conflicts"]
