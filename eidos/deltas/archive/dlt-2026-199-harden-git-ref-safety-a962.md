---
type: delta/mutation
id: DLT-2026-199-HARDEN-GIT-REF-SAFETY-A962
title: "Harden Git Ref Safety, Commit-Range Drift Snapshots, and Workspace Glob Resolution"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: critical
  motivation: "Prevent Git argument injection (e.g. --output= file overwrite) and ambiguous-ref failures, preserve export-ignore files and linguist-generated/vendored filtering in commit-range detect_drift snapshots, fix monorepo subproject blob prefix collisions and non-HEAD auto base-ref resolution, restore untouched constructor/Kotlin/Swift consumer detection, and fix Next.js [id] literal path and segment-boundary glob matching."
vcs:
  branch: main
  base_commit: 21454958c11d727699958a425756e66d2b368629
mutations:
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-INVARIANT-TRACEABILITY-VERIFIER
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-VCS-DRIFT-AND-WORKSPACE-HARDENING
---
# SpecDelta: Harden Git Ref Safety, Commit-Range Drift Snapshots, and Workspace Glob Resolution
