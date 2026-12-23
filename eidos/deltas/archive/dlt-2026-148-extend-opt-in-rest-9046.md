---
type: delta/mutation
id: DLT-2026-148-EXTEND-OPT-IN-REST-9046
title: "Extend Opt-In REST HTTP Authorization Parity to Spring, NestJS, and FastAPI"
status: applied
intent:
  kind: feature
  motivation: "Opt-in authorization attribute parity for rest_http contracts currently extracts authorization metadata only for C# ASP.NET Core, leaving modern Java/Kotlin Spring, TypeScript NestJS, and Python FastAPI services with route parity but no authorization drift checks."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-CONTRACT-POLYGLOT-AUTH-PARITY
---
# SpecDelta: Extend Opt-In REST HTTP Authorization Parity to Spring, NestJS, and FastAPI
