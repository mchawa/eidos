---
type: delta/mutation
id: DLT-2026-149-SURFACE-ADVISORY-VALIDATION-WARNINGS-0BBC
title: Surface Advisory Validation Warnings in Living Web Portal and Add Fail-On-Warnings Flag
status: applied
intent:
  kind: feature
  motivation: "ValidationReport.warnings is currently surfaced only in CLI terminal and JSON outputs, leaving Living Web Portal reviewers blind to advisory warnings and preventing strict CI pipelines from opting into failing builds when new over-scoped source_path or prose symbol warnings are introduced."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CMP-PORTAL-SERVER
  - operation: modify
    target: SCR-PORTAL-HOME
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CTR-EIDOS-PORTAL
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-EXP-001
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-VALIDATION-WARNINGS-PORTAL-AND-CI-ESCALATION
---
# SpecDelta: Surface Advisory Validation Warnings in Living Web Portal and Add Fail-On-Warnings Flag
