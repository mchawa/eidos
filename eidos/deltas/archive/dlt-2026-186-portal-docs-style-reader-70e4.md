---
type: delta/mutation
id: DLT-2026-186-PORTAL-DOCS-STYLE-READER-70E4
title: "Portal Docs-Style Reader, De-Carded Views, and Full-Screen Flow Viewer"
status: applied
intent:
  kind: feature
  motivation: "Reduce card visual noise across the Living Web Portal by introducing a docs-style 3-pane split reader in Catalog, de-carding prose surfaces and content views (Business, Deltas, Explorations, Team Memory) with optimal 90ch narrative measure and collapsible native metadata disclosures, and adding full-screen diagram expansion to User Flows and Mermaid diagrams."
vcs:
  branch: main
  base_commit: 80be731730f437462cc0897fcdc398028f6047b0
mutations:
  - operation: modify
    target: UIC-PORTAL-READER
  - operation: modify
    target: SCR-PORTAL-CATALOG
  - operation: modify
    target: SCR-PORTAL-BUSINESS
  - operation: modify
    target: SCR-PORTAL-DELTAS
  - operation: modify
    target: SCR-PORTAL-EXPLORATIONS
  - operation: modify
    target: SCR-PORTAL-MEMORY
  - operation: modify
    target: SCR-PORTAL-DESIGN
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-DOCS-READER-AND-FLOW-FULLSCREEN
  - operation: modify
    target: CMP-PORTAL-ASSETS
---
# SpecDelta: Portal Docs-Style Reader, De-Carded Views, and Full-Screen Flow Viewer
