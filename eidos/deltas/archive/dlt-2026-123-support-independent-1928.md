---
type: delta/mutation
id: DLT-2026-123-SUPPORT-INDEPENDENT-1928
title: Support Independent Sub-Project Eidos Directories in Monorepos
status: applied
intent:
  kind: feature
  motivation: "Enable monorepos to host independent sub-project eidos/ directories (e.g. packages/api/eidos/, services/billing/eidos/) sharing a single enclosing .git root, where each sub-project resolves source_path, specification_file, test_binding, knowledge graph indexing, SpecDelta baselines, drift detection, CLI commands, and portals strictly within its own sub-project directory boundary without cross-project bleed, while sharing a single Git-root Harrier ONNX semantic model cache (<git_root>/eidos/.cache) and a single Git-root Agent Plugin and AGENTS.md installation."
vcs:
  branch: main
  base_commit: 02ced8d932d8f9d4332d053df98539439272a216
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-REPO-INITIALIZER
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-HOOK-RUNNER
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: CAP-VCS-001
  - operation: add
    target: INV-MONOREPO-SUBPROJECT-ISOLATION
---
# SpecDelta: Support Independent Sub-Project Eidos Directories in Monorepos
