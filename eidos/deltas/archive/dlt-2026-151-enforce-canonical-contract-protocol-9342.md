---
type: delta/mutation
id: DLT-2026-151-ENFORCE-CANONICAL-CONTRACT-PROTOCOL-9342
title: Enforce Canonical Contract Protocol Enum with Conditional Custom Protocol
status: applied
intent:
  kind: feature
  motivation: "tech/contract currently leaves protocol as an open free-text string (pattern: non-whitespace), allowing misspelled or non-canonical protocol names (e.g. grpc, rest, open_api) to pass schema validation silently while bypassing ContractParityValidator; enforcing a strict canonical protocol enum plus an explicit other option with a conditionally required custom_protocol field eliminates silent parity bypasses while preserving extensibility for niche or custom protocols."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-DOMAIN-MODELS
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CTR-EIDOS-PORTAL
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
---
# SpecDelta: Enforce Canonical Contract Protocol Enum with Conditional Custom Protocol
