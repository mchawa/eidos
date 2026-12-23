---
type: delta/mutation
id: DLT-2026-187-DECOUPLE-STRUCTURAL-3B4A
title: Decouple Structural Sync from Semantic Workers via Query-Time Semantic Sync
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the over-engineered 4-path semantic sync architecture and auto_semantic=False suppression sprawl across 5 production callers and 11 test files by confining sync_index strictly to structural/AST/FTS5 synchronization (plus synchronous orphan pruning) and consolidating automatic semantic embedding synchronization to the single query-time boundary where spec_embeddings are actually consumed (1-10 inline refresh, >10 or incomplete non-blocking background catch-up, plus explicit foreground eidos index sync / eidos index semantic sync)."
vcs:
  branch: main
  base_commit: 2a6366d4188d0aa147434fa934fa25cf127e50b2
mutations:
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: modify
    target: INV-INDEX-SYNC-CLI-CONTROLS
  - operation: modify
    target: INV-INDEX-STATUS-AST-TELEMETRY
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-SEMANTIC-COMPLETE-RRF-GATE
---
# SpecDelta: Decouple Structural Sync from Semantic Workers via Query-Time Semantic Sync
