---
type: design/ui-component
id: UIC-PORTAL-READER
title: "Portal Living Specification Reader"
design_system: "DS-CORE"
status: active
category: content

variants:
  - name: "focused-prose"
    description: "Expansive inline reading stage with optimal reading typography (90ch narrative prose measure within max-w-4xl xl:max-w-5xl) and quiet borderless sticky right-hand outline navigation."
  - name: "reader-friendly-themes"
    description: "Clean soft off-white light mode (#fafafa unified canvas, #1f2328 ink, adaptive light code blocks) and balanced dimmed slate dark mode (#1c2026 unified canvas, #e6edf3 ink, zero pitch-black halation) with WCAG AA+ contrast and Forced Colors support."

states:
  - default
  - section_active
decisions:
  - id: DEC-PORTAL-UNCRAMPED-INSPECTOR-PROSE
    title: "Eliminate Nested Scroll Traps and Double-Boxed Framing in Container/Component Inspector Full Specification"
    decision: "Render AsciiDocRenderer directly inside the scrollable Sheet flow in ArchitectureView (#c4InspectorDrawer) with no fixed max-h cap, no redundant outer card wrapper, full drawer width (measure='full'), inline Full Specification support for focused internal CMP-* components, and an 'Open in Full Reader' button using requestSpecNavigation(id, { mode: 'reader' }) to launch SpecReader directly in CatalogView."
    rationale: "Sheet already provides a 95vh scrollable modal viewport (max-w-[94vw] 2xl:max-w-[1550px]). Nesting a max-h-[360px] overflow-y-auto card around AsciiDocRenderer (which already renders its own padded card) creates double scrollbars and leaves barely ~260px of readable text; an explicit mode='reader' navigation option is required to reach the full-stage SpecReader with sticky TOC instead of looping back to ArchitectureView."
    rejected_alternatives:
      - option: "Increase the inner container cap from max-h-[360px] to max-h-[560px]"
        reason_rejected: "Retains the nested scroll-within-scroll trap and double card padding that degrade wheel scrolling and readability."
      - option: "Call bare requestSpecNavigation(inspectedComponent.id) for 'Open in Full Reader'"
        reason_rejected: "App.tsx routeToEntity maps CNT-* and CMP-* IDs back to the Architecture tab and re-opens #c4InspectorDrawer in a no-op loop instead of opening SpecReader."
    graduated_from: DLT-2026-159-FIX-CRAMPED-FULL-SPECIFICATION-F29C
---
# UI Component: Portal Living Specification Reader

## 1. Component Purpose & Reading Ergonomics
The Portal Living Specification Reader (`UIC-PORTAL-READER`) establishes the borderless, docs-style reading stage for long-form technical documentation across the Eidos Living Web Portal:
- **Borderless Reading Stage & Optimal Measure**: Renders directly inline in `CatalogView` (or inside an enlarged `Sheet` drawer) without double-nested cards; narrative prose blocks (`p`, lists, definition lists, blockquotes, admonitions) follow a comfortable `90ch` reading measure (`prose-measure-narrative`) while wide tables, code snippets, and embedded Mermaid diagrams expand across `max-w-4xl xl:max-w-5xl` (or full drawer width via `measure="full"`).
- **Deduplicated Editorial Header, Readable Verified Rules & Book Navigation**: Displays breadcrumbs, category/validation/status badges, a single deduplicated document title (`hideLeadingTitle`), resolved parent domain/container links, a clickable `"N Rules Verified"` anchor jumping to an inline **Verified Rules** (`#spec-verified-rules`) section rendering every frontmatter invariant rule with humanized titles and plain-language prose (included in the right-hand TOC), and sequential Previous / Next document links (`prevSpec`, `nextSpec`).
- **Typographic Hierarchy**: Distinct, readable type sizes based on `DS-CORE` tokens:
  - Title (H1): `26px`–`30px` bold with tracking-tight.
  - Section Headings (H2): `20px`–`24px` bold with top breathing room and hoverable anchor links.
  - Subsection Headings (H3): `18px` semibold with visual hierarchy.
  - Body Copy: `15.5px`–`16px` with relaxed `1.75` line-height.
  - Code Snippets: `13px` monospace with syntax styling and one-click copy.
- **Human-Centric Specification Header**: Renders human-readable document titles, clean category badges, plain `Valid` / `Needs Attention` health pills, humanized status badges, resolved parent domain and container title links with clean tooltips, and human-titled cross-reference links via `EntityLabelProvider`—omitting raw ID copy chips, raw file path pills, and raw YAML/JSON frontmatter inspectors from visible reader chrome.
- **Reader-Friendly Light & Dark Themes**: Soft off-white light mode (`#fafafa` unified sidebar and reading canvas, `#1f2328` ink, `#59636e` secondary ink, `#f4f6f8` light code surfaces) and balanced dimmed slate dark mode (`#1c2026` unified canvas, `#22272f` elevated surfaces, `#e6edf3` ink, `#9aa4b2` secondary ink, `#161a20` code surfaces), eliminating harsh glare and pitch-black halation while honoring WCAG AA contrast, neutral inline code styling (distinct from `--link`), `<meta name="color-scheme" content="light dark">`, and `@media (forced-colors: active)`.

