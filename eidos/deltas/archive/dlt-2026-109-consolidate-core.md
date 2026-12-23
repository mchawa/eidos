---
type: delta/mutation
id: DLT-2026-109-CONSOLIDATE-CORE
title: "Consolidate Core Workspace Resolution, Excluded Directory Sets, and Entity Prefix Registry"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate duplicated workspace/path resolution heuristics, divergent excluded-directory sets, duplicate tracked-file and test-file classifiers, and five separate entity prefix/path inference tables across core, index, and vcs modules."
vcs:
  branch: main
  base_commit: aa3bd6d52481a6984c6db704df0c93f2c68c453b
mutations:
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-SPEC-PARSER
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-DELTA-AUDITOR
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CMP-DRIFT-DETECTOR
---
# SpecDelta: Consolidate Core Workspace Resolution, Excluded Directory Sets, and Entity Prefix Registry
