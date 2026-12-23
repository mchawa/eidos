---
type: delta/mutation
id: DLT-2026-179-PRESERVE-SPEC-3056
title: Preserve Spec Embeddings Across Schema Version Migrations
status: applied
intent:
  kind: enabler
  motivation: "Prevent unrelated SQLite knowledge-graph SCHEMA_VERSION bumps (such as adding new cache tables like public_surface_cache, mermaid_validation_cache, or memory_freshness_cache) from dropping expensive-to-recompute Harrier ONNX spec_embeddings rows (90-220s CPU rebuilds) while executing migrations atomically, strictly preserving INV-SEMANTIC-COMPLETE-RRF-GATE, and failing closed whenever the embedding schema, model format, or column layout changes or the database is corrupted."
vcs:
  branch: main
  base_commit: 63b0ed550bff0ce056d440caf67f1b0805f69dba
mutations:
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Preserve Spec Embeddings Across Schema Version Migrations
