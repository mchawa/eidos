---
type: delta/mutation
id: DLT-2026-120-SCALABLE-PORTAL-9B81
title: "Scalable Portal UX: Scope Lens, Full-Page C4 Stage, and Progressive Hierarchy"
status: rejected
intent:
  kind: feature
  motivation: "Eliminate information overload and visual clutter in the Eidos Living Web Portal on large codebases by introducing a global Scope Lens, a dedicated almost-full-page C4 diagram canvas, segmented sub-views replacing endless card walls, true C4 container-to-component nesting with progressive collapse in the Catalog, an active-first SpecDeltas view, and in-drawer back-navigation breadcrumbs."
decisions:
  - id: DEC-PORTAL-PROGRESSIVE-UX-AND-SCOPE-LENS
    title: "Enforce Progressive Disclosure, Global Scope Lens, and Dedicated Full-Page C4 Stage"
    decision: "Provide a persistent top-bar Scope Lens (All System, Domain DOM-*, Container CNT-*), a dedicated almost-full-page C4 diagram overlay canvas, segmented sub-tabs in ArchitectureView, bounded Domain cards in BusinessView, container-nested C4 trees with collapsed-by-default subgroups in CatalogView, active-first DeltasView layout selection, and an in-drawer entity navigation history stack."
    rationale: "Large repositories with dozens of containers and hundreds of components, decisions, invariants, and historical deltas overwhelm flat unscoped grids and inline diagram cards. Progressive disclosure and a dedicated full-viewport C4 canvas preserve visual clarity without sacrificing zero-backend static compatibility."
    rejected_alternatives:
      - option: Keep single-scroll stacked grids across all views and rely solely on browser Ctrl+F
        reason_rejected: "Creates multi-thousand-pixel vertical card walls for Containers, Contracts, Decisions, Capabilities, and Invariants that are disorienting to navigate."
      - option: Aggressive C4 node/edge pruning inside Mermaid generator
        reason_rejected: Hides real architectural structure; giving architects a dedicated almost-full-page interactive canvas preserves full C4 fidelity with ample screen real estate.
vcs:
  branch: main
  base_commit: 0bc0f43c83c19d5afb79a347a98f24309e78d4b2
mutations:
  - operation: modify
    target: CNT-EIDOS-PORTAL
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-SERVER
  - operation: modify
    target: CTR-EIDOS-PORTAL
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-PROGRESSIVE-UX
  - operation: modify
    target: UIC-PORTAL-SHELL
  - operation: modify
    target: UIC-PORTAL-READER
  - operation: modify
    target: SCR-PORTAL-ARCHITECTURE
  - operation: modify
    target: SCR-PORTAL-BUSINESS
  - operation: modify
    target: SCR-PORTAL-DESIGN
  - operation: modify
    target: SCR-PORTAL-CATALOG
  - operation: modify
    target: SCR-PORTAL-DELTAS
---
# SpecDelta: Scalable Portal UX: Scope Lens, Full-Page C4 Stage, and Progressive Hierarchy
