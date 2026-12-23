---
type: delta/mutation
id: DLT-2026-143-ADD-ADVISORY-VALIDATION-WARNINGS-943B
title: Add Advisory Validation Warnings for Over-Scoped source_path Entries and Prose Symbol Drift
status: applied
intent:
  kind: feature
  motivation: "eidos validate currently emits only blocking errors (schema_errors and broken_references), leaving two real drift blind spots undetected: (1) over-scoped directories in multi-entry CMP-*.source_path that contribute zero symbols to == Public Surface and inject spurious consumes_api/depends_on edges, and (2) nonexistent code symbols referenced outside == Public Surface in active CNT-*/CMP-* narrative sections."
vcs:
  branch: main
  base_commit: f5fb0f2a5d56e8ea5d4c9c092a82e329bda97372
mutations:
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-VALIDATION-ADVISORY-WARNINGS
---
# SpecDelta: Add Advisory Validation Warnings for Over-Scoped source_path Entries and Prose Symbol Drift
