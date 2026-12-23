---
type: delta/mutation
id: DLT-2026-171-ADD-TEAM-MEMORY-CLI-D661
title: "Add Team Memory CLI, Sanitizer, Dedup & eidos-memory Skill (Phase 3)"
status: applied
intent:
  kind: feature
  motivation: "Graduate Phase 3 of EXP-2026-012 by delivering the deterministic team memory lifecycle engine (CMP-MEMORY-ENGINE: collision-resistant MEM-* IDs, zero-warning AsciiDoc body sanitizer, calibrated BM25 and pre-computed Harrier overlap detection, standalone/embedded promotion target resolution, and non-blocking memory auditing), mounting the 8-subcommand 'eidos memory' CLI group (CMP-CLI-MEMORY-COMMANDS: add, list, search, show, verify, archive, audit, promote) under CTR-EIDOS-CLI 1.9.0, and shipping the dedicated 5th bundled Agent Skill ('eidos-memory', <= 450 words) plus concise AGENTS.md trigger while keeping all 4 existing skills within their original no-growth word ceilings.\n"
graduated_from: EXP-2026-012
vcs:
  branch: main
  base_commit: b9f03f93280614f7e564d1cb9db004d1afa6dc5c
mutations:
  - operation: add
    target: CMP-MEMORY-ENGINE
  - operation: add
    target: CMP-CLI-MEMORY-COMMANDS
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CNT-EIDOS-CLI
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-MEMORY-LIFECYCLE-AND-SANITIZER
  - operation: modify
    target: CAP-AGENT-001
  - operation: add
    target: INV-MEMORY-CLI-AND-SKILL-PARITY
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Add Team Memory CLI, Sanitizer, Dedup & eidos-memory Skill (Phase 3)
