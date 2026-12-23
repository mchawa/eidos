---
type: agent/memory
id: MEM-KEEP-POLYGLOT-MANIFEST-DIRTY-CHECKS-C4E3
title: "Keep polyglot manifest dirty checks symmetrical across code/source, code/test, and Phase 6"
category: feedback
status: active
summary: "Always query doc_type IN ('code/source', 'code/test') in manifest dirty checks and refresh manifest digests after Phase 6 test discovery so sync and check_index_dirty never diverge."
targets:
  entities:
    - CMP-INCREMENTAL-SYNC-ENGINE
  paths:
    - src/eidos/core/index/sync/polyglot_manifests.py
    - src/eidos/core/index/sync/write_phases.py
    - src/eidos/core/index/sync/dirty.py
verified_at: "2026-12-23"
verified_commit: 0e886890da0d30f3ac3707805f6d38f67d12cfef
---
# Memory: Keep polyglot manifest dirty checks symmetrical across code/source, code/test, and Phase 6

## Guidance

In polyglot_manifests.py, dirty.py, and write_phases.py: (1) every manifest digest helper (_check_polyglot_manifests_dirty, _check_php_composer_dirty) must inspect the exact same non-spec file universe as check_index_dirty (doc_type IN ('code/source', 'code/test')); (2) refresh manifest digests via _refresh_test_manifest_digests at the end of Phase 6 (_discover_and_sync_test_files) because force=True rebuilds wipe symbol_mappings before is_dirty() and discover non-src test files only in Phase 6 after Phase 5 has already run.

## Why

Querying only doc_type = 'code/source' in _check_polyglot_manifests_dirty while check_index_dirty passed all non-spec disk_files (including code/test) caused permanent is_dirty=True loops on Go, Rust, and .NET repos with depth >= 2 test manifests such as Tests.csproj, even after eidos index sync --force.
