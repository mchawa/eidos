---
type: design/client
id: CLT-WEB-PORTAL
title: "Web Living Documentation Portal"
status: active
platform: "web"

design_system: "DS-CORE"

container: "CNT-EIDOS-PORTAL"

screens:
  - "eidos/design/clients/web-portal/screens/portal-home.md"
  - "eidos/design/clients/web-portal/screens/portal-business.md"
  - "eidos/design/clients/web-portal/screens/portal-design.md"
  - "eidos/design/clients/web-portal/screens/portal-architecture.md"
  - "eidos/design/clients/web-portal/screens/portal-deltas.md"
  - "eidos/design/clients/web-portal/screens/portal-explorations.md"
  - "eidos/design/clients/web-portal/screens/portal-memory.md"
  - "eidos/design/clients/web-portal/screens/portal-catalog.md"

flows:
  - "eidos/design/clients/web-portal/flows/spec-exploration.md"
---
# Client: Web Living Documentation Portal

## 1. Client Identity & Platform Archetype
The Web Living Documentation Portal (`CLT-WEB-PORTAL`) is the primary desktop and mobile web surface for Eidos:
- **Platform**: Responsive Web Application (SPA / SSR architecture).
- **Bound Design System**: Styled with `DS-CORE` and standard W3C Design Tokens Studio variables.
- **Technical Container**: Implemented and served by `CNT-EIDOS-PORTAL` over an embedded Python HTTP/JSON-RPC daemon.

## 2. Viewport & Shell Layout
- **Shell Navigation, Bidirectional Route-to-Drawer Sync, Lazy Delta Hydration & Ref-Counted Scroll Locking (`useSelectedEntity`, `useBodyScrollLock`, `hydrateDeltaMutations`)**: Collapsible responsive sidebar (`UIC-PORTAL-SIDEBAR`), top breadcrumbs, trimmed/clamped/Cmd+K-toggled/auto-scrolled `CommandDialog` search, percent-encoding-safe `#/<tab>/<entity>` hash routing (`parseRouteHash`, `safeDecodeURIComponent`) backed by a single `{ tab, id, nonce }` selection state (`resolveTabForEntityId`, `isEntityInTabCollection` falling back to the Catalog Docs Reader when an entity is absent from its prefix-inferred typed collection, `selectEntityOnTab`, `clearSelectionForTab` syncing `#/<tab>/<id>` back to `#/<tab>` on close/deletion), Validation Issues clicking straight into Catalog Docs Reader (`mode: "reader"`), pure `projectPortalData` projection decoupled from effect-scoped `registerSpecChunks` hydration plus `hydrateDeltaMutations` merging full chunked `mutations[].details` / `expect` metadata when `./specs/<id>.json` chunks load on demand, bidirectional route-clear drawer closing across all six entity views (`MemoryView`, `DeltasView`, `ExplorationsView`, `BusinessView`, `ArchitectureView`, `DesignView`), ref-counted `document.body.style.overflow` locking via `useBodyScrollLock` across `Sheet` and Full-Page C4 overlays, multi-client `#designClientSelect` reachability on the User Flows tab with automatic client switching on `FLOW-*` deep links, `ArchitectureView` `inspectedComponentId` cleanup on inspector close and in-view Container-to-Contract drawer handoff without clearing `App.selection`, unified ID-only live entity selection via `useSelectedEntity` and `findEntityById` across `BusinessView` and `DesignView` (alongside SSE deletion cleanup in `MemoryView` and `ArchitectureView` delivering live SSE drawer and flow-modal refresh, automatic overlay close on deletion or cross-navigation, and case-insensitive `#/design/<id>` deep-linking), and `CatalogView` `resolveSpecTarget` cross-reference resolution.
- **Shared Diagram Stage, Strict SVG/Sentinel Sanitization, Unified C4 Node Slugs, Full-Screen Modal, Modular View Composition & Drawer Primitives**: Interactive pan/zoom Mermaid stage (`mermaidStage.ts`, guarding SVG `getBBox()` against hidden/headless exceptions; `c4Highlight.ts` exporting canonical `sanitizeNodeSlug` shared across C4 highlighting, heatmap overlays, and `c4NodeResolver.ts` in parity with backend Mermaid ID sanitization; and `mermaid.ts` `isUnsafeMermaidClickStatement` plus iterative Mermaid entity-sentinel decoding and strict DOM/CSS/media/DOM-clobbering SVG sanitization stripping `<dialog>`, `popover`, `<foreignObject>` custom properties, overlay `position`/`inset`, and CSS `image` / `url` subresources matching backend HTTP(S)-only click sanitization), accessible top-layer `FullscreenDialog` (`closedby="any"` with pointer light-dismiss fallback and `MermaidDiagramProps` `resetFullscreenSignal` closing internal diagram modals on navigation) shared across standalone diagrams and `DesignView` user flows (`#flowFullscreenDialog`), deduplicated entity drawer specification sections (`SpecDrawerParts`: `OpenInReaderButton` and `DrawerSpecDocumentSection` suppressing duplicate leading H1 titles across all views), and modular view decomposition across `views/architecture/`, `views/business/`, `views/catalog/`, and `views/design/` preserving every DOM ID (`#businessRulesTable`, `#catalogDocsReader`, `#tokenSwatchesGrid`, `#designClientSelect`, `#activeClientDetails`, `#clientFlowsPanel`, `#omnichannelFlowsPanel`, `#flowFullscreenDialog`) and interaction contract.
- **Layout Breakpoints**: Desktop (>1024px), Tablet (768px-1024px), Mobile (<768px).
- **Accessibility**: WCAG 2.1 Level AA compliant with full keyboard navigation and high-contrast color tokens.
