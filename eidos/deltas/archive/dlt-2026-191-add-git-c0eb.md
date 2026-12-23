---
type: delta/mutation
id: DLT-2026-191-ADD-GIT-C0EB
title: Add Git Co-Change Storage Incremental Sync and Component Edge Projection
status: applied
intent:
  kind: feature
  motivation: "Implement Phase 1 of EXP-2026-014 safely and standalone by persisting deterministic, recency-weighted Git co-change statistics in SQLite (SCHEMA_VERSION 2.25.0, 18 managed tables preserving spec_embeddings), syncing incrementally via zero-subprocess .git/HEAD ref resolution with HEAD-advance dirty detection and monorepo/worktree safety, projecting deduplicated component-level co_changed_with edges under git_cochange (inferred, lowest precedence), enforcing terminal 1-hop leaf blast-radius traversal and RemovalAuditor/Portal/DeltaConflict isolation in the same phase, and exposing read-only cochange telemetry in eidos index status."
graduated_from: EXP-2026-014
vcs:
  branch: main
  base_commit: e473ff0222b86d94ce3f23ff256d343a36cc58c4
mutations:
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: modify
    target: INV-INDEX-EPISTEMIC-PROVENANCE
  - operation: modify
    target: INV-INDEX-MEMORY-GRAPH-AND-FRESHNESS-CACHE
  - operation: add
    target: INV-INDEX-GIT-COCHANGE-SYNC
---
# SpecDelta: Add Git Co-Change Storage Incremental Sync and Component Edge Projection
