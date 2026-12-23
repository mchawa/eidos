---
type: delta/mutation
id: DLT-2026-197-IMPROVE-TASK-432F
title: "Improve Task-Based Context Slicing Recall via Rank-Ordered Retention, Polyglot Symbol/Path Lookup, and Defined-Symbol FTS Projection"
status: applied
intent:
  kind: feature
  motivation: "Graduate EXP-2026-015 into a universal, polyglot, corpus-size-invariant production design: close the gap between FTS5 search recall and task-only guardrails context slicing recall (+14.5 pp Hit@Budget, +16.4 pp Component Recall, +15.8 pp File Recall, +0.4 pp Search Recall@5, +0.024 Search MRR@5 on live n=117 commits with zero budget overruns, zero stop-word lists, and zero AI calls) via rank-ordered Stage 2 trimming across direct invariants and components, deferred inferred parent-container ordering, O(log N) exact defined-symbol and polyglot _CODE_EXTS segment-anchored path lookups, and component-defined AST symbol/stem projection into specs_fts.symbols."
vcs:
  branch: main
  base_commit: bd0bd5bc9effeff8ea8193218cb78f33bd6d5e60
mutations:
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-CONTEXT-TASK-RECALL-AND-SYMBOL-RESOLUTION
---
# SpecDelta: Improve Task-Based Context Slicing Recall via Rank-Ordered Retention, Polyglot Symbol/Path Lookup, and Defined-Symbol FTS Projection
