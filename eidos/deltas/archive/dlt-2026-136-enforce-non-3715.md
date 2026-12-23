---
type: delta/mutation
id: DLT-2026-136-ENFORCE-NON-3715
title: "Enforce Non-Empty v1 Schema Constraints, Add CLI Client Platform and Delta Show Command, and Enforce Per-File POL-005 Coverage"
status: applied
intent:
  kind: enabler
  severity: medium
  motivation: "Close schema strictness gaps across all 16 v1 JSON Schemas (forbidding blank/whitespace titles, rules, routes, manifests, and empty code_paths arrays, and adding 'cli' to client.schema.yaml's platform enum), add a first-class 'eidos delta show <DLT-ID>' command so coding agents can inspect active and archived SpecDeltas without raw file reads while preserving the disjoint spec/delta CLI boundary, and align CI and test_pol_005_statement_test_coverage with POL-005-STATEMENT-TEST-COVERAGE by enforcing strictly >90% statement coverage on every individual Python source file under src/eidos/."
vcs:
  branch: main
  base_commit: e1022b338ebd4a42d4774fa444ef35f6874b8acf
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-EXP-002
  - operation: modify
    target: INV-CLIENT-DESIGN-BINDING
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: INV-SPEC-VALIDATION
  - operation: modify
    target: CAP-PROD-002
  - operation: add
    target: INV-DELTA-CLI-INSPECTION
  - operation: modify
    target: POL-005-STATEMENT-TEST-COVERAGE
  - operation: modify
    target: INV-POL-005-STATEMENT-TEST-COVERAGE
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Enforce Non-Empty v1 Schema Constraints, Add CLI Client Platform and Delta Show Command, and Enforce Per-File POL-005 Coverage
