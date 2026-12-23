---
type: delta/mutation
id: DLT-2026-135-FIX-CONTRACT-6A95
title: "Fix Contract and Public Surface Parity, YAML and Workspace Edge Cases, and SpecDelta Lifecycle Verification"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: high
  motivation: "Eliminate false positives and false passes in gRPC/protobuf, OpenAPI, cli_args, and == Public Surface contract/AST validation; harden YAML frontmatter scalar updates, trailing document-end markers, invalid UTF-8 handling, parent-directory-first entity type inference, Git-tracked excluded-dir preservation, repo-relative .agents checks, cached monorepo discovery, and {a,b} brace globs; and fix SpecDelta ID branch collisions, ambiguous/broad prefix lookups, vacuous mutations: [] verification, shallow/CRLF baseline hashing, expect: post-conditions on remove/deprecate/null/test_binding, destructive exploration archiving, tombstone pattern schema parity, changelog misattribution/hardcoded branding, and invalid scaffolder fallback IDs."
vcs:
  branch: main
  base_commit: e1022b338ebd4a42d4774fa444ef35f6874b8acf
mutations:
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-SPEC-PARSER
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-DELTA-ENGINE
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DELTA-AUDITOR
  - operation: modify
    target: CMP-CHANGELOG-GENERATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: CAP-PROD-002
  - operation: modify
    target: INV-SPEC-VALIDATION
  - operation: modify
    target: INV-SPEC-GRAPH-INTEGRITY
  - operation: modify
    target: INV-ENGINE-GENERICITY
  - operation: modify
    target: INV-FOREIGN-REPO-E2E
  - operation: modify
    target: INV-MUTATION-REVERSIBILITY
  - operation: modify
    target: INV-DELTA-VERIFY-MODIFICATION-EVIDENCE
  - operation: modify
    target: INV-DELTA-EXPLORATION-ARCHIVE-LEDGER
  - operation: modify
    target: INV-DELTA-CHANGELOG-GENERATION
---
# SpecDelta: Fix Contract and Public Surface Parity, YAML and Workspace Edge Cases, and SpecDelta Lifecycle Verification
