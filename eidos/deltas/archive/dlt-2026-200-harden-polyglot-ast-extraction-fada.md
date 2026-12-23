---
type: delta/mutation
id: DLT-2026-200-HARDEN-POLYGLOT-AST-EXTRACTION-FADA
title: "Harden Polyglot AST Extraction, Incremental Index Sync, Traversal, and Context Budgets"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: high
  motivation: "Eliminate crashes and silent data loss across OpenAPI YAML parsing, PHP composer.json dirty loops, archived-delta graduated_to incremental edge rebuilds,stale specs_fts AST symbols, brace-glob code indexing, polyglot AST/HTTP/fixture extraction, nested SQLite write transactions, SQLite compound-SELECT/parameter/LIKE limits, symlink glob walks, and TieredContextSlice budget-cache accounting."
vcs:
  branch: main
  base_commit: 21454958c11d727699958a425756e66d2b368629
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-SYNC-AND-CONTEXT-HARDENING
---
# SpecDelta: Harden Polyglot AST Extraction, Incremental Index Sync, Traversal, and Context Budgets
