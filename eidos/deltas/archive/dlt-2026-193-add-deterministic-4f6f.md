---
type: delta/mutation
id: DLT-2026-193-ADD-DETERMINISTIC-4F6F
title: Add Deterministic Git-History Retrieval Evaluation Harness
status: applied
intent:
  kind: feature
  motivation: "Provide a 100% local, zero-AI-call retrieval evaluation harness (`eidos index eval`) that replays recent Git commits against the current synced SQLite index as a vocabulary-alignment and upper-bound localization diagnostic—feeding commit subjects into `eidos index search` (excluding `delta/mutation`, `agent/memory`, and `product/exploration`) and `eidos context -t` (lexical BM25 and optional Harrier Hybrid RRF) and scoring Recall@K, MRR, and budget hit-rate against the components and files edited in each commit—so teams can objectively detect blind-spot components and tune retrieval settings in seconds."
vcs:
  branch: main
  base_commit: a8119e84f6b57e5feb1a249b6cee574b39e1630a
mutations:
  - operation: add
    target: CMP-RETRIEVAL-EVAL-HARNESS
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-GIT-REPLAY-EVAL
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Add Deterministic Git-History Retrieval Evaluation Harness
