---
type: delta/mutation
id: DLT-2026-102-ADD-EIDOS
title: Add eidos spec schema CLI introspection and frontmatter authoring guardrails
status: applied
intent:
  kind: feature
  motivation: "Eliminate agent YAML frontmatter trial-and-error by exposing dynamic v1 schema introspection (`eidos spec schema [TYPE] [--json]`) loaded directly from `assets/schemas/v1/` and tightening bundled Agent Skills with explicit `additionalProperties: false` guardrails and complete `SYS-*` / `ARCH-*` YAML examples."
vcs:
  branch: main
  base_commit: 0823a463a3591688ed251721de4de5501a77734c
mutations:
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CAP-PROD-001
---
# SpecDelta: Add eidos spec schema CLI introspection and frontmatter authoring guardrails
