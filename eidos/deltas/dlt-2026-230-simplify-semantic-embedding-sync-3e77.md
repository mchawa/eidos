---
type: delta/mutation
id: DLT-2026-230-SIMPLIFY-SEMANTIC-EMBEDDING-SYNC-3E77
title: "Simplify Semantic Embedding Sync with Data-Derived Completeness and Configurable Inline Refresh"
status: applied
vcs:
  branch: refactor/simplify-semantic-sync
  base_commit: b18b58d60a555eca1a6ad2ae623d860992ab4c7f
intent:
  kind: enabler
  motivation: "Eliminate the fragile detached background semantic worker, cross-platform parent-to-child lock handoff (POSIX pass_fds, Windows offset-4096 handoff markers, ctypes PID probes, stderr fd-2 truncation/dup2, and daemon reaper threads), mutable metadata['semantic_sync_complete'] flag poisoning, deferred SQLite transaction races, Windows msvcrt.LK_LOCK 10s contention timeouts, and repeated full-corpus Python SHA-256 hashing by consolidating semantic embedding updates to explicit foreground CLI sync plus bounded, eidos.yaml-configurable query-time inline refresh (context.semantic.max_inline_refresh), persisting spec-only embed_sha256 digests on entities (SCHEMA_VERSION 2.27.0 while preserving spec_embeddings), deriving completeness purely from SQL coverage, and committing batches atomically under _advisory_db_lock + _immediate_write_transaction."
