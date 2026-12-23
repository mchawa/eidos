---
type: design/screen
id: SCR-PORTAL-ARCHITECTURE
title: "Technical Architecture & C4 Topologies View"
route: "/architecture"
status: active

slots:
  c4_explorer_viewport: "UIC-PORTAL-SHELL"
  c4_breadcrumbs: "UIC-PORTAL-SHELL"
  c4_level_controls: "UIC-PORTAL-SHELL"
  c4_inspector_drawer: "UIC-PORTAL-SHELL"
  containers_table: "UIC-PORTAL-SHELL"
  contracts_table: "UIC-PORTAL-SHELL"

states:
  - name: "loading"
    description: "Skeleton loader displayed during topology extraction."
  - name: "level_1_context"
    description: "Interactive C4 Level 1 System Context topology with clickable system node to drill into Containers."
  - name: "level_2_containers"
    description: "Interactive C4 Level 2 Container topology structured into semantic architectural tiers with visible inter-container dependency connections and clickable containers to drill into Level 3 Components."
  - name: "level_3_components"
    description: "Interactive C4 Level 3 Component Whitebox view showing internal building blocks and responsibilities."
  - name: "component_inspected"
    description: "Slide-over drawer detailing selected module responsibility, source path, and contract bindings."
  - name: "full_page_c4"
    description: "In-place fixed full-viewport zoomed-in C4 diagram stage (z-[45], 25%–400% zoom, Escape dismissal) above NavigationRail and below Sheet inspectors."
  - name: "connection_highlighted"
    description: "Interactive component-and-connections focus isolating a selected node's incoming and outgoing SVG edges, edge labels, and direct neighbors while dimming unrelated elements."
  - name: "heatmap_overlay"
    description: "Optional advisory C4 Risk Heatmap overlay (#c4HeatmapToggle) shading Level 2 containers by max component risk score and Level 3 components directly via orthogonal CSS classes, alongside a human-readable Shadow Boundary Coupling summary."
  - name: "error"
    description: "Alert state when architecture manifests are invalid."
---
# Screen: Technical Architecture & C4 Topologies View

## 1. View Purpose & Engineering Scope
The Technical Architecture View (`SCR-PORTAL-ARCHITECTURE`) visualizes the technical runtime structures implementing the system's capabilities using human-readable titles, plain-language labels, and slug-free Mermaid diagrams:
- **Hierarchical Architecture Explorer**: Dynamic clickable zoom across **System Context**, **Containers**, and **Components** (preserving internal `#c4LevelSwitcher`, `#btnC4Level1`–`3`, `#c4Breadcrumbs`, `#c4ContainerSelect`, `#c4DiagramContainer`, `#c4ActiveDiagram`, and `#c4InspectorDrawer` hooks) with pan-drag click suppression, Mermaid v12 `<uniqueId>-flowchart-*` prefix normalization (`extractMermaidNodeCoreId`) over stable component-ID-derived node IDs (`mod_<CMP_SLUG>`, `peer_<CNT_SLUG>`, `ctr_<CTR_SLUG>`), and node-only DOM delegation that excludes `<g class="cluster">` subgraphs and `<path class="flowchart-link">` edges from click and blast-radius targeting.
- **Interactive Breadcrumbs & Navigation**: Seamless drill-down on click with human-readable tooltips, ancestor navigation trail, container quick-switcher dropdown displaying container titles, and level-up controls.
- **Component Inspector Drawer**: Slide-over details drawer revealing module responsibilities, resolved upstream/downstream container and external service titles, resolved contract bindings, uncramped full-height **Full Specification** Markdown prose (`measure="full"`, zero nested scroll boxes) for both Containers (`CNT-*`) and focused internal Components (`CMP-*`), a one-click **"Open in Full Reader"** escalation action launching `SpecReader` with sticky Table of Contents, and automatic drawer dismissal when drilling down into internal component diagrams.
- **Containers & Components Matrix**: Container and internal module cards leading with human-readable titles, humanized container types (`Web App`, `CLI App`, `Library`), and one-click `"Explore Internal Components"` drill-down.
- **Full-Page Zoomed C4 Stage (`full_page_c4`)**: Explicit **"Full Page"** toggle (`#btnC4FullPage` / `#btnC4ExitFullPage`) promoting the live `#c4DiagramContainer` in-place to a `z-[45]` full-viewport dialog opening at a readable zoomed-in scale (`1.0x`–`1.5x`, interactive `25%`–`400%` wheel/button zoom, `"Fit All"`, `"100%"`, and `Escape` dismissal respecting open `Sheet` drawers), centering any highlighted node in root SVG coordinate space (`getSvgNodeBoxInRootSpace` / `RectBox2D`) rather than local untransformed `getBBox()` coordinates.
- **Component & Connection Highlighting (`connection_highlighted`)**: Toolbar component focus selector (`#c4HighlightSelect`), `All / Incoming / Outgoing` direction toggle, **"Focus Connections"** canvas click mode (`#btnC4FocusMode` plus `Shift`/`Alt`+click), floating Connection Summary Pill (`<Title> • X incoming • Y outgoing`), and `"Highlight on Diagram"` drawer action that isolate a component's incoming and outgoing connections (nodes, SVG edge paths, and `.edgeLabel` text) while dimming unrelated elements.
- **Advisory Governance Risk Heatmap Overlay (`heatmap_overlay`, `INV-PORTAL-C4-HOTSPOT-HEATMAP`)**: Optional toolbar toggle (`#c4HeatmapToggle`, hidden at C4 Level 1) with an accessible Low/Medium/High legend (`#c4HeatmapLegend`) that aggregates `max(component.risk_score)` onto Level 2 container nodes and shades Level 3 component nodes directly via orthogonal CSS classes (`c4-heatmap-node`, `data-risk-level`) independent of `restoreC4SvgStyles` and `data-orig-stroke`, paired with a human-readable advisory Shadow Boundary Coupling banner (`#c4ShadowBoundariesPanel`, resolved titles only).
- **Interactive Blast Radius Simulator & SVG Highlighting**: Client-side impact analyzer over pre-computed `data.edges` highlighting **Direct Impact** (`data-blast-hop="1"`) and **Indirect Impact** (`data-blast-hop="2"`) nodes and connecting edges directly on the diagram canvas while listing upstream dependencies, downstream dependents, and enforced rules with resolved human titles.
- **Boundary Interface Contracts & Architectural Decisions**: Interactive contract and decision explorers surfacing resolved provider/consumer container titles, humanized protocol badges (`HTTP JSON`, `CLI`, `Python API`), and full Markdown readers.
- **Modular View Architecture (`DEC-PORTAL-ARCHITECTURE-VIEW-DECOMPOSITION`)**: Implemented across `ArchitectureView.tsx` and five acyclic submodules under `views/architecture/` (`c4NodeResolver.ts`, `ArchitectureHeader.tsx`, `C4DiagramCanvas.tsx`, `ArchitectureCatalogCards.tsx`, and `ArchitectureInspectorDrawer.tsx`) preserving every DOM ID, keyboard/Escape flow, and visual state.
