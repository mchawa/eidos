---
type: delta/mutation
id: DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F
title: "Add Remote Index Pull, Remote Semantic Embedding, Config Extensions, and Portal Sandbox Compatibility"
status: applied
intent:
  kind: feature
  motivation: "Enable thin developer workstations and zero-weight index builders to configure remote index/embedding endpoints in eidos/eidos.yaml, embed spec documents and queries via self-hosted POST /v1/embed, pull and cold-start auto-seed verified prebuilt SQLite index snapshots via a modular remote/ subpackage and eidos index pull, and host static Living Web Portal bundles cleanly inside opaque null-origin CSP sandboxed iframes with option-safe chunk filenames."
mutations:
  - operation: add
    target: CMP-REMOTE-SNAPSHOT-PULL
    details: "Introduce RemoteSnapshotPull component owning the 5-module (< 800 LOC each) acyclic subpackage src/eidos/core/index/remote/{__init__,config,selection,transport,install}.py under CNT-EIDOS-INDEX with DEC-INDEX-REMOTE-SNAPSHOT-PULL."
    expect:
      frontmatter:
        container: "CNT-EIDOS-INDEX"
        status: "active"
        source_path:
          - "src/eidos/core/index/remote/__init__.py"
          - "src/eidos/core/index/remote/config.py"
          - "src/eidos/core/index/remote/selection.py"
          - "src/eidos/core/index/remote/transport.py"
          - "src/eidos/core/index/remote/install.py"
        decisions.id:
          - "DEC-INDEX-REMOTE-SNAPSHOT-PULL"
      body:
        contains:
          - "pull_remote_index"
          - "select_closest_snapshot"
          - "sync_after"
          - "skip_if_exists"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Add ArchitecturalIndex._maybe_auto_seed() cold-start fail-open seeding hook, export close_cached_index(eidos_dir: Path) -> None in Public Surface, and project remote_embed_configured/remote_embed_docs in get_index_status()."
    expect:
      body:
        contains:
          - "close_cached_index"
          - "_maybe_auto_seed"
          - "remote_embed_configured"
  - operation: modify
    target: CNT-EIDOS-INDEX
    details: "Register CMP-REMOTE-SNAPSHOT-PULL (remote/{__init__,config,selection,transport,install}.py) as the 11th disjoint component across eight subpackages, add semantic/remote.py under CMP-SEMANTIC-EMBEDDING-ENGINE, and harmonize offline determinism wording with POL-ZERO-AI-CALL-DEPENDENCY."
    expect:
      body:
        contains:
          - "CMP-REMOTE-SNAPSHOT-PULL"
          - "remote/__init__.py"
          - "semantic/remote.py"
  - operation: modify
    target: ARCH-EIDOS
    details: "Update Solution Strategy CNT-EIDOS-INDEX component count and list to all 11 disjoint C4 components including CMP-RETRIEVAL-EVAL-HARNESS and CMP-REMOTE-SNAPSHOT-PULL."
    expect:
      body:
        contains:
          - "CMP-REMOTE-SNAPSHOT-PULL"
          - "CMP-RETRIEVAL-EVAL-HARNESS"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Add src/eidos/core/index/semantic/remote.py to source_path, record DEC-SEMANTIC-REMOTE-HTTP-EMBEDDING-CONTRACT (remote priority on remote_embed_docs=True, local-first fail-open query fallback, worker-indexer EIDOS_INDEX_REMOTE_TOKEN precedence, external eidos-factory contracts), and expose remote POST /v1/embed symbols in Public Surface."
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
          - "EIDOS_INDEX_REMOTE_TOKEN"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Extend RepoConfig for context.index (ContextIndexConfig, INDEX_ENCODINGS, DEFAULT_INDEX_TOKEN_ENV), context.semantic.remote_embed_url/remote_embed_docs, strict token_env validation, pre-strip C0/C1 control-char URL env checks, and 5 new EIDOS_* env vars including EIDOS_INDEX_AUTO_SEED."
    expect:
      body:
        contains:
          - "ContextIndexConfig"
          - "EIDOS_INDEX_REMOTE_URL"
          - "EIDOS_INDEX_AUTO_SEED"
          - "EIDOS_SEMANTIC_REMOTE_EMBED_URL"
  - operation: modify
    target: CNT-EIDOS-CORE
    details: "Document context.index, extended context.semantic schema properties, and the 5 new EIDOS_* env overrides (including EIDOS_INDEX_AUTO_SEED) inside assets/schemas/config/eidos-config.v1.schema.yaml."
    expect:
      body:
        contains:
          - "context.index"
          - "EIDOS_INDEX_AUTO_SEED"
          - "remote_embed_url"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Expose index_pull_cmd (eidos index pull) and pull_remote_index from eidos.core.index.remote on index_commands.py (< 650 LOC), add remote-aware index sync/status/semantic status handling, and update DEC-CLI-INDEX-COMMAND-DECOMPOSITION and INV-CLI-INDEX-COMMAND-DECOMPOSITION to 12 subcommands."
    expect:
      frontmatter:
        invariants.id:
          - "INV-CLI-INDEX-COMMAND-DECOMPOSITION"
      body:
        contains:
          - "index_pull_cmd"
          - "pull_remote_index"
          - "remote_embed_configured"
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.5.0 adding eidos index pull options, cold-start auto_seed / EIDOS_INDEX_AUTO_SEED documentation, remote-aware eidos index sync/status, and remote HTTP embedding support in eidos index semantic."
    expect:
      frontmatter:
        version: "4.5.0"
      body:
        contains:
          - "pull [--url <url>]"
          - "EIDOS_INDEX_AUTO_SEED"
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
    details: "Bump CAP-LIVING-SPEC-ENGINE to 1.37.0 and update INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE for context.index, EIDOS_INDEX_AUTO_SEED, and remote_embed_* config keys."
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
    details: "Bump CAP-AST-CODE-GRAPH to 1.29.0, register CMP-REMOTE-SNAPSHOT-PULL, harmonize POL-ZERO-AI-CALL-DEPENDENCY prose, and add INV-INDEX-REMOTE-SNAPSHOT-PULL."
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
          - "auto_seed"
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
    details: "Harmonize INV-POL-ZERO-AI-CALL-DEPENDENCY, Enforcement Rule 2, and Enforcement Rule 4 so zero generative LLM SDKs/calls co-exist cleanly with strictly opt-in self-hosted deterministic Harrier HTTP embedding (fail-open retrieval BM25 fallback, fail-closed opt-in remote_embed_docs=True doc sync)."
    expect:
      frontmatter:
        invariants.id:
          - "INV-POL-ZERO-AI-CALL-DEPENDENCY"
      body:
        contains:
          - "context.semantic.remote_embed_url"
          - "remote_embed_docs=True"
  - operation: modify
    target: INV-POL-ZERO-AI-CALL-DEPENDENCY
    details: "Harmonize rule text to forbid generative LLM SDKs/calls while qualifying opt-in self-hosted Harrier HTTP embedding fail-open retrieval and fail-closed remote_embed_docs=True doc sync."
    expect:
      frontmatter:
        rule: "remote_embed_docs=True"
        test_binding: "tests/test_policy_zero_ai.py::test_pyproject_contains_zero_ai_dependencies"
  - operation: modify
    target: INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE
    details: "Extend rule to cover context.index.*, context.semantic.remote_embed_*, EIDOS_INDEX_AUTO_SEED, and pre-strip C0/C1 control-char URL env checks."
    expect:
      frontmatter:
        rule: "EIDOS_INDEX_AUTO_SEED"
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
    details: "Bind INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT to tests/test_semantic_remote.py::test_remote_semantic_embedding_contract covering external eidos-factory POST /v1/embed, remote priority on remote_embed_docs=True, local ONNX query priority with fail-open fallback, and worker-indexer EIDOS_INDEX_REMOTE_TOKEN precedence."
    expect:
      frontmatter:
        rule: "POST /v1/embed"
        test_binding: "tests/test_semantic_remote.py::test_remote_semantic_embedding_contract"
  - operation: add
    target: INV-INDEX-REMOTE-SNAPSHOT-PULL
    details: "Bind INV-INDEX-REMOTE-SNAPSHOT-PULL to tests/test_index_pull.py::test_inv_index_remote_snapshot_pull covering the 5-module remote/ subpackage, auto_seed / EIDOS_INDEX_AUTO_SEED, WAL sidecar cleanup, vanished-candidate fail-closed errors, and close_cached_index."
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
  branch: feat/eidos-factory-integration
  base_commit: 29e7e76337588ecf7d6675170d2cb0373b9d8bc8
