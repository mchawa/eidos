---
type: tech/container
id: CNT-EIDOS-PORTAL
title: "Eidos Living Web Portal & Static Site Generator"
status: active
container_type: "web_app"
runtime: "Python 3.12 / HTTP / orjson / React 19 / Tailwind v4 / MD3 / Mermaid.js (bundled) / markdown-it (bundled)"
source_path:
  - "src/eidos/portal"
  - "assets/portal"

domain: DOM-EXPERIENCE-PORTAL
tier: presentation

contracts:
  provides:
    - "CTR-EIDOS-PORTAL"
  consumes: []

decisions:
  - id: DEC-PORTAL-HASH-ROUTING
    title: "Enforce Hash-Based Deep Linking (#/...) Across Static and Live Portal Deployments"
    decision: "Synchronize all view switches, C4 drill-down levels, and SpecReader modal inspections with window.location.hash (#/<view>, #/architecture/<container-id>, ?spec=<SPEC-ID>)."
    rationale: "Static hosting providers (GitHub Pages, GitLab Pages, S3, and local file:// bundles) cannot rewrite arbitrary HTML5 History API paths (/architecture/CNT-EIDOS-CORE) to index.html without custom server rules; hash routing makes every view, container whitebox diagram, and specification modal bookmarkable and shareable with zero server configuration."
    graduated_from: DLT-2026-108-SCALABLE-STATIC
  - id: DEC-PORTAL-PAYLOAD-DEDUP-AND-CLIENT-BFS
    title: "Deduplicate Spec Bodies in Serialized Portal Payload and Pre-Compute Directed Graph Edges"
    decision: "Strip duplicate body/description strings from specialized entity collections during static serialization (_deduplicate_portal_payload) and re-hydrate them in the browser from data.specs, while exporting pre-computed directed graph edges (data['edges']) and validation diagnostics (data['validation'])."
    rationale: "Cuts serialized static JSON payload size by ~40-50% while unlocking interactive client-side Blast Radius simulation and validation health diagnostics in 100% static builds."
    graduated_from: DLT-2026-108-SCALABLE-STATIC
  - id: DEC-PORTAL-PROGRESSIVE-MTIME-POLLING
    title: "Progressive Live-Reload Polling via Lightweight /api/version Endpoint"
    decision: "Expose a lightweight GET /api/version endpoint returning the repository mtime tuple and poll it every 3 seconds only when window.__EIDOS_DATA__ is absent (live server mode), plus GET /api/drift for live uncommitted drift status."
    rationale: "Live portal sessions automatically refresh when specifications change on disk, while static builds remain 100% network-silent."
    graduated_from: DLT-2026-108-SCALABLE-STATIC
  - id: DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING
    title: "Enforce Mermaid Strict Security, Loopback-Only Server Isolation, SSE Live Drift, and Lazy Local Static Spec Chunks"
    decision: "Configure Mermaid with securityLevel: 'strict' (binding C4 node drill-down clicks via post-render DOM event listeners instead of Mermaid inline JS callbacks), enforce DOMPurify SANITIZE_DOM: true and idprefix: 'spec-' on AsciiDoc rendering, restrict tokens.manifest resolution to repo_root via Path.resolve().is_relative_to(repo_root), remove wildcard CORS and validate Host headers on eidos portal serve while streaming workspace/code/test drift updates over GET /api/events (SSE), and emit local relative spec-body JSON chunks (specs/<id>.json) + code-split local assets in eidos portal build (retaining --single-file for file:// bundles)."
    rationale: "Mermaid securityLevel: 'loose' and unescaped error innerHTML allow arbitrary XSS via spec prose, wildcard CORS exposes private architecture graphs to any open browser tab, ignoring src/ and tests/ leaves live drift stale, and inlining all spec bodies + Mermaid/Asciidoctor into a single 6.73 MB index.html scales poorly to 2,000+ specs—whereas local relative chunks keep zero remote origin dependencies (INV-PORTAL-AIR-GAPPED-BUNDLE) while cutting initial HTML parse overhead dramatically."
    rejected_alternatives:
      - option: "Retain Mermaid securityLevel: 'loose' and rely solely on regex escaping in generator.py"
        reason_rejected: "Raw [mermaid] diagram blocks in AsciiDoc specs still reach Mermaid's parser directly and bypass Python-side flow generator escaping."
      - option: "Load Mermaid.js and Asciidoctor.js from public CDNs to shrink index.html"
        reason_rejected: "Violates INV-PORTAL-AIR-GAPPED-BUNDLE and breaks offline / air-gapped enterprise environments."
    graduated_from: DLT-2026-132-HARDEN-WEB-D1D8
  - id: DEC-PORTAL-HUMAN-FIRST-PRESENTATION
    title: "Enforce Human-First Presentation Layer via React Context While Keeping Canonical IDs Strictly Internal"
    decision: "Centralize UI title resolution and formatting in EntityLabelProvider / useEntityLabels (src/eidos/portal/frontend/src/lib/presentation.ts) paired with human-readable Mermaid labels in src/eidos/portal/mermaid.py and invariant title enrichment in src/eidos/portal/generator.py, keeping canonical IDs strictly internal to /api/data JSON, hash routes, DOM data attributes, stable Mermaid node IDs, and hidden search indexes."
    rationale: "Rendering raw identifiers and internal jargon directly in UI chrome or tooltips creates cognitive friction for stakeholders. Supplying the entity label index via React Context avoids prop-drilling across AsciiDocRenderer call sites while keeping renderAsciiDoc() pure, and stable component-ID-derived Mermaid node IDs preserve exact click and blast-radius binding after title humanization."
    rejected_alternatives:
      - option: "Strip canonical IDs and enum keys from /api/data JSON payloads in generator.py"
        reason_rejected: "Breaks CTR-EIDOS-PORTAL consumers, DEC-PORTAL-HASH-ROUTING deep links, client-side Blast Radius graph edge matching, and lazy ./specs/<id>.json chunk loading."
      - option: "Hide slugs behind an opt-in 'Clean Mode' toggle while keeping raw IDs visible by default"
        reason_rejected: "Leaves the default portal experience cluttered with raw slugs and jargon."
    graduated_from: DLT-2026-140-REMOVE-SLUGS-E1D7
  - id: DEC-PORTAL-C4-FULLPAGE-AND-CONNECTION-FOCUS
    title: "In-Place Full-Page C4 Stage Overlay (z-[45]) and Unified Underscore-Safe Mermaid v12 SVG Connection Highlighting"
    decision: "Promote the live #c4DiagramContainer/#c4ActiveDiagram viewport in-place into a fixed full-page stage (fixed inset-0 sm:inset-2 z-[45] — strictly above NavigationRail z-40 and header z-30, strictly below Sheet z-50 and CommandDialog z-50) with zoomed-in initial scaling (>= 1.0x up to 1.5x default entry zoom, max 4.0x interactive zoom), and unify both component-connection focus and Blast Radius SVG styling in a pure helper (src/eidos/portal/frontend/src/lib/c4Highlight.ts) that parses Mermaid source edges and matches Mermaid v12 SVG nodes (data-id / flowchart-<nodeId>-<n>), edge paths (data-edge='true', data-id='L_<src>_<dst>_<n>'), and .edgeLabel groups against the known diagram node ID set with mutual exclusion between highlight focus and blast-radius simulation."
    rationale: "Promoting the same SVG container avoids unmounting/re-rendering Mermaid on full-page toggle (zero flicker, preserved DOM hooks and highlight state); layering at z-[45] avoids colliding with NavigationRail (z-40) while keeping Sheet inspectors (z-50) above the full-page diagram; matching against known rendered node IDs avoids underscore-splitting bugs on Eidos node IDs (CNT_EIDOS_CLI, mod_CMP_PORTAL_ASSETS) and covers PER_*/EXT_* nodes missing data-c4-entity; and routing both focus-highlight and blast-radius through one style-restoration pipeline prevents data-orig-* attribute corruption."
    rejected_alternatives:
      - option: "Mount a separate duplicate overlay container for full-page mode at z-40"
        reason_rejected: "Collides with NavigationRail (z-40), breaks the single #c4DiagramContainer wheel listener and diagramRef SVG lifecycle on toggle, and causes visual flicker."
      - option: "Regenerate Mermaid diagram syntax with inline linkStyle directives whenever a user selects a component"
        reason_rejected: "Triggers asynchronous Mermaid re-parse and dagre re-layout on every click, causing flicker, layout jitter, and lost pan/zoom state."
      - option: "Split Mermaid SVG edge IDs on '_' to extract source and target node IDs"
        reason_rejected: "Fails deterministically because Eidos Mermaid node IDs (CNT_EIDOS_CORE, mod_CMP_PORTAL_ASSETS, peer_CNT_EIDOS_CLI) contain multiple underscores."
    graduated_from: DLT-2026-160-ADD-FULL-PAGE-ZOOMED-BC96
  - id: DEC-PORTAL-MEMORY-AUDIT-AND-CROSSLINKS
    title: "Isolate Portal Team Memory Diagnostics in Dedicated memory_audit Channel with Human-First Cross-Links"
    decision: "Expose Git-native team memories (agent/memory, MEM-*) via top-level memories[] (with repo-relative paths and deduplicated AsciiDoc bodies) and memory_audit fields in get_portal_data() (reusing CMP-MEMORY-ENGINE with use_semantic=False), render SCR-PORTAL-MEMORY (#/memory) plus HomeView health summaries and inline ArchitectureView/BusinessView EntityMemoriesStrip cross-links, sanitize freshness diagnostic reasons through presentation.ts so raw IDs and .adoc paths never leak into visible chrome, and never inject memory staleness or expiry into validation.warnings."
    rationale: "Keeping memory freshness and hygiene strictly inside memory_audit prevents advisory operational notes from flipping validation health or Advisory Warning counters (INV-VALIDATION-WARNINGS-PORTAL-AND-CI-ESCALATION), while running overlap checks with use_semantic=False guarantees sub-10ms deterministic portal generation without ONNX model startup latency and deduplicating memory bodies preserves INV-PORTAL-STATIC-SCALABILITY across chunked and --single-file exports."
    rejected_alternatives:
      - option: "Surface stale and expired team memories inside validation.warnings on the portal diagnostics drawer"
        reason_rejected: "Conflates non-blocking operational memory staleness with formal specification governance warnings and violates EXP-2026-012's strict non-blocking audit channel boundary."
      - option: "Hide team memories exclusively inside the generic Specs Catalog without a dedicated view or C4/Domain cross-links"
        reason_rejected: "Buries freshness, expiry, promotion lineage, and entity-anchored operational warnings where stakeholders inspecting Architecture or Business views cannot see them."
    graduated_from: EXP-2026-012
  - id: DEC-PORTAL-DOCUMENT-MERMAID-RENDERING
    title: "Render Embedded AsciiDoc Mermaid Blocks Post-DOMPurify via AST Slot Extraction, Sibling React Portals, and One Serialized Strict Mermaid Queue"
    decision: "Detect [mermaid] and [source,mermaid] blocks directly on the @asciidoctor/core v4.1.1 AST inside renderAsciiDoc using doc.findBy plus recursive traversal of table.rows.{head,body,foot} cell inner documents, extract verbatim source and plain-text normalized captions into RenderedAsciiDoc.mermaidBlocks, tag matched AST blocks with a CSPRNG per-parse nonced role so raw HTML passthroughs cannot spoof diagram slots, leave DOMPurify SANITIZE_CONFIG (SANITIZE_DOM: true and FORBID_TAGS including svg/style/button) unchanged, strip untrusted .adoc-mermaid-slot/[data-mermaid-index]/adoc-mermaid-* markers unconditionally in decorate and replace only nonce-matched blocks with deterministic .adoc-mermaid-slot placeholders, mount interactive DocumentMermaidBlock cards post-sanitization via sibling React 19 createPortal calls outside AsciiDocRenderer's click container, route both ArchitectureView C4 diagrams and document Mermaid blocks through one serialized theme-reactive renderMermaidSvg queue enforcing securityLevel: 'strict' and sanitizeMermaidCode, and use non-scroll-trapping modifier-wheel zoom (Ctrl/Cmd+wheel) for embedded document diagrams."
    rationale: "Reading the Asciidoctor AST handles [mermaid] (---- and .... fences), [source,mermaid], case variants, .Title captions, nested dlist/list/admonition/example/table blocks, comments (////), and [source,asciidoc] examples accurately while preserving verbatim Mermaid syntax before HTML escaping; CSPRNG per-parse nonced roles keep sanitized HTML deterministic while blocking passthrough slot spoofing; sibling createPortal preserves valid DOM nesting at arbitrary depth without leaking synthetic clicks into AsciiDocRenderer.handleClick; and routing all portal Mermaid callers through one serialized queue eliminates multi-diagram and theme-toggle race conditions with zero new npm dependencies."
    rejected_alternatives:
      - option: "Post-HTML DOM scanning for code[data-lang='mermaid']"
        reason_rejected: "Silently misses all [mermaid] blocks because @asciidoctor/core strips the unknown [mermaid] style from emitted HTML."
      - option: "Registering a global Asciidoctor.js Extensions block or treeProcessor"
        reason_rejected: "Introduces global extension registry lifecycle coupling across parses without avoiding the post-DOMPurify SVG mounting constraint."
      - option: "Pre-parse regex extraction on raw AsciiDoc strings"
        reason_rejected: "Misfires on [source,asciidoc] documentation examples, //// comment blocks, and ++++ passthroughs, and cannot preserve nested block structures cleanly."
      - option: "Relaxing DOMPurify FORBID_TAGS to allow svg and style prior to sanitization"
        reason_rejected: "Weakens INV-PORTAL-XSS-AND-SERVER-ISOLATION and exposes raw-HTML SVG/XSS vectors from untrusted specification prose."
      - option: "Splitting sanitized HTML strings around placeholders instead of ReactDOM createPortal"
        reason_rejected: "Produces malformed HTML whenever a Mermaid block is nested inside an admonition, example block, sidebar, dlist, or a| table cell."
    graduated_from: DLT-2026-173-RENDER-EMBEDDED-ASCIIDOC-MERMAID-C538
