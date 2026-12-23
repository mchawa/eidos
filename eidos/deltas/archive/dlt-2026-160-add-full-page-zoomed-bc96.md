---
type: delta/mutation
id: DLT-2026-160-ADD-FULL-PAGE-ZOOMED-BC96
title: Add Full-Page Zoomed C4 Diagram Mode and Component Connection Highlighting
status: applied
intent:
  kind: feature
  motivation: "The inline C4 diagram viewport in ArchitectureView (580px default / 800px expanded, with autoFitDiagram capped at 1.0x zoom) is cramped and hard to read on real-world repositories, and selecting an entity in the Blast Radius panel only outlines nodes while leaving all diagram arrows and edge labels tangled at full opacity. Adding a dedicated Full-Page zoomed-in diagram stage and interactive component-and-connection highlighting lets architects inspect large C4 Level 1–3 diagrams comfortably and trace any specific component's incoming and outgoing connections at a glance."
vcs:
  branch: main
  base_commit: e3e8cb79b502922c2603575241e4bba9a3ec92c9
mutations:
  - operation: modify
    target: CNT-EIDOS-PORTAL
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: SCR-PORTAL-ARCHITECTURE
  - operation: modify
    target: CAP-EXP-001
  - operation: add
    target: INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT
---
# SpecDelta: Add Full-Page Zoomed C4 Diagram Mode and Component Connection Highlighting
