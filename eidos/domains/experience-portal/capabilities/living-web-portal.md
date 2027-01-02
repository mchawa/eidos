---
type: product/capability
id: CAP-LIVING-WEB-PORTAL
title: "Interactive Living Web Portal & Visual Documentation Engine"
domain: DOM-EXPERIENCE-PORTAL
status: active
version: "1.16.0"

business:
  personas:
    - eidos/personas/software-architect.md
    - eidos/personas/software-engineer.md
    - eidos/personas/design-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/git-source-of-truth.md
    - eidos/policies/continuous-documentation-sync.md

experience:
  clients:
    - "eidos/design/clients/web-portal/client.md"
  design_systems:
    - "eidos/design/systems/core/system.md"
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
    - "eidos/design/flows/cli-serve-and-browse.md"
  ui_components:
    - "eidos/design/systems/core/components/portal-shell.md"
    - "eidos/design/systems/core/components/portal-sidebar.md"
    - "eidos/design/systems/core/components/portal-metric-card.md"
    - "eidos/design/systems/core/components/portal-reader.md"

technical:
  containers:
    - "CNT-EIDOS-PORTAL"
    - "CNT-EIDOS-CLI"
  contracts:
    - "CTR-EIDOS-PORTAL"
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-PORTAL-ZERO-NODE-DEP
      rule: "The web portal daemon and static site builder must operate using Python standard library without external Node.js/npm dependencies."
      test_binding: "tests/test_portal.py::test_portal_data_generation"
    - id: INV-PORTAL-AIR-GAPPED-BUNDLE
      rule: "The portal bundle served by 'eidos portal serve' and emitted by 'eidos portal build' must load zero scripts, stylesheets, fonts, or other subresources from remote origins; Mermaid.js, markdown-it, and web fonts are embedded."
      test_binding: "tests/test_portal_static_and_cli.py::test_portal_bundle_has_no_remote_subresources"
    - id: INV-PORTAL-INTERACTIVE-C4
      rule: "The portal must render a dynamic hierarchical C4 architecture explorer enabling clickable drill-down from L1 System Context to L2 Containers and L3 Component Whiteboxes with breadcrumbs and component inspection."
      test_binding: "tests/test_portal_static_and_cli.py::test_static_portal_builder"
    - id: INV-PORTAL-READING-ERGONOMICS
      rule: "The portal living specification viewer must enforce a minimum 15px body prose, 90ch optimal narrative reading measure, dynamic in-page Table of Contents (TOC) outlines, and non-blocking metadata headers."
      test_binding: "tests/test_portal.py::test_portal_reading_ergonomics"
    - id: INV-PORTAL-C4-CONTAINER-HIERARCHY
      rule: "The portal C4 Level 2 Container Diagram must structure containers into semantic architectural tiers within the system boundary and explicitly render declared inter-container dependency connections and contract bindings."
      test_binding: "tests/test_portal.py::test_c4_level2_container_hierarchy_and_connections"
    - id: INV-PORTAL-STATIC-SCALABILITY
      rule: "Static portal builds must escape '\\u003c!--' and '<\\/' in embedded JSON, externalize specification bodies into lazy local 'specs/<id>.json' chunks by default (with opt-in '--single-file' archive support), deduplicate window.__EIDOS_DATA__ and data.json payloads, and export pre-computed directed graph edges, validation diagnostics, and hash-based deep-linking routes."
      test_binding: "tests/test_portal_static_and_cli.py::test_portal_static_scalability_and_deep_linking"
    - id: INV-PORTAL-XSS-AND-SERVER-ISOLATION
      rule: "The Living Web Portal must render Mermaid diagrams under securityLevel 'strict', sanitize Markdown HTML with DOMPurify SANITIZE_DOM=true and idprefix='spec-', escape HTML/comment delimiters in flow diagrams and embedded JSON, reject tokens.manifest paths resolving outside repo_root, omit wildcard CORS headers, and reject mismatched Host headers on eidos portal serve."
      test_binding: "tests/test_portal_static_and_cli.py::test_portal_xss_sanitization_path_containment_and_host_cors_isolation"
    - id: INV-PORTAL-LIVE-DRIFT-SSE
      rule: "eidos portal serve must track eidos/, src/, and tests/ modifications in its snapshot cache, fail closed on _get_cached_drift errors, stream live updates via GET /api/events (SSE) wired to /api/drift in the UI, format object-typed external_systems in C4 Level 1 diagrams without Python dict reprs, and hydrate Screen Spec bodies and Exploration exit_criteria/recommendations."
      test_binding: "tests/test_portal.py::test_portal_live_drift_sse_c4_context_and_screen_hydration"
    - id: INV-PORTAL-HUMAN-READABLE-UI
      rule: "The Living Web Portal UI and generated Mermaid diagrams must present resolved human-readable titles, humanized enum/state/type labels, and plain-language copy across all views, tooltips, and placeholders—never rendering raw Eidos ID slugs, raw schema type slugs, literal backticks, raw filesystem/test paths, or unnecessary technical jargon—while keeping canonical IDs internal for hash deep linking, DOM/Mermaid click delegation, and hidden search indexing."
      test_binding: "tests/test_portal.py::test_portal_human_readable_ui_and_slug_free_diagrams"
    - id: INV-PORTAL-INSPECTOR-FULL-SPEC-READING
      rule: "Container and Component inspector drawers (#c4InspectorDrawer) must render Full Specification prose for both containers (CNT-*) and focused internal components (CMP-*) without fixed-height nested scroll traps (max-h-[360px]) or redundant double-nested card frames, honor MarkdownRenderer measure='full', and expose 'Open in Full Reader' navigation with mode='reader' to launch SpecReader directly."
      test_binding: "tests/test_portal.py::test_portal_inspector_full_specification_ergonomics"
    - id: INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT
      rule: "ArchitectureView must provide an in-place full-page zoomed C4 diagram stage (#btnC4FullPage, z-[45], 25%–400% zoom, readable >= 1.0x initial scale) and underscore-safe client-side SVG highlighting of any component's incoming and outgoing connections (#c4HighlightSelect, #btnC4FocusMode, data-c4-highlight, data-c4-edge-state) under Mermaid securityLevel 'strict' with clean style restoration and mutual exclusion with blast-radius highlighting."
      test_binding: "tests/test_portal.py::test_portal_c4_fullpage_and_connection_highlighting"
    - id: INV-PORTAL-TEAM-MEMORY-SURFACE
      rule: "The Living Web Portal must export Git-native team memories (memories[] with repo-relative paths and computed freshness) and dedicated non-blocking memory_audit hygiene diagnostics in get_portal_data() without mutating validation.warnings or validation.is_clean, deduplicate memory bodies across chunked and --single-file static exports, and expose SCR-PORTAL-MEMORY (#/memory), HomeView memory health summaries, and inline C4/Domain cross-links under INV-PORTAL-HUMAN-READABLE-UI."
      test_binding: "tests/test_portal.py::test_portal_team_memory_payload_crosslinks_and_empty_state"
    - id: INV-PORTAL-DOCUMENT-MERMAID-RENDERING
      rule: "MarkdownRenderer (UIC-PORTAL-READER) must extract embedded fenced ```mermaid and ~~~mermaid Markdown blocks at the markdown-it (html: false) token level into deterministic .md-mermaid-slot placeholders (blocking raw HTML slot spoofing), preserve untouched DOMPurify SANITIZE_DOM=true and FORBID_TAGS sanitization, and mount interactive Mermaid v12 diagrams post-DOMPurify via sibling React portals and a single serialized securityLevel 'strict' queue shared with ArchitectureView (with View Source / Copy controls, non-scroll-trapping modifier-wheel zoom, reactive light/dark theming, and human-readable role='alert' raw-source error fallback)."
      test_binding: "tests/test_portal.py::test_portal_document_mermaid_rendering"
    - id: INV-PORTAL-DOCS-READER-AND-FLOW-FULLSCREEN
      rule: "CatalogView must default to a borderless 3-pane Docs Reader (#catalogDocsReader) with deduplicated SpecReader titles, 90ch narrative prose measure (with wide table/code/Mermaid breakouts), and Prev/Next document navigation; Business, Deltas, Explorations, and Memory views must present de-carded scannable lists/tables with native <details> metadata disclosures; and DesignView User Flows plus MermaidDiagram toolbars must provide native <dialog> Full Screen expansion (data-flow-fullscreen, #flowFullscreenDialog) without leaking raw Eidos entity IDs."
      test_binding: "tests/test_portal.py::test_portal_docs_reader_decarded_views_and_flow_fullscreen"
    - id: INV-PORTAL-C4-HOTSPOT-HEATMAP
      rule: "PortalGenerator.get_portal_data must export governance_health.hotspots and governance_health.shadow_boundary_violations enriched with resolved human titles while keeping top-level edges strictly free of git_cochange; PortalAssets must ship the optional #c4HeatmapToggle C4 Risk Heatmap overlay (hidden at Level 1, aggregating max(component.risk_score) onto Level 2 containers and shading Level 3 components directly via orthogonal CSS classes safe across restoreC4SvgStyles) plus HomeView hotspot and shadow-boundary summaries using resolved human titles only (zero raw IDs or file paths), staying within <= 5 MiB raw / <= 2 MiB gzip air-gapped bundle limits with zero new npm dependencies."
      test_binding: "tests/test_portal.py::test_portal_hotspot_payload_and_c4_heatmap_bundle"
    - id: INV-PORTAL-AND-CLI-RESILIENCE-HARDENING
      rule: "CLI --json commands must emit pure ANSI-free UTF-8 JSON via echo_json even under FORCE_COLOR=1, 'eidos doctor' must handle sqlite3.Error gracefully, 'eidos delta status' must reject non-delta specs, 'eidos portal serve' and 'eidos portal build' must resolve subdirectory/custom -p spec roots accurately, PortalServer must drain unexpected client bytes in /api/events without CPU spin loops while supporting IPv6 (--host ::1) and rejecting %00 NUL bytes with HTTP 400, PortalGenerator and mermaid.py must tolerate null/malformed frontmatter dicts and sanitize custom C4 tier IDs/titles, and the compiled Portal SPA bundle (bundle.html.gz) must preserve lowercase 'all' CatalogView filtering, tolerate malformed '%' URL/fragment encodings without URIError, and clear stale entity selections on hash/command navigation."
      test_binding: "tests/test_portal_contracts_and_invariants.py::test_inv_portal_and_cli_resilience_hardening"
    - id: INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION
      rule: "PortalGenerator, PortalServer, and the compiled Portal SPA bundle (bundle.html.gz) must share build_validation_summary across static and live server endpoints, extract FLOW-* [mermaid]/[source,mermaid] blocks via extract_mermaid_blocks (ignoring //// block comments and honoring .Title/.... fences) and Markdown H2 summaries outside fenced blocks, recognize ARCH-* and MEM-* prefixes in Mermaid humanization, guard SVG getBBox() calls against exceptions across both MermaidDiagram and ArchitectureView, suppress duplicate leading H1 titles inside all entity drawers (including ArchitectureView), and resolve relative ../ and .html cross-references uniformly in CatalogView via resolveSpecTarget."
      test_binding: "tests/test_portal_contracts_and_invariants.py::test_inv_portal_unified_stage_drawer_and_selection"
    - id: INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION
      rule: "All Living Web Portal views (including CatalogView.tsx, BusinessView.tsx, and presentation.ts) must resolve source-relative .md paths exclusively through specNav.ts's single canonical resolveRelativeSpecPath and specPathSegmentsMatchResolved helpers with zero duplicate private implementations, guarded by dev-only fast-check property tests while keeping assets/portal/bundle.html.gz <= 5 MiB uncompressed."
      test_binding: "tests/test_portal_spec_nav_invariants.py::test_inv_portal_canonical_spec_path_resolution"
    - id: INV-PORTAL-ARCHITECTURE-VIEW-MODULARITY
      rule: "ArchitectureView.tsx and its five decomposed submodules under src/eidos/portal/frontend/src/components/views/architecture/ (c4NodeResolver.ts, ArchitectureHeader.tsx, C4DiagramCanvas.tsx, ArchitectureCatalogCards.tsx, ArchitectureInspectorDrawer.tsx) must each remain strictly < 750 LOC with strictly acyclic imports, preserve backwards-compatible named re-exports on ArchitectureView.tsx, and compile into an air-gapped assets/portal/bundle.html.gz <= 5 MiB uncompressed."
      test_binding: "tests/test_portal.py::test_portal_architecture_view_modular_decomposition"
    - id: INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ
      rule: "CMP-PORTAL-BUILDER must route all static site directory and artifact writes through safe_fs, refusing symlinked output_dir, assets/, specs/, index.html, data.json, and favicon.svg across chunked and --single-file builds, while dev-only fast-check property fuzzing (src/eidos/portal/frontend/tests/property-mermaid-highlight.test.ts) guards parseMermaidEdges, matchSvgEdgeEndpoints, and buildHighlightOptions with zero runtime bundle size increase (<= 5 MiB)."
      test_binding: "tests/test_portal_safe_build_and_fuzz.py::test_inv_portal_safe_build_and_mermaid_fuzz"
    - id: INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY
      rule: "CMP-PORTAL-ASSETS must centralize ID-only live entity selection via useSelectedEntity and case-insensitive findEntityById across DesignView.tsx and BusinessView.tsx (refreshing open drawers and fullscreen flow dialogs live across SSE reloads, auto-closing on entity deletion, and clearing overlays on cross-navigation within <= 5 MiB air-gapped bundle limits), and configure frontend lib/mermaid.ts with securityLevel 'strict', locked secure keys, and hardened dompurifyConfig."
      test_binding: "tests/test_portal_guardrails.py::test_inv_portal_live_selection_and_mermaid_click_parity"
    - id: INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING
      rule: "Portal chunk builders must enforce bounded-length collision-loop _spec_chunk_filename uniqueness; PortalServer must return HTTP 400 with security headers on malformed IPv6 URLs and HTTP 403 on duplicate Host headers; PortalGenerator (portal/mermaid.py) must sanitize C4 Level 1-3 node IDs via _sanitize_mermaid_node_id in parity with frontend sanitizeNodeSlug and DocumentMermaidBlock must copy verbatim trimmed source; and PortalAssets must eliminate chunkCache vs React state split-brain via useSyncExternalStore, accept single-slash rooted spec links in isSpecDocumentPath, strip reserved portal classes/data-spec-ref and enforce spec- ID isolation plus /\\ external-link hardening in markdown.ts, and scope SpecReader DOM lookups to stageRef."
      test_binding: "tests/test_portal_sync_and_isolation_hardening.py::test_inv_portal_sync_isolation_and_mermaid_hardening"
    - id: INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY
      rule: "CMP-PORTAL-ASSETS (App.tsx compiled into assets/portal/bundle.html.gz) must guard window.history.replaceState calls inside a SecurityError/DOMException-tolerant helper so tab switching, entity selection, and deep-link clearing work cleanly inside opaque null-origin CSP sandboxed iframes without allow-same-origin, while CMP-PORTAL-BUILDER (_spec_chunk_filename in builder.py) must strip leading/trailing hyphens alongside dots and underscores so every generated spec chunk filename starts with an alphanumeric character (or 'spec' fallback), respects Windows reserved names, and remains length-bounded and collision-free."
      test_binding: "tests/test_portal_sandbox_compat.py::test_inv_portal_sandbox_and_chunk_filename_safety"
    - id: INV-PORTAL-SECURITY-SPEC-COMPATIBILITY
      rule: "PortalGenerator must include singleton tech/security (SEC-*) specifications in get_portal_data(), collect their embedded DEC-* decisions with source_type 'security', humanize SEC|TRUST|TB|OOS prefixes in portal/mermaid.py without creating broken links, and validate against portal-data.v1.schema.yaml without wire schema changes; PortalAssets must categorize tech/security under Overview & Policies as a Security Scope subgroup between System Overview and Governance Policies in catalogTree.ts, map 'tech/security' to 'Security Scope' and humanize SEC|TRUST|TB|OOS IDs in presentation.ts, and compile into an air-gapped assets/portal/bundle.html.gz <= 5 MiB uncompressed."
      test_binding: "tests/test_portal.py::test_portal_security_spec_decisions_and_catalog_compatibility"
