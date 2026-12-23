---
type: delta/mutation
id: DLT-2026-166-EXPAND-CANONICAL-5F92
title: "Expand Canonical Contract Protocols with Polyglot Interface, WSDL, Avro, SQL DDL, tRPC, WebSocket, MCP, Polyglot CLI, OpenAPI 3.1 Webhooks, and Bidirectional JSON Schema Parity"
status: applied
intent:
  kind: feature
  motivation: "Eidos currently enforces a 10-value canonical tech/contract protocol enum (9 verified protocols plus other/custom_protocol), skips non-Python files on cli_args contracts, inspects only paths (ignoring OpenAPI 3.1 webhooks) on openapi contracts, and checks json_schema only forward-only on top-level properties (ignoring $defs/definitions and phantom removed properties). Adding 7 first-class canonical protocols (code_interface, wsdl, avro, sql_ddl, trpc, websocket, mcp) alongside polyglot cli_args support (Go cobra, Rust clap, Node/TS commander/yargs, C# System.CommandLine), OpenAPI 3.1 webhooks parity, and bidirectional json_schema + $defs/definitions parity closes these contract drift blind spots via deterministic, zero-network static verification across two focused leaf parity modules while preserving POL-004 and INV-CORE-MODULAR-COMPONENT-COHESION."
vcs:
  branch: main
  base_commit: a5a0191b6fc8f38fa9dc54622c53eb9bb8fd71ba
mutations:
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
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
  - operation: modify
    target: INV-CONTRACT-PROTOCOL-SCHEMA-SYNC
  - operation: add
    target: INV-CONTRACT-EXTENDED-PROTOCOLS-PARITY
  - operation: add
    target: INV-CONTRACT-CLI-OPENAPI-JSONSCHEMA-PARITY
  - operation: modify
    target: INV-BROWNFIELD-DETERMINISTIC-DISCOVERY
---
# SpecDelta: Expand Canonical Contract Protocols with Polyglot Interface, WSDL, Avro, SQL DDL, tRPC, WebSocket, MCP, Polyglot CLI, OpenAPI 3.1 Webhooks, and Bidirectional JSON Schema Parity
