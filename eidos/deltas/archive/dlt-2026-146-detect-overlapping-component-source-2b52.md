---
type: delta/mutation
id: DLT-2026-146-DETECT-OVERLAPPING-COMPONENT-SOURCE-2B52
title: Detect Overlapping Component Source Paths and ASP.NET Core Base Controller Inheritance
status: applied
intent:
  kind: feature
  motivation: "Brownfield polyglot repositories frequently exhibit two structural blind spots: (1) sibling CMP-* components declaring overlapping source_path directories or files that skew AST ownership and consumes_api edges without any validation warning, and (2) enterprise ASP.NET Core controllers inheriting [Route] and [Authorize] attributes from a shared BaseApiController defined in another file."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CNT-EIDOS-CORE
  - operation: modify
    target: CAP-PROD-001
  - operation: add
    target: INV-OVERLAPPING-SOURCE-PATH-AND-BASE-CONTROLLER-PARITY
---
# SpecDelta: Detect Overlapping Component Source Paths and ASP.NET Core Base Controller Inheritance
