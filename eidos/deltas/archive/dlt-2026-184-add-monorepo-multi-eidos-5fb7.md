---
type: delta/mutation
id: DLT-2026-184-ADD-MONOREPO-MULTI-EIDOS-5FB7
title: "Add Monorepo Multi-Eidos CLI Auto-Routing, Multi-Subproject Drift/Hook Evaluation, and Agent Guidance"
status: applied
intent:
  kind: feature
  motivation: "Prevent AI agents working from a monorepo root from accidentally targeting a missing or root-only eidos/ directory instead of the active sub-project eidos/, by combining monorepo guidance in AGENTS.md and bundled skills with deterministic CLI path/diff auto-routing, fail-closed sub-project discovery hints, and multi-subproject drift, validate, and Stop hook evaluation across both subproject-only and root+subproject layouts."
vcs:
  branch: main
  base_commit: 33b1d6793beb80fabc412d1b78cbc2d712ab10e7
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
  - operation: modify
    target: CMP-HOOK-RUNNER
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Add Monorepo Multi-Eidos CLI Auto-Routing, Multi-Subproject Drift/Hook Evaluation, and Agent Guidance