## 2. Dynamic Table of Contents (TOC) & On-This-Page Navigation
For multi-section specifications with two or more H2 headings:
- A quiet, borderless sticky right-hand navigation rail (`border-l`) renders the hierarchical section tree (`## ` and `### `).
- Real-time scroll-spy tracks reading progress and highlights the current section with a left-edge accent bar.
- Clicking any outline entry smoothly scrolls the viewport to the target heading anchor.

## 3. Optimal Reading Ergonomics
To maximize cognitive focus and remove interface clutter, the reader eliminates redundant view-mode and font-scaling toggles in favor of carefully balanced defaults:
- **Always-Rendered Clean Prose**: Always presents the rendered specification document directly.
- **Locked Optimal Typography**: Standardizes on the ideal reading line-height and font size.
- **Section Permalinks**: Hovering over any section heading reveals an anchor link button for instant permalink copying.
- **Uncramped Embedded Inspector Reading (`DEC-PORTAL-UNCRAMPED-INSPECTOR-PROSE`)**: Inspector drawers hosting `MarkdownRenderer` (such as `#c4InspectorDrawer` in `SCR-PORTAL-ARCHITECTURE`) must never trap specification prose inside fixed-height nested scroll containers (e.g., `max-h-[360px] overflow-y-auto`) or double-nested card frames; prose expands naturally across the scrollable `Sheet` height and drawer width (`measure="full"`) and exposes an **"Open in Full Reader"** action (`requestSpecNavigation(id, { mode: "reader" })`) to launch the full-stage `SpecReader` with sticky Table of Contents.

## 4. Strict Eidos Markdown Rendering (`markdown-it`)
Specification bodies are rendered through `markdown-it` (`CommonMark + table + strikethrough`, `html: false`) mirroring Python's `markdown-it-py` dialect, so the reader renders portable Eidos Markdown blocks cleanly:

- **Blockquotes** (`> ...`, as in `eidos/system.md`) and **GitHub/GitLab 5 Alerts** (top-level `> [!NOTE]`, `> [!TIP]`, `> [!IMPORTANT]`, `> [!WARNING]`, `> [!CAUTION]`) rendered as colored callout cards (`.md-alert`).
- **GFM Pipe Tables** inside horizontally scrollable `.md-table-scroll` wrappers and **GFM Strikethrough** (`~~text~~`).
- **Fenced Code Blocks** (```` ``` ```` / `~~~`) with language badges and one-click copy buttons (`.md-code-block`, `.md-copy-btn`).
- **Embedded Mermaid Diagrams** (fenced `` ```mermaid `` and `~~~mermaid` blocks): Extracted at the `markdown-it` token level and mounted **post-DOMPurify** into deterministic `.md-mermaid-slot` placeholders (verified via CSPRNG per-parse nonces) as interactive Mermaid v12 SVG diagram cards (`DocumentMermaidBlock`, `securityLevel: "strict"` and `sanitizeMermaidCode`). Each card renders an optional caption header (defaulting to `"Diagram"`), `View Source` / `View Diagram` and `Copy` controls, pan/zoom/fit/expand controls with non-scroll-trapping modifier-wheel zoom (`Ctrl`/`Cmd`+wheel so vertical prose scrolling is never hijacked), and reactive light/dark theme synchronization.
- **Cross references**: Standard relative Markdown links (`[label](./other.md)` / `[label](../spec.md#anchor)`) and entity links (`[label](#SPEC-ID)`) are resolved to in-portal spec navigation (the Catalog spec inspector) and never leave the single-page app; in-page `#anchor` links scroll smoothly.

Raw HTML is disabled (`html: false`), pure `<!-- ... -->` comments are stripped outside fenced code and code spans before rendering, rendered HTML is sanitized through DOMPurify (`SANITIZE_DOM: true`, no scripts, iframes, styles, `<svg>`, or event handlers), untrusted slot markers are stripped unconditionally, and heading IDs (`spec-*`) and the sticky outline come from the same `markdown-it` parse, so `Table of Contents` anchors always match rendered headings. Mermaid, `markdown-it`, and the Geist fonts are embedded in the portal bundle (`INV-PORTAL-AIR-GAPPED-BUNDLE`).

## 5. Accessibility & Verification
- **WCAG Conformance**: Level AA (`aria-role: article`; embedded Mermaid diagram cards expose `role="figure"` with accessible `aria-label` captions, labeled zoom/expand toolbar controls, and a single `role="alert"` human-readable error notice `"Unable to render diagram."` paired with sanitized raw-source fallback on invalid or empty diagrams).
- **Keyboard Navigation**: Tab and Shift+Tab traverse section anchors, interactive code blocks, and embedded diagram controls (`View Source` / `View Diagram`, `Copy`, zoom, fit, reset, and expand); Enter navigates via sticky Table of Contents.
- **Automated Verification**: Exercised by `tests/test_portal.py::test_portal_reading_ergonomics` and `tests/test_portal.py::test_portal_document_mermaid_rendering`.
