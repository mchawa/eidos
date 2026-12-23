---
type: delta/mutation
id: DLT-2026-174-REMOVE-NUMBERING-FROM-LIVING-E4E4
title: Remove Numbering from Living Specification IDs and Align Semantic Naming Conventions
status: applied
intent:
  kind: enabler
  motivation: "Eliminate arbitrary numeric IDs and numbered filenames across living specifications (SYS-*, ARCH-*, CAP-*, POL-*, and policy INV-*/DEC-*) in favor of descriptive semantic names, while aligning v1 schema descriptions, scaffolder filename/example synthesis, CLI help, bundled skills, tests, and docs (keeping chronological EXP-2026-* and DLT-2026-* numbering intact)."
tombstone:
  allowed_reasons:
    - path: eidos/explorations/
      reason: Historical adopted/discarded explorations (EXP-2026-*) retain original snapshot prose references.
    - path: tests/test_scaffolder.py
      reason: INV-ENGINE-GENERICITY negative regex guards intentionally keep legacy numbered Eidos-self ID patterns blocked.
    - path: tests/test_portal.py
      reason: "BANNED_JARGON negative UI test retains legacy 'POL-002 Traceability' regression token."
    - path: src/eidos/portal/frontend/tests/presentation.test.ts
      reason: "BANNED_JARGON negative UI test retains legacy 'POL-002 Traceability' regression token."
vcs:
  branch: main
  base_commit: 809743ada6d6ba36ca72eb6f208a534a2db3c365
mutations:
  - operation: modify
    target: SYS-EIDOS
  - operation: modify
    target: ARCH-EIDOS
  - operation: remove
    target: CAP-AGENT-001
  - operation: add
    target: CAP-AGENT-ADAPTER
  - operation: remove
    target: CAP-AGENT-002
  - operation: add
    target: CAP-AST-CODE-GRAPH
  - operation: remove
    target: CAP-EXP-001
  - operation: add
    target: CAP-LIVING-WEB-PORTAL
  - operation: remove
    target: CAP-EXP-002
  - operation: add
    target: CAP-MULTI-DESIGN-SYSTEMS
  - operation: remove
    target: CAP-PROD-001
  - operation: add
    target: CAP-LIVING-SPEC-ENGINE
  - operation: remove
    target: CAP-PROD-002
  - operation: add
    target: CAP-SPEC-DELTA-MUTATIONS
  - operation: remove
    target: CAP-PROD-003
  - operation: add
    target: CAP-EXPLORATION-DISCOVERY
  - operation: remove
    target: CAP-VCS-001
  - operation: add
    target: CAP-DRIFT-DETECTION
  - operation: remove
    target: POL-001-GIT-SOURCE-OF-TRUTH
  - operation: remove
    target: INV-POL-001-GIT-SOURCE-OF-TRUTH
  - operation: add
    target: POL-GIT-SOURCE-OF-TRUTH
  - operation: add
    target: INV-POL-GIT-SOURCE-OF-TRUTH
  - operation: remove
    target: POL-002-INVARIANT-TEST-ENFORCEMENT
  - operation: remove
    target: INV-POL-002-INVARIANT-TEST-ENFORCEMENT
  - operation: add
    target: POL-INVARIANT-TEST-ENFORCEMENT
  - operation: add
    target: INV-POL-INVARIANT-TEST-ENFORCEMENT
  - operation: remove
    target: POL-003-CONTINUOUS-DOCUMENTATION-SYNC
  - operation: remove
    target: INV-POL-003-CONTINUOUS-DOCUMENTATION-SYNC
  - operation: add
    target: POL-CONTINUOUS-DOCUMENTATION-SYNC
  - operation: add
    target: INV-POL-CONTINUOUS-DOCUMENTATION-SYNC
  - operation: remove
    target: POL-004-ZERO-AI-CALL-DEPENDENCY
  - operation: remove
    target: INV-POL-004-ZERO-AI-CALL-DEPENDENCY
  - operation: add
    target: POL-ZERO-AI-CALL-DEPENDENCY
  - operation: add
    target: INV-POL-ZERO-AI-CALL-DEPENDENCY
  - operation: remove
    target: POL-005-STATEMENT-TEST-COVERAGE
  - operation: remove
    target: INV-POL-005-STATEMENT-TEST-COVERAGE
  - operation: add
    target: POL-STATEMENT-TEST-COVERAGE
  - operation: add
    target: INV-POL-STATEMENT-TEST-COVERAGE
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CNT-EIDOS-VCS
  - operation: modify
    target: CNT-EIDOS-DOCS
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-DELTA-AUDITOR
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-GETTING-STARTED
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-INVARIANT-TRACEABILITY-VERIFIER
  - operation: modify
    target: CMP-MEMORY-ENGINE
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: DOM-SPEC-ENGINE
  - operation: modify
    target: DOM-VCS-LIFECYCLE
  - operation: modify
    target: SCR-PORTAL-CATALOG
---
# SpecDelta: Remove Numbering from Living Specification IDs and Align Semantic Naming Conventions
