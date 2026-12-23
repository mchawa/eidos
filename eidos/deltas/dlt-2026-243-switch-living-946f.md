---
type: delta/mutation
id: DLT-2026-243-SWITCH-LIVING-946F
title: Switch living specifications from AsciiDoc to strict Eidos Markdown
status: applied
intent:
  kind: enabler
  motivation: "Replace AsciiDoc (.adoc / @asciidoctor/core) across Eidos with strict portable Eidos Markdown (.md) backed by mirrored markdown-it-py and markdown-it parsers plus deterministic dialect linting (drift.checks.markdown_dialect) so specifications render natively on GitHub, GitLab, VS Code, and the Living Web Portal without multi-flavour drift."
mutations:
  - operation: modify
    target: CMP-SPEC-PARSER
    details: "Switch SpecParser from AsciiDoc helpers to markdown-it-py tokenization and Markdown comment/fence/section scanners."
    expect:
      body:
        contains:
          - "parse_markdown_tokens"
          - "strip_markdown_comments"
          - "strip_markdown_fenced_blocks"
          - "scan_markdown_h2_sections"
          - "extract_markdown_section_summary"
        not_contains:
          - "strip_asciidoc_comments"
  - operation: modify
    target: CMP-SPEC-VALIDATOR
    details: "Add strict Eidos Markdown dialect linter (markdown_dialect.py) and record DEC-SPEC-STRICT-EIDOS-MARKDOWN."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/spec/markdown_dialect.py"
        decisions.id:
          - "DEC-SPEC-STRICT-EIDOS-MARKDOWN"
      body:
        contains:
          - "lint_markdown_dialect"
          - "DialectViolation"
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
    details: "Extract fenced ```mermaid / ~~~mermaid Markdown blocks and expose resolve_markdown_line_offset."
    expect:
      body:
        contains:
          - "resolve_markdown_line_offset"
        not_contains:
          - "resolve_adoc_line_offset"
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
    details: "Switch contract section parsing to GFM pipe-table helpers (iter_markdown_section_rows, split_markdown_table_cells)."
    expect:
      body:
        contains:
          - "iter_markdown_section_rows"
          - "split_markdown_table_cells"
        not_contains:
          - "iter_asciidoc_section_rows"
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    details: "Switch Public Surface and import_boundary spec parsing from == Public Surface / .adoc to ## Public Surface / .md."
    expect:
      body:
        contains:
          - "## Public Surface"
          - "iter_markdown_section_rows"
  - operation: modify
    target: CMP-MEMORY-ENGINE
    details: "Switch team memory sanitization to strict Eidos Markdown via sanitize_memory_markdown_body."
    expect:
      body:
        contains:
          - "sanitize_memory_markdown_body"
        not_contains:
          - "sanitize_memory_asciidoc_body"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Add drift.checks.markdown_dialect configuration knob (error | warn | off, default error)."
    expect:
      body:
        contains:
          - "markdown_dialect"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Replace @asciidoctor/core and AsciiDocRenderer with markdown-it and MarkdownRenderer across the air-gapped portal SPA."
    expect:
      body:
        contains:
          - "MarkdownRenderer"
          - "markdown-it"
          - ".md-mermaid-slot"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Use Markdown section/comment helpers and fenced Mermaid extraction in portal data synthesis."
    expect:
      body:
        contains:
          - "extract_markdown_section_summary"
  - operation: modify
    target: CNT-EIDOS-CORE
    details: "Record markdown-it-py runtime and strict Eidos Markdown dialect enforcement in CNT-EIDOS-CORE."
    expect:
      frontmatter:
        runtime: "Python 3.12 / Hatchling / fastyaml-rs / markdown-it-py / orjson / jsonschema / quickjs-ng"
      body:
        contains:
          - "DEC-SPEC-STRICT-EIDOS-MARKDOWN"
  - operation: modify
    target: CNT-EIDOS-PORTAL
    details: "Replace bundled Asciidoctor.js with bundled markdown-it in CNT-EIDOS-PORTAL."
    expect:
      frontmatter:
        runtime: "Python 3.12 / HTTP / orjson / React 19 / Tailwind v4 / MD3 / Mermaid.js (bundled) / markdown-it (bundled)"
      body:
        contains:
          - "INV-MARKDOWN-DIALECT-ENFORCEMENT"
  - operation: modify
    target: UIC-PORTAL-READER
    details: "Update Portal Living Specification Reader for markdown-it, MarkdownRenderer, and GitHub/GitLab 5 Alerts."
    expect:
      body:
        contains:
          - "MarkdownRenderer"
          - "[!NOTE]"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Replace AsciiDoc zero-warning invariant with strict Eidos Markdown dialect enforcement across living specs."
    expect:
      frontmatter:
        technical.invariants.id:
          - "INV-MARKDOWN-DIALECT-ENFORCEMENT"
      body:
        contains:
          - "INV-MARKDOWN-DIALECT-ENFORCEMENT"
          - "lint_markdown_dialect"
  - operation: remove
    target: INV-ASCIIDOC-ZERO-WARNING-HYGIENE
    details: "Retire AsciiDoc zero-warning invariant upon clean-break migration to strict Eidos Markdown."
  - operation: add
    target: INV-MARKDOWN-DIALECT-ENFORCEMENT
    details: "Bind strict portable Eidos Markdown dialect enforcement and Portal markdown-it parity to automated tests."
    expect:
      frontmatter:
        rule: "lint_markdown_dialect"
        test_binding: "tests/test_markdown_dialect.py::test_inv_markdown_dialect_enforcement"
  - operation: modify
    target: SYS-EIDOS
    details: "Update SYS-EIDOS technical profile to strict Eidos Markdown, markdown-it-py, and markdown-it."
    expect:
      body:
        contains:
          - "Strict Eidos Markdown"
          - "markdown-it-py"
  - operation: modify
    target: ARCH-EIDOS
    details: "Migrate ARCH-EIDOS container/contract links and data-storage profile from .adoc to .md."
    expect:
      body:
        contains:
          - "./containers/core.md"
          - "strict Eidos Markdown"
