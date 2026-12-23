---
type: delta/mutation
id: DLT-2026-156-ADD-PARALLEL-SPECDELTA-TARGET-5569
title: Add Parallel SpecDelta Target and Blast-Radius Conflict Detection
status: applied
intent:
  kind: feature
  motivation: "When multiple engineers or autonomous agents author parallel SpecDeltas concurrently, eidos delta create prevents ID collisions but provides no deterministic check for overlapping mutation targets or 1-hop blast-radius conflicts across active and proposed SpecDeltas."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-002
  - operation: add
    target: INV-DELTA-PARALLEL-CONFLICT-DETECTION
---
# SpecDelta: Add Parallel SpecDelta Target and Blast-Radius Conflict Detection
