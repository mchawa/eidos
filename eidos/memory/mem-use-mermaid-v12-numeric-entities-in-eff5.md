---
type: agent/memory
id: MEM-USE-MERMAID-V12-NUMERIC-ENTITIES-IN-EFF5
title: Use Mermaid v12 numeric entities in sequenceDiagram generation
category: feedback
status: active
summary: "Use Mermaid numeric entities (#35;, #59;, #60;, #62;, #34;) instead of HTML named entities in sequenceDiagram prose, and skip entity-terminating semicolons in split_mermaid_statements."
targets:
  entities:
    - CMP-MERMAID-VALIDATOR
    - CMP-PORTAL-GENERATOR
  paths:
    - src/eidos/core/spec/mermaid_syntax.py
    - src/eidos/portal/mermaid.py
verified_at: "2026-12-30"
verified_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# Memory: Use Mermaid v12 numeric entities in sequenceDiagram generation

## Guidance

In portal Mermaid generation (src/eidos/portal/mermaid.py), escape sequenceDiagram prose with str.maketrans to Mermaid numeric entities (#35;, #59;, #60;, #62;, #34;) rather than html.escape, and skip entity-terminating semicolons when splitting statements in src/eidos/core/spec/mermaid_syntax.py.

## Why

Mermaid v12 rejects HTML named entities and unescaped semicolons in sequenceDiagram with Parse error. Reconciled under DLT-2026-250 after retiring custom dual-language Mermaid WAFs.
