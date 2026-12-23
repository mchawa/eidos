---
type: agent/memory
id: MEM-USE-MERMAID-V12-NUMERIC-ENTITIES-IN-EFF5
title: Use Mermaid v12 numeric entities in sequenceDiagram and fixed-point sanitization
category: feedback
status: active
summary: "Use Mermaid numeric entities (#35;, #59;, #60;, #62;, #34;) instead of HTML named entities in sequenceDiagram prose, and strip YAML frontmatter plus %%{...}%% directives inside one fixed-point loop."
targets:
  entities:
    - CMP-MERMAID-VALIDATOR
    - CMP-PORTAL-ASSETS
    - CMP-PORTAL-GENERATOR
  paths:
    - src/eidos/core/spec/mermaid_syntax.py
    - src/eidos/portal/mermaid.py
    - src/eidos/portal/mermaid_sanitize.py
    - src/eidos/portal/frontend/src/lib/mermaid.ts
verified_at: "2026-12-08"
verified_commit: 40b8c1e8b54615f4dd479d659d82d5bab00c9096
---
# Memory: Use Mermaid v12 numeric entities in sequenceDiagram and fixed-point sanitization

## Guidance

In portal Mermaid generation, escape sequenceDiagram prose with str.maketrans to Mermaid numeric entities (#35;, #59;, #60;, #62;, #34;) rather than html.escape, skip entity-terminating semicolons when splitting statements, and strip YAML frontmatter and %%{...}%% directives inside the same fixed-point loop in both mermaid.py and mermaid.ts.

## Why

Mermaid v12 rejects HTML named entities and unescaped semicolons in sequenceDiagram with Parse error, and single-pass directive or pre-loop frontmatter stripping can be bypassed by nested decoys or directive-before-frontmatter payloads.
