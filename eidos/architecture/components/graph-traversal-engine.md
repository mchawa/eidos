---
type: tech/component
id: CMP-GRAPH-TRAVERSAL-ENGINE
title: GraphTraversalEngine
container: CNT-EIDOS-INDEX
status: active
source_path:
  - src/eidos/core/index/graph/traversal.py
  - src/eidos/core/index/graph/hotspots.py
  - src/eidos/core/index/graph/affected_tests.py
decisions:
  - id: DEC-BLAST-RADIUS-SYMBOL-REFERENCE-PROJECTION
    title: "Project symbol_references callers on symbol-scoped blast radius instead of global edges"
    decision: "On exact AST symbol queries in execute_k_hop_traversal, project direct non-test symbol_references caller components as depth-1 neighbors (provenance='ast_reference', confidence='derived', via_rel_type='references_symbol') with exact file:line caller evidence when min_confidence <= 'derived', upgrading coarse depth-1 derived/inferred edges while preserving observed edges and omitting ast_reference under min_confidence='observed'."
    rationale: "Keeps the global edges table component-scoped while giving symbol-scoped blast-radius queries exact caller-site evidence and dynamic/facade caller visibility."
  - id: DEC-GRAPH-BOUNDED-BFS-TRAVERSAL
    title: "Execute k-hop blast-radius traversal via bounded hop-by-hop BFS instead of path-string recursive CTE"
    decision: "Replace the recursive path-string CTE in execute_k_hop_traversal with iterative hop-by-hop shortest-path BFS using indexed source/target UNION ALL joins and per-node best-certainty pruning."
    rationale: "Path-string UNION prevented SQLite from deduplicating nodes visited at equal or shallower depth, causing exponential row blowup (88k+ rows / 7.35s at depth 4) on cyclic hub graphs while discarding >99.7% of rows in Python."
    rejected_alternatives:
      - option: "Retain recursive CTE with an arbitrary LIMIT cap"
        reason_rejected: "Arbitrary row caps silently truncate valid shortest-path neighbors on dense graphs."
    graduated_from: DLT-2026-231-HARDEN-INDEX-480A
---
# Component: GraphTraversalEngine

## Responsibility
Executes bounded hop-by-hop shortest-path BFS `k`-hop blast-radius traversals (`execute_k_hop_traversal`), multi-target blast-radius symbol/path resolution (`resolve_blast_radius_targets`), incoming reference lookups, file/symbol-to-entity resolution, indexed catalog reconstruction (`query_spec_catalog_in_db`), SpecDelta impact analysis (`compute_delta_impact_in_db`), architecture governance health scorecard computation (`compute_governance_health`), deterministic governance risk hotspot scoring (`compute_architectural_hotspots`), bidirectional code-only shadow boundary violation detection (`detect_shadow_boundary_violations`), and 4-tier diff-scoped affected test selection (`compute_affected_tests`, `format_affected_tests`) across `graph/traversal.py`, `graph/hotspots.py`, and `graph/affected_tests.py`.

## Key Responsibilities & Collaborators
- **Hub-Scoped & Confidence-Filtered Bounded BFS Blast Radius (`DEC-GRAPH-BOUNDED-BFS-TRAVERSAL`)**: Resolves entity IDs, specification paths, source file paths, and AST/IaC/YAML symbols (`kind NOT IN ('import', 'namespace')`, including `IAC_CONFIG_SYMBOL_KINDS` in `_NON_PATH_SYMBOL_KINDS` and `resolve_symbol_or_path_in_db` plus case-insensitive global-namespace and namespaced `.php` symbols via `include_internal_flags=True` on `resolve_symbol_or_path_in_db` and `lower(file_path) LIKE '%.php'`) to seed entity IDs (`resolve_blast_radius_targets`, filtering to `CMP-*` seeds when component matches resolve), expands frontiers hop-by-hop via indexed `source_id`/`target_id` `UNION ALL` joins seeded by SQLite `json_each` with visited-node deduplication (eliminating exponential simple-path blowup on cyclic hubs), filters edges by `min_confidence` (`observed > derived > inferred`), and traverses forward and reverse architectural edges up to `max_depth` hops while projecting bottleneck hop `provenance`, `confidence`, `via_rel_type`, and `evidence` on both `execute_k_hop_traversal` and `execute_incoming_references`. Suppresses hop >= 2 sibling fan-out through organizational hub nodes (`DOM-*`, `DS-*`, `PER-*`, `ARCH-*`, `SYS-*`, `DLT-*`, `EXP-*`, `MEM-*`), ranks `git_cochange` (`co_changed_with`) edges at lowest certainty (`0`) under `min_confidence = "inferred"` with terminal 1-hop leaf semantics so co-change never bridges into depth-2 neighborhoods and is strictly excluded under `derived`/`observed`, restricts `agent/memory` nodes in blast-radius results to directly anchored `active` memories (`hop = 1`), and excludes both advisory `agent/memory` and inferred `git_cochange` incoming edges from `execute_incoming_references` so team notes and historical co-change never trigger false-positive `RemovalAuditor` deletion violations. On symbol-scoped queries (`DEC-BLAST-RADIUS-SYMBOL-REFERENCE-PROJECTION`, `INV-SYMBOL-REF-CONTEXT-AND-BLAST-RADIUS`), projects direct non-test `symbol_references` caller components as depth-1 `provenance='ast_reference'` (`via_rel_type='references_symbol'`) neighbors with `file:line` caller evidence when `min_confidence <= 'derived'` (strictly omitted under `'observed'`).
- **Indexed Catalog, SpecDelta Impact & Governance Health (`INV-INDEX-GOVERNANCE-HEALTH-SCORECARD`, `INV-INDEX-HEALTH-GENERATED-AND-COMPONENT-SCOPE`)**: Reconstructs `(specs_by_id, invariant_map)` directly from `entities` (`query_spec_catalog_in_db`, normalizing `file_path` via `normalize_rel_path` so hidden spec roots like `.eidos/` stay intact, and excluding `invariant`, `delta/mutation`, and `agent/memory` so the 15-type living specification catalog stays aligned with `CMP-LIFECYCLE-SCAFFOLDER`), computes direct `affects` and transitive `blast_radius` sets (`compute_delta_impact_in_db`) for `CMP-PORTAL-GENERATOR` and `eidos delta`, and computes deterministic governance health metrics (`compute_governance_health`: source file ownership % excluding gitignored and `linguist-generated`/`linguist-vendored` files, unowned files, component-scoped Public Surface coverage (`documented_components`/`total_components` alongside `documented_containers`/`total_containers` and backward-compatible `documented_entities`/`total_entities`), verified contract `specification_file` coverage, capability bound-invariant coverage, validation warning counts, guarded `ratchet_baseline` `max_imports` debt totals, and disjoint `memory_audit` lifecycle/freshness counts backed by `memory_freshness_cache`).

