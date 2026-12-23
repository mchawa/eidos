---
type: delta/mutation
id: DLT-2026-210-BOOST-TASK-CONTEXT-SLICING-81FB
title: Boost Task Context Slicing and Blast Radius with AST Symbol References
status: applied
intent:
  kind: feature
  motivation: "Leverage the polyglot symbol_references call/instantiation/inheritance graph already persisted in eidos/.cache/index.db (26,100+ edges in Eidos alone from DLT-2026-194) to sharpen symbol-scoped eidos index blast-radius precision with caller-site evidence and recover cross-container caller components in eidos context -t via ICF-gated symbol-reference boosting—strictly within existing tier token budgets and verified via eidos index eval."
vcs:
  branch: main
  base_commit: 427b5a958cd38b8c3592c331e1e88130810cbeb5
mutations:
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-SYMBOL-REF-CONTEXT-AND-BLAST-RADIUS
---
# SpecDelta: Boost Task Context Slicing and Blast Radius with AST Symbol References
