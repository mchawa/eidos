---
type: delta/mutation
id: DLT-2026-244-SUPPORT-REMOTE-E18E
title: "Support Remote Index Snapshot Pull, Model-Dir Override, and Remote Harrier Embeddings"
status: applied
intent:
  kind: feature
  motivation: "Enable developer laptops and autonomous worker sandboxes to warm-start eidos/.cache/index.db from immutable, SHA-256-verified remote index snapshots (manual `eidos index pull` plus fail-open cold auto-seeding), preserve warm Public Surface caches across fresh-clone mtimes via content sha256, run a persistent stdio `eidos index embed-worker --model-dir <PATH>` helper for centralized embedding servers, and call an optional user-configured remote `/v1/embed` endpoint with deterministic fallback to local indexing and FTS5 BM25."
mutations:
  - operation: modify
    target: POL-ZERO-AI-CALL-DEPENDENCY
    details: "Clarify Rule 2 to permit optional, user-configured self-hosted deterministic Harrier ONNX embedding and read-only index snapshot endpoints (with 100% deterministic fallback to local indexing and FTS5 BM25) while keeping generative/third-party LLM and AI APIs strictly prohibited."
    expect:
      body:
        contains:
          - "self-hosted"
          - "snapshot"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Add optional context.index (remote_url, repo_id, auto_seed; env EIDOS_INDEX_REMOTE_URL/EIDOS_FACTORY_URL, EIDOS_INDEX_REPO_ID/EIDOS_FACTORY_REPO_ID, EIDOS_INDEX_AUTO_SEED) and context.semantic.{remote_embed_url, remote_embed_docs} (env EIDOS_SEMANTIC_REMOTE_EMBED_URL, EIDOS_SEMANTIC_REMOTE_EMBED_DOCS) to assets/schemas/config/eidos-config.v1.schema.yaml, config_models.py, and config_validation.py (enforcing HTTP/HTTPS-only non-credential URLs and never persisting auth tokens in eidos.yaml)."
    expect:
      body:
        contains:
          - "IndexRemoteConfig"
          - "remote_url"
          - "remote_embed_url"
          - "remote_embed_docs"
  - operation: modify
    target: CNT-EIDOS-INDEX
    details: "Register CMP-REMOTE-INDEX-CLIENT (remote.py), bump SCHEMA_VERSION to 2.28.0 (adding sha256 to public_surface_cache while keeping EMBEDDING_SCHEMA_VERSION='1'), and record DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED (with rejected_alternatives)."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED"
      body:
        contains:
          - "CMP-REMOTE-INDEX-CLIENT"
          - "2.28.0"
          - "remote_embed_url"
  - operation: add
    target: CMP-REMOTE-INDEX-CLIENT
    details: "Add stdlib-only remote snapshot pull and auto-seed client component at src/eidos/core/index/remote.py negotiating zstd (Python >=3.14) or gzip, resolving integer repo_id via explicit config or GET /v1/repos origin-slug match, verifying wire and uncompressed SHA-256 digests + bounded decompression + SQLite/schema compatibility, atomically swapping index.db under index.db.lock, and failing open on offline/network/auth errors."
    expect:
      frontmatter:
        container: "CNT-EIDOS-INDEX"
        source_path: "src/eidos/core/index/remote.py"
      body:
        contains:
          - "pull_remote_index_snapshot"
          - "maybe_auto_seed_remote_snapshot"
          - "resolve_remote_repo_id"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Bump SCHEMA_VERSION to 2.28.0 (keeping EMBEDDING_SCHEMA_VERSION='1'), add sha256 column to public_surface_cache in storage.py (updating load_public_surface_cache/save_public_surface_cache), invoke fail-open maybe_auto_seed_remote_snapshot on cold start in ArchitecturalIndex._ensure_synced, and thread optional model_dir through setup_semantic, sync_semantic, and get_semantic_status."
    expect:
      body:
        contains:
          - "2.28.0"
          - "sha256"
          - "model_dir"
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    details: "Update PublicSurfaceValidator in src/eidos/core/spec/surface_validator.py to fall back from (file_path, mtime_ns, st_size) to (suffix, st_size, sha256) in public_surface_cache so fresh clones seeded from remote snapshots reuse cached AST summaries without re-parsing unchanged files."
    expect:
      body:
        contains:
          - "sha256"
          - "public_surface_cache"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Add src/eidos/core/index/semantic/remote.py (stdlib HTTP client calling POST /v1/embed with Bearer token, is_query=true|false, base64 float32 validation, and deterministic None/BM25 fallback) and src/eidos/core/index/semantic/worker.py (persistent stdio JSON-lines run_embed_worker_stdio loop), support explicit model_dir / EIDOS_SEMANTIC_MODEL_DIR override in resolve_semantic_model_dir / get_semantic_engine / setup_semantic_model / sync_spec_embeddings / get_semantic_index_status, and wire remote query/doc embedding fallback into encode_semantic_query and sync_spec_embeddings."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/semantic/__init__.py"
          - "src/eidos/core/index/semantic/model.py"
          - "src/eidos/core/index/semantic/sync.py"
          - "src/eidos/core/index/semantic/remote.py"
          - "src/eidos/core/index/semantic/worker.py"
      body:
        contains:
          - "EIDOS_SEMANTIC_MODEL_DIR"
          - "encode_texts_remote"
          - "run_embed_worker_stdio"
  - operation: modify
    target: CMP-MEMORY-ENGINE
    details: "Update _scan_precomputed_semantic_overlaps in src/eidos/core/lifecycle/memory/overlaps.py to encode queries via encode_semantic_query (automatically honoring remote /v1/embed) and support pure-Python cosine fallback when numpy is not installed."
    expect:
      body:
        contains:
          - "encode_semantic_query"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Add `eidos index pull` (index_pull_cmd) and `eidos index embed-worker` (index_embed_worker_cmd) commands and add `--model-dir` option to `eidos index semantic` in src/eidos/cli/index_commands.py."
    expect:
      body:
        contains:
          - "index_pull_cmd"
          - "index_embed_worker_cmd"
          - "--model-dir"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.2.0 documenting `eidos index pull`, `eidos index embed-worker`, and `eidos index semantic --model-dir`."
    expect:
      frontmatter:
        version: "4.2.0"
      body:
        contains:
          - "eidos index pull"
          - "eidos index embed-worker"
          - "--model-dir"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER to 3.3.0 registering CMP-REMOTE-INDEX-CLIENT and binding INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED and INV-REMOTE-EMBED-CLIENT-AND-WORKER."
    expect:
      frontmatter:
        version: "3.3.0"
        technical.components:
          - "CMP-REMOTE-INDEX-CLIENT"
        technical.invariants.id:
          - "INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED"
          - "INV-REMOTE-EMBED-CLIENT-AND-WORKER"
  - operation: add
    target: INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED
    details: "Bind remote snapshot pull/auto-seed verification (zstd/gzip, wire + uncompressed SHA-256, schema check, atomic flock swap, fail-open offline fallback, and public_surface_cache sha256 warm-start)."
    expect:
      frontmatter:
        rule: "SHA-256"
        test_binding: "tests/test_remote_index.py::test_remote_snapshot_pull_auto_seed_and_surface_sha256_warm_start"
  - operation: add
    target: INV-REMOTE-EMBED-CLIENT-AND-WORKER
    details: "Bind --model-dir / EIDOS_SEMANTIC_MODEL_DIR override, stdio embed-worker JSON-lines protocol, remote POST /v1/embed query & bounded inline doc embedding with deterministic BM25 fallback, and memory overlap remote support."
    expect:
      frontmatter:
        rule: "embed-worker"
        test_binding: "tests/test_remote_index.py::test_remote_embed_client_model_dir_and_stdio_worker"