mutations:
  - operation: modify
    target: CNT-EIDOS-INDEX
    details: "Record DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC superseding the detached background worker and mutable semantic_sync_complete clauses of DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC and DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION (adding supersession notes to both prior decisions); update container prose to SCHEMA_VERSION 2.27.0 with persisted entities.embed_sha256, data-derived completeness, and configurable context.semantic.max_inline_refresh."
    expect:
      frontmatter:
        status: active
        decisions.id:
          - "DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC"
          - "DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC"
          - "DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION"
      body:
        contains:
          - "DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC"
          - "2.27.0"
        not_contains:
          - "semantic_sync_complete"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Bump SCHEMA_VERSION to 2.27.0 keeping EMBEDDING_SCHEMA_VERSION at '1' so existing compatible spec_embeddings survive migration intact; add embed_sha256 TEXT NOT NULL DEFAULT '' column to entities DDL; remove _SEMANTIC_SYNC_COMPLETE_KEY / _normalize_semantic_sync_complete from ensure_cache_schema; retry msvcrt.LK_NBLCK cleanly on Windows blocking _acquire_os_file_lock instead of hitting CRT's 10s EDEADLK timeout; remove last_sync_error / last_sync_error_log and forward max_inline_refresh in ArchitecturalIndex.get_index_status(); accept explicit progress_cb on ArchitecturalIndex.setup_semantic and sync_semantic; update == Public Surface accordingly."
    expect:
      frontmatter:
        status: active
        source_path:
          - src/eidos/core/index/graph/storage.py
          - src/eidos/core/index/graph/graph_index.py
      body:
        contains:
          - "2.27.0"
          - "embed_sha256"
          - "max_inline_refresh"
          - "sync_semantic"
        not_contains:
          - "semantic_sync_complete"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Compute and persist spec-only embed_sha256 on entities during structural sync (sync/write_phases.py) via a shared spec-symbols-aware digest helper for active embeddable specs and child invariants (preserving exact byte-for-byte parity with spec_embeddings.content_sha256 and storing '' for non-embeddable delta/mutation, product/exploration, and archived/inactive memories) so semantic staleness and completeness checks execute as O(1) SQL queries without full-corpus Python text hashing."
    expect:
      frontmatter:
        status: active
        source_path:
          - src/eidos/core/index/sync/__init__.py
          - src/eidos/core/index/sync/write_phases.py
      body:
        contains:
          - "embed_sha256"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Remove the detached background worker, parent-to-child lock handoff, Windows handoff markers, ctypes PID probes, dead _is_lockfile_pid_alive, semantic_sync.log capture/truncation, metadata['semantic_sync_complete'] flag, and global _ACTIVE_PROGRESS_CALLBACK / _SUPPRESS_AUTO_SEMANTIC_REFRESH state; derive is_semantic_index_complete(conn, *, model_id: str | None = None) purely from SQL coverage decoupled from max_inline_refresh; read O(1) staleness via entities.embed_sha256 (with empty-hash fallback for raw SQL fixtures); wrap short SQLite batch commits and orphan pruning in _advisory_db_lock + _immediate_write_transaction while keeping _semantic_sync_lock strictly around ONNX encoding; honor context.semantic.max_inline_refresh (default 10, 0 disables inline refresh) and expose max_inline_refresh (removing last_sync_error / last_sync_error_log) in get_semantic_index_status; accept explicit progress_cb on setup_semantic_model and sync_spec_embeddings; update == Public Surface accordingly."
    expect:
      frontmatter:
        status: active
        source_path:
          - src/eidos/core/index/semantic/__init__.py
          - src/eidos/core/index/semantic/model.py
          - src/eidos/core/index/semantic/sync.py
      body:
        contains:
          - "DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC"
          - "max_inline_refresh"
          - "embed_sha256"
          - "progress_cb"
        not_contains:
          - "_spawn_detached_semantic_worker"
          - "_run_detached_semantic_worker"
          - "semantic_sync_complete"
          - "semantic_sync.log"
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
    details: "Remove background catch-up worker spawning from execute_fts_query; run bounded query-time inline refresh (1..context.semantic.max_inline_refresh stale/missing specs when spec_embeddings is non-empty, query_embedding is None, connection is writable, and max_inline_refresh > 0) before gating Hybrid RRF on data-derived is_semantic_index_complete(conn), falling back deterministically to FTS5 BM25 when coverage is incomplete."
    expect:
      frontmatter:
        status: active
        source_path: src/eidos/core/index/graph/fts_query.py
      body:
        contains:
          - "DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC"
          - "max_inline_refresh"
        not_contains:
          - "background catch-up"
  - operation: modify
    target: CMP-RETRIEVAL-EVAL-HARNESS
    details: "Update retrieval-eval-harness.md prose to reflect strictly read-only replay with zero inline semantic refreshes (replacing obsolete detached background ONNX worker wording)."
    expect:
      frontmatter:
        status: active
        source_path: src/eidos/core/index/eval_harness.py
      body:
        contains:
          - "inline semantic refreshes"
        not_contains:
          - "background ONNX workers"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Add non-negative integer context.semantic.max_inline_refresh (default 10, minimum 0) to assets/schemas/config/eidos-config.v1.schema.yaml, SemanticConfig, _ALL_LEAF_KEYS, STARTER_CONFIG_YAML, and EIDOS_SEMANTIC_MAX_INLINE_REFRESH env-var override parsing in src/eidos/core/workspace/config.py."
    expect:
      frontmatter:
        status: active
        source_path: src/eidos/core/workspace/config.py
      body:
        contains:
          - "max_inline_refresh"
          - "EIDOS_SEMANTIC_MAX_INLINE_REFRESH"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Remove _format_semantic_error_cell, last_sync_error / semantic_sync.log display, and background-worker copy from eidos index status and eidos index semantic status; render config-aware max_inline_refresh stale hints; pass explicit progress_cb into setup_semantic and sync_semantic without global callback/suppression state."
    expect:
      frontmatter:
        status: active
        source_path: src/eidos/cli/index_commands.py
      body:
        contains:
          - "max_inline_refresh"
        not_contains:
          - "last_sync_error"
          - "semantic_sync.log"
  - operation: modify
    target: CMP-CLI-DOCTOR-COMMANDS
    details: "Remove detached worker worker_error / semantic_sync.log diagnostics from _check_semantic_index in src/eidos/cli/doctor_commands.py and emit config-aware max_inline_refresh stale/incomplete advisories while remaining strictly non-blocking."
    expect:
      frontmatter:
        status: active
        source_path: src/eidos/cli/doctor_commands.py
      body:
        contains:
          - "max_inline_refresh"
        not_contains:
          - "worker_error"
          - "semantic_sync.log"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.1.0, update eidos index status SCHEMA_VERSION to 2.27.0, and document context.semantic.max_inline_refresh / EIDOS_SEMANTIC_MAX_INLINE_REFRESH config resolution on semantic search and status."
    expect:
      frontmatter:
        status: active
        version: "4.1.0"
      body:
        contains:
          - "2.27.0"
          - "max_inline_refresh"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER to 3.2.0 and update INV-SEMANTIC-COMPLETE-RRF-GATE, INV-AGENT-HYBRID-SEMANTIC-FALLBACK, INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES, and Hybrid Retrieval prose for data-derived completeness, configurable context.semantic.max_inline_refresh, atomic batch commits, and zero detached background workers."
    expect:
      frontmatter:
        status: active
        version: "3.2.0"
        technical.invariants.id:
          - "INV-SEMANTIC-COMPLETE-RRF-GATE"
          - "INV-AGENT-HYBRID-SEMANTIC-FALLBACK"
          - "INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES"
      body:
        contains:
          - "INV-SEMANTIC-COMPLETE-RRF-GATE"
          - "max_inline_refresh"
        not_contains:
          - "semantic_sync_complete"
          - "detached background catch-up"
  - operation: modify
    target: INV-SEMANTIC-COMPLETE-RRF-GATE
    details: "Redefine INV-SEMANTIC-COMPLETE-RRF-GATE around data-derived SQL coverage completeness decoupled from max_inline_refresh (no mutable semantic_sync_complete flag), configurable context.semantic.max_inline_refresh inline refresh (including 0 opt-out), atomic SQLite batch commits under _advisory_db_lock + _immediate_write_transaction, zero detached background worker spawns, and deterministic FTS5 BM25 fallback."
    expect:
      frontmatter:
        rule: "max_inline_refresh"
        test_binding: "tests/test_semantic_index.py::test_partial_semantic_embeddings_fall_back_to_bm25"
  - operation: modify
    target: INV-AGENT-HYBRID-SEMANTIC-FALLBACK
    details: "Update INV-AGENT-HYBRID-SEMANTIC-FALLBACK to reference persisted entities.embed_sha256 and serialized _semantic_sync_lock foreground/inline sync instead of background refresh."
    expect:
      frontmatter:
        rule: "embed_sha256"
        test_binding: "tests/test_semantic_index.py::test_hybrid_semantic_rrf_and_deterministic_fallback"
  - operation: modify
    target: INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES
    details: "Extend INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES to cover context.semantic.max_inline_refresh and EIDOS_SEMANTIC_MAX_INLINE_REFRESH."
    expect:
      frontmatter:
        rule: "max_inline_refresh"
        test_binding: "tests/test_config.py::test_context_memory_hook_plugin_and_portal_config_overrides"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Bump CAP-AST-CODE-GRAPH to 1.25.0 and update INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION, INV-INDEX-SYNC-CLI-CONTROLS, INV-INDEX-STATUS-AST-TELEMETRY, INV-INDEX-GIT-REPLAY-EVAL, and body prose for SCHEMA_VERSION 2.27.0 (entities.embed_sha256), retirement of metadata['semantic_sync_complete'] and detached workers, and max_inline_refresh status telemetry."
    expect:
      frontmatter:
        status: active
        version: "1.25.0"
        technical.invariants.id:
          - "INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION"
          - "INV-INDEX-SYNC-CLI-CONTROLS"
          - "INV-INDEX-STATUS-AST-TELEMETRY"
          - "INV-INDEX-GIT-REPLAY-EVAL"
      body:
        contains:
          - "INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION"
          - "2.27.0"
        not_contains:
          - "semantic_sync_complete"
  - operation: modify
    target: INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION
    details: "Update INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION so SCHEMA_VERSION 2.27.0 migrations preserve compatible spec_embeddings via EMBEDDING_SCHEMA_VERSION with data-derived completeness and zero dependency on retired metadata['semantic_sync_complete']."
    expect:
      frontmatter:
        rule: "data-derived"
        test_binding: "tests/test_semantic_index.py::test_spec_embeddings_preserved_across_schema_migration_and_invalidated_on_embedding_version_bump"
  - operation: modify
    target: INV-INDEX-SYNC-CLI-CONTROLS
    details: "Update INV-INDEX-SYNC-CLI-CONTROLS so foreground 'eidos index sync' and inline semantic refresh serialize cleanly on semantic_sync.lock with zero detached ONNX worker processes."
    expect:
      frontmatter:
        rule: "zero detached ONNX"
        test_binding: "tests/test_dotnet_polyglot_fixes.py::test_parallel_sync_lock_and_cli_no_semantic_json"
  - operation: modify
    target: INV-INDEX-STATUS-AST-TELEMETRY
    details: "Extend INV-INDEX-STATUS-AST-TELEMETRY to include effective max_inline_refresh in read-only semantic index status telemetry."
    expect:
      frontmatter:
        rule: "max_inline_refresh"
        test_binding: "tests/test_graph_index.py::test_index_status_ast_telemetry"
  - operation: modify
    target: INV-INDEX-GIT-REPLAY-EVAL
    details: "Update INV-INDEX-GIT-REPLAY-EVAL wording from zero background ONNX worker spawns to zero inline semantic refreshes over the strictly read-only connection."
    expect:
      frontmatter:
        rule: "zero inline semantic refreshes"
        test_binding: "tests/test_eval_harness.py::test_git_replay_retrieval_eval_metrics_blind_spots_and_fallbacks"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Bump CAP-LIVING-SPEC-ENGINE to 1.35.0 and update Unified SQLite Cache prose from SCHEMA_VERSION 2.26.0 to 2.27.0."
    expect:
      frontmatter:
        status: active
        version: "1.35.0"
      body:
        contains:
          - "2.27.0"
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
    details: "Update docs/guides/cli.md (and docs-user-guides.md) to document context.semantic.max_inline_refresh, EIDOS_SEMANTIC_MAX_INLINE_REFRESH, SCHEMA_VERSION 2.27.0, and data-derived completeness in place of semantic_sync_complete."
    expect:
      frontmatter:
        status: active
        source_path: docs/guides
      body:
        contains:
          - "2.27.0"
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
    details: "Update docs/concepts/architectural-index.md and docs/concepts/how-eidos-works.md (and docs-core-concepts.md) to document SCHEMA_VERSION 2.27.0, persisted entities.embed_sha256, and data-derived completeness without retired semantic_sync_complete."
    expect:
      frontmatter:
        status: active
        source_path: docs/concepts
      body:
        contains:
          - "2.27.0"
