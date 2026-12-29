---
type: delta/mutation
id: DLT-2026-246-HARDEN-ARCHITECTURE-WITH-CHOKEPOINTS-5C43
title: "Harden architecture with chokepoints, equivalence invariants, unified scanners, language adapters, and fail-closed telemetry"
status: applied
intent:
  kind: enabler
  motivation: "Co-evolve all Eidos living specifications, contracts, and test-bound invariants across Phases 1–5 of the architecture hardening plan: single-chokepoint containment & SQLite active views (SCHEMA_VERSION 2.28.0), RepoFileFilter & CLI uniformity, Hypothesis equivalence invariants & Portal Draft 2020-12 JSON Schema contract, unified linear-time markdown_blocks & SQL DDL lexer + Portal Option A allowlist, LanguageAdapter registry & <1,200 LOC decomposition of 5 remaining monoliths, and unified analysis_coverage telemetry + fail-closed contract/delta verification."
mutations:
  - operation: modify
    target: CTR-EIDOS-CLI
    expect:
      frontmatter:
        version: "4.4.0"
      body:
        contains:
          - "analysis_coverage"
          - "2.28.0"
  - operation: modify
    target: CTR-EIDOS-PORTAL
    expect:
      frontmatter:
        version: "1.4.0"
      body:
        contains:
          - "portal-data.v1.schema.yaml"
          - "analysis_coverage"
  - operation: modify
    target: CAP-DRIFT-DETECTION
    expect:
      frontmatter:
        version: "1.26.0"
      body:
        contains:
          - "INV-DRIFT-LIVE-VS-SNAPSHOT-EQUIVALENCE"
          - "analysis_coverage"
  - operation: modify
    target: CMP-SPEC-PARSER
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/spec/markdown_blocks.py"
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/spec/contracts/sql_lexer.py"
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/ast_diff_members.py"
          - "src/eidos/core/index/languages"
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/graph/traversal_impact.py"
          - "src/eidos/core/index/graph/traversal_resolve.py"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/sync/test_bindings_index.py"
          - "src/eidos/core/index/sync/analysis_coverage.py"
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/context/render.py"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    expect:
      frontmatter:
        source_path:
          - "src/eidos/vcs/consumers_barrels.py"
          - "src/eidos/vcs/consumers_symbols.py"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    expect:
      body:
        contains:
          - "2.28.0"
          - "ValidatedCacheDb"
          - "active_entities"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    expect:
      body:
        contains:
          - "ContainedPath"
          - "RepoFileFilter"
  - operation: modify
    target: CMP-CLI-APP
    expect:
      body:
        contains:
          - "workspace_path_option"
          - "INV-CLI-SAFE-FS-CHOKEPOINT"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    expect:
      body:
        contains:
          - "portal-data.v1.schema.yaml"
          - "mermaid_node_slug_vectors.json"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    expect:
      body:
        contains:
          - "FOREIGN_OBJECT_ALLOWED_TAGS"
          - "SVG_ALLOWED_CSS_PROPS"
  - operation: modify
    target: CMP-DELTA-ENGINE
    expect:
      body:
        contains:
          - "INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED"
  - operation: modify
    target: CMP-SPEC-VALIDATOR
    expect:
      body:
        contains:
          - "INV-VALIDATE-VS-DRIFT-PARITY"
          - "markdown_blocks.py"
  - operation: modify
    target: CNT-EIDOS-CORE
    expect:
      body:
        contains:
          - "portal-data.v1.schema.yaml"
          - "markdown_blocks.py"
          - "contracts/sql_lexer.py"
  - operation: modify
    target: CNT-EIDOS-INDEX
    expect:
      body:
        contains:
          - "2.28.0"
          - "active_entities"
          - "analysis_coverage.py"
  - operation: add
    target: INV-SQLITE-CONNECT-CHOKEPOINT
    expect:
      frontmatter:
        test_binding: "tests/test_safe_fs_guardrail.py::test_inv_sqlite_connect_chokepoint_guardrail"
  - operation: add
    target: INV-CLI-SAFE-FS-CHOKEPOINT
    expect:
      frontmatter:
        test_binding: "tests/test_phase1_cli_uniformity.py::test_inv_cli_safe_fs_chokepoint_guardrail"
  - operation: add
    target: INV-CLI-UNIFORM-JSON-ERROR-HARNESS
    expect:
      frontmatter:
        test_binding: "tests/test_phase1_cli_uniformity.py::test_inv_cli_uniform_json_error_and_hostile_harness"
  - operation: add
    target: INV-INDEX-INCREMENTAL-FORCE-EQUIVALENCE
    expect:
      frontmatter:
        test_binding: "tests/test_phase2_equivalence_invariants.py::test_inv_index_incremental_force_equivalence"
  - operation: add
    target: INV-DRIFT-LIVE-VS-SNAPSHOT-EQUIVALENCE
    expect:
      frontmatter:
        test_binding: "tests/test_phase2_equivalence_invariants.py::test_inv_drift_live_vs_snapshot_equivalence"
  - operation: add
    target: INV-VALIDATE-VS-DRIFT-PARITY
    expect:
      frontmatter:
        test_binding: "tests/test_phase2_equivalence_invariants.py::test_inv_validate_vs_drift_parity"
  - operation: add
    target: INV-PORTAL-SCHEMA-CONTRACT
    expect:
      frontmatter:
        test_binding: "tests/test_phase2_portal_contract.py::test_inv_portal_schema_contract"
  - operation: add
    target: INV-MARKDOWN-LINEAR-TIME-SCANNING
    expect:
      frontmatter:
        test_binding: "tests/test_phase3_markdown_blocks.py::test_inv_markdown_linear_time_scanning"
  - operation: add
    target: INV-ANALYSIS-COVERAGE-HONESTY
    expect:
      frontmatter:
        test_binding: "tests/test_phase5_analysis_coverage.py::test_inv_analysis_coverage_honesty"
  - operation: add
    target: INV-CONTRACTS-AND-DELTAS-FAIL-CLOSED
    expect:
      frontmatter:
        test_binding: "tests/test_phase5_fail_closed_contracts.py::test_inv_contracts_and_deltas_fail_closed"
