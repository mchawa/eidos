---
type: delta/mutation
id: DLT-2026-189-MERGE-BUNDLED-8CDC
title: Merge Bundled Skills into Single Unified Eidos Skill with Progressive References
status: applied
intent:
  kind: enabler
  motivation: "Consolidate the 5 separate bundled Agent Skills (eidos, eidos-spec, eidos-plan, eidos-ops, eidos-memory) into a single unified 'eidos' Agent Skill following the agentskills.io 3-stage progressive disclosure pattern (skills/eidos/SKILL.md + skills/eidos/references/{spec,plan,ops,memory}.md), eliminating startup catalog clutter across all 9 supported coding harnesses while preserving core Eidos workflow activation, per-document no-growth word ceilings, recursive truthfulness checks, and fresh-install simplicity."
vcs:
  branch: main
  base_commit: bd42f7f357c47d050a82f34f021427c1a25038c5
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-PLUGIN-VALIDATOR
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-PLUGIN-SKILL-SIZE-CEILING
  - operation: modify
    target: INV-PLUGIN-SKILL-CLI-PARITY
  - operation: modify
    target: INV-PLUGIN-SKILL-DELTA-RECONCILIATION
  - operation: modify
    target: INV-PLUGIN-INSTALL-TRUTHFULNESS
  - operation: modify
    target: INV-MEMORY-CLI-AND-SKILL-PARITY
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Merge Bundled Skills into Single Unified Eidos Skill with Progressive References
