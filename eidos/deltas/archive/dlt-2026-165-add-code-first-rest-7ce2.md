---
type: delta/mutation
id: DLT-2026-165-ADD-CODE-FIRST-REST-7CE2
title: Add Code-First REST Controller Discovery to eidos spec discover
status: applied
intent:
  kind: feature
  motivation: "eidos spec discover currently detects schema-first interface artifacts (OpenAPI, AsyncAPI, Protobuf, GraphQL, OpenRPC), leaving code-first REST APIs (ASP.NET Core Controllers / Minimal APIs, FastAPI, NestJS, Express, Spring Boot) undiscovered as rest_http contract candidates during brownfield onboarding."
vcs:
  branch: main
  base_commit: 0912edd982113b35971257fb712f7c01626710cb
mutations:
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-BROWNFIELD-REST-CONTROLLER-DISCOVERY
---
# SpecDelta: Add Code-First REST Controller Discovery to eidos spec discover
