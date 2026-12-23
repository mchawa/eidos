---
type: delta/mutation
id: DLT-2026-153-ADD-DETERMINISTIC-BROWNFIELD-DISCOVERY-56F8
title: Add Deterministic Brownfield Discovery Command eidos spec discover
status: applied
intent:
  kind: feature
  motivation: "Onboarding existing polyglot repositories onto Eidos currently requires manual inspection of project manifests, API schemas, and test suites before scaffolding containers and contracts; a deterministic zero-AI eidos spec discover command scanning workspace manifests and interface artifacts will accelerate brownfield onboarding while upholding POL-004."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-BROWNFIELD-DETERMINISTIC-DISCOVERY
---
# SpecDelta: Add Deterministic Brownfield Discovery Command eidos spec discover
