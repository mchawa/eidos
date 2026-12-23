---
type: delta/mutation
id: DLT-2026-198-HARDEN-SPEC-VALIDATION-CONTRACT-E202
title: "Harden Spec Validation, Contract Parity, Lifecycle Paths, and Plugin Config Editing"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: critical
  motivation: "Eliminate exponential SignalR ReDoS, Python PublicSurfaceValidator ast.walk scope leaks, multi-file Python cli_args false positives, string-corrupting comment stripping, literal [id] and absolute glob crashes, doc-relative import-boundary bypasses, YAML plain-scalar apostrophe frontmatter wipes, scaffolder/archive path traversal and symlink escapes, SpecDelta INV-*/0-byte/empty-expect verification gaps, and plugin .aider.conf.yml/CLAUDE.md/SemVer edge cases."
vcs:
  branch: main
  base_commit: 21454958c11d727699958a425756e66d2b368629
mutations:
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DESIGN-ENGINE
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-SPEC-VALIDATION-AND-PARITY-HARDENING
  - operation: modify
    target: CAP-SPEC-DELTA-MUTATIONS
  - operation: add
    target: INV-LIFECYCLE-AND-DELTA-HARDENING
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING
---
# SpecDelta: Harden Spec Validation, Contract Parity, Lifecycle Paths, and Plugin Config Editing
