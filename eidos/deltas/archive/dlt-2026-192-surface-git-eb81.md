---
type: delta/mutation
id: DLT-2026-192-SURFACE-GIT-EB81
title: Surface Git Co-Change in Blast-Radius Traversal Budgeted Context and Config
status: applied
intent:
  kind: feature
  motivation: "Implement Phase 2 of EXP-2026-014 (building sequentially after DLT-2026-191-ADD-GIT-C0EB) by attaching Stage-0 headroom-only file-level co_changed_files hints in eidos context with --cochange/--no-cochange override, exposing closed context.cochange configuration knobs in eidos/eidos.yaml and EIDOS_COCHANGE_ENABLED with config-driven rebuild/opt-out, sharing worktree/monorepo-safe HEAD resolution, and synchronizing CLI contract, command-tree snapshot, and user/concept documentation."
graduated_from: EXP-2026-014
vcs:
  branch: main
  base_commit: e473ff0222b86d94ce3f23ff256d343a36cc58c4
mutations:
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-REPO-CONFIG
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-CONTEXT-COCHANGE-BUDGET-AND-BLAST-ISOLATION
---
# SpecDelta: Surface Git Co-Change in Blast-Radius Traversal Budgeted Context and Config
