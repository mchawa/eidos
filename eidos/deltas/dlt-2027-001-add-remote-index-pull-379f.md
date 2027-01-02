---
type: delta/mutation
id: DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F
title: "Add Remote Index Pull, Remote Semantic Embedding, Config Extensions, and Portal Sandbox Compatibility"
status: applied
intent:
  kind: feature
  motivation: "Enable thin developer workstations and zero-weight index builders to configure remote index/embedding endpoints in eidos/eidos.yaml, embed spec documents and queries via self-hosted POST /v1/embed, pull verified prebuilt SQLite index snapshots via eidos index pull, and host static Living Web Portal bundles cleanly inside opaque null-origin CSP sandboxed iframes with option-safe chunk filenames."
mutations:
  - operation: add
    target: CMP-REMOTE-SNAPSHOT-PULL
    details: "Introduce RemoteSnapshotPull component owning src/eidos/core/index/remote_pull.py under CNT-EIDOS-INDEX with DEC-INDEX-REMOTE-SNAPSHOT-PULL."
    expect:
      frontmatter:
        container: "CNT-EIDOS-INDEX"
        status: "active"
        source_path: "src/eidos/core/index/remote_pull.py"
        decisions.id:
          - "DEC-INDEX-REMOTE-SNAPSHOT-PULL"
      body:
        contains:
          - "pull_remote_index"
          - "select_closest_snapshot"
  - operation: modify
    target: CNT-EIDOS-INDEX
    details: "Register CMP-REMOTE-SNAPSHOT-PULL (remote_pull.py) as the 11th disjoint component and add semantic/remote.py under CMP-SEMANTIC-EMBEDDING-ENGINE."
    expect:
      body:
        contains:
          - "CMP-REMOTE-SNAPSHOT-PULL"
          - "semantic/remote.py"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Add src/eidos/core/index/semantic/remote.py to source_path, record DEC-SEMANTIC-REMOTE-HTTP-EMBEDDING-CONTRACT, and expose remote POST /v1/embed symbols in Public Surface."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/core/index/semantic/remote.py"
        decisions.id:
          - "DEC-SEMANTIC-REMOTE-HTTP-EMBEDDING-CONTRACT"
      body:
        contains:
          - "encode_remote_texts"
          - "encode_remote_query"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Extend RepoConfig for context.index (ContextIndexConfig, INDEX_ENCODINGS, DEFAULT_INDEX_TOKEN_ENV), context.semantic.remote_embed_url/remote_embed_docs, strict token_env validation, and 4 new EIDOS_* env vars."
    expect:
      body:
        contains:
          - "ContextIndexConfig"
          - "EIDOS_INDEX_REMOTE_URL"
          - "EIDOS_SEMANTIC_REMOTE_EMBED_URL"
  - operation: modify
    target: CNT-EIDOS-CORE
    details: "Document context.index and extended context.semantic schema properties inside assets/schemas/config/eidos-config.v1.schema.yaml."
    expect:
      body:
        contains:
          - "context.index"
          - "remote_embed_url"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Expose index_pull_cmd (eidos index pull) and pull_remote_index on index_commands.py (< 650 LOC) and update INV-CLI-INDEX-COMMAND-DECOMPOSITION to 12 subcommands."
    expect:
      frontmatter:
        invariants.id:
          - "INV-CLI-INDEX-COMMAND-DECOMPOSITION"
      body:
        contains:
          - "index_pull_cmd"
          - "pull_remote_index"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.5.0 adding eidos index pull options and remote HTTP embedding support in eidos index semantic."
    expect:
      frontmatter:
        version: "4.5.0"
      body:
        contains:
          - "pull [--url <url>]"
          - "remote_embed_url"
  - operation: modify
    target: CMP-PORTAL-BUILDER
    details: "Document option-safe alphanumeric-leading _spec_chunk_filename hyphen stripping in builder.py."
    expect:
      body:
        contains:
          - "INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY"
          - "option-safe"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Document opaque null-origin CSP sandbox safeReplaceHash handling in App.tsx compiled into assets/portal/bundle.html.gz."
    expect:
      body:
        contains:
          - "INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY"
          - "safeReplaceHash"
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
    details: "Bump CAP-LIVING-SPEC-ENGINE to 1.37.0 and update INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE for context.index and remote_embed_* config keys."
    expect:
      frontmatter:
        version: "1.37.0"
        technical.invariants.id:
          - "INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE"
      body:
        contains:
          - "INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER to 3.4.0 and add INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT."
    expect:
      frontmatter:
        version: "3.4.0"
        technical.invariants.id:
          - "INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT"
      body:
        contains:
          - "INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT"
  - operation: modify
    target: CAP-AST-CODE-GRAPH
    details: "Bump CAP-AST-CODE-GRAPH to 1.29.0, register CMP-REMOTE-SNAPSHOT-PULL, and add INV-INDEX-REMOTE-SNAPSHOT-PULL."
    expect:
      frontmatter:
        version: "1.29.0"
        technical.components:
          - "CMP-REMOTE-SNAPSHOT-PULL"
        technical.invariants.id:
          - "INV-INDEX-REMOTE-SNAPSHOT-PULL"
      body:
        contains:
          - "INV-INDEX-REMOTE-SNAPSHOT-PULL"
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
    details: "Bump CAP-LIVING-WEB-PORTAL to 1.15.0 and add INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY."
    expect:
      frontmatter:
        version: "1.15.0"
        technical.invariants.id:
          - "INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY"
      body:
        contains:
          - "INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY"
  - operation: modify
    target: POL-ZERO-AI-CALL-DEPENDENCY
    details: "Clarify Enforcement Rule 2 so explicit user-configured self-hosted HTTP embedding endpoints remain compatible with zero external generative LLM API calls and 100% deterministic BM25 fallback."
    expect:
      body:
        contains:
          - "context.semantic.remote_embed_url"
  - operation: modify
    target: INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE
    details: "Extend rule to cover context.index.* and context.semantic.remote_embed_* fail-closed validation and precedence."
    expect:
      frontmatter:
        rule: "context.index.remote_url"
        test_binding: "tests/test_config.py::test_repo_config_schema_precedence_and_subproject_isolation"
  - operation: modify
    target: INV-CLI-INDEX-COMMAND-DECOMPOSITION
    details: "Update subcommand count from 11 to 12 to include eidos index pull on index_commands.py (< 650 LOC)."
    expect:
      frontmatter:
        rule: "all 12 subcommands"
        test_binding: "tests/test_cli_index_decomposition.py::test_inv_cli_index_command_decomposition"
  - operation: add
    target: INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT
    details: "Bind INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT to tests/test_semantic_remote.py::test_remote_semantic_embedding_contract."
    expect:
      frontmatter:
        rule: "POST /v1/embed"
        test_binding: "tests/test_semantic_remote.py::test_remote_semantic_embedding_contract"
  - operation: add
    target: INV-INDEX-REMOTE-SNAPSHOT-PULL
    details: "Bind INV-INDEX-REMOTE-SNAPSHOT-PULL to tests/test_index_pull.py::test_inv_index_remote_snapshot_pull."
    expect:
      frontmatter:
        rule: "Closest Merge-Base Snapshot Selection"
        test_binding: "tests/test_index_pull.py::test_inv_index_remote_snapshot_pull"
  - operation: add
    target: INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY
    details: "Bind INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY to tests/test_portal_sandbox_compat.py::test_inv_portal_sandbox_and_chunk_filename_safety."
    expect:
      frontmatter:
        rule: "window.history.replaceState"
        test_binding: "tests/test_portal_sandbox_compat.py::test_inv_portal_sandbox_and_chunk_filename_safety"
