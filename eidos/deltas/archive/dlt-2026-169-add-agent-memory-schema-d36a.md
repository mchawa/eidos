---
type: delta/mutation
id: DLT-2026-169-ADD-AGENT-MEMORY-SCHEMA-D36A
title: "Add Agent Memory Schema, Validation & Drift Isolation (Phase 1)"
status: applied
intent:
  kind: feature
  motivation: "Graduate Phase 1 of EXP-2026-012 by establishing the canonical 17th Eidos v1 schema (agent/memory, MEM-*) and template under assets/schemas/v1/agent/, extending defs.yaml decision.graduated_from to accept MEM-*, registering MEM- in DomainModels and AssetLocator, rejecting direct memory creation in LifecycleScaffolder in favor of Phase 3's eidos memory add, isolating advisory memory target references from blocking SpecValidator broken_references and ValidationReport.warnings (--fail-on-warnings safe), and splitting eidos/memory/** into ChangedFilesClassification.memory_files so memory edits neither mask structural code drift nor defeat CMP-HOOK-RUNNER's zero-edit Q&A Stop hook short-circuit.\n"
graduated_from: EXP-2026-012
vcs:
  branch: main
  base_commit: b9f03f93280614f7e564d1cb9db004d1afa6dc5c
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-ASSET-LOCATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: INV-SPEC-VALIDATION
  - operation: modify
    target: INV-DOCS-SYNCHRONIZATION
  - operation: add
    target: INV-AGENT-MEMORY-SCHEMA-ISOLATION
  - operation: modify
    target: CAP-VCS-001
  - operation: add
    target: INV-DRIFT-MEMORY-FILE-ISOLATION
---
# SpecDelta: Add Agent Memory Schema, Validation & Drift Isolation (Phase 1)
