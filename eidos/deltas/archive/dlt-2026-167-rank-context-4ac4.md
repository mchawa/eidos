---
type: delta/mutation
id: DLT-2026-167-RANK-CONTEXT-4AC4
title: Rank Context Capability Invariants by AST Test-to-Source Coupling and ID Specificity
status: applied
intent:
  kind: enabler
  motivation: "Replace fragile lexical-only capability invariant ranking in TieredContextCompressor with observed AST test-to-source import coupling and ID token specificity precision, while isolating hermetic ranking assertions from live-catalog smoke tests in tests/test_context.py."
vcs:
  branch: main
  base_commit: 93b3d8155b9197553437f501f0a14faaf2a76796
mutations:
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CAP-AGENT-002
  - operation: modify
    target: INV-CONTEXT-GUARDRAIL-INVARIANT-RETENTION
---
# SpecDelta: Rank Context Capability Invariants by AST Test-to-Source Coupling and ID Specificity
