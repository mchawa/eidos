---
type: delta/mutation
id: DLT-2026-170-INDEX-TEAM-MEMORY-FRESHNESS-C09A
title: "Index Team Memory, Freshness Cache & Context Attachment (Phase 2)"
status: applied
intent:
  kind: feature
  motivation: "Graduate Phase 2 of EXP-2026-012 by indexing team-scoped agent/memory (MEM-*) specifications into the unified SQLite knowledge graph (SCHEMA_VERSION 2.23.0, 15 tables), materializing anchors_entity and promoted_to graph edges, scoping specs_fts (and therefore spec_embeddings) to active non-archived memories, adding a stateless HEAD-keyed memory_freshness_cache with rebase/shallow-clone/0-commit-safe deterministic freshness evaluation, and attaching relevant memories to TieredContextSlice (eidos context) via a secondary budgeted pass with Stage 0 memory-first pruning so memories never displace primary architectural entities.\n"
graduated_from: EXP-2026-012
vcs:
  branch: main
  base_commit: b9f03f93280614f7e564d1cb9db004d1afa6dc5c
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
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-CONTEXT-TEAM-MEMORY-ATTACHMENT
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-MEMORY-GRAPH-AND-FRESHNESS-CACHE
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Index Team Memory, Freshness Cache & Context Attachment (Phase 2)
