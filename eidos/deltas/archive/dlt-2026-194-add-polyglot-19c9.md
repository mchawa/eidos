---
type: delta/mutation
id: DLT-2026-194-ADD-POLYGLOT-19C9
title: Add Polyglot AST Symbol Reference Graph and Find-References CLI
status: applied
intent:
  kind: feature
  motivation: "Index lightweight polyglot AST symbol call and reference sites in SQLite (`symbol_references`, `SCHEMA_VERSION` 2.26.0) to power `eidos index find-references <SYMBOL> --json` (replacing noisy grep fan-out for caller discovery), increase precision of `eidos drift` `untouched_consumers` without dropping constant or callback usages, and enrich `repo-map` centrality ranking with import-scoped symbol reference frequency."
vcs:
  branch: main
  base_commit: a0b3ecdac93559d5d2739f69a57efdb31902208c
mutations:
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-INDEX-EPISTEMIC-PROVENANCE
  - operation: modify
    target: INV-INDEX-GIT-COCHANGE-SYNC
  - operation: add
    target: INV-INDEX-SYMBOL-REFERENCE-GRAPH
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Add Polyglot AST Symbol Reference Graph and Find-References CLI
