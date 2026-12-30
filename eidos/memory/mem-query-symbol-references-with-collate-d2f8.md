---
type: agent/memory
id: MEM-QUERY-SYMBOL-REFERENCES-WITH-COLLATE-D2F8
title: Query symbol_references with COLLATE NOCASE to hit idx_symrefs_symbol_test
category: feedback
status: active
summary: Always match symbol_references.referenced_symbol with COLLATE NOCASE (for example WHERE referenced_symbol = ? COLLATE NOCASE or WHERE referenced_symbol COLLATE NOCASE IN (...)) instead of LOWER(referenced_symbol) =...
targets:
  entities:
    - CMP-GRAPH-STORAGE
    - CMP-GRAPH-TRAVERSAL-ENGINE
    - CMP-TIERED-CONTEXT-COMPRESSOR
  paths:
    - src/eidos/core/index/graph/storage_schema.py
    - src/eidos/core/index/graph/traversal.py
    - src/eidos/core/index/context/__init__.py
verified_at: "2026-12-30"
verified_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# Memory: Query symbol_references with COLLATE NOCASE to hit idx_symrefs_symbol_test

## Guidance

Always match symbol_references.referenced_symbol with COLLATE NOCASE (for example WHERE referenced_symbol = ? COLLATE NOCASE or WHERE referenced_symbol COLLATE NOCASE IN (...)) instead of LOWER(referenced_symbol) = LOWER(?). Verify new SQL queries on symbol_references with EXPLAIN QUERY PLAN so SQLite uses SEARCH ... USING INDEX idx_symrefs_symbol_test.

## Why

idx_symrefs_symbol_test indexes (referenced_symbol COLLATE NOCASE, is_test). Wrapping referenced_symbol in LOWER() bypasses the covering index and causes full-table SCAN symbol_references regressions during blast-radius and task context slicing.
