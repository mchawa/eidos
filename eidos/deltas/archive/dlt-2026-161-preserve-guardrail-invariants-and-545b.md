---
type: delta/mutation
id: DLT-2026-161-PRESERVE-GUARDRAIL-INVARIANTS-AND-545B
title: Preserve Guardrail Invariants and Headroom in Tiered Context Slicing
status: applied
intent:
  kind: bug
  motivation: "When slicing files under high-invariant capabilities at guardrails tier (<= 1,000 tokens), incidental token overlap in test_binding paths can promote a narrow invariant ahead of foundational capability invariants, and _enforce_token_budget can evict invariants down to a single item while leaving >300 tokens of unused budget headroom."
vcs:
  branch: main
  base_commit: deb9b48e8b6206c5f9cae9bb306a95b150c7ec8d
mutations:
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CAP-AGENT-002
  - operation: add
    target: INV-CONTEXT-GUARDRAIL-INVARIANT-RETENTION
---
# SpecDelta: Preserve Guardrail Invariants and Headroom in Tiered Context Slicing
