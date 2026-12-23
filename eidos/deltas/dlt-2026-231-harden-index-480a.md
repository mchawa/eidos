---
type: delta/mutation
id: DLT-2026-231-HARDEN-INDEX-480A
title: "Harden Index Sync Correctness, Shortest-Path BFS Traversal, and Dirty-Check Performance"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate exponential k-hop CTE blowup (7.35s at depth 4), quadratic known_files import rescans (518ms per context slice), excessive Path.resolve() churn in check_index_dirty, symlinked source_path symbol loss, eidos.yaml exclude incremental desync, zombie non-src indexed_files, polyglot manifest dirty-check blind spots, shallow-clone memory freshness cache misses, and provenance precedence contradictions."
mutations:
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    details: "Replace recursive path-string CTE in execute_k_hop_traversal with bounded hop-by-hop shortest-path BFS over indexed edge joins and record DEC-GRAPH-BOUNDED-BFS-TRAVERSAL."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-GRAPH-BOUNDED-BFS-TRAVERSAL"
      body:
        contains:
          - "DEC-GRAPH-BOUNDED-BFS-TRAVERSAL"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Canonicalize symlinked source_path directories, re-project spec mappings on eidos.yaml config changes, prune moved/removed non-src zombie indexed_files, track go.mod/Cargo.toml/.*proj manifest digests, add O(1) pre-normalized known_files resolution, skip duplicate Phase 3 import derivation (derive_imports: bool = True), and gate/deduplicate Phase 6 test-root walks."
    expect:
      body:
        contains:
          - "derive_imports: bool = True"
          - "polyglot_manifests_sha256"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Bump CAP-AST-CODE-GRAPH from 1.25.0 to 1.26.0 and bind INV-INDEX-SYNC-BFS-AND-DIRTY-PERF."
    expect:
      frontmatter:
        version: "1.26.0"
        technical.invariants.id:
          - "INV-INDEX-SYNC-BFS-AND-DIRTY-PERF"
  - operation: add
    target: INV-INDEX-SYNC-BFS-AND-DIRTY-PERF
    details: "Bind INV-INDEX-SYNC-BFS-AND-DIRTY-PERF on CAP-AST-CODE-GRAPH to tests/test_index_sync_bfs_and_dirty_perf.py::test_inv_index_sync_bfs_and_dirty_perf."
    expect:
      frontmatter:
        rule: "execute_k_hop_traversal"
        test_binding: "tests/test_index_sync_bfs_and_dirty_perf.py::test_inv_index_sync_bfs_and_dirty_perf"
vcs:
  branch: feat/dlt-2026-231-index-sync-traversal-perf
  base_commit: 08adb3fcce523b06d697da67d7c7fd50d2defac4
---
# SpecDelta: Harden Index Sync Correctness, Shortest-Path BFS Traversal, and Dirty-Check Performance

## Problem Statement
A v0.44.0 deep audit of the index sync, dirty-checking, graph traversal, and memory freshness subsystems uncovered 3 critical performance bottlenecks and 6 correctness bugs:

1. **Exponential `k`-hop traversal CTE (`traversal.py`)**: Projecting full `path` strings into recursive `UNION` prevented visited-node deduplication on cyclic hubs (88,410 rows / 7.35s at `max_depth=4`).
2. **Quadratic `known_files` rescan (`code_graph.py`)**: `resolve_import_target_files` and `resolve_import_target_file` rescanned `known_files` twice per import row (518ms–548ms per call).
3. **Redundant `Path.resolve()` churn (`dirty.py`, `spec_edges.py`, `project_paths.py`)**: `check_index_dirty` resolved 234 `explicit_code_files` before checking `disk_files` and re-resolved non-symlink test files (871 `Path.resolve()` calls, ~260ms).
4. **Symlinked `source_path` symbol loss & `eidos.yaml` exclude desync (`spec_edges.py`, `write_phases.py`, `dirty.py`)**: Lexical symlink directory mappings mismatched dereferenced scans; `config_changed` skipped spec re-projection; moved/removed non-`src/` `package_path` files persisted as zombies; `.csproj`/`go.mod`/`Cargo.toml` manifest edits were invisible to `is_dirty()`.
5. **Memory freshness cache & provenance SQL parity (`memories.py`, `storage.py`)**: `resolve_memory_freshness_batch` dropped writes when `db_path=None` and left shallow-clone `unverifiable` verdicts uncached; `_PROVENANCE_RANK_SQL_EXPR` hardcoded provenance ranks separately from `EDGE_PROVENANCE_PRECEDENCE`.

## Proposed Specification Changes
- `CMP-GRAPH-TRAVERSAL-ENGINE`: Record `DEC-GRAPH-BOUNDED-BFS-TRAVERSAL` for bounded hop-by-hop shortest-path BFS in `execute_k_hop_traversal`.
- `CMP-INCREMENTAL-SYNC-ENGINE`: Update dirty-checking, manifest tracking (`polyglot_manifests_sha256`), symlinked directory canonicalization, `eidos.yaml` parity, zombie pruning, and `rebuild_spec_edges(..., derive_imports=True)`.
- `CMP-GRAPH-STORAGE` `(body-only; no spec mutation)`: Derive `_PROVENANCE_RANK_SQL_EXPR` dynamically from `EDGE_PROVENANCE_PRECEDENCE` as a single source of truth preserving `INV-INDEX-EPISTEMIC-PROVENANCE`.
- `CMP-TIERED-CONTEXT-COMPRESSOR` `(body-only; no spec mutation)`: Persist `memory_freshness_cache` via inferred `db_path` and cache shallow-clone `unverifiable` verdicts keyed by `.git/shallow` stat signature.
- `CMP-PROJECT-RESOLVER` `(body-only; no spec mutation)`: Add internal `_resolved_root` / `_skip_fs_resolve` fast-path parameters to `is_polyglot_test_file`.
- `CAP-AST-CODE-GRAPH` (`1.26.0`): Add `INV-INDEX-SYNC-BFS-AND-DIRTY-PERF`.

## Implementation Plan
1. Replace recursive path CTE in `src/eidos/core/index/graph/traversal.py` with bounded hop-by-hop BFS and derive `_PROVENANCE_RANK_SQL_EXPR` dynamically from `EDGE_PROVENANCE_PRECEDENCE` in `src/eidos/core/index/graph/storage.py` `(body-only; no spec mutation)`.
2. Add `_known_normalized` fast path and `_check_polyglot_manifests_dirty` in `src/eidos/core/index/sync/code_graph.py`, optimize `check_index_dirty` & prune zombies in `src/eidos/core/index/sync/dirty.py`, canonicalize symlinked dirs & add `derive_imports` in `src/eidos/core/index/sync/spec_edges.py`, update `src/eidos/core/index/sync/write_phases.py` and `src/eidos/core/index/sync/__init__.py`, and add fast-path args to `src/eidos/core/workspace/project_paths.py` `(body-only; no spec mutation)`.
3. Deduplicate path checks and cache shallow-clone verdicts in `src/eidos/core/index/context/memories.py` `(body-only; no spec mutation)`.
4. Add `tests/test_index_sync_bfs_and_dirty_perf.py::test_inv_index_sync_bfs_and_dirty_perf`, verify and apply `DLT-2026-231-HARDEN-INDEX-480A`.
