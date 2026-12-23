---
type: delta/mutation
id: DLT-2026-157-ADD-TURNKEY-CI-WORKFLOW-1FD9
title: Add Turnkey CI Workflow Templates to eidos init
status: applied
intent:
  kind: feature
  motivation: "Teams initializing Eidos with eidos init currently receive the living specification skeleton but must hand-author CI/CD pipelines to enforce eidos validate and eidos drift on pull requests; adding an opt-in --ci github|gitlab flag to eidos init scaffolds non-destructive, deterministic CI workflow templates out of the box."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-REPO-INITIALIZER
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-INIT-CI-WORKFLOW-TEMPLATES
---
# SpecDelta: Add Turnkey CI Workflow Templates to eidos init
