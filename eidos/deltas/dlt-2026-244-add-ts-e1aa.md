---
type: delta/mutation
id: DLT-2026-244-ADD-TS-E1AA
title: "Add TS/JS Path Alias Resolution, Consumer Precision, Boundaries-Only Drift, and Platform Hardening"
status: applied
intent:
  kind: feature
  motivation: "Resolve TypeScript/JavaScript tsconfig.json and jsconfig.json path aliases into code_couplings, import_boundaries, and reverse test imports; eliminate false JS/TS re-export and unexported-helper symbol_removed advisories in untouched_consumers; enable progressive brownfield adoption via drift.checks.spec_coverage, eidos drift --boundaries-only, advisory unanalyzed_owned_files, unresolved JS/TS import diagnostics, and full boundary evidence with explicit truncation notices; and harden Git < 2.40 .gitattributes isolation and cross-platform Linux/Windows execution."
mutations:
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Add strictly acyclic <1,200 LOC leaf module src/eidos/core/index/sync/ts_config.py (parse_jsonc, TsPathRule, TsConfig, TsConfigContext, UnresolvedJsTsImportsSummary, discover_ts_config_context, discover_package_json_dependencies), graduate DEC-INDEX-TS-PATH-ALIAS-RESOLUTION, extend polyglot_manifests.py dirty-checking and Phase 6 refresh for tsconfig.json/jsconfig.json and repo-local extends targets, extend polyglot_imports.py (PolyglotImportContext.ts_context, resolve_import_target_file(s), build_reverse_test_import_map, collect_unresolved_js_ts_imports) with ESM extension remapping, and preserve 100% identity re-export parity on code_graph.py."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/sync/ts_config.py"
        decisions.id:
          - "DEC-INDEX-TS-PATH-ALIAS-RESOLUTION"
      body:
        contains:
          - "parse_jsonc"
          - "discover_ts_config_context"
          - "collect_unresolved_js_ts_imports"
          - "INV-INDEX-TS-PATH-ALIASES"
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
    details: "Broaden JS/TS explicit and wildcard re-export extraction in boundary_symbol_map (ast_diff.py) from index.* barrels to all JS/TS modules (.ts, .tsx, .mts, .cts, .js, .jsx, .mjs, .cjs)."
    expect:
      body:
        contains:
          - "INV-DRIFT-TS-CONSUMER-PRECISION"
          - "boundary_symbol_map"
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    details: "Emit full deterministic boundary_violations[].evidence plus total_evidence (removing silent [:10] slicing) in evaluate_import_boundaries and export format_evidence_preview and format_boundary_violation_message."
    expect:
      body:
        contains:
          - "format_evidence_preview"
          - "format_boundary_violation_message"
          - "total_evidence"
  - operation: modify
    target: CMP-SPEC-VALIDATOR
    details: "Add boundaries_only: bool = False fast path to SpecValidator.validate_directory (enforcing import_boundaries/ratchet_baseline while skipping public_surface, contract_parity, mermaid, markdown_dialect, and deprecated_references checks) and route boundary diagnostics through format_boundary_violation_message."
    expect:
      body:
        contains:
          - "boundaries_only"
          - "spec_coverage"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Add drift.checks.spec_coverage (error | warn | off, default error) across DriftChecksConfig, _ALL_LEAF_KEYS, STARTER_CONFIG_YAML, _build_config_from_dict, and assets/schemas/config/eidos-config.v1.schema.yaml."
    expect:
      body:
        contains:
          - "spec_coverage"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Graduate DEC-WORKSPACE-GIT-PRE240-ATTR-ISOLATION and bind INV-VCS-GIT-PRE240-ATTR-ISOLATION: isolate Git < 2.40 source_ref .gitattributes via temporary GIT_INDEX_FILE (_check_attr_from_source_ref_index) without leaking working-tree attributes and include st_size + bounded <=64 KiB blake2b .gitignore digests in _subproject_cache_signature."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WORKSPACE-GIT-PRE240-ATTR-ISOLATION"
        invariants.id:
          - "INV-VCS-GIT-PRE240-ATTR-ISOLATION"
      body:
        contains:
          - "DEC-WORKSPACE-GIT-PRE240-ATTR-ISOLATION"
          - "INV-VCS-GIT-PRE240-ATTR-ISOLATION"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Graduate DEC-VCS-TS-CONSUMER-PRECISION and DEC-VCS-BOUNDARIES-ONLY-AND-UNANALYZED-ADVISORY: add JS/TS re-export preservation, unexported helper filtering, and Tree-sitter named-import/case-sensitive consumer precision (consumers.py, structural.py); wire drift.checks.spec_coverage, detect_drift(..., boundaries_only=False), build_spec_coverage_warnings, strictly advisory unanalyzed_owned_files, unresolved JS/TS import warnings, and truncation-aware evidence previews across drift.py, drift_stages.py, and report.py (<1,200 LOC, detect_drift <300 lines)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-VCS-TS-CONSUMER-PRECISION"
          - "DEC-VCS-BOUNDARIES-ONLY-AND-UNANALYZED-ADVISORY"
      body:
        contains:
          - "boundaries_only"
          - "unanalyzed_owned_files"
          - "build_spec_coverage_warnings"
          - "INV-DRIFT-TS-CONSUMER-PRECISION"
          - "INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS"
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
    details: "Expose --boundaries-only on eidos drift, render truncation-aware boundary violation previews (soft_wrap=True) and Rich-escaped unanalyzed_owned_files, emit boundaries_only, full evidence + total_evidence, and unanalyzed_owned_files in single-project and monorepo JSON payloads."
    expect:
      body:
        contains:
          - "boundaries_only"
          - "unanalyzed_owned_files"
          - "total_evidence"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.2.0 documenting eidos drift --boundaries-only, drift.checks.spec_coverage, boundaries_only, unanalyzed_owned_files, and boundary_violations[].total_evidence."
    expect:
      frontmatter:
        version: "4.2.0"
      body:
        contains:
          - "--boundaries-only"
          - "unanalyzed_owned_files"
          - "total_evidence"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Extend CAP-AST-CODE-GRAPH (1.28.0) with native TS/JS tsconfig.json/jsconfig.json path alias resolution, manifest dirty checking, and unresolved alias/local import diagnostics under INV-INDEX-TS-PATH-ALIASES."
    expect:
      frontmatter:
        version: "1.28.0"
        technical.invariants.id:
          - "INV-INDEX-TS-PATH-ALIASES"
      body:
        contains:
          - "INV-INDEX-TS-PATH-ALIASES"
  - operation: add
    target: INV-INDEX-TS-PATH-ALIASES
    details: "Bind INV-INDEX-TS-PATH-ALIASES to tests/test_ts_path_aliases.py::test_saraab_nextjs_path_alias_coupling_and_boundaries under CAP-AST-CODE-GRAPH."
    expect:
      frontmatter:
        rule: "tsconfig.json"
        test_binding: "tests/test_ts_path_aliases.py::test_saraab_nextjs_path_alias_coupling_and_boundaries"
  - operation: modify
    target: CAP-DRIFT-DETECTION
    details: "Extend CAP-DRIFT-DETECTION (1.25.0) with JS/TS consumer precision (INV-DRIFT-TS-CONSUMER-PRECISION) and boundaries-only mode, drift.checks.spec_coverage, unanalyzed_owned_files, full evidence previews, and unresolved JS/TS import warnings (INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS)."
    expect:
      frontmatter:
        version: "1.25.0"
        technical.invariants.id:
          - "INV-DRIFT-TS-CONSUMER-PRECISION"
          - "INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS"
      body:
        contains:
          - "INV-DRIFT-TS-CONSUMER-PRECISION"
          - "INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS"
  - operation: add
    target: INV-DRIFT-TS-CONSUMER-PRECISION
    details: "Bind INV-DRIFT-TS-CONSUMER-PRECISION to tests/test_ts_consumers_reexports.py::test_named_import_precision_alias_namespace_and_case_sensitivity under CAP-DRIFT-DETECTION."
    expect:
      frontmatter:
        rule: "boundary_symbol_map"
        test_binding: "tests/test_ts_consumers_reexports.py::test_named_import_precision_alias_namespace_and_case_sensitivity"
  - operation: add
    target: INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS
    details: "Bind INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS to tests/test_drift_saraab_ux.py::test_fix3_boundaries_only_cli_and_engine_workflow under CAP-DRIFT-DETECTION."
    expect:
      frontmatter:
        rule: "--boundaries-only"
        test_binding: "tests/test_drift_saraab_ux.py::test_fix3_boundaries_only_cli_and_engine_workflow"
  - operation: add
    target: INV-VCS-GIT-PRE240-ATTR-ISOLATION
    details: "Bind INV-VCS-GIT-PRE240-ATTR-ISOLATION to tests/test_bug_hunt_v42_vcs.py::test_git_pre_240_check_attr_source_fallback_isolates_working_tree_gitattributes under CMP-PROJECT-RESOLVER."
    expect:
      frontmatter:
        rule: "GIT_INDEX_FILE"
        test_binding: "tests/test_bug_hunt_v42_vcs.py::test_git_pre_240_check_attr_source_fallback_isolates_working_tree_gitattributes"
