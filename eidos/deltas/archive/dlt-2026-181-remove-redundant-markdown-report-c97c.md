---
type: delta/mutation
id: DLT-2026-181-REMOVE-REDUNDANT-MARKDOWN-REPORT-C97C
title: Remove Redundant --markdown Report Flag and summary_markdown Renderer from eidos drift
status: applied
intent:
  kind: enabler
  motivation: "Remove the redundant --markdown/-m flag on eidos drift and the ~125-line Markdown table renderer (summary_markdown) because CI drift gates are consumed programmatically via --json by AI coding agents or via standard terminal output, eliminating maintenance overhead across a third drift renderer."
vcs:
  branch: main
  base_commit: 218cfb91a839bfd736a15d531a151117d02d3f96
mutations:
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CNT-EIDOS-VCS
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: modify
    target: INV-DRIFT-READY-TO-APPLY-DELTAS
  - operation: modify
    target: INV-DRIFT-UNTOUCHED-CONSUMERS
  - operation: modify
    target: CMP-REPO-INITIALIZER
  - operation: modify
    target: CMP-PORTAL-ASSETS
---
# SpecDelta: Remove Redundant --markdown Report Flag and summary_markdown Renderer from eidos drift
