---
type: delta/mutation
id: DLT-2026-215-REORGANIZE-CORE-COMPONENTS-INTO-7B2E
title: Reorganize Multi-File Core Components into Component-Aligned Python Subpackages
status: applied
intent:
  kind: enabler
  motivation: "Eliminate flat prefixed module sprawl across src/eidos/core/index/ (35 flat files), src/eidos/core/spec/ (6 contract-parity modules), and src/eidos/core/lifecycle/ (3 memory modules) by grouping multi-file component clusters (>= 3 files) into clean Python subpackages mapped onto their owning C4 Level 3 CMP-* components (ast/, http/, context/, sync/, semantic/, graph/, contracts/, memory/) with zero leftover flat shim files, establishing DEC-ARCH-COMPONENT-SUBPACKAGES as the standing package-layout rule while preserving 100% behavioral, coverage, and import-boundary parity."
vcs:
  branch: main
  base_commit: 694ca91541d84e487d1c70ee8bf6a3f9a38443c3
mutations:
  - operation: modify
    target: ARCH-EIDOS
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: CAP-AST-CODE-GRAPH
---
# SpecDelta: Reorganize Multi-File Core Components into Component-Aligned Python Subpackages
