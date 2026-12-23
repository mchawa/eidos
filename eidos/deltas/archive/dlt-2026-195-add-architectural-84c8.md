---
type: delta/mutation
id: DLT-2026-195-ADD-ARCHITECTURAL-84C8
title: Add Architectural Hotspots Shadow Boundary Violations and Portal C4 Heatmap
status: applied
intent:
  kind: feature
  motivation: "Unify Eidos's existing Git co-change/churn statistics, static import graph, import_boundaries tier/container rules, INV-* invariant density, and ratchet_baseline debt to detect strictly advisory Shadow Boundary Violations (mutually isolated code container pairs exhibiting strong historical co-change coupling despite zero static imports) and Governance Risk Hotspots (high-churn, high-fan-in components with low invariant coverage or ratchet debt), surfacing them in `eidos index health` and as an optional interactive C4 heatmap overlay in the Living Web Portal without breaching the 5 MiB air-gapped bundle cap."
vcs:
  branch: main
  base_commit: a983541e619564b48acf9e8e9327a81851e56c03
mutations:
  - operation: modify
    target: CNT-EIDOS-INDEX
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: SCR-PORTAL-ARCHITECTURE
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CTR-EIDOS-PORTAL
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-INDEX-HOTSPOTS-AND-SHADOW-BOUNDARIES
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-C4-HOTSPOT-HEATMAP
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
---
# SpecDelta: Add Architectural Hotspots Shadow Boundary Violations and Portal C4 Heatmap
