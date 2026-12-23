---
type: delta/mutation
id: DLT-2026-163-REFINE-GOVERNANCE-HEALTH-SCORECARD-FA1C
title: Refine Governance Health Scorecard Ownership Filtering and Public Surface Breakdown
status: applied
intent:
  kind: enabler
  motivation: "eidos index health currently counts auto-generated/gitignored build artifacts (such as hatch-vcs _version.py) as unowned source files and mixes C4 Level 2 containers (which use == Architectural Boundary) with Level 3 components (which use == Public Surface), artificially capping Public Surface coverage at 87% on Eidos's own repository."
vcs:
  branch: main
  base_commit: 3f5c04d3194d7d23da4c0809e44c3e3f12098817
mutations:
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CAP-AGENT-002
  - operation: add
    target: INV-INDEX-HEALTH-GENERATED-AND-COMPONENT-SCOPE
---
# SpecDelta: Refine Governance Health Scorecard Ownership Filtering and Public Surface Breakdown
