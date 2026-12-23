---
type: delta/mutation
id: DLT-2026-185-ADD-GLOBAL-ROOT-PATH-08A4
title: Add Global Root -p/--path Option and Optional --design-system Flag on spec create
status: applied
intent:
  kind: feature
  motivation: "Allow users and AI agents in monorepos to pass '-p <subproject>/eidos' either globally before any subcommand (e.g. 'eidos -p packages/api/eidos validate') or after the subcommand without plugin split-brain, and allow 'eidos spec create' to target a specific DS-* design system safely via optional '--design-system' / '-d' in multi-design-system repositories."
vcs:
  branch: main
  base_commit: 2213cbe0438a20b56d8a6cc54ab3a3f0334f4405
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DESIGN-ENGINE
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-SPEC-CREATE-DESIGN-SYSTEM-FLAG
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Add Global Root -p/--path Option and Optional --design-system Flag on spec create
