---
type: delta/mutation
id: DLT-2026-177-SURFACE-UNTOUCHED-3F20
title: Surface Untouched Sibling Consumers in Drift Detection
status: applied
intent:
  kind: feature
  motivation: "Provide deterministic, polyglot, harness-agnostic review signals in eidos drift by surfacing untouched governed source files outside the diff that import and reference modified, removed, or body-changed symbols (including 1-hop re-export barrels and deleted targets), without requiring AI subagents or non-generic coverage-report parsers."
vcs:
  branch: main
  base_commit: 4c69da2468fd26bef7f1bcf1b9ba5c9faf15a972
mutations:
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-VCS
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-DRIFT-UNTOUCHED-CONSUMERS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Surface Untouched Sibling Consumers in Drift Detection
