---
type: delta/mutation
id: DLT-2026-218-DECOMPOSE-ARCHITECTURE-VIEW-PORTAL-6D3E
title: Decompose ArchitectureView.tsx into Modular C4 Architecture Subcomponents
status: applied
intent:
  kind: enabler
  motivation: "Decompose the 2,679-line ArchitectureView.tsx monolith into cohesive, strictly acyclic React 19 + pure TypeScript modules under src/eidos/portal/frontend/src/components/views/architecture/ (each < 700 LOC) while preserving 100% of C4 interactive hooks, Mermaid strict security, human-first presentation, full-page zoom/highlighting, risk heatmap overlays, inspector drawer ergonomics, and air-gapped <= 5 MiB compiled bundle limits."
vcs:
  branch: main
  base_commit: edb24467d12c16fa49124d12963c9d7e8b48f79b
mutations:
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: SCR-PORTAL-ARCHITECTURE
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-ARCHITECTURE-VIEW-MODULARITY
---
# SpecDelta: Decompose ArchitectureView.tsx into Modular C4 Architecture Subcomponents
