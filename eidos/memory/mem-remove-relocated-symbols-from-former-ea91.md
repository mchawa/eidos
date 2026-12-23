---
type: agent/memory
id: MEM-REMOVE-RELOCATED-SYMBOLS-FROM-FORMER-EA91
title: Remove relocated symbols from former CMP-* specs on cross-component re-exports
category: feedback
status: active
summary: "When moving a def/class symbol from CMP-A to CMP-B while leaving 'from B import fn' in CMP-A for backward compatibility, remove backticked fn references from CMP-A's .md Public Surface and prose and document fn in..."
targets:
  entities:
    - CMP-DRIFT-DETECTOR
  paths:
    - src/eidos/vcs/structural.py
verified_at: "2026-12-06"
verified_commit: ecc58bd69ce5abe1aca53c4590a8bd0355a91869
---
# Memory: Remove relocated symbols from former CMP-* specs on cross-component re-exports

## Guidance

When moving a def/class symbol from CMP-A to CMP-B while leaving 'from B import fn' in CMP-A for backward compatibility, remove backticked fn references from CMP-A's .md Public Surface and prose and document fn in CMP-B's .md spec.

## Why

src/eidos/vcs/structural.py tracks defined AST symbols (not bare import statements) across sibling files of the same CMP-* only, and stale_removed_symbol surfaces once SpecDeltas transition to applied.