vcs:
  branch: feat/remote-index-snapshots-and-embed
  base_commit: ab792ba0ad3d33af9c5107ebc699129ff1f9a371
---
# SpecDelta: Support Remote Index Snapshot Pull, Model-Dir Override, and Remote Harrier Embeddings

## Problem Statement
Every fresh developer checkout and autonomous worker sandbox must cold-build `eidos/.cache/index.db` and, for semantic search, install `eidos-ai[semantic]` plus ~716 MB of Harrier ONNX weights locally. When an external self-hosted index server (such as `eidos-factory` `index-service`) pre-builds immutable snapshots and hosts a warm Harrier ONNX embedding endpoint, `eidos` needs:
1. Optional remote index/embed configuration (`eidos/eidos.yaml` + env vars, never persisting auth tokens in YAML).
2. Read-only `eidos index pull` plus fail-open cold auto-seeding with wire + uncompressed SHA-256 verification and `public_surface_cache` content-hash warm-start across fresh clone timestamps.
3. Explicit `--model-dir` / `EIDOS_SEMANTIC_MODEL_DIR` override and a persistent stdio `eidos index embed-worker` helper so centralized index servers can share one warm Harrier ONNX model across repositories without importing ML packages into server `uv.lock` manifests.
4. Optional remote `POST /v1/embed` encoding for queries, bounded inline doc refreshes, and memory overlap checks with 100% deterministic fallback to FTS5 BM25 when unreachable or returning `503`.

## Non-Goals
- No third-party or generative LLM API calls (`POL-ZERO-AI-CALL-DEPENDENCY` remains blocking).
- No snapshot upload/writeback from CLI clients to remote servers.
- No new runtime HTTP dependencies (`urllib.request` stdlib only, matching `DEC-CLI-DOCTOR-UPDATE-CHECK`).
- No breaking change to `EMBEDDING_SCHEMA_VERSION` (`"1"` preserved so existing `spec_embeddings` survive `SCHEMA_VERSION` `2.28.0` migration).

