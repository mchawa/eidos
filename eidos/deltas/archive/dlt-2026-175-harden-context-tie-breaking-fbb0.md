---
type: delta/mutation
id: DLT-2026-175-HARDEN-CONTEXT-TIE-BREAKING-FBB0
title: "Harden Context Tie-Breaking, CLI Help AST Diffing, Schema Genericity, and Doctor Open-Delta Diagnostics"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate alphabetical ID sensitivity in eidos context capability/policy slicing, ignore prose-only CLI help string edits inside Typer/Click descriptors during AST structural drift classification, extend INV-ENGINE-GENERICITY to bundled v1 schemas, surface non-blocking ready-to-apply open SpecDeltas in eidos doctor, and prevent stale mid-run coverage.json false failures in test_pol_statement_test_coverage."
vcs:
  branch: main
  base_commit: 1493b2d71cad8693766f931f37c988d7c17ef9b3
mutations:
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
  - operation: modify
    target: CMP-CLI-DOCTOR-HOOKS
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: modify
    target: INV-ENGINE-GENERICITY
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Harden Context Tie-Breaking, CLI Help AST Diffing, Schema Genericity, and Doctor Open-Delta Diagnostics
