---
type: delta/mutation
id: DLT-2026-144-ALIGN-DESIGN-SCREEN-PATHS-D4AB
title: "Enforce Client-Scoped design/screen Paths and Ownership, Add --client to spec create, and Align Modern Contract Protocols"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: medium
  motivation: "Three schema, scaffolder, and validation discrepancies currently undermine design and contract integrity: (1) eidos spec create screen scaffolds into flat eidos/design/screens/ even though docs and eidos-spec declare client-scoped eidos/design/clients/<app>/screens/<screen> specs as canonical, and eidos validate fails to enforce client-scoped screen placement; (2) active design/screen (SCR-*) specs with no owning design/client (CLT-*.screens) pass validation silently and render with client: N/A in the portal; and (3) contract.schema.yaml omits modern runtime-handled protocol aliases (grpc_proto, rest_openapi, http_json, rest_http) while ContractParityValidator treats protobuf and grpc_proto inconsistently."
vcs:
  branch: main
  base_commit: f5fb0f2a5d56e8ea5d4c9c092a82e329bda97372
mutations:
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-DESIGN-ENGINE
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-EXP-002
  - operation: add
    target: INV-DESIGN-SCREEN-CLIENT-OWNERSHIP
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
---
# SpecDelta: Enforce Client-Scoped design/screen Paths and Ownership, Add --client to spec create, and Align Modern Contract Protocols
