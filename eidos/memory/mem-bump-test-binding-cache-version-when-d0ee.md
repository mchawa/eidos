---
type: agent/memory
id: MEM-BUMP-TEST-BINDING-CACHE-VERSION-WHEN-D0EE
title: Bump _TEST_BINDING_CACHE_VERSION when test token filtering changes
category: feedback
status: active
summary: Bump _TEST_BINDING_CACHE_VERSION in storage_schema.py whenever ast_test_spans.py or extract_test_file_cache_payload changes skipped-test or file_tokens filtering.
targets:
  entities:
    - CMP-AST-SYMBOL-INDEXER
    - CMP-GRAPH-STORAGE
    - CMP-INVARIANT-TRACEABILITY-VERIFIER
  paths:
    - src/eidos/core/index/graph/storage_schema.py
    - src/eidos/core/index/ast/test_spans.py
    - src/eidos/core/index/ast/indexer.py
    - src/eidos/vcs/invariants.py
verified_at: "2026-12-30"
verified_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# Memory: Bump _TEST_BINDING_CACHE_VERSION when test token filtering changes

## Guidance

Whenever you change how ast_test_spans.py or extract_test_file_cache_payload strips skipped tests, suite headers, or comments when computing cached file_tokens or spans, bump _TEST_BINDING_CACHE_VERSION in src/eidos/core/index/graph/storage_schema.py and keep tests/test_dotnet_polyglot_fixes.py in sync. Keep vcs/invariants.py delegating TS/JS call stripping to scan_and_strip_ts_calls so live fallback and cached sync never diverge.

## Why

vcs/invariants.py reads pre-computed file_tokens directly from SQLite test_binding_cache. Without a cache version bump, existing index.db caches retain stale tokens from skipped tests or suite headers and silently pass invariant verification.
