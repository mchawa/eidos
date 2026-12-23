---
type: delta/mutation
id: DLT-2026-226-ENFORCE-SGROOT-AST-CHOKEPOINT-1CDC
title: Enforce SgRoot AST Chokepoint Primitives and Fix Polyglot AST and HTTP Extraction
status: applied
intent:
  kind: enabler
  motivation: "Eliminate duplicated Tree-sitter parsing, comment-filtering, Rust #[cfg(test)] scanning, and text/line-number AST shortcuts across polyglot symbol, HTTP, test-span, and design-diff extractors (13 verified functional bugs) by centralizing canonical SgRoot chokepoint primitives in src/eidos/core/index/ast/lexers.py (re-exported on ast/preprocess.py) backed by an AST CI guardrail."
vcs:
  branch: fix/dlt-2026-226-sgroot-ast-chokepoint
  base_commit: b18b58d60a555eca1a6ad2ae623d860992ab4c7f
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-AST-SGROOT-CHOKEPOINT-GUARDRAIL
---
# SpecDelta: Enforce SgRoot AST Chokepoint Primitives and Fix Polyglot AST and HTTP Extraction