vcs:
  branch: feat/markdown-specs
  base_commit: 404b7df938765c172e15a13a08677cc2e9fc0a40
---
# SpecDelta: Switch living specifications from AsciiDoc to strict Eidos Markdown

## Problem Statement
AsciiDoc (`.adoc`) solved Markdown flavour fragmentation but created friction across native GitHub/GitLab previews, VS Code editing without extensions, AI coding agents, and the Portal SPA bundle size (`@asciidoctor/core` added ~900 KiB). Switching to unconstrained Markdown would re-introduce multi-flavour drift. Eidos therefore switches as a clean break (zero `.adoc` backward compatibility on disk) to **strict portable Eidos Markdown** (`.md`), enforced deterministically in `eidos validate` / `eidos drift` via `lint_markdown_dialect` and rendered identically in the browser via `markdown-it`.

## Proposed Specification Changes
- **Dialect & Parser (`CMP-SPEC-PARSER`, `CMP-SPEC-VALIDATOR`, `DEC-SPEC-STRICT-EIDOS-MARKDOWN`)**: Adopt YAML frontmatter + CommonMark 0.31.2 + GFM pipe tables + GFM strikethrough + fenced code/`mermaid` blocks + ATX headings + relative `.md` links + pure `<!-- ... -->` comments + top-level GitHub/GitLab 5 Alerts (`> [!NOTE]`, `TIP`, `IMPORTANT`, `WARNING`, `CAUTION`). Reject raw HTML/JSX, Setext headings, 4-space indented code blocks, Obsidian wikilinks/embeds, MkDocs admonitions, Pandoc fenced divs/attributes, GitLab `>>>` multiline quotes, footnotes, non-canonical alerts, and AsciiDoc syntax via `drift.checks.markdown_dialect` (`error | warn | off`, default `error`).
- **Workspace, Index, Lifecycle, VCS, CLI & Portal (`CNT-EIDOS-CORE`, `CNT-EIDOS-INDEX`, `CNT-EIDOS-VCS`, `CNT-EIDOS-CLI`, `CNT-EIDOS-PORTAL`, `UIC-PORTAL-READER`)**: Migrate all 17 spec schemas/templates, spec-root-scoped `.md` classification (preventing repo docs like `AGENTS.md`/`README.md` from being mistaken for living specs), Mermaid/contract/surface/memory parsers, CLI commands, and Portal frontend (`markdown-it` + `MarkdownRenderer`).
- **Invariants (`CAP-LIVING-SPEC-ENGINE`)**: Retire `INV-ASCIIDOC-ZERO-WARNING-HYGIENE` and add `INV-MARKDOWN-DIALECT-ENFORCEMENT` bound to `tests/test_markdown_dialect.py::test_inv_markdown_dialect_enforcement` and `src/eidos/portal/frontend/tests/markdown.test.ts`.

## Implementation Plan
1. Update dependencies (`markdown-it-py`, `markdown-it`), config/v1 schemas, and all 17 `.template.md` blueprints (`assets/schemas/**`, `pyproject.toml`).
2. Implement `src/eidos/core/spec/markdown_dialect.py` and migrate `src/eidos/core/spec/**`, `workspace/**`, `index/**`, `lifecycle/**`, `vcs/**`, `cli/**`, and `portal/*.py` (covered via owning `CMP-*` / `CNT-*` specs).
3. Replace `@asciidoctor/core` with `markdown-it` and `MarkdownRenderer` in `src/eidos/portal/frontend/` and rebuild `assets/portal/bundle.html.gz` (`CMP-PORTAL-ASSETS`, `UIC-PORTAL-READER`).
4. Migrate all 385 living specs under `eidos/`, bump Agent Skills to `6.0.0`, refresh `.agents/skills/` and `AGENTS.md`, and update `docs/` and `README.md` (`CNT-EIDOS-PLUGIN`, `CNT-EIDOS-DOCS`).
5. Migrate Portal Vitest and Python pytest suites, add comprehensive tests for `markdown_dialect.py` (`INV-MARKDOWN-DIALECT-ENFORCEMENT`), regenerate `tests/fixtures/cli_command_tree.json`, verify `>90%` per-file & diff coverage, verify/apply/audit `DLT-2026-243-SWITCH-LIVING-946F`, and pass all CI gates.
