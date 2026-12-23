---
type: delta/mutation
id: DLT-2026-145-PERSIST-PUBLIC-SURFACE-AST-8EFC
title: Persist Public Surface AST Symbol Cache in SQLite Index
status: applied
intent:
  kind: enabler
  motivation: "PublicSurfaceValidator currently caches extracted public and component-scoped AST symbols only in an in-memory per-process dictionary, forcing every cold eidos validate invocation to re-parse all declared CNT-* and CMP-* source files from disk; persisting content-and-stat-keyed public-surface symbol summaries in index.db via non-blocking opportunistic cache I/O will accelerate repeated validation runs on large solutions without risking stale reads."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AGENT-002
  - operation: add
    target: INV-INDEX-PUBLIC-SURFACE-CACHE
---
# SpecDelta: Persist Public Surface AST Symbol Cache in SQLite Index
