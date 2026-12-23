---
type: delta/mutation
id: DLT-2026-173-RENDER-EMBEDDED-ASCIIDOC-MERMAID-C538
title: Render Embedded AsciiDoc Mermaid Diagrams in Living Web Portal
status: applied
intent:
  kind: feature
  motivation: "Living specifications in eidos/ already author and validate embedded [mermaid] and [source,mermaid] AsciiDoc blocks (via CMP-MERMAID-VALIDATOR and INV-MERMAID-SPEC-VALIDATION in eidos validate / eidos drift), including ARCH-EIDOS-001 (C4Context), FLOW-CLI-SERVE-AND-BROWSE (sequenceDiagram), and FLOW-PORTAL-EXPLORATION (flowchart LR). Yet in the Living Web Portal, AsciiDocRenderer (UIC-PORTAL-READER) never renders embedded Mermaid blocks as diagrams: @asciidoctor/core strips the unknown [mermaid] style completely into untagged <pre> code blocks and leaves [source,mermaid] as raw dark source text. Rendering embedded Mermaid blocks post-DOMPurify via AST-level slot extraction, React portals, and a unified serialized strict Mermaid v12 queue brings visual diagram rendering to every specification reader across all 8 portal views while preserving INV-PORTAL-XSS-AND-SERVER-ISOLATION, INV-PORTAL-AIR-GAPPED-BUNDLE, INV-PORTAL-READING-ERGONOMICS, and INV-PORTAL-HUMAN-READABLE-UI."
vcs:
  branch: main
  base_commit: ad83a9265340378c88c9b4b97c58e6b3a1d06a09
mutations:
  - operation: modify
    target: CNT-EIDOS-PORTAL
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: UIC-PORTAL-READER
  - operation: modify
    target: CAP-EXP-001
  - operation: add
    target: INV-PORTAL-DOCUMENT-MERMAID-RENDERING
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Render Embedded AsciiDoc Mermaid Diagrams in Living Web Portal
