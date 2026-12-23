---
type: delta/mutation
id: DLT-2026-159-FIX-CRAMPED-FULL-SPECIFICATION-F29C
title: Fix Cramped Full Specification Reading Space in Container and Component Inspector
status: applied
intent:
  kind: bug
  bug_classification: spec_violation
  severity: medium
  motivation: "Inside the Architecture view's Container/Component Inspector drawer (#c4InspectorDrawer in ArchitectureView.tsx), the Full Specification section is trapped inside a max-h-[360px] overflow-y-auto inner scroll container wrapped in a redundant bordered card around AsciiDocRenderer, leaving less than ~260px of vertical text space inside an already-scrollable 95vh Sheet—violating UIC-PORTAL-READER and INV-PORTAL-READING-ERGONOMICS—and focused internal components (CMP-*) do not surface their own uncramped Full Specification prose."
vcs:
  branch: main
  base_commit: 6ebe7cc422274d691049077f0c92d04c9316a366
mutations:
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: UIC-PORTAL-READER
  - operation: modify
    target: SCR-PORTAL-ARCHITECTURE
  - operation: modify
    target: CAP-EXP-001
  - operation: add
    target: INV-PORTAL-INSPECTOR-FULL-SPEC-READING
---
# SpecDelta: Fix Cramped Full Specification Reading Space in Container and Component Inspector