tombstone:
  search_tokens:
    - "_spawn_detached_semantic_worker"
    - "_run_detached_semantic_worker"
    - "_maybe_trigger_semantic_catchup_for_query"
    - "_passes_detached_worker_preflight"
    - "_reap_detached_worker_process"
    - "_try_acquire_semantic_worker_lock"
    - "_release_semantic_worker_lock"
    - "_is_windows_handoff_active"
    - "_is_pid_alive"
    - "_is_lockfile_pid_alive"
    - "_get_semantic_worker_log_path"
    - "_clear_semantic_worker_log"
    - "_read_last_semantic_worker_error"
    - "_SEMANTIC_SYNC_COMPLETE_KEY"
    - "_normalize_semantic_sync_complete"
    - "_format_semantic_error_cell"
    - "SEMANTIC_SYNC_COMPLETE_KEY"
    - "SEMANTIC_SYNC_LOG_NAME"
    - "_SUPPRESS_AUTO_SEMANTIC_REFRESH"
    - "_ACTIVE_PROGRESS_CALLBACK"
    - "semantic_sync_complete"
    - "semantic_sync.log"
  allowed_reasons:
    - path: "eidos/architecture/containers/index.md"
      pattern: "(semantic_sync_complete|_spawn_detached_semantic_worker|_run_detached_semantic_worker)"
      reason: "Historical superseded DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION and DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC frontmatter records retained for auditability."