vcs:
  branch: main
  base_commit: ab792ba0ad3d33af9c5107ebc699129ff1f9a371
---
# SpecDelta: Add TS/JS Path Alias Resolution, Consumer Precision, Boundaries-Only Drift, and Platform Hardening

## Problem Statement
Real-world TypeScript/Next.js brownfield trials and Debian 12 / Windows CI runs surfaced five high-impact gaps:
1. **Unresolved TS/JS Path Aliases**: Imports such as `@/lib/supabase/admin` configured in JSONC `tsconfig.json` / `jsconfig.json` (`paths`, `baseUrl`, `extends`, `${configDir}`) did not resolve in `polyglot_imports.py`, blinding `code_couplings`, `import_boundaries`, `untouched_consumers`, and reverse test imports without emitting any unresolved-import diagnostic.
2. **False `symbol_removed` Consumer Noise**: Moving exported types/classes into sibling non-`index.*` re-export files (`export type { ... } from './types'`) or removing unexported JS/TS helpers triggered spurious `symbol_removed` advisories on unrelated or case-mismatched consumers.
3. **All-or-Nothing Brownfield Adoption & Silent Truncation**: Teams adopting `import_boundaries` incrementally had no `--boundaries-only` CLI mode or configurable `drift.checks.spec_coverage`, changed non-AST owned files (such as `.sql` migrations) had zero visibility in drift output, and `evaluate_import_boundaries` silently sliced `evidence[:10]` without reporting `total_evidence` or truncation indicators.
4. **Git < 2.40 `.gitattributes` Leakage & Coarse-mtime Subproject Cache Stale Hits**: On Git 2.39.x (Debian 12), `git check-attr --source=<ref>` exits 129 and fell back to working-tree `.gitattributes`, while `_subproject_cache_signature()` relied solely on `st_mtime_ns` and missed same-tick `.gitignore` rewrites.
5. **Cross-Platform Path & Test-Harness Traps**: Windows path separators leaked into PHP `__DIR__`/`__FILE__` includes and `storage.json_dumps(PurePath)`, while POSIX-only `fcntl`/`jq`/unlink-while-open test paths failed on Windows or minimal Linux containers.

