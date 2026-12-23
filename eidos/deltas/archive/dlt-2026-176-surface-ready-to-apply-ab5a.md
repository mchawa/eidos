---
type: delta/mutation
id: DLT-2026-176-SURFACE-READY-TO-APPLY-AB5A
title: Surface Ready-to-Apply SpecDeltas in Eidos Drift and Fail-On-Warnings
status: applied
intent:
  kind: feature
  motivation: "Surface diff-touched and spec-overlapping open SpecDeltas (proposed/in_review/approved) whose declared mutations are already 100% verified on disk as advisory ready_to_apply_deltas in eidos drift (JSON, Rich terminal, and Markdown PR summaries) and escalate all ready_to_apply_deltas to exit code 1 under --fail-on-warnings so finished SpecDeltas are never merged or committed unapplied."
vcs:
  branch: main
  base_commit: cf9e05751c07dcaaf555054cde291947a4174be0
mutations:
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-DRIFT-READY-TO-APPLY-DELTAS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
---
# SpecDelta: Surface Ready-to-Apply SpecDeltas in Eidos Drift and Fail-On-Warnings
