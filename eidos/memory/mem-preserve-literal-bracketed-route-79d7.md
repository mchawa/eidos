---
type: agent/memory
id: MEM-PRESERVE-LITERAL-BRACKETED-ROUTE-79D7
title: Preserve literal bracketed route segments in index sync and dirty tracking
category: feedback
status: active
summary: "Never treat '[' identically to '*' or '?' in sync, ownership, or dirty-tracking path checks; preserve literal Next.js/SvelteKit segments like [locale] and [id]."
targets:
  entities:
    - CMP-INCREMENTAL-SYNC-ENGINE
    - CMP-TIERED-CONTEXT-COMPRESSOR
  paths:
    - src/eidos/core/index/sync/__init__.py
    - src/eidos/core/index/sync/code_graph.py
    - src/eidos/core/index/sync/dirty.py
    - src/eidos/core/index/context/globs.py
verified_at: "2026-12-30"
verified_commit: 9c8397a06a7d8363ad842436a11ec944eb5a8282
---
# Memory: Preserve literal bracketed route segments in index sync and dirty tracking

## Guidance

When classifying source_path, owned_path, package_path, specification_file, or workspace.tests.include patterns in sync/__init__.py, sync/code_graph.py, sync/dirty.py, and context/globs.py, check '*' and '?' separately from '['. Prefer existing literal paths/prefixes containing '[' on disk before falling back to glob prefix truncation so root-level routes like [locale]/page.tsx and app/users/[id]/route.ts stay owned, indexed, and dirty-tracked alongside character-class globs like mod_[a-z].py.

## Why

Treating any '[' as a glob wildcard causes prefix splitting to yield an empty prefix for leading bracket segments such as [locale]/page.tsx and filters out specification_file paths like app/users/[id]/route.ts.