## Proposed Specification Changes
- **TS/JS Path Alias Resolution & Diagnostics (`CMP-INCREMENTAL-SYNC-ENGINE`, `CAP-AST-CODE-GRAPH` `1.28.0`, `DEC-INDEX-TS-PATH-ALIAS-RESOLUTION`, `INV-INDEX-TS-PATH-ALIASES`)**:
  * Add strictly acyclic `< 1,200` LOC leaf module `src/eidos/core/index/sync/ts_config.py` exporting `parse_jsonc`, `TsPathRule`, `TsConfig`, `TsConfigContext`, `UnresolvedJsTsImportsSummary`, `discover_ts_config_context`, and `discover_package_json_dependencies` (with single/array `extends`, repo-local `node_modules` extends, cycle/depth/node/size/containment guards, TS 5.5+ `${configDir}`, inherited `baseUrl`, nearest-ancestor monorepo selection, and ESM `.js`/`.jsx`/`.mjs`/`.cjs` -> `.ts`/`.tsx`/`.d.ts`/`.mts`/`.cts` + `/index.*` barrel probing).
  * Extend `polyglot_manifests.py` (`_check_polyglot_manifests_dirty`, `_refresh_test_manifest_digests` over `_MANIFEST_TRACKED_EXTS`) to track `tsconfig.json`, `jsconfig.json`, and repo-local `extends` target files with Phase 6 parity (`MEM-KEEP-POLYGLOT-MANIFEST-DIRTY-CHECKS-C4E3`).
  * Thread `TsConfigContext` through `PolyglotImportContext`, `resolve_import_target_file(s)`, `build_reverse_test_import_map`, and `_derive_ast_import_edges`, export `collect_unresolved_js_ts_imports` on `polyglot_imports.py` and `code_graph.py`, and register `ts_config.py` in `DECOMPOSED_FACADE_GROUPS` and `FACADE_EXPORT_CONTRACTS`.
