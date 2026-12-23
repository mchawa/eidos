---
type: delta/mutation
id: DLT-2026-155-ADD-ACTIVE-TO-DEPRECATED-4AC3
title: Add Active-to-Deprecated Dependency and Undeclared Tier Guardrail Warnings
status: applied
intent:
  kind: feature
  motivation: "Two silent governance regressions currently pass eidos validate without feedback: (1) status: active specifications continuing to reference deprecated or retired entities (CNT-*, CMP-*, CTR-*, DS-*, CLT-*), and (2) CNT-* containers declaring a tier slug (e.g. a typo like cor instead of core) that does not appear in ARCH-*.import_boundaries.tier_rules, silently bypassing tier boundary enforcement."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-LIFECYCLE-AND-TIER-GUARDRAIL-WARNINGS
---
# SpecDelta: Add Active-to-Deprecated Dependency and Undeclared Tier Guardrail Warnings