vcs:
  branch: fix/bug-hunt-v131-hardening
  base_commit: 5fe201ea87b0cbefa042dd7aed21c2720e927ebe
---
# SpecDelta: Harden architecture with chokepoints, equivalence invariants, unified scanners, language adapters, and fail-closed telemetry

## Problem Statement
Phases 1–5 of the architecture hardening program introduced single-chokepoint containment and SQLite active views (`SCHEMA_VERSION = "2.28.0"`), unified `RepoFileFilter` and CLI path/JSON uniformity, Hypothesis equivalence invariants and the Draft 2020-12 Living Web Portal JSON Schema (`assets/schemas/portal/portal-data.v1.schema.yaml`), linear-time `markdown_blocks.py` and stateful `sql_lexer.py` parsers, Portal Option A SVG/HTML/CSS allowlisting, the polyglot `LanguageAdapter` registry and `< 1,200` LOC decomposition of five remaining monoliths, and unified `analysis_coverage` telemetry plus fail-closed contract/delta auditing. All owning living specifications, interface contracts, and 10 new test-bound invariants must be co-evolved so `eidos validate`, `eidos drift`, and `eidos index health` stay 100% synchronized.

## Proposed Specification Changes
- Register all new Phase 3–5 source modules (`markdown_blocks.py`, `contracts/sql_lexer.py`, `ast_diff_members.py`, `languages/`, `consumers_barrels.py`, `consumers_symbols.py`, `traversal_impact.py`, `traversal_resolve.py`, `test_bindings_index.py`, `analysis_coverage.py`, `context/render.py`) in their owning `CMP-*` `source_path` declarations and `## Public Surface` sections.
- Declare and test-bind all 10 new `INV-*` invariants across `CMP-GRAPH-STORAGE`, `CMP-CLI-APP`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CAP-DRIFT-DETECTION`, `CAP-LIVING-SPEC-ENGINE`, `CMP-PORTAL-GENERATOR`, `CMP-SPEC-PARSER`, and `CMP-CONTRACT-PARITY-VALIDATOR`.
- Bump `CTR-EIDOS-CLI` to `4.4.0`, `CTR-EIDOS-PORTAL` to `1.4.0`, and `CAP-DRIFT-DETECTION` to `1.26.0`, updating `SCHEMA_VERSION` references to `2.28.0` and documenting `analysis_coverage` telemetry and `portal-data.v1.schema.yaml` across living specs and `docs/`.

## Implementation Plan
1. Update `assets/schemas/portal/portal-data.v1.schema.yaml` with optional `GovernanceHealth.analysis_coverage`.
2. Extend `tests/test_pipeline_facade_parity.py` to cover all five Phase 4 decomposed monoliths and shared caches.
3. Co-evolve all affected `CMP-*`, `CNT-*`, `CTR-*`, `CAP-*`, and `docs/` files.
4. Verify and apply `DLT-2026-246-HARDEN-ARCHITECTURE-WITH-CHOKEPOINTS-5C43`, then run full validation, drift, health, Vitest, Ruff, and pytest gates.
