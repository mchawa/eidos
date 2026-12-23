---
type: delta/mutation
id: DLT-2026-205-CONSOLIDATE-PORTAL-83C2
title: "Consolidate Portal Backend Extraction and React SPA Selection, Stage, Dialog, and Drawer Primitives"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate duplicated validation summary builders, naive [mermaid] regexes, fence-blind AsciiDoc H2 regexes, and 5-way invariant dict builders in src/eidos/portal/*.py, and consolidate 7-way selection state + 3x entity routers in App.tsx, duplicated SVG sizing/pan/zoom stage logic (with unguarded getBBox() in ArchitectureView.tsx), duplicated native <dialog> fullscreen polyfills, duplicated DesignView flow cards, 3x C4 node matchers, 10x 'Open in Full Reader' + 9x drawer spec sections (with missing hideLeadingTitle in ArchitectureView.tsx), and hand-rolled CatalogView target lookups across the React SPA."
vcs:
  branch: main
  base_commit: ecc58bd69ce5abe1aca53c4590a8bd0355a91869
mutations:
  - operation: modify
    target: CMP-PORTAL-GENERATOR
  - operation: modify
    target: CMP-PORTAL-SERVER
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CLT-WEB-PORTAL
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION
---
# SpecDelta: Consolidate Portal Backend Extraction and React SPA Selection, Stage, Dialog, and Drawer Primitives
