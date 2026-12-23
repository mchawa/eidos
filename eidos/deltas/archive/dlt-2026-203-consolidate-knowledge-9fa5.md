---
type: delta/mutation
id: DLT-2026-203-CONSOLIDATE-KNOWLEDGE-9FA5
title: "Consolidate Knowledge Graph Index, Polyglot Import Resolution, and VCS Drift Helpers"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate 5x copy-pasted polyglot reverse-import builders, 5x opportunistic SQLite cache load/save pairs, 12x manual 400-chunk SQLite loops, 4x SQL LIKE escapers, duplicated sync.py Composer/cascade-eviction blocks, duplicated AST comment/declarator scanners, and duplicated VCS test-file/ownership resolvers while fixing uncapped O(2^k) brace-glob expansion in context_globs.py, missing C#/Java/Kotlin/Go test import resolution in hotspots.py and context.py, missing backslash LIKE escaping in spec_edges.py, missing is_dotnet_bin_dir pruning in invariants.py, and CNT-* eclipsing child CMP-* in diff.py."
vcs:
  branch: main
  base_commit: ecc58bd69ce5abe1aca53c4590a8bd0355a91869
mutations:
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-RETRIEVAL-EVAL-HARNESS
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-INVARIANT-TRACEABILITY-VERIFIER
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-UNIFIED-POLYGLOT-IMPORTS-AND-STORAGE
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-VCS-UNIFIED-TEST-DISCOVERY-AND-OWNERSHIP
---
# SpecDelta: Consolidate Knowledge Graph Index, Polyglot Import Resolution, and VCS Drift Helpers
