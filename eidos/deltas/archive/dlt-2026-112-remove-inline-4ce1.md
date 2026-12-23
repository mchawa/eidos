---
type: delta/mutation
id: DLT-2026-112-REMOVE-INLINE-4CE1
title: Remove Inline Components and SpecDelta Mutation Parent
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the dual-mode inline vs. promoted C4 Level 3 component model so that all CMP-* components are standalone specifications under eidos/architecture/components/, remove the obsolete eidos spec component promote/inline commands (CMP-CLI-COMPONENT-COMMANDS), and remove mutations[].parent from SpecDelta schemas and lifecycle engines with zero backward-compatibility shims."
vcs:
  branch: main
  base_commit: 05536df63a44c9d1d203eec206f857ae4f964f24
mutations:
  - operation: remove
    target: CMP-CLI-COMPONENT-COMMANDS
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CNT-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CNT-EIDOS-PORTAL
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CNT-EIDOS-VCS
  - operation: modify
    target: CNT-EIDOS-DOCS
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-DELTA-AUDITOR
  - operation: modify
    target: CMP-SPEC-PARSER
  - operation: modify
    target: CMP-DESIGN-ENGINE
  - operation: modify
    target: CMP-REPO-INITIALIZER
  - operation: modify
    target: CMP-ASSET-LOCATOR
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-CHANGELOG-GENERATOR
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-CLI-PORTAL-COMMANDS
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CMP-PORTAL-SERVER
  - operation: modify
    target: CMP-PORTAL-BUILDER
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-PLUGIN-VALIDATOR
  - operation: modify
    target: CMP-HOOK-MANAGER
  - operation: modify
    target: CMP-HOOK-RUNNER
  - operation: modify
    target: CMP-DOCS-GETTING-STARTED
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CONFIG
  - operation: modify
    target: ARCH-EIDOS-001
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: CAP-PROD-002
  - operation: modify
    target: CAP-AGENT-001
---
# SpecDelta: Remove Inline Components and SpecDelta Mutation Parent