---
# Capability: Interactive Living Web Portal & Visual Documentation Engine

## Job To Be Done (JTBD)
Explore, search, and visually inspect living C4 architecture models, multi-client screens, and SpecDelta lifecycles without opening an IDE or compiling external frontend bundles.

## Intent
Technical specifications and architecture models are often trapped in raw text files or separate wikis. This capability provides a local, zero-dependency embedded HTTP server (`eidos portal serve`) and static site builder (`eidos portal build`) that turns living Markdown files into an interactive single-page application.

## Key Responsibilities
- Real-time inspection and clickable hierarchical exploration of C4 Level 1 (Context), Level 2 (Containers), and Level 3 (Component Whitebox) models using client-side Mermaid rendering (`securityLevel: "strict"`), an in-place **full-page** zoomed diagram stage (`z-[45]`, up to `400%` zoom), interactive component-and-**connections** SVG highlighting (`c4Highlight.ts`), direct C4 SVG node Blast Radius simulation, and boundary interface contract (`CTR-*`) inspection.
- Slide-over component inspection drawer with uncramped full-height **Full Specification** prose for both containers and focused internal components plus **"Open in Full Reader"** escalation into `SpecReader`, lazy local `specs/<id>.json` body loading (with `--single-file` offline archive support), DOMPurify `SANITIZE_DOM` Markdown rendering, and shareable `window.location.hash` (`#/...`) deep linking revealing module responsibilities, source paths, bound contracts, and catalog specifications.
- Same-origin loopback `Host` header isolation and real-time Server-Sent Events (`GET /api/events`) streaming live workspace and uncommitted drift (`/api/drift`) updates across `eidos/`, `src/`, and `tests/`.
- Interactive SpecDelta Kanban dashboard and Chronological Timeline tracking proposed, in-review, and applied mutations.
- Full-text fuzzy search (`⌘K`), real-time category filtering, and inline validation diagnostics (including non-blocking amber advisory validation `warnings` badges and collapsible diagnostics lists) across all catalog entities.
- Modular `ArchitectureView.tsx` decomposition (`INV-PORTAL-ARCHITECTURE-VIEW-MODULARITY`) across five `< 750` LOC acyclic subcomponents under `views/architecture/` compiled into the air-gapped `assets/portal/bundle.html.gz` SPA bundle.
- **Team Operational Memory View & Inline Entity Cross-Links (`SCR-PORTAL-MEMORY`, `INV-PORTAL-TEAM-MEMORY-SURFACE`)**: Surfaces Git-native team memories (`agent/memory`, `MEM-*`) with category/freshness filters, non-blocking `memory_audit` hygiene highlights (separate from `validation.warnings`), zero-memory onboarding guidance, `HomeView` memory health summary, and inline active memory cross-links inside C4 container/component and Domain/Capability inspection drawers.
- **Interactive Embedded Markdown Mermaid Diagram Rendering (`INV-PORTAL-DOCUMENT-MERMAID-RENDERING`)**: Automatically renders embedded Markdown Mermaid (`[mermaid]` and `[source,mermaid]`) diagram blocks as interactive, theme-reactive Mermaid v12 SVG cards post-DOMPurify across all 8 portal views sharing `MarkdownRenderer` (`UIC-PORTAL-READER`), with caption headers, `View Source` / `Copy` controls, non-scroll-trapping modifier-wheel zoom, and human-readable raw-source error fallbacks under `securityLevel: "strict"`.
- **Interactive C4 Governance Risk Heatmap & Human-First Presentation (`INV-PORTAL-C4-HOTSPOT-HEATMAP`, `INV-PORTAL-HUMAN-READABLE-UI`)**: Provides an optional `#c4HeatmapToggle` C4 Risk Heatmap overlay (hidden at Level 1, aggregating `max(component.risk_score)` on Level 2 containers and shading Level 3 components orthogonally via CSS classes safe across `restoreC4SvgStyles`) alongside human-readable advisory hotspot and shadow-boundary summaries in `HomeView` and `ArchitectureView`, while rendering human-readable titles, humanized statuses/types/states, plain-language copy, and clean Mermaid diagram labels across every view without leaking raw entity IDs or file paths.
- **CLI JSON Purity, Portal Server Socket/IPv6 Safety & SPA Navigation Resilience (`INV-PORTAL-AND-CLI-RESILIENCE-HARDENING`)**: Ensures ANSI-free `--json` CLI output via `echo_json` under `FORCE_COLOR=1`, graceful `sqlite3.Error` handling in `eidos doctor`, non-delta rejection in `eidos delta status`, canonical `-p` subdirectory/custom spec-root resolution across `eidos portal serve` and `eidos portal build`, non-spinning monotonic-deadline client-byte draining in `GET /api/events` alongside `AF_INET6` IPv6 (`--host ::1`) and `%00` HTTP 400 safety, null-safe `PortalGenerator` payloads, custom C4 tier escaping, and resilient SPA routing/filtering compiled into `assets/portal/bundle.html.gz`.
- **Unified Portal Extraction, Selection Routing, Diagram Stage, Fullscreen Dialog & Drawer Primitives (`INV-PORTAL-UNIFIED-STAGE-DRAWER-AND-SELECTION`, `INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY`)**: Shares `build_validation_summary` across `PortalGenerator` and `PortalServer`, delegates `FLOW-*` `[mermaid]`/`[source,mermaid]` extraction to `extract_mermaid_blocks` (ignoring `////` block comments and honoring `.Title` / `....` fences) and H2 summaries to `CMP-SPEC-PARSER`, recognizes `ARCH-*` and `MEM-*` prefixes in Mermaid humanization, enforces proportional upstream Mermaid `securityLevel: "strict"`, locked `secure` keys, and hardened `dompurifyConfig` in `lib/mermaid.ts`, centralizes SPA single-selection routing (`App.tsx`) and ID-only live entity selection (`useSelectedEntity`, `findEntityById` across `DesignView.tsx` and `BusinessView.tsx` for live SSE refresh, deletion auto-close, overlay teardown on cross-navigation, and case-insensitive `#/design/<id>` deep links), `try/catch`-guarded `getBBox()` pan/zoom stage (`mermaidStage.ts`), native `FullscreenDialog`, and `SpecDrawerParts` (suppressing duplicate leading H1 titles across all entity drawers including `ArchitectureView`), and resolves relative `../` and `.html` cross-references uniformly in `CatalogView` via `resolveSpecTarget`.
- **Canonical Portal Relative Spec Path Resolution (`INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION`)**: Unifies source-relative `.md` cross-reference resolution across `CatalogView.tsx`, `BusinessView.tsx`, `presentation.ts`, and drawers onto `specNav.ts`'s `resolveRelativeSpecPath` and `specPathSegmentsMatchResolved` exports (eliminating `CatalogView.tsx`'s duplicate resolver), verified via dev-only `fast-check` property tests (`property-spec-nav.test.ts`) with zero runtime bundle bloat (`<= 5 MiB` uncompressed).
- **Symlink-Safe Static Portal Builds, Option-Safe Chunk Filenames, Opaque-Origin Sandbox Compatibility & Frontend Mermaid Highlight Fuzzing (`INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ`, `INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`)**: Routes every `CMP-PORTAL-BUILDER` static build write (`output_dir`, `assets/`, `specs/`, `index.html`, `data.json`, `favicon.svg`) through `safe_fs` (rejecting symlinks across both chunked and `--single-file` exports), enforces alphanumeric-leading option-safe `_spec_chunk_filename` names (stripping leading and trailing `.`, `_`, and `-`), guards `window.history.replaceState` against `SecurityError`/`DOMException` for opaque `null`-origin CSP sandboxed iframes in `App.tsx` (compiled into `assets/portal/bundle.html.gz`), and guards frontend Mermaid edge/node parsing and entity decoding (`c4Highlight.ts`, `c4NodeResolver.ts`) with dev-only `fast-check` fuzzing (`property-mermaid-highlight.test.ts`) inside the `<= 5 MiB` air-gapped bundle cap.
- **First-Class Security Scope Compatibility (`INV-PORTAL-SECURITY-SPEC-COMPATIBILITY`)**: Includes singleton `tech/security` (`SEC-*`) specifications in `PortalGenerator` payloads, collects embedded `DEC-*` decisions with `source_type="security"`, humanizes `SEC|TRUST|TB|OOS` prefixes across Python Mermaid synthesis and frontend `presentation.ts` without broken sub-item links, and places `tech/security` in `SCR-PORTAL-CATALOG` (`Overview & Policies` -> `Security Scope` subgroup between System Overview and Governance Policies) without changing `portal-data.v1.schema.yaml` or `CTR-EIDOS-PORTAL` inside the `<= 5 MiB` uncompressed bundle budget.