## Proposed Specification Changes
- Update `POL-ZERO-AI-CALL-DEPENDENCY` Rule 2 to allow optional user-configured self-hosted deterministic Harrier ONNX embedding and read-only snapshot servers with deterministic local/BM25 fallback.
- Extend `CMP-REPO-CONFIG` (`eidos-config.v1.schema.yaml`, `config_models.py`, `config_validation.py`) with `context.index.{remote_url, repo_id, auto_seed}` and `context.semantic.{remote_embed_url, remote_embed_docs}`.
- Add `CMP-REMOTE-INDEX-CLIENT` (`src/eidos/core/index/remote.py`) under `CNT-EIDOS-INDEX` and record `DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED`.
- Bump `SCHEMA_VERSION` to `2.28.0` in `CMP-GRAPH-STORAGE` (`storage.py`) adding `sha256` to `public_surface_cache`, wire content-hash warm-start in `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR` (`surface_validator.py`), and invoke fail-open cold auto-seed in `ArchitecturalIndex._ensure_synced`.
- Extend `CMP-SEMANTIC-EMBEDDING-ENGINE` with `semantic/remote.py`, `semantic/worker.py`, and `--model-dir` / `EIDOS_SEMANTIC_MODEL_DIR` override; update `CMP-MEMORY-ENGINE` (`overlaps.py`) to use `encode_semantic_query` with stdlib cosine fallback.
- Add `eidos index pull`, `eidos index embed-worker`, and `eidos index semantic --model-dir` in `CMP-CLI-INDEX-COMMANDS` / `CTR-EIDOS-CLI` (`4.2.0`), update `docs/guides/cli.md` and `tests/fixtures/cli_command_tree.json`, and bind two new invariants on `CAP-AGENT-ADAPTER` (`3.3.0`).

## Implementation Plan
1. **Config & Policy (`CMP-REPO-CONFIG`, `POL-ZERO-AI-CALL-DEPENDENCY`)**: Extend `assets/schemas/config/eidos-config.v1.schema.yaml`, `src/eidos/core/workspace/config_models.py`, and `src/eidos/core/workspace/config_validation.py` (`IndexRemoteConfig` + `SemanticConfig` remote fields + env mappings, strictly rejecting credentials in URLs and never reading tokens from YAML). Update `eidos/policies/zero-ai-call-dependency.md`.
2. **Storage & Public Surface Content-Hash Warm-Start (`CMP-GRAPH-STORAGE`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`)**: Bump `SCHEMA_VERSION = "2.28.0"` in `src/eidos/core/index/graph/storage.py` (preserving `EMBEDDING_SCHEMA_VERSION = "1"`), add `sha256 TEXT NOT NULL DEFAULT ''` to `public_surface_cache`, update `load_public_surface_cache` / `save_public_surface_cache`, and update `src/eidos/core/spec/surface_validator.py` to fall back to `(suffix, st_size, sha256)`.
3. **Remote Snapshot Client (`CMP-REMOTE-INDEX-CLIENT`, `CMP-GRAPH-STORAGE`)**: Implement `src/eidos/core/index/remote.py` (`resolve_remote_repo_id`, `pull_remote_index_snapshot`, `maybe_auto_seed_remote_snapshot`) using stdlib `urllib.request`, `gzip`, Python 3.14+ `compression.zstd`, bounded decompression, wire + uncompressed SHA-256 checks, SQLite/schema verification, and atomic `_advisory_db_lock` swap. Wire cold auto-seed in `src/eidos/core/index/graph/graph_index.py`.
4. **Model-Dir Override, Remote Embed Client & Stdio Worker (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-MEMORY-ENGINE`)**: Add `model_dir` / `EIDOS_SEMANTIC_MODEL_DIR` support across `src/eidos/core/index/semantic/{model,sync,__init__}.py`, implement `src/eidos/core/index/semantic/remote.py` and `src/eidos/core/index/semantic/worker.py`, wire remote query and bounded doc embedding with BM25 fallback, and update `src/eidos/core/lifecycle/memory/overlaps.py` (body-only fallback + `encode_semantic_query`).
5. **CLI, Contract, Docs & Tests (`CMP-CLI-INDEX-COMMANDS`, `CTR-EIDOS-CLI`, `CAP-AGENT-ADAPTER`)**: Add `eidos index pull`, `eidos index embed-worker`, and `eidos index semantic --model-dir` in `src/eidos/cli/index_commands.py`; update `eidos/architecture/contracts/cli.md` (`4.2.0`), `docs/guides/cli.md`, `tests/fixtures/cli_command_tree.json`, and living specs; add `tests/test_remote_index.py` ensuring strictly `>90.0%` statement coverage on every Python module (`POL-STATEMENT-TEST-COVERAGE`), run `eidos delta verify`, fresh adversarial diff audit, `eidos delta apply`, and final `eidos drift --uncommitted --json`.