---
# SpecDelta: Simplify Semantic Embedding Sync with Data-Derived Completeness and Configurable Inline Refresh

## Problem Statement
The current semantic embedding synchronization layer (`src/eidos/core/index/semantic/sync.py`, ~940 LOC) suffers from six compounding sources of fragility and complexity:

1. **Fragile detached background worker & cross-platform lock handoff (~350–400 LOC)**: Spawning a detached `subprocess.Popen([sys.executable, "-c", ...])` child from inside read queries requires POSIX `pass_fds` inheritance vs. Windows byte-offset-4096 handoff markers (`handoff <pid> <ts>`, 30s grace window, `ctypes.WinDLL("kernel32")` `OpenProcess` probes), daemon reaper threads, OS `fd 2` `samestat`/`ftruncate`/`dup2(devnull)` log gymnastics, global `_SUPPRESS_AUTO_SEMANTIC_REFRESH`, and a hardcoded `"PYTEST_CURRENT_TEST" in os.environ` production bypass.
2. **Mutable `metadata['semantic_sync_complete']` flag poisoning**: `sync_spec_embeddings` flips `semantic_sync_complete = '0'` before encoding even 1 stale spec—poisoning concurrent readers or Ctrl+C runs even when 99% of vectors are fresh—while unconditionally stamping `'1'` at the end of a long run even if specs changed mid-encoding.
3. **Deferred SQLite write races**: `sync_spec_embeddings` writes batches via bare `with conn:` (`DEFERRED` transactions) without acquiring `_advisory_db_lock` or `BEGIN IMMEDIATE`, risking `SQLITE_BUSY` failures when colliding with concurrent `sync_index` or schema migrations.
4. **Windows `msvcrt.LK_LOCK` 10-second `EDEADLK` timeout**: `_acquire_os_file_lock(..., blocking=True)` calls `msvcrt.LK_LOCK`, which retries only 10 times (~10s) before raising `EDEADLK`, breaking concurrent foreground ONNX syncs that legitimately run 30–200s.
5. **Repeated full-corpus Python hashing**: Because `sync_index` does not persist each spec's embedding input digest in SQLite, `get_semantic_index_status`, `_refresh_stale_embeddings_for_query`, and `sync_spec_embeddings` repeatedly load all `specs_fts.body_text` rows into Python, run `compound_identifier_subtokens`, format every document, and compute SHA-256 across the full corpus.
6. **Hardcoded inline refresh threshold & global callback state**: The query-time inline refresh cap is hardcoded to `10`, and CLI progress reporting mutates module-level `_ACTIVE_PROGRESS_CALLBACK` instead of passing an explicit `progress_cb`.

## Proposed Architectural Decision (`DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC`)
To be recorded in `CNT-EIDOS-INDEX` (`eidos/architecture/containers/index.adoc`), superseding the detached-worker clause of `DEC-INDEX-QUERY-TIME-SEMANTIC-SYNC` and the `metadata['semantic_sync_complete']` preservation clause of `DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION`:

