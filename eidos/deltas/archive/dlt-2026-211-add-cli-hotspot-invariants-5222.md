---
type: delta/mutation
id: DLT-2026-211-ADD-CLI-HOTSPOT-INVARIANTS-5222
title: Add CLI Hotspot Invariants and Decompose Heavy Core Pipeline Modules
status: applied
intent:
  kind: enabler
  motivation: "Close two concrete governance and maintainability gaps surfaced by eidos index health and codebase metrics: (1) eliminate zero-invariant coverage on top-15 CLI hotspot components CMP-CLI-INIT-COMMAND (risk 44.2, 0 invariants) and CMP-CLI-DELTA-COMMANDS (risk 41.1, 0 invariants); and (2) decompose the six remaining 1,790-1,980 LOC core/index/lifecycle/workspace modules along their natural internal pipeline stages under DEC-ARCH-MODULAR-COMPONENT-COHESION (zero artificial new CMP-* helper nodes, 100% backwards-compatible facade re-exports, acyclic imports) so eidos index affected-tests and eidos context -f slices stay sharp."
vcs:
  branch: main
  base_commit: 427b5a958cd38b8c3592c331e1e88130810cbeb5
mutations:
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: add
    target: INV-CLI-INIT-COMMAND-IDEMPOTENCY
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: add
    target: INV-CLI-DELTA-COMMANDS-LIFECYCLE-GUARDS
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: add
    target: INV-DECOMPOSED-CORE-PIPELINE-FACADES
---
# SpecDelta: Add CLI Hotspot Invariants and Decompose Heavy Core Pipeline Modules