---
# Container: Eidos Living Web Portal (C4 Level 2 Container)

## Architectural Boundary
This container represents the graphical web interface under `src/eidos/portal/` and packaged bundle assets under `assets/portal/`. It enables non-IDE stakeholders (product managers, architects, designers, and compliance officers) to visually navigate the living architecture, inspect C4 topologies, simulate architectural blast radius directly on C4 SVG nodes (`INV-PORTAL-STATIC-SCALABILITY`), monitor SpecDelta lifecycles and real-time workspace drift, and explore multi-design system tokens via hash-based deep linking (`DEC-PORTAL-HASH-ROUTING`).

## Internal Structure & Key Mechanisms
- **Dual Deployment Modes & Loopback Isolation (`CTR-EIDOS-PORTAL`, `DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING`)**: Operates either as a same-origin isolated HTTP + Server-Sent Events preview server (`eidos portal serve`, validating `Host` headers and streaming live `eidos/` + `src/` + `tests/` drift/version updates over `/api/events` alongside `/api/data`, `/api/version`, `/api/drift`, and `/api/validate`) or as a zero-backend static site export (`eidos portal build`, emitting chunked `./assets/*` + `./specs/<id>.json` by default or a standalone `index.html` with `--single-file`).
- **Strict XSS Sanitization & Payload Chunking (`DEC-PORTAL-PAYLOAD-DEDUP-AND-CLIENT-BFS`, `DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING`)**: Configures Mermaid with `securityLevel: "strict"` and DOM-delegated C4 drill-down listeners, enforces `html: false`, DOMPurify `SANITIZE_DOM: true`, and `spec-` heading ID prefixing on Markdown bodies, restricts `tokens.manifest` inside `repo_root`, and lazy-loads per-spec `./specs/<id>.json` body chunks on SpecReader open while retaining pre-computed `data.edges` and `data.validation` for instant client-side Blast Radius simulation.
- **Human-First UI & Diagram Presentation (`DEC-PORTAL-HUMAN-FIRST-PRESENTATION`, `INV-PORTAL-HUMAN-READABLE-UI`)**: Separates internal canonical identifiers (preserved in `/api/data` wire JSON, `#/<tab>/<id>` hash routes, `data-c4-entity`/`data-spec-ref` DOM hooks, stable component-ID-derived Mermaid node IDs, and invisible `searchText` indexes) from all user-facing headings, badges, breadcrumbs, tooltips, placeholders, cross-reference links, and diagram node labels via `EntityLabelProvider` in `CMP-PORTAL-ASSETS` and humanized Mermaid/invariant synthesis in `CMP-PORTAL-GENERATOR`.
- **In-Place Full-Page Zoomed C4 Stage & Unified SVG Connection Highlighting (`DEC-PORTAL-C4-FULLPAGE-AND-CONNECTION-FOCUS`, `INV-PORTAL-C4-FULLPAGE-AND-CONNECTION-HIGHLIGHT`)**: Promotes the live `#c4DiagramContainer` viewport in-place into a `z-[45]` full-page dialog (above `NavigationRail` `z-40`, below `Sheet` `z-50`) at a readable zoomed-in entry scale (`1.0x`–`1.5x`, interactive `0.25x`–`4.0x`), and highlights any component's incoming/outgoing SVG edges, edge labels, and connected neighbors via `c4Highlight.ts` under Mermaid `securityLevel: "strict"`.
- **Team Operational Memory View & Isolated Audit Channel (`DEC-PORTAL-MEMORY-AUDIT-AND-CROSSLINKS`, `INV-PORTAL-TEAM-MEMORY-SURFACE`, `SCR-PORTAL-MEMORY`)**: Exports Git-native `agent/memory` notes (`memories[]`) and deterministic non-blocking freshness/overlap diagnostics (`memory_audit`) separately from `validation.warnings`, surfacing them in the `#/memory` Team Memory view, `HomeView` memory health summary, `CatalogView` Team Memory category, `CMD+K` spotlight search, and inline `EntityMemoriesStrip` cross-links inside C4 and Domain/Capability drawers.
- **Post-DOMPurify Embedded Markdown Mermaid Rendering (`DEC-PORTAL-DOCUMENT-MERMAID-RENDERING`, `INV-PORTAL-DOCUMENT-MERMAID-RENDERING`)**: Extracts fenced `` ```mermaid `` and `~~~mermaid` blocks directly from the `markdown-it` token stream with CSPRNG per-parse nonced slot tagging before HTML conversion, keeps `DOMPurify` `SANITIZE_CONFIG` strictly unchanged, strips untrusted slot markers unconditionally while converting verified blocks into deterministic `.md-mermaid-slot` placeholders, mounts interactive `DocumentMermaidBlock` cards via sibling React 19 portals outside `MarkdownRenderer`'s click handler, and serializes all document and `ArchitectureView` C4 Mermaid v12 renders through one theme-reactive `renderMermaidSvg` queue enforcing `securityLevel: "strict"` and non-scroll-trapping `Ctrl`/`Cmd`+wheel zoom.

## Air-Gapped Bundle (`INV-PORTAL-AIR-GAPPED-BUNDLE`)
Both the single-file bundle served by `eidos portal serve` (and `eidos portal build --single-file`) and the default chunked static export (`eidos portal build`, emitting local `./assets/*` and `./specs/<id>.json`) load zero scripts, stylesheets, fonts, or other subresources from remote origins, so C4 diagrams and the specification reader work in air-gapped environments (and over `file://` with `--single-file`):

- **Mermaid.js** is imported from npm at the version pinned in `package.json` / `pnpm-lock.yaml` (lazy `import()` folded inline by the single-file build; the ELK layout engine is not shipped, `dagre` is the portal layout).
- **`markdown-it`** (`CommonMark + table + strikethrough`, `html: false`) renders strict Eidos Markdown specification bodies directly in the browser, mirroring Python's `markdown-it-py` dialect.
- **Fonts**: Geist and Geist Mono latin `woff2` subsets from `@fontsource`; the `Inter` / `JetBrains Mono` stacks in `tokens.json` fall through to system fonts.
- **Build & Packaging**: `cd src/eidos/portal/frontend && pnpm build:assets` runs the Vite 8 build (using ESM `import.meta.dirname` in `vite.config.ts` with zero deprecation warnings) and `scripts/build_assets.py`, which writes deterministic gzip-compressed `assets/portal/bundle.html.gz` (marked `linguist-generated=true` in `.gitattributes`) and `assets/portal/favicon.svg`, and refuses bundles with remote references, more than one `</head>`, or more than 5 MiB. Build-time Vitest (`src/eidos/portal/frontend/tests/markdown.test.ts`) additionally verifies clean strict Eidos Markdown rendering across all living `.md` specifications (`INV-MARKDOWN-DIALECT-ENFORCEMENT`). CI enforces bundle parity via `python3 scripts/build_assets.py --check`, and `hatch_build.py` synchronizes assets during `uv build`. Node.js is a build-time dependency only (`INV-PORTAL-ZERO-NODE-DEP`).

## Quality Attributes & Operational Policies
- **Zero Runtime Node.js Dependency (`INV-PORTAL-ZERO-NODE-DEP`)**: End users run `eidos portal serve` and `eidos portal build` using only Python and the pre-compiled `assets/portal/bundle.html.gz` asset.
- **Air-Gapped & Offline Integrity (`INV-PORTAL-AIR-GAPPED-BUNDLE`)**: Zero external CDN, font, or telemetry requests at runtime.