- **Decision**: Remove detached background semantic catch-up workers, cross-platform parent-to-child lock handoff, PID liveness probes, stderr log file truncation, global callback/suppression state, and the mutable `metadata['semantic_sync_complete']` flag. Persist spec-only `embed_sha256` digests on `entities` (`SCHEMA_VERSION` `2.27.0` while keeping `EMBEDDING_SCHEMA_VERSION = "1"` so warm `spec_embeddings` survive migration intact), derive `is_semantic_index_complete(conn, *, model_id: str | None = None)` purely from SQL coverage decoupled from `max_inline_refresh` (`covered == total`, or `missing <= 10` and `covered / total >= 0.85`), expose `context.semantic.max_inline_refresh` (default `10`, minimum `0`, env `EIDOS_SEMANTIC_MAX_INLINE_REFRESH`) in `eidos/eidos.yaml` strictly to bound synchronous query-time inline refresh when `use_semantic=True`, keep `_semantic_sync_lock` solely around ONNX encoding (with Windows `LK_NBLCK` retry loop for true blocking waits), and wrap each short SQLite batch upsert/prune in `_advisory_db_lock` + `_immediate_write_transaction`.
- **Rationale**: Detached background worker spawning from read queries introduced ~400 LOC of fragile OS-specific lock handoff, Windows trampoline PID mismatch, recycled-PID lock poisoning, `WinError 32` log unlink races, and `PYTEST_CURRENT_TEST` production guards; flipping `metadata['semantic_sync_complete'] = '0'` before encoding even 1 edited spec poisoned concurrent readers and Ctrl+C runs; bare deferred SQLite commits risked `SQLITE_BUSY` races against `sync_index`; and full-corpus Python SHA-256 hashing repeated work on every status/query/sync call. Persisting `embed_sha256` during structural sync and decoupling data-derived completeness from `max_inline_refresh` makes semantic synchronization deterministic, fast (`<0.1 ms` staleness check), and consistent across `index search`, `index status`, `index eval`, and `memory audit`.
- **Rejected Alternatives**:
  * *Retain detached background workers with child-self-locking `python -m` worker and atomic error sidecar file*: Still spawns detached processes from read queries, requires process-lifecycle/reaper handling and background error reporting across CLI/doctor, and adds operational complexity when configurable inline refresh plus explicit `eidos index sync` / `eidos index semantic sync` already covers both daily edits and large pulls deterministically.
  * *Couple `is_semantic_index_complete` `max_missing_gap` to `context.semantic.max_inline_refresh`*: Setting `max_inline_refresh: 0` would disable Hybrid RRF across an entire 100-spec repository the moment 1 new spec is added and would cause `index search`/`status` to diverge from `eval_harness.py` and `memory/overlaps.py`.
  * *Keep `metadata['semantic_sync_complete']` as a global `0`/`1` flag alongside SQL coverage checks*: A global mutable flag is easily poisoned by Ctrl+C or concurrent 1-spec updates and can falsely mark stale snapshots complete if specs are edited mid-sync, whereas SQL coverage against persisted `entities.embed_sha256` is always truthful.

## Proposed Specification Changes

### 1. Configurable Inline Refresh Cap (`CMP-REPO-CONFIG`, `CTR-EIDOS-CLI`)
- Add `context.semantic.max_inline_refresh` (`type: integer`, `minimum: 0`, `default: 10`) to `assets/schemas/config/eidos-config.v1.schema.yaml`, `SemanticConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`, and `EIDOS_SEMANTIC_MAX_INLINE_REFRESH` env-var resolution in `src/eidos/core/workspace/config.py`.
- Setting `max_inline_refresh: 0` cleanly disables query-time inline embedding refresh while preserving Hybrid RRF over already-synced embeddings (including when up to 10 specs are missing at `>= 85%` coverage) and explicit `eidos index sync` / `eidos index semantic sync`.
- Bump `CTR-EIDOS-CLI` to `4.1.0` (`SCHEMA_VERSION` `2.27.0` and `context.semantic.max_inline_refresh` / `EIDOS_SEMANTIC_MAX_INLINE_REFRESH` documentation; zero Typer CLI flags, commands, or help strings change).

### 2. Persisted `entities.embed_sha256`, Windows Blocking Lock Hardening & `SCHEMA_VERSION` `2.27.0` (`CMP-GRAPH-STORAGE`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CNT-EIDOS-INDEX`)
- Bump `SCHEMA_VERSION` from `"2.26.0"` to `"2.27.0"` in `src/eidos/core/index/graph/storage.py` while keeping `EMBEDDING_SCHEMA_VERSION = "1"` unchanged (`DEC-SEMANTIC-EMBEDDING-SCHEMA-BUMP-CONTRACT`, `DEC-INDEX-PRESERVE-EMBEDDINGS-ON-SCHEMA-MIGRATION`) so existing warm `spec_embeddings` rows survive upgrade intact with zero re-embedding.
- Add `embed_sha256 TEXT NOT NULL DEFAULT ''` to `entities` in `_CACHE_SCHEMA_STATEMENTS` (preserving the 19-table schema).
- Harden `_acquire_os_file_lock(..., blocking=True)` on Windows in `src/eidos/core/index/graph/storage.py` to retry `msvcrt.LK_NBLCK` with a short sleep instead of failing after CRT's 10-second `LK_LOCK` `EDEADLK` cap.
- Remove `_SEMANTIC_SYNC_COMPLETE_KEY` and `_normalize_semantic_sync_complete` from `src/eidos/core/index/graph/storage.py`.
- In `src/eidos/core/index/sync/write_phases.py`, compute `entities.embed_sha256` using a single shared helper (shared with `semantic/sync.py`) that computes `spec_symbols = compound_identifier_subtokens(f"{title} {jtbd_or_rule} {body_text}").strip()` identically for both regular specs (moving `_build_spec_fts_fields` and embeddability checks ahead of `INSERT INTO entities`) and child `invariant` rows (using `entities.title = rule_str`, `jtbd_or_rule = rule_str`, `body_text = str(parent_title or "")`), storing `''` for non-embeddable `delta/mutation`, `product/exploration`, archived deltas, and inactive/archived `agent/memory`.
- In `src/eidos/core/index/graph/graph_index.py`, remove `last_sync_error` / `last_sync_error_log` from `get_index_status()` `semantic_summary`, forward `"max_inline_refresh": sem_full["max_inline_refresh"]`, accept optional `progress_cb` on `setup_semantic` and `sync_semantic`, and update `CMP-GRAPH-STORAGE` `== Public Surface`.

