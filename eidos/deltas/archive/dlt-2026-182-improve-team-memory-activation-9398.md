---
type: delta/mutation
id: DLT-2026-182-IMPROVE-TEAM-MEMORY-ACTIVATION-9398
title: "Improve Team Memory Activation, Capture Ergonomics, Guardrails Guidance, and Advisory Drift/Doctor Visibility"
status: applied
intent:
  kind: feature
  motivation: "Team operational memories (eidos/memory/mem-*.md) are severely underutilized in day-to-day engineering sessions because (1) AGENTS.md only triggers capture \"when corrected\" rather than on self-discovered build/test/CI/tooling gotchas and eidos/SKILL.md omits memory checks from its Stage 2 pre-completion review, (2) eidos context strips actionable guidance unless --tier deep is requested, (3) eidos memory add requires verbose mandatory flags without auto-inferring entity anchors from --file or uncommitted diffs and lacks an in-place update command, and (4) neither eidos drift nor eidos doctor surfaces non-blocking memory advisories. Delivering these four quick wins closes the capture, surfacing, and maintenance feedback loops while preserving strict non-blocking memory isolation and existing skill word ceilings.\n"
vcs:
  branch: main
  base_commit: 218cfb91a839bfd736a15d531a151117d02d3f96
mutations:
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-MEMORY-LIFECYCLE-AND-SANITIZER
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-CONTEXT-TEAM-MEMORY-ATTACHMENT
  - operation: modify
    target: INV-MEMORY-CLI-AND-SKILL-PARITY
  - operation: add
    target: INV-DOCTOR-TEAM-MEMORY-ADVISORY
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-DRIFT-AFFECTED-MEMORIES-ADVISORY
---
# SpecDelta: Improve Team Memory Activation, Capture Ergonomics, Guardrails Guidance, and Advisory Drift/Doctor Visibility