vcs:
  branch: main
  base_commit: 29e7e76337588ecf7d6675170d2cb0373b9d8bc8
---
# SpecDelta: Add Remote Index Pull, Remote Semantic Embedding, Config Extensions, and Portal Sandbox Compatibility

## Problem Statement
Developer workstations without local ONNX weights and zero-weight CI/server index builders (`eidos-factory`'s `worker-indexer` and `api-index`) need four coordinated client-side capabilities in `eidos`:
1. Backward-compatible `eidos/eidos.yaml` schema and loader support for `context.index.*` and `context.semantic.remote_embed_*` plus `EIDOS_*` env overrides without storing secrets.
2. Zero-extra-dependency remote HTTP embedding (`POST /v1/embed`) for fail-closed document batch indexing (`remote_embed_docs=True`) and fail-open query fallback when local ONNX is absent.
3. A verified `eidos index pull` CLI and client implementing `CTR-API-INDEX` conditional caching (`304`), no-`Authorization` presigned redirects (`302`), 4-step Closest Merge-Base Snapshot Selection (`404`), streaming SHA-256 + SQLite verification, atomic `index.db` replacement, and incremental local sync catch-up.
4. Living Web Portal compatibility inside opaque `null`-origin CSP sandboxed iframes (`sandbox="allow-scripts"` without `allow-same-origin`) and alphanumeric-leading option-safe spec chunk filenames.

## Non-Goals
- Adding third-party HTTP/compression PyPI dependencies (strictly stdlib + existing `orjson`).
- Storing raw API tokens inside `eidos/eidos.yaml` or adding snapshot upload endpoints (pull is strictly read-only).
- Calling external generative LLM APIs (`POL-ZERO-AI-CALL-DEPENDENCY`).

## Proposed Specification Changes
- **Config (`CMP-REPO-CONFIG`, `CNT-EIDOS-CORE`, `CAP-LIVING-SPEC-ENGINE`, `INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE`)**: Extend `assets/schemas/config/eidos-config.v1.schema.yaml` (`version: 1`, `additionalProperties: false`) with `context.index.{remote_url,repo_id,token_env,encoding,auto_seed}` and `context.semantic.{remote_embed_url,remote_embed_docs}`, add `ContextIndexConfig` + 4 `CONFIG_ENV_VARS` overrides in `config_models.py`, `config_validation.py`, and `config.py`.
- **Remote Semantic Embedding (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `CAP-AGENT-ADAPTER`, `POL-ZERO-AI-CALL-DEPENDENCY`, `INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT`)**: Add `src/eidos/core/index/semantic/remote.py`, integrate fail-closed batch doc sync in `semantic/sync.py` (gated on `remote_embed_docs=True`) and fail-open query fallback in `semantic/model.py`, re-export public symbols on `semantic/__init__.py`.
- **Remote Snapshot Pull (`CMP-REMOTE-SNAPSHOT-PULL`, `CNT-EIDOS-INDEX`, `CMP-CLI-INDEX-COMMANDS`, `CTR-EIDOS-CLI` `4.5.0`, `CAP-AST-CODE-GRAPH`, `INV-INDEX-REMOTE-SNAPSHOT-PULL`, `INV-CLI-INDEX-COMMAND-DECOMPOSITION`)**: Add `src/eidos/core/index/remote_pull.py` (honoring `INV-SQLITE-CONNECT-CHOKEPOINT` via `storage_conn.py` and `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL` via `safe_fs`), expose `eidos index pull` in `src/eidos/cli/index_commands.py` (`CNT-EIDOS-CLI` covered via `CMP-CLI-INDEX-COMMANDS` and `CTR-EIDOS-CLI`), regenerate `tests/fixtures/cli_command_tree.json`, update `tests/test_cli_index_decomposition.py`, and document in `docs/guides/cli.md` and `docs/concepts/architectural-index.md`.
- **Portal Sandbox & Chunk Filenames (`CMP-PORTAL-BUILDER`, `CMP-PORTAL-ASSETS`, `CAP-LIVING-WEB-PORTAL`, `INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`)**: Guard `window.history.replaceState` via `safeReplaceHash` in `src/eidos/portal/frontend/src/App.tsx`, rebuild deterministic `assets/portal/bundle.html.gz` (`CNT-EIDOS-PORTAL` covered via `CMP-PORTAL-BUILDER` and `CMP-PORTAL-ASSETS`), and strip leading/trailing `-` alongside `._` in `src/eidos/portal/builder.py::_spec_chunk_filename`.

## Implementation Plan
1. **Config Schema & Loader**: Extend `assets/schemas/config/eidos-config.v1.schema.yaml`, `src/eidos/core/workspace/config_models.py`, `src/eidos/core/workspace/config_validation.py`, `src/eidos/core/workspace/config.py`, and `tests/test_config.py` (`INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE`).
2. **Remote Semantic Embedding**: Add `src/eidos/core/index/semantic/remote.py`, update `src/eidos/core/index/semantic/{model.py,sync.py,__init__.py}`, and add `tests/test_semantic_remote.py` (`INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT`).
3. **Remote Snapshot Pull & CLI**: Add `src/eidos/core/index/remote_pull.py`, wire `eidos index pull` in `src/eidos/cli/index_commands.py` (`< 650` LOC), add `tests/test_index_pull.py` (`INV-INDEX-REMOTE-SNAPSHOT-PULL`), refresh `tests/fixtures/cli_command_tree.json` and `tests/test_cli_index_decomposition.py` (`INV-CLI-INDEX-COMMAND-DECOMPOSITION`), and update `docs/guides/cli.md` and `docs/concepts/architectural-index.md` (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).
4. **Portal Sandbox & Chunk Filename Fixes**: Update `src/eidos/portal/frontend/src/App.tsx`, `src/eidos/portal/frontend/tests/spa-resilience.test.ts`, `assets/portal/bundle.html.gz`, `src/eidos/portal/builder.py`, and `tests/test_portal_sandbox_compat.py` (`INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`).
5. **Verification & Apply**: Run `eidos delta verify DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F --json`, `eidos drift --uncommitted --json`, full linters/typechecks/pytest/docs/frontend gates, adversarial review (`@verifier`), `eidos delta apply DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F`, and final post-apply `eidos drift --uncommitted --json`.
