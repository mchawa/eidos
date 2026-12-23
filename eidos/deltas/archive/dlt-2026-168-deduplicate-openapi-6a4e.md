---
type: delta/mutation
id: DLT-2026-168-DEDUPLICATE-OPENAPI-6A4E
title: "Deduplicate OpenAPI vs rest_http Discovery, Prioritize Service Container Types, and Harden FastAPI Route Scanning"
status: applied
intent:
  kind: bug
  bug_classification: spec_gap
  severity: medium
  motivation: "Eliminate three real-world brownfield discovery defects reported on OpenAPI-first FastAPI repositories: redundant unmapped rest_http candidates alongside mapped/co-located OpenAPI contracts, web services with [project.scripts] or package.json bin entries misclassified as cli, and FastAPI routes missed due to @*.api_route, keyword path=, dotted decorator targets, imperative add_api_route/add_route, f-string/concat paths, or over-broad test filename filtering."
vcs:
  branch: main
  base_commit: 14013a9a5927dceaca316612d7beddecf065f9c6
mutations:
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CAP-PROD-001
  - operation: modify
    target: INV-BROWNFIELD-DETERMINISTIC-DISCOVERY
  - operation: modify
    target: INV-BROWNFIELD-REST-CONTROLLER-DISCOVERY
---
# SpecDelta: Deduplicate OpenAPI vs rest_http Discovery, Prioritize Service Container Types, and Harden FastAPI Route Scanning
