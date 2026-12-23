---
type: agent/memory
id: MEM-GUARD-MARKDOWN-SPEC-ROOT-DETECTION-8013
title: Guard Markdown spec root detection and CommonMark line/tilde/comment quirks
category: feedback
status: active
summary: "Require Eidos frontmatter for top-level *.md root detection, split markdown-it tok.map lines on literal \\n, neutralize column-0 ~~~strike~~~ spans, and omit --> in HTML comments."
targets:
  entities:
    - CMP-MERMAID-VALIDATOR
    - CMP-PORTAL-ASSETS
    - CMP-PROJECT-RESOLVER
    - CMP-SPEC-PARSER
    - CMP-SPEC-VALIDATOR
  paths:
    - src/eidos/core/spec/markdown_dialect.py
    - src/eidos/core/spec/parser.py
    - src/eidos/core/spec/mermaid_validator.py
    - src/eidos/core/workspace/project_paths.py
    - src/eidos/portal/frontend/src/lib/markdown.ts
verified_at: "2026-12-23"
verified_commit: 404b7df938765c172e15a13a08677cc2e9fc0a40
---
# Memory: Guard Markdown spec root detection and CommonMark line/tilde/comment quirks

## Guidance

1. In src/eidos/core/workspace/project_paths.py, keep _has_eidos_spec_frontmatter() on top-level *.md checks so repo-root AGENTS.md or README.md are never misclassified as Eidos spec directories. 2. Whenever indexing markdown-it-py tok.map line numbers, split normalized text with .split('\n') instead of .splitlines() because Python splitlines() splits on Unicode separators (\x1e, \u2028, \u2029) while CommonMark only splits on \n. 3. CommonMark section 4.5 treats column-0 ~~~strike~~~ as an opening tilde code fence; use neutralize_inline_tilde_spans() in structural scanners and reject unclosed fences in markdown_dialect.py. 4. Never embed literal --> (e.g. Mermaid arrows) inside <!-- ... --> HTML comments because CommonMark terminates the comment at the first -->.

## Why

Caught by Hypothesis (\x1e counterexample), Vitest/pytest fence-swallowing failures, and workspace root detection tests during the AsciiDoc-to-Eidos-Markdown clean-break migration (DLT-2026-243-SWITCH-LIVING-946F).