### 3. Data-Derived Completeness, Atomic Batch Commits & Removal of Detached Workers (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-FTS-QUERY-ENGINE`, `CMP-RETRIEVAL-EVAL-HARNESS`)
- **Delete detached background worker & handoff machinery** from `src/eidos/core/index/semantic/sync.py` and `src/eidos/core/index/semantic/__init__.py`: remove `_spawn_detached_semantic_worker`, `_run_detached_semantic_worker`, `_maybe_trigger_semantic_catchup_for_query`, `_passes_detached_worker_preflight`, `_reap_detached_worker_process`, `_try_acquire_semantic_worker_lock`, `_release_semantic_worker_lock`, `_is_windows_handoff_active`, `_is_pid_alive`, `_is_lockfile_pid_alive`, `_get_semantic_worker_log_path`, `_clear_semantic_worker_log`, `_read_last_semantic_worker_error`, `SEMANTIC_SYNC_COMPLETE_KEY`, `SEMANTIC_SYNC_LOG_NAME`, `_SUPPRESS_AUTO_SEMANTIC_REFRESH`, and `_ACTIVE_PROGRESS_CALLBACK`.
- **Pure OS advisory lock for active foreground/inline encoders**: keep `_semantic_sync_lock(eidos_dir)` and `_is_semantic_sync_locked_by_other(eidos_dir)` strictly on OS advisory locks (`fcntl.flock` on POSIX, `msvcrt.locking` at byte offset `4096` on Windows) with zero PID-liveness fallback or handoff files.
- **Data-derived `is_semantic_index_complete(conn, *, model_id: str | None = None) -> bool` (decoupled from `max_inline_refresh`)**: compute `total_embeddable` and `covered_count` (embeddable `specs_fts` entities with a row in `spec_embeddings`, optionally filtered by `model_id` only when explicitly passed so custom `model_id` callers/fixtures and `model_id`-stale status checks stay consistent) in a single SQL query; return `True` iff `total_embeddable > 0` and `covered_count > 0` and (`missing == 0` or (`missing <= _SEMANTIC_MAX_MISSING_GAP` (10) and `covered_count / total_embeddable >= _SEMANTIC_MIN_COMPLETE_RATIO` (0.85))).
- **O(1) SQL staleness checks**: read `(total, covered, fresh, stale_or_missing)` directly via `entities.embed_sha256` joined against `spec_embeddings` (`content_sha256` and `model_id == HARRIER_MODEL_ID`), with a targeted fallback computing the shared digest helper only for embeddable rows whose `embed_sha256 == ''` (preserving compatibility with hand-inserted raw SQL test fixtures).
- **Atomic SQLite batch commits (strictly acyclic lock order)**: hold `_semantic_sync_lock` around ONNX encoding (never holding `index.db.lock` during CPU inference), and wrap each short SQLite batch upsert and final orphan-prune `DELETE` inside `_advisory_db_lock(_resolve_conn_db_path(conn))` + `_immediate_write_transaction(conn)` (`_semantic_sync_lock -> _advisory_db_lock`, never reversed; safe for `:memory:` and nested transactions via `SAVEPOINT`).
- **Single query-time boundary (`CMP-FTS-QUERY-ENGINE`)**: in `execute_fts_query`, when `use_semantic=True`, `query_embedding is None`, `eidos_dir is not None`, and `spec_embeddings` is non-empty, resolve `max_inline_refresh` from `eidos/eidos.yaml` (`0` skips inline refresh; CLI callers already resolve `use_semantic` from `context.semantic.enabled`, so explicit `use_semantic=True` overrides `enabled: false` while still honoring `max_inline_refresh`), synchronously refresh `1..max_inline_refresh` stale/missing specs inline (skipping on `PRAGMA query_only = ON` or contended `semantic_sync.lock`), and then gate Hybrid RRF on data-derived `is_semantic_index_complete(conn)`. When coverage is incomplete, fall back 100% deterministically to FTS5 BM25 (`POL-ZERO-AI-CALL-DEPENDENCY`).
- **Explicit `progress_cb`**: thread `progress_cb: Callable[[dict[str, Any]], None] | None = None` directly through `setup_semantic_model`, `sync_spec_embeddings`, `ArchitecturalIndex.setup_semantic`, and `ArchitecturalIndex.sync_semantic`, and update `CMP-SEMANTIC-EMBEDDING-ENGINE` `== Public Surface`.

