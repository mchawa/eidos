---
type: agent/memory
id: MEM-MATCH-REAL-MERMAID-V12-DOM-PREFIXES-F4DC
title: "Match real Mermaid v12 DOM prefixes, nested edgeLabels, and avoid html.escape apostrophes"
category: feedback
status: active
summary: "In Mermaid v12 portal code and tests: (1) strip unique SVG prefixes with /^(?:flowchart-|.*?-flowchart-)/ rather than /^flowchart-/ because mermaid@12.4.0 emits id='eidos-mermaid-c4-N-flowchart-<id>-<idx>' with..."
targets:
  entities:
    - CMP-PORTAL-ASSETS
    - CMP-PORTAL-GENERATOR
  paths:
    - src/eidos/portal/mermaid.py
    - src/eidos/portal/frontend/src/components/views/ArchitectureView.tsx
    - src/eidos/portal/frontend/src/lib/c4Highlight.ts
verified_at: "2026-12-09"
verified_commit: befffc5a1903fdb83b90356624a542d19d34d407
---
# Memory: Match real Mermaid v12 DOM prefixes, nested edgeLabels, and avoid html.escape apostrophes

## Guidance

In Mermaid v12 portal code and tests: (1) strip unique SVG prefixes with /^(?:flowchart-|.*?-flowchart-)/ rather than /^flowchart-/ because mermaid@12.4.0 emits id='eidos-mermaid-c4-N-flowchart-`<id>`-`<idx>`' with data-id=null; (2) query only real g.node elements (excluding .cluster subgraphs and .flowchart-link edges) and top-level g.edgeLabel elements (reading data-id from child g.label[data-id], never matching nested `<span class='edgeLabel'>`); (3) escape Mermaid HTML labels through _escape_mermaid_html_text instead of html.escape so apostrophes do not emit &#x27;.

## Why

Synthetic SVG test mocks lacked eidos-mermaid-c4-N- prefixes, cluster/edge IDs, and nested `<foreignObject>``<span class='edgeLabel'>` markup, hiding live C4 click, Blast Radius, and edge-label dimming regressions as well as unescaped `<img>`/`<a>` HTML injection in Level 2 contract edge labels.