- **JS/TS Consumer & Re-Export Precision (`CMP-AST-DIFF-CLASSIFIER`, `CMP-DRIFT-DETECTOR`, `CAP-DRIFT-DETECTION` `1.25.0`, `DEC-VCS-TS-CONSUMER-PRECISION`, `INV-DRIFT-TS-CONSUMER-PRECISION`)**:
  * Broaden JS/TS re-export extraction in `boundary_symbol_map` (`ast_diff.py`) to all JS/TS modules and wire `_covered_by_reexports` + `still_present_reexports` into `structural.py` and `consumers.py` (preserving class-to-reexport and `default`-to-`export { default } from` refactors).
  * Filter non-exported ESM/CommonJS helpers out of consumer tracking (remapping `export { Internal as Public }` to public aliases), scope JS/TS consumers via Tree-sitter explicit import/re-export bindings (`_parse_js_ts_file_imports` with `ts_context`), and enforce exact-case matching for case-sensitive languages (keeping `.php` case-insensitive).
- **Boundaries-Only Drift, `drift.checks.spec_coverage`, Unanalyzed Owned Files & Full Evidence (`CMP-REPO-CONFIG`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, `CMP-SPEC-VALIDATOR`, `CMP-DRIFT-DETECTOR`, `CMP-CLI-DRIFT-COMMANDS`, `CTR-EIDOS-CLI` `4.2.0`, `DEC-VCS-BOUNDARIES-ONLY-AND-UNANALYZED-ADVISORY`, `INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS`)**:
  * Add `drift.checks.spec_coverage: error | warn | off` (default `error`) across `config_models.py`, `config.py`, and `assets/schemas/config/eidos-config.v1.schema.yaml`.
  * Emit full `boundary_violations[].evidence` + `total_evidence` in `boundary_validator.py` with shared truncation-aware formatters (`format_evidence_preview`, `format_boundary_violation_message`) across CLI, `report.py`, `drift_stages.py`, and `validator.py`.
  * Add `boundaries_only: bool = False` across `SpecValidator.validate_directory`, `detect_drift` (kept `< 300` lines via `_resolve_spec_coverage_verdict` and `_collect_drift_advisories`), and `eidos drift --boundaries-only`; add `build_spec_coverage_warnings`, strictly advisory `unanalyzed_owned_files`, and live `collect_unresolved_js_ts_imports` warnings in `validation_warnings`.
  * Update `CTR-EIDOS-CLI` (`4.2.0`), regenerate `tests/fixtures/cli_command_tree.json` (`MEM-REGENERATE-CLI-COMMAND-TREE-JSON-082B`), and synchronize `docs/guides/cli.md` (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).
- **Git < 2.40 & Cross-Platform Hardening (`CMP-PROJECT-RESOLVER`, `DEC-WORKSPACE-GIT-PRE240-ATTR-ISOLATION`, `INV-VCS-GIT-PRE240-ATTR-ISOLATION`)**:
  * Replace leaky working-tree `git check-attr` fallback on Git `< 2.40` (exit 129) with `_check_attr_from_source_ref_index` temp `GIT_INDEX_FILE` + `core.sparseCheckout=false read-tree` + `check-attr --cached --stdin -z` (failing closed on invalid refs), and include `st_size` + bounded `<= 64 KiB` `blake2b` `.gitignore` digests in `_subproject_cache_signature`.
  * Normalize PHP `__DIR__`/`__FILE__` includes via `.as_posix()` (`src/eidos/core/index/ast/php.py`, body-only; no spec mutation) and `PurePath` serialization via `.as_posix()` in `json_dumps` (`src/eidos/core/index/graph/storage.py`, body-only; no spec mutation), and guard POSIX-only test paths (`fcntl`, `jq`, unlink-while-open, SQLite singleton close).

