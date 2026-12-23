---
type: delta/mutation
id: DLT-2026-154-ADD-ARCHITECTURE-GOVERNANCE-HEALTH-4C33
title: Add Architecture Governance Health Scorecard to Index CLI and Portal
status: applied
intent:
  kind: feature
  motivation: "Architects and engineering leads currently lack a single deterministic governance health scorecard quantifying source file ownership coverage, Public Surface documentation rate, contract specification_file verification rate, capability invariant coverage, and import-boundary ratchet debt across the repository."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-GRAPH-STORAGE
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: SCR-PORTAL-HOME
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-AGENT-002
  - operation: add
    target: INV-INDEX-GOVERNANCE-HEALTH-SCORECARD
---
# SpecDelta: Add Architecture Governance Health Scorecard to Index CLI and Portal
