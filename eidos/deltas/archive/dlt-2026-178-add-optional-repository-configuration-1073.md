---
type: delta/mutation
id: DLT-2026-178-ADD-OPTIONAL-REPOSITORY-CONFIGURATION-1073
title: Add Optional Repository Configuration File (eidos/eidos.yaml)
status: applied
intent:
  kind: feature
  motivation: "Provide an optional, schema-validated, project-scoped eidos/eidos.yaml configuration file inside the eidos/ directory (keeping repository roots uncluttered and monorepo sub-projects self-contained under <subproject>/eidos/eidos.yaml) with ergonomic CLI scaffolding and introspection (eidos config init/show/schema) for repo-level engine and workflow settings (workspace exclusions/test globs/sub-project exclusions, drift defaults/ ignore paths/check severities, context budgets/semantic mirror, team memory drift thresholds/caps, archive retention, plugin targets/hooks/update checks, and portal serve/build defaults) under deterministic CLI > EIDOS_* env > eidos/eidos.yaml > built-in defaults precedence, while preserving 100% zero-config operation when absent and keeping architectural truth strictly inside eidos/*.md.\n"
vcs:
  branch: main
  base_commit: 95116f7804d635e293a4aacb3d8cef674a9672d6
mutations:
  - operation: add
    target: CMP-REPO-CONFIG
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-ASSET-LOCATOR
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-INVARIANT-TRACEABILITY-VERIFIER
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-HOOK-RUNNER
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CNT-EIDOS-CLI
  - operation: add
    target: CMP-CLI-CONFIG-COMMANDS
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: modify
    target: CMP-CLI-PORTAL-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE
  - operation: modify
    target: CAP-DRIFT-DETECTION
  - operation: add
    target: INV-DRIFT-CONFIG-ENFORCEMENT-AND-SNAPSHOT-ISOLATION
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Add Optional Repository Configuration File (eidos/eidos.yaml)