- **Cross-Signal Governance Hotspots & Shadow Boundary Violations (`graph/hotspots.py`, `DEC-INDEX-SHADOW-BOUNDARY-ADVISORY-ONLY`, `INV-INDEX-HOTSPOTS-AND-SHADOW-BOUNDARIES`, `INV-CONTEXT-READONLY-AND-WORKSPACE-CONTAINMENT`)**: Computes deterministic 0..100 component risk hotspots (`compute_architectural_hotspots`) unifying `git_file_commits` churn, distinct incoming `code_couplings` fan-in plus import-scoped logarithmic `symbol_references` weight, effective `INV-*` coverage (direct `CMP-*` invariants plus `CAP-*` invariants bound via `implements` or test-file imports resolved via `build_reverse_test_import_map`—including C#/Java/Kotlin multi-segment namespace walking and same-package Go `*_test.go` pairing—alongside `load_component_to_container_map`), and `ratchet_baseline` debt (threading each spec's `source_file_path` into `resolve_ref` so relative `.md` references resolve identically to `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`), and detects strictly advisory bidirectional code-only (`_CODE_EXTS`) `shadow_boundary_violations` (`detect_shadow_boundary_violations`) where BOTH `A -> B` and `B -> A` are forbidden by `tier_rules.{deny,allow}` or `CNT-*.import_boundary.{deny,allow}` (with `source_file_path` resolution) while excluding statically coupled and `ratchet_baseline` pairs.

- **Diff-Scoped 4-Tier Affected Test Selection (`graph/affected_tests.py`, `DEC-INDEX-AFFECTED-TEST-SELECTION-BOUNDARY`, `INV-DRIFT-AFFECTED-TESTS`)**: Computes deterministic deduplicated affected test targets (`compute_affected_tests`, passing `package_paths=resolver.package_dirs()` to `is_polyglot_test_file` and reusing `build_reverse_test_import_map` and `load_component_to_container_map`) strictly free of `eidos.vcs.*` imports across four tiers (`direct_invariant`, `ast_test_consumer` via `code_symbols` `is_test=1` imports + scoped `symbol_references`, `downstream_invariant` at 1-hop `min_confidence="derived"`, and 2-step `git_cochange_sibling_tests` via `query_cochanged_files` including same-package Go `*_test.go` whitebox tests), and formats runner-ready invocations (`format_affected_tests` for `json`, `paths`, `pytest`, `vitest`, `go`).

## Public Surface
- `resolve_blast_radius_targets(conn: sqlite3.Connection, symbol_or_path: str) -> list[str]`
- `execute_k_hop_traversal(conn: sqlite3.Connection, entity_id: str | Sequence[str], max_depth: int = 2, min_confidence: str = "inferred") -> list[dict[str, Any]]`
- `execute_incoming_references(conn: sqlite3.Connection, target_id_or_path: str) -> list[dict[str, Any]]`
- `resolve_symbol_or_path_in_db(conn: sqlite3.Connection, query: str, *, include_internal_flags: bool = False) -> list[dict[str, Any]]`
- `query_spec_catalog_in_db(conn: sqlite3.Connection, eidos_dir: Path, repo_root: Path | None = None)`
- `compute_delta_impact_in_db(conn: sqlite3.Connection, mutations: list[dict[str, Any]]) -> tuple[dict[str, list[str]], dict[str, list[str]]]`
- `compute_governance_health(conn: sqlite3.Connection, repo_root: Path, eidos_dir: Path, *, validation_report: Any = None, hotspots_limit: int = 15) -> dict[str, Any]`
- `compute_architectural_hotspots(conn: sqlite3.Connection, repo_root: Path, eidos_dir: Path, *, limit: int = 15) -> list[dict[str, Any]]`
- `detect_shadow_boundary_violations(conn: sqlite3.Connection, *, repo_root: Path | None = None, min_support: int = 3, min_confidence: float = 0.50, min_lift: float = 1.5) -> list[dict[str, Any]]`
- `compute_affected_tests(conn: sqlite3.Connection, repo_root: Path, eidos_dir: Path, changed_files: Sequence[str], *, include_cochange: bool = True, repo_config: Any = None) -> list[dict[str, Any]]`
- `format_affected_tests(affected: Sequence[dict[str, Any]], fmt: str, *, changed_files: Sequence[str] = (), include_cochange: bool = True) -> str`

## Design Constraints & Operational Notes
- **Sub-2ms Traversal Latency**: All graph neighborhood and catalog queries run entirely against indexed SQLite tables without disk scans.
