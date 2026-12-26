---
type: tech/component
id: CMP-REMOTE-INDEX-CLIENT
title: RemoteIndexClient
container: CNT-EIDOS-INDEX
status: active
source_path: src/eidos/core/index/remote.py
---
# Component: RemoteIndexClient

## Responsibility
Implements the optional, stdlib-only read-only remote index snapshot pull and cold auto-seed client (`src/eidos/core/index/remote.py`, `DEC-INDEX-REMOTE-SNAPSHOT-AND-EMBED`) so fresh developer checkouts and ephemeral worker sandboxes can warm-start `eidos/.cache/index.db` from immutable, SHA-256-verified snapshots served by a self-hosted index server without adding third-party HTTP dependencies.

## Key Responsibilities & Collaborators
- **Stdlib Transport, Cross-Origin Redirect Isolation & Repo ID Discovery (`INV-REMOTE-INDEX-SNAPSHOT-PULL-AND-SEED`)**: Enforces HTTP(S)-only non-credential, query/fragment-free remote URLs, reads optional Bearer tokens strictly from environment variables (`resolve_remote_index_token`: `EIDOS_INDEX_REMOTE_TOKEN` / `EIDOS_FACTORY_INDEX_TOKEN`, never from `eidos.yaml`), opens HTTP(S) connections via `open_remote_http_url` blocking HTTPS-to-HTTP downgrades, credential-bearing redirects, and stripping `Authorization` headers on cross-origin hops (`_NoCrossOriginAuthRedirectHandler`), and resolves the remote integer repository ID either from explicit configuration or via `GET /v1/repos` matching the normalized lowercase Git `origin` slug (`parse_git_remote_slug`, `resolve_remote_repo_id`).
- **Compression Negotiation, Untrusted SQLite Hardening & WAL-Safe Installation**: Negotiates `zstd` (Python >=3.14 stdlib `compression.zstd`) or `gzip`, enforces bounded decompression bomb caps (`DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES`), validates both wire (`X-Eidos-Snapshot-Wire-Sha256`) and uncompressed (`X-Eidos-Snapshot-Sha256`) SHA-256 digests, stages via `safe_fs`, inspects snapshots read-only (`?mode=ro&immutable=1` with `PRAGMA trusted_schema = OFF`, `PRAGMA query_only = ON`, rejecting any SQLite `trigger`, `view`, or unexpected virtual table, verifying `metadata`/`entities` tables, `PRAGMA quick_check`, and `schema_version`/`embedding_schema_ver`), and installs under `CMP-GRAPH-STORAGE`'s `_advisory_db_lock` using atomic `safe_write_bytes` on cold start or SQLite's online backup API when overwriting a live database (`pull_remote_index_snapshot`).
- **Fail-Open Cold Auto-Seeding**: Invoked lazily by `CMP-GRAPH-STORAGE` (`ArchitecturalIndex`) with `only_if_missing=True` (re-checked inside `_advisory_db_lock`) when `eidos/.cache/index.db` is missing and `context.index.{remote_url, auto_seed}` are enabled (`maybe_auto_seed_remote_snapshot`), catching transport, auth, and validation errors cleanly so offline environments fall back deterministically to local indexing.

## Public Surface
- `DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES`, `RemoteIndexError`
- `open_remote_http_url(req: urllib.request.Request, *, timeout: float, urlopen_fn: Callable[..., Any] | None = None) -> Any`
- `resolve_remote_index_token(env: Mapping[str, str] | None = None) -> str`
- `parse_git_remote_slug(remote_url: str) -> str | None`
- `resolve_remote_repo_id(remote_url: str, *, repo_root: Path, configured_repo_id: int | None = None, token: str = "", timeout: float = 10.0, urlopen_fn: Callable[..., Any] | None = None) -> int | None`
- `pull_remote_index_snapshot(eidos_dir: Path, *, repo_root: Path | None = None, db_path: Path | None = None, remote_url: str | None = None, repo_id: int | None = None, sha: str = "latest", token: str | None = None, force: bool = False, only_if_missing: bool = False, timeout: float = 30.0, max_uncompressed_bytes: int = DEFAULT_SNAPSHOT_MAX_UNCOMPRESSED_BYTES, env: Mapping[str, str] | None = None, urlopen_fn: Callable[..., Any] | None = None) -> dict[str, Any]`
- `maybe_auto_seed_remote_snapshot(eidos_dir: Path, db_path: Path, *, repo_root: Path | None = None, timeout: float = 10.0, env: Mapping[str, str] | None = None, urlopen_fn: Callable[..., Any] | None = None) -> bool`

## Design Constraints & Operational Notes
- **Acyclic Storage Leaf Coupling (`INV-CORE-MODULAR-COMPONENT-COHESION`)**: Imports only `src/eidos/core/index/graph/storage.py` (`SCHEMA_VERSION`, `EMBEDDING_SCHEMA_VERSION`, `_advisory_db_lock`, `_is_memory_db_path`) and lazy `CMP-REPO-CONFIG` loaders—never `graph_index.py` or `sync/`.
- **Strict Read-Only Client Boundary (`POL-ZERO-AI-CALL-DEPENDENCY`)**: Never uploads or mutates remote snapshot state and never requires network connectivity for core Eidos workflows.
