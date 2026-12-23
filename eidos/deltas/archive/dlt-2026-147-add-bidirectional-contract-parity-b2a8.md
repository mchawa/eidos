---
type: delta/mutation
id: DLT-2026-147-ADD-BIDIRECTIONAL-CONTRACT-PARITY-B2A8
title: Add Bidirectional Contract Parity for AsyncAPI and JSON-RPC Stdio Protocols
status: applied
intent:
  kind: feature
  motivation: "Seven of the nine protocols documented in contract.schema.yaml now enforce bidirectional parity in ContractParityValidator, leaving asyncapi (event channels and operations) and json_rpc_stdio (JSON-RPC / MCP tool and method names) as the only two unverified schema protocols."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-CONTRACT-ASYNCAPI-AND-JSONRPC-PARITY
---
# SpecDelta: Add Bidirectional Contract Parity for AsyncAPI and JSON-RPC Stdio Protocols