## Non-Goals
- Do not invoke `tsc`, Node.js, or external bundlers for JS/TS import resolution (`POL-ZERO-AI-CALL-DEPENDENCY`).
- Do not resolve unindexed `node_modules` third-party packages into `code_couplings` (only repo-local source targets and `node_modules` `tsconfig.json` `extends` presets).
- Do not make `unanalyzed_owned_files` or `untouched_consumers` blocking drift failures.

## Implementation Plan
1. **TS/JS Path Aliases & Manifest Dirty Checking (`CMP-INCREMENTAL-SYNC-ENGINE`, `CAP-AST-CODE-GRAPH`)**:
   * Create `src/eidos/core/index/sync/ts_config.py` (`< 1,200` LOC) and integrate into `src/eidos/core/index/sync/polyglot_manifests.py`, `src/eidos/core/index/sync/polyglot_imports.py`, and `src/eidos/core/index/sync/code_graph.py`.
   * Register `eidos.core.index.sync.ts_config` and `collect_unresolved_js_ts_imports` in `tests/test_pipeline_facade_parity.py` (`DECOMPOSED_FACADE_GROUPS`, `FACADE_EXPORT_CONTRACTS`), and add `tests/test_ts_path_aliases.py` binding `INV-INDEX-TS-PATH-ALIASES`.
2. **JS/TS Re-Export & Consumer Precision (`CMP-AST-DIFF-CLASSIFIER`, `CMP-DRIFT-DETECTOR`, `CAP-DRIFT-DETECTION`)**:
   * Update `src/eidos/core/index/ast_diff.py`, `src/eidos/vcs/structural.py` (`< 1,200` LOC), and `src/eidos/vcs/consumers.py`, and add `tests/test_ts_consumers_reexports.py` binding `INV-DRIFT-TS-CONSUMER-PRECISION`.
3. **Boundaries-Only Drift, `spec_coverage`, Unanalyzed Owned Files & Full Evidence (`CMP-REPO-CONFIG`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, `CMP-SPEC-VALIDATOR`, `CMP-DRIFT-DETECTOR`, `CMP-CLI-DRIFT-COMMANDS`, `CTR-EIDOS-CLI`)**:
   * Update `src/eidos/core/workspace/config_models.py`, `src/eidos/core/workspace/config.py`, and `assets/schemas/config/eidos-config.v1.schema.yaml` (covered via parent `CNT-EIDOS-CORE`).
   * Update `src/eidos/core/spec/boundary_validator.py`, `src/eidos/core/spec/validator.py`, `src/eidos/vcs/drift.py`, `src/eidos/vcs/drift_stages.py`, `src/eidos/vcs/report.py`, and `src/eidos/cli/drift_commands.py` (all decomposed modules strictly `< 1,200` LOC; `detect_drift` `< 300` lines).
   * Add `tests/test_drift_saraab_ux.py` binding `INV-DRIFT-BOUNDARIES-ONLY-AND-UX-DIAGNOSTICS`, regenerate `tests/fixtures/cli_command_tree.json`, and update `docs/guides/cli.md`.
4. **Git < 2.40 & Cross-Platform Hardening (`CMP-PROJECT-RESOLVER`)**:
   * Update `src/eidos/core/workspace/project_git.py` and bind `INV-VCS-GIT-PRE240-ATTR-ISOLATION` in `tests/test_bug_hunt_v42_vcs.py` plus regression tests in `tests/test_bug_hunt_wave2_vcs_workspace.py`.
   * Update `src/eidos/core/index/ast/php.py` (body-only; no spec mutation) and `src/eidos/core/index/graph/storage.py` (body-only; no spec mutation) for Windows POSIX path normalization, and guard POSIX-only checks in `tests/test_ast_indexer.py`, `tests/test_dedup_wave2_index_vcs.py`, `tests/test_graph_index.py`, `tests/test_delta_engine.py`, `tests/test_portal.py`, and `tests/test_semantic_portal_workflow_hardening.py`.
5. **Verification & Review (`POL-STATEMENT-TEST-COVERAGE`, `POL-CONTINUOUS-DOCUMENTATION-SYNC`)**:
   * Co-evolve all mutated living specs and contracts, verify `eidos validate eidos --json`, `eidos delta verify DLT-2026-244-ADD-TS-E1AA --json`, `eidos drift --uncommitted --json`, `ruff check`/`format`, and full `uv run pytest` prior to Wave 3 independent review and `eidos delta apply`.
