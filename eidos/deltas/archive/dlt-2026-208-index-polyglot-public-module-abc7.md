---
type: delta/mutation
id: DLT-2026-208-INDEX-POLYGLOT-PUBLIC-MODULE-ABC7
title: Index Polyglot Public Module Constants and Type Aliases in Code Symbols
status: applied
intent:
  kind: feature
  motivation: "Close a polyglot AST indexing blind spot where eidos index find-symbol and task context lookup silently miss exported module-level constants and type aliases (for example, AST_LANGUAGE_MAP in src/eidos/core/index/ast_preprocess.py currently returns 0 matches in find-symbol) because variable/constant extraction is implemented only for TS/JS."
vcs:
  branch: main
  base_commit: 427b5a958cd38b8c3592c331e1e88130810cbeb5
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-AST-PUBLIC-CONSTANTS-AND-TYPE-ALIASES
---
# SpecDelta: Index Polyglot Public Module Constants and Type Aliases in Code Symbols