### 4. Status, CLI, Doctor, Docs & Invariant Cleanup (`CMP-CLI-INDEX-COMMANDS`, `CMP-CLI-DOCTOR-COMMANDS`, `CMP-DOCS-USER-GUIDES`, `CMP-DOCS-CORE-CONCEPTS`, `CAP-AGENT-ADAPTER`, `CAP-AST-CODE-GRAPH`, `CAP-LIVING-SPEC-ENGINE`)
- Expose `max_inline_refresh` and remove `last_sync_error` / `last_sync_error_log` from `get_semantic_index_status` and `ArchitecturalIndex.get_index_status()`.
- Update `eidos index status`, `eidos index semantic status`, and `eidos doctor` (`_check_semantic_index`) to drop `_format_semantic_error_cell` / `worker_error` / `semantic_sync.log` handling and display config-aware stale hints (`stale <= max_inline_refresh` vs. `> max_inline_refresh` or `0`).
- Update `docs/guides/cli.md`, `docs/concepts/architectural-index.md`, and `docs/concepts/how-eidos-works.md` alongside `CAP-AGENT-ADAPTER` (`3.2.0`), `CAP-AST-CODE-GRAPH` (`1.25.0`), `CAP-LIVING-SPEC-ENGINE` (`1.35.0`), and the seven modified invariants (`INV-SEMANTIC-COMPLETE-RRF-GATE`, `INV-AGENT-HYBRID-SEMANTIC-FALLBACK`, `INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES`, `INV-INDEX-EMBEDDINGS-SCHEMA-PRESERVATION`, `INV-INDEX-SYNC-CLI-CONTROLS`, `INV-INDEX-STATUS-AST-TELEMETRY`, `INV-INDEX-GIT-REPLAY-EVAL`).

## Implementation Plan

1. **Config Schema & Precedence (`CMP-REPO-CONFIG`, `CNT-EIDOS-CORE` covered via child `CMP-REPO-CONFIG`)**:
   * Add `context.semantic.max_inline_refresh` (`type: integer`, `minimum: 0`, `default: 10`) to `assets/schemas/config/eidos-config.v1.schema.yaml`.
   * Update `src/eidos/core/workspace/config.py` (`SemanticConfig`, `_ALL_LEAF_KEYS`, `STARTER_CONFIG_YAML`, `CONFIG_ENV_VARS`, `_apply_env_overrides`, `_build_config_from_dict`) to parse and validate `context.semantic.max_inline_refresh` and `EIDOS_SEMANTIC_MAX_INLINE_REFRESH` with fail-closed non-negative integer checks.
2. **Schema, Blocking Lock & Structural Sync Digest (`CMP-GRAPH-STORAGE`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CNT-EIDOS-INDEX`)**:
   * Update `src/eidos/core/index/graph/storage.py`: bump `SCHEMA_VERSION` to `"2.27.0"` (keeping `EMBEDDING_SCHEMA_VERSION = "1"`), add `embed_sha256 TEXT NOT NULL DEFAULT ''` to `entities`, remove `_SEMANTIC_SYNC_COMPLETE_KEY` / `_normalize_semantic_sync_complete`, and make Windows `_acquire_os_file_lock(..., blocking=True)` retry `msvcrt.LK_NBLCK` cleanly without hitting CRT's 10s `EDEADLK` cap.
   * Update `src/eidos/core/index/sync/write_phases.py` to compute and persist `entities.embed_sha256` via a shared spec-symbols-aware digest helper for active embeddable entities (evaluating `_build_spec_fts_fields` before `INSERT INTO entities`) and child invariants (`entities.title = rule_str`, `body_text = str(parent_title or "")`), storing `''` for non-embeddable types/archived memories.
   * Update `src/eidos/core/index/graph/graph_index.py` to remove `last_sync_error` / `last_sync_error_log` from `get_index_status()` `semantic_summary`, forward `max_inline_refresh`, and accept optional `progress_cb` on `setup_semantic` and `sync_semantic`.
3. **Semantic Engine & Query Boundary (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-FTS-QUERY-ENGINE`, `CMP-RETRIEVAL-EVAL-HARNESS` prose-only)**:
   * Simplify `src/eidos/core/index/semantic/sync.py`, `src/eidos/core/index/semantic/__init__.py`, and `src/eidos/core/index/semantic/model.py`: share the spec-symbols-aware digest helper with `write_phases.py`; remove all detached worker, lock-handoff, PID-probe, log-truncation, `semantic_sync_complete`, and global callback/suppression code; implement SQL-backed staleness (with empty-hash fallback) & decoupled data-derived `is_semantic_index_complete(conn, *, model_id: str | None = None)`; wrap SQLite batch upserts and orphan prunes in `_advisory_db_lock` + `_immediate_write_transaction`; wire `context.semantic.max_inline_refresh` into `_refresh_stale_embeddings_for_query` and `get_semantic_index_status`; pass explicit `progress_cb`.
   * Simplify `src/eidos/core/index/graph/fts_query.py`: remove `_maybe_trigger_semantic_catchup_for_query`, run bounded inline refresh (honoring `max_inline_refresh`) before `is_semantic_index_complete(conn)` gating, and preserve read-only `PRAGMA query_only = ON` safety (`INV-INDEX-GIT-REPLAY-EVAL`).
