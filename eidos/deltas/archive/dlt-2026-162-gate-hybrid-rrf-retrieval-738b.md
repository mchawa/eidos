---
type: delta/mutation
id: DLT-2026-162-GATE-HYBRID-RRF-RETRIEVAL-738B
title: Gate Hybrid RRF Retrieval on Complete Semantic Embedding Sync
status: applied
intent:
  kind: bug
  motivation: "When a local Harrier ONNX semantic sync is interrupted mid-run, spec_embeddings is left partially populated (e.g., 126/176 entities), causing Hybrid RRF queries to fuse incomplete cosine rankings with BM25 and silently demote unembedded specifications."
vcs:
  branch: main
  base_commit: 8035ba42f0aebea767b8fee2a90c416b0350310a
mutations:
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CAP-AGENT-001
  - operation: add
    target: INV-SEMANTIC-COMPLETE-RRF-GATE
---
# SpecDelta: Gate Hybrid RRF Retrieval on Complete Semantic Embedding Sync
