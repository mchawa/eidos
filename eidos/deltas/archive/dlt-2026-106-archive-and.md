---
type: delta/mutation
id: DLT-2026-106-ARCHIVE-AND
title: Archive and Slim Historical SpecDeltas and Explorations in Subdirectories Keeping Last 15
status: applied
intent:
  kind: feature
  motivation: "Prevent top-level directory clutter, FTS5 lexical search pollution (50-70% historical delta noise), and Web Portal payload bloat (1.55 MB / 66.3% duplicate delta JSON) by moving reconciled SpecDeltas (applied/rejected) and concluded Explorations (adopted/discarded) beyond the 15 most recent items (--keep-recent 15 default) into eidos/deltas/archive/ and eidos/explorations/archive/ with in-place AsciiDoc prose and expect: block slimming (~88% byte reduction), while keeping every archived record as a standard schema-valid AsciiDoc specification."
graduated_from: EXP-2026-008
vcs:
  branch: main
  base_commit: f6424c18987b4a2fd8a836413c7d88fc46331595
mutations:
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-CHANGELOG-GENERATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CAP-PROD-002
  - operation: add
    target: INV-DELTA-EXPLORATION-ARCHIVE-LEDGER
  - operation: modify
    target: CAP-PROD-003
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Archive and Slim Historical SpecDeltas and Explorations in Subdirectories Keeping Last 15