4. **CLI & Doctor Surfacing (`CMP-CLI-INDEX-COMMANDS`, `CMP-CLI-DOCTOR-COMMANDS`, `CTR-EIDOS-CLI`, `CNT-EIDOS-CLI` covered via child components)**:
   * Update `src/eidos/cli/index_commands.py` to remove `_format_semantic_error_cell` / `last_sync_error`, pass explicit `progress_cb` from `_semantic_cli_progress`, and display config-aware `max_inline_refresh` hints in `eidos index status`.
   * Update `src/eidos/cli/doctor_commands.py` to remove `worker_error` / `last_sync_error` / `semantic_sync.log` checks from `_check_semantic_index` and surface config-aware `max_inline_refresh` hints.
   * Verify zero Typer CLI tree drift (`tests/fixtures/cli_command_tree.json` unchanged per `MEM-REGENERATE-CLI-COMMAND-TREE-JSON-082B`).
5. **Documentation, Living Specifications, Team Memory & Tests (`CMP-DOCS-USER-GUIDES`, `CMP-DOCS-CORE-CONCEPTS`, `CNT-EIDOS-DOCS` covered via child components, `POL-STATEMENT-TEST-COVERAGE`, `POL-INVARIANT-TEST-ENFORCEMENT`, `POL-ZERO-AI-CALL-DEPENDENCY`)**:
   * Update `docs/guides/cli.md`, `docs/concepts/architectural-index.md`, and `docs/concepts/how-eidos-works.md` to document `context.semantic.max_inline_refresh`, `EIDOS_SEMANTIC_MAX_INLINE_REFRESH`, `SCHEMA_VERSION` `2.27.0`, persisted `entities.embed_sha256`, and data-derived completeness (removing retired `semantic_sync_complete` references).
   * Co-evolve all 15 living specs declared in `mutations:` (`CNT-EIDOS-INDEX`, `CMP-GRAPH-STORAGE`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-FTS-QUERY-ENGINE`, `CMP-RETRIEVAL-EVAL-HARNESS`, `CMP-REPO-CONFIG`, `CMP-CLI-INDEX-COMMANDS`, `CMP-CLI-DOCTOR-COMMANDS`, `CTR-EIDOS-CLI`, `CAP-AGENT-ADAPTER`, `CAP-AST-CODE-GRAPH`, `CAP-LIVING-SPEC-ENGINE`, `CMP-DOCS-USER-GUIDES`, `CMP-DOCS-CORE-CONCEPTS`).
   * Reconcile `eidos/memory/mem-guard-windows-locks-pids-uv-6b77.adoc` via `eidos memory update` to remove obsolete detached-worker handoff / `_is_pid_alive` / `fd 2` log-unlink clauses while preserving Python 3.15 `importorskip` coverage and Windows offset-4096 `msvcrt.locking` guidance.
   * Update and expand tests across all affected suites—`tests/test_semantic_index.py`, `tests/test_config.py` (including `len(env_vars) == 12` and detached-worker mock cleanup), `tests/test_graph_index.py`, `tests/test_dotnet_polyglot_fixes.py`, `tests/test_cochange.py`, `tests/test_bug_hunt_v42_index_context.py`, `tests/test_bug_hunt_wave3_index_context.py` (explicit column lists on 6 `INSERT INTO entities` statements), `tests/test_pipeline_facade_parity.py`, `tests/test_memory.py`, `tests/test_eval_harness.py`, `tests/test_portal.py`, `tests/test_symbol_references.py`, `tests/test_five_scope_audit_regressions.py`, `tests/test_diff_review_9f7959f_regressions.py`, and `tests/test_validator.py` (accepting optional `progress_cb` in CLI mocks)—verifying byte-for-byte `entities.embed_sha256` hash parity across regular specs and child invariants, decoupled data-derived completeness (including `max_inline_refresh: 0` with 1 new spec and Ctrl+C / 1-spec edit resilience), `EIDOS_SEMANTIC_MAX_INLINE_REFRESH`, atomic `_advisory_db_lock` + `BEGIN IMMEDIATE` batch commits, `2.26.0 -> 2.27.0` `spec_embeddings` preservation, and `>90.0%` per-file statement coverage (`INV-POL-STATEMENT-TEST-COVERAGE`, keeping stdlib assertions outside `pytest.importorskip()` blocks).
   * Run pytest + coverage gate, `eidos delta verify DLT-2026-230 --json`, `eidos delta apply DLT-2026-230`, `eidos delta audit DLT-2026-230 --strict --json`, `eidos drift --uncommitted --json`, and Stage 2 adversarial diff review.
