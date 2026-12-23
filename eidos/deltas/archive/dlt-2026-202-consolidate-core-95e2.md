---
type: delta/mutation
id: DLT-2026-202-CONSOLIDATE-CORE-95E2
title: "Consolidate Core Spec, Workspace, Lifecycle, and Plugin Shared Primitives"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate duplicated brace-glob parsers, root system.md detectors, AsciiDoc comment/section scanners, YAML inline-comment splitters, local JSON Schema $ref resolvers, Git worktree/HEAD/shallow helpers, symlink/atomic-write utilities, contract parity loaders/scanners, and lifecycle archive/delta/memory boilerplate across CNT-EIDOS-CORE and CNT-EIDOS-PLUGIN while fixing latent divergences (0o600 permission clobbering, symlinked-root bypass, single-H2 contract wipeout, missing MEM prefix, unguarded audit_delta ambiguity, and upward core->vcs lazy import)."
vcs:
  branch: main
  base_commit: ecc58bd69ce5abe1aca53c4590a8bd0355a91869
mutations:
  - operation: modify
    target: CMP-SPEC-PARSER
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-REPO-CONFIG
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-DELTA-AUDITOR
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-PLUGIN-VALIDATOR
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-CORE-SHARED-PRIMITIVES-DEDUP
  - operation: modify
    target: CAP-SPEC-DELTA-MUTATIONS
  - operation: add
    target: INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP
---
# SpecDelta: Consolidate Core Spec, Workspace, Lifecycle, and Plugin Shared Primitives