---
# SpecDelta: Add Remote Index Pull, Remote Semantic Embedding, Config Extensions, and Portal Sandbox Compatibility

## Problem Statement
Developer workstations without local ONNX weights and zero-weight CI/server index builders (external `eidos-factory`'s `worker-indexer` and `api-index`) need four coordinated client-side capabilities in `eidos`:
1. Backward-compatible `eidos/eidos.yaml` schema and loader support for `context.index.*` and `context.semantic.remote_embed_*` plus 5 `EIDOS_*` env overrides (including `EIDOS_INDEX_AUTO_SEED`) without storing secrets.
2. Zero-extra-dependency remote HTTP embedding (`POST /v1/embed`, external `CTR-API-INDEX` / `CTR-SVC-EMBED`) for remote-priority fail-closed document batch indexing (`remote_embed_docs=True`), worker-indexer `EIDOS_INDEX_REMOTE_TOKEN` precedence, and local-first fail-open query fallback when local ONNX is absent.
3. A verified `eidos index pull` CLI and modular 5-file `< 800` LOC subpackage (`src/eidos/core/index/remote/`) implementing external `CTR-API-INDEX` conditional caching (`304`), no-`Authorization` manually intercepted presigned redirects (`302`), 4-step Closest Merge-Base Snapshot Selection (`404`) with vanished-candidate fail-closed errors, streaming SHA-256 + SQLite verification with WAL sidecar cleanup, atomic `index.db` replacement via `close_cached_index`, cold-start fail-open `ArchitecturalIndex._maybe_auto_seed()`, and incremental local sync catch-up.
4. Living Web Portal compatibility inside opaque `null`-origin CSP sandboxed iframes (`sandbox="allow-scripts"` without `allow-same-origin`) and alphanumeric-leading option-safe spec chunk filenames.

## Non-Goals
- Adding third-party HTTP/compression PyPI dependencies (strictly stdlib + existing `orjson`).
- Storing raw API tokens inside `eidos/eidos.yaml` or adding snapshot upload endpoints (pull is strictly read-only).
- Calling external generative LLM APIs (`POL-ZERO-AI-CALL-DEPENDENCY`).
- Expanding the 9-module `SAFE_FS_ALLOWLIST` in `tests/test_safe_fs_guardrail.py` (`remote/install.py` routes atomic replaces through `safe_fs._replace_with_nt_readonly_retry`).

## Proposed Specification Changes
- **Config (`CMP-REPO-CONFIG`, `CNT-EIDOS-CORE`, `CAP-LIVING-SPEC-ENGINE`, `INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE`)**: Extend `assets/schemas/config/eidos-config.v1.schema.yaml` (`version: 1`, `additionalProperties: false`) with `context.index.{remote_url,repo_id,token_env,encoding,auto_seed}` and `context.semantic.{remote_embed_url,remote_embed_docs}`, add `ContextIndexConfig` + 5 `CONFIG_ENV_VARS` overrides (including `EIDOS_INDEX_AUTO_SEED`) and pre-strip C0/C1 control-char URL env checks in `config_models.py`, `config_validation.py`, and `config.py`.
- **Remote Semantic Embedding & Policy Alignment (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `CAP-AGENT-ADAPTER`, `POL-ZERO-AI-CALL-DEPENDENCY`, `INV-POL-ZERO-AI-CALL-DEPENDENCY`, `INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT`)**: Add `src/eidos/core/index/semantic/remote.py`, integrate remote-priority fail-closed batch doc sync/inline refresh in `semantic/sync.py` (when `remote_embed_docs=True` and remote endpoint configured) and local-first fail-open query fallback in `semantic/model.py`, re-export public symbols on `semantic/__init__.py`, and harmonize `POL-ZERO-AI-CALL-DEPENDENCY` and sibling specs.
- **Remote Snapshot Pull, Auto-Seed & CLI (`CMP-REMOTE-SNAPSHOT-PULL`, `CMP-GRAPH-STORAGE`, `CNT-EIDOS-INDEX`, `ARCH-EIDOS`, `CMP-CLI-INDEX-COMMANDS`, `CTR-EIDOS-CLI` `4.5.0`, `CAP-AST-CODE-GRAPH`, `INV-INDEX-REMOTE-SNAPSHOT-PULL`, `INV-CLI-INDEX-COMMAND-DECOMPOSITION`)**: Add 5-module acyclic `< 800` LOC subpackage `src/eidos/core/index/remote/{__init__,config,selection,transport,install}.py` (honoring `INV-SQLITE-CONNECT-CHOKEPOINT` via `storage_conn.py` and `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL` via `safe_fs`), add `ArchitecturalIndex._maybe_auto_seed()`, `close_cached_index()`, and remote semantic status projection in `src/eidos/core/index/graph/graph_index.py`, expose `eidos index pull` and remote-aware `index sync`/`index status`/`index semantic status` in `src/eidos/cli/index_commands.py` and `src/eidos/cli/index_analytics_commands.py` (`CNT-EIDOS-CLI` covered via `CMP-CLI-INDEX-COMMANDS` and `CTR-EIDOS-CLI`), regenerate `tests/fixtures/cli_command_tree.json`, update `tests/test_cli_index_decomposition.py` and `tests/test_modular_architecture.py`, and document in `docs/guides/cli.md` and `docs/concepts/architectural-index.md` (`CMP-DOCS-USER-GUIDES` and `CMP-DOCS-CORE-CONCEPTS` body-only; no spec mutation).
- **Portal Sandbox & Chunk Filenames (`CMP-PORTAL-BUILDER`, `CMP-PORTAL-ASSETS`, `CAP-LIVING-WEB-PORTAL`, `INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`)**: Guard `window.history.replaceState` via `safeReplaceHash` in `src/eidos/portal/frontend/src/App.tsx`, rebuild deterministic `assets/portal/bundle.html.gz` (`CNT-EIDOS-PORTAL` covered via `CMP-PORTAL-BUILDER` and `CMP-PORTAL-ASSETS`), and strip leading/trailing `-` alongside `._` in `src/eidos/portal/builder.py::_spec_chunk_filename`.

## Implementation Plan
1. **Config Schema & Loader**: Extend `assets/schemas/config/eidos-config.v1.schema.yaml`, `src/eidos/core/workspace/config_models.py`, `src/eidos/core/workspace/config_validation.py`, `src/eidos/core/workspace/config.py`, and `tests/test_config.py` (`INV-REPO-CONFIG-SCHEMA-AND-PRECEDENCE`).
2. **Remote Semantic Embedding**: Add `src/eidos/core/index/semantic/remote.py`, update `src/eidos/core/index/semantic/{model.py,sync.py,__init__.py}`, and add `tests/test_semantic_remote.py` (`INV-SEMANTIC-REMOTE-EMBEDDING-CONTRACT`).
3. **Remote Snapshot Pull, Auto-Seed & CLI**: Add 5-module `src/eidos/core/index/remote/{__init__,config,selection,transport,install}.py` (`< 800` LOC each), add `_maybe_auto_seed()` / `close_cached_index()` / remote status projection in `src/eidos/core/index/graph/graph_index.py`, wire `eidos index pull` and remote-aware sync/status in `src/eidos/cli/index_commands.py` and `src/eidos/cli/index_analytics_commands.py` (`< 650` LOC each), add `tests/test_index_pull.py` (`INV-INDEX-REMOTE-SNAPSHOT-PULL`), refresh `tests/fixtures/cli_command_tree.json`, `tests/test_cli_index_decomposition.py`, and `tests/test_modular_architecture.py` (`INV-CLI-INDEX-COMMAND-DECOMPOSITION`), and update `docs/guides/cli.md` and `docs/concepts/architectural-index.md` (`POL-CONTINUOUS-DOCUMENTATION-SYNC`, body-only; no spec mutation).
4. **Portal Sandbox & Chunk Filename Fixes**: Update `src/eidos/portal/frontend/src/App.tsx`, `src/eidos/portal/frontend/tests/spa-resilience.test.ts`, `assets/portal/bundle.html.gz`, `src/eidos/portal/builder.py`, and `tests/test_portal_sandbox_compat.py` (`INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`).
5. **Verification & Apply**: Run `eidos validate eidos --json`, `eidos delta verify DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F --json`, `eidos drift --uncommitted --json`, full linters/typechecks/pytest/docs/frontend gates, adversarial review (`@verifier`), `eidos delta apply DLT-2027-001-ADD-REMOTE-INDEX-PULL-379F`, and final post-apply `eidos drift --uncommitted --json`.
