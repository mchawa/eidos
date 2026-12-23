---
type: delta/mutation
id: DLT-2026-225-RESTORE-MULTI-SKILL-AGENT-8B82
title: Restore Multi-Skill Agent Layout for skills.sh
status: applied
intent:
  kind: enabler
  motivation: "Restore the 5-skill top-level Agent Skills catalog (eidos, eidos-spec, eidos-plan, eidos-ops, eidos-memory) under skills/ for native multi-skill distribution via skills.sh (npx skills add mchawa/eidos / uvx npx-skills add mchawa/eidos) while retaining skills/eidos/references/setup.md for rare one-off CLI/repo onboarding, eliminating the pull-based reference-file skip failure mode while preserving eidos doctor multi-skill skew detection and all per-skill word ceilings."
vcs:
  branch: main
  base_commit: 81f32c67674c6211e0200e9f5bb4f831cecff892
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-AGENT-ONBOARDING
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-PLUGIN-SKILL-SIZE-CEILING
  - operation: modify
    target: INV-PLUGIN-SKILL-CLI-PARITY
  - operation: modify
    target: INV-PLUGIN-SKILL-DELTA-RECONCILIATION
  - operation: modify
    target: INV-DOCTOR-SKILL-SKEW-DETECTION
  - operation: modify
    target: INV-MEMORY-CLI-AND-SKILL-PARITY
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-ENGINE-GENERICITY
  - operation: modify
    target: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Restore Multi-Skill Agent Layout for skills.sh
