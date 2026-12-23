---
type: delta/mutation
id: DLT-2026-150-ADD-EARLIER-SPECDELTA-AUTHORING-39A4
title: Add Earlier SpecDelta Authoring Guardrails for Changelog Hygiene and Duplicate Decision Hints
status: applied
intent:
  kind: enabler
  motivation: "Two SpecDelta authoring pitfalls currently pass eidos validate or produce cryptic errors only late in testing: (1) raw AsciiDoc file extensions in delta intent motivation text leak into compiled CHANGELOG output, and (2) declaring a DEC-* ID in both a proposed delta's decisions block and a target container's expect post-condition produces a generic duplicate-ID collision without explaining that planned decisions belong on the owning container or component."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-CHANGELOG-GENERATOR
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CAP-PROD-002
  - operation: add
    target: INV-DELTA-AUTHORING-GUARDRAILS
---
# SpecDelta: Add Earlier SpecDelta Authoring Guardrails for Changelog Hygiene and Duplicate Decision Hints
