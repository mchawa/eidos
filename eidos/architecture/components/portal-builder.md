---
type: tech/component
id: CMP-PORTAL-BUILDER
title: StaticSiteBuilder
container: CNT-EIDOS-PORTAL
status: active
source_path: src/eidos/portal/builder.py
---
# Component: StaticSiteBuilder

## Responsibility
Compiles self-contained, zero-backend static documentation portals (`index.html`, `data.json`, `favicon.svg`) for GitHub Pages, GitLab Pages, S3, and offline `file://` inspection (`eidos portal build`).

## Key Responsibilities & Collaborators
- **Chunked Local Static Export, Stale Output Pruning & Payload Deduplication (`DEC-PORTAL-PAYLOAD-DEDUP-AND-CLIENT-BFS`, `DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING`, `INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING`, `INV-PORTAL-SANDBOX-AND-CHUNK-FILENAME-SAFETY`)**: Deduplicates prose strings in exported JSON payloads (including `memories`) and by default (`single_file=False`) externalizes local `./assets/*` JS/CSS bundles and per-entity `./specs/<id>.json` body chunks via length-bounded, option-safe, collision-counter-unique `_spec_chunk_filename` naming (stripping leading and trailing `.`, `_`, and `-` characters on both base and truncated stems so every chunk filename starts with an alphanumeric `[A-Za-z0-9]` character or `"spec"` fallback, capped at `<= 120` base chars with SHA-256 hash suffixes to prevent `ENAMETOOLONG` and case/duplicate overwrites, and prefixing Windows reserved device stems including dotted forms like `CON.v1` -> `spec_CON.v1.json`) alongside compact `index.html` and `data.json` files (while supporting `--single-file` / `single_file=True` to inline all assets, spec bodies, and `/favicon.ico` as an inline `data:image/svg+xml` URI into a single standalone `index.html` for `file://` archives), and prunes stale `specs/*.json` chunks and prior hashed `assets/portal-*.{js,css}` bundles via `_prune_stale_portal_files` (removing empty `specs/` and `assets/` directories on `single_file=True`).
- **Safe Inline Script Embedding**: Escapes `<!--` as `\u003c!--` alongside `</` (`\u003c/`), `U+2028`, and `U+2029` when embedding `window.__EIDOS_DATA__` so HTML comments inside specification prose never corrupt script-data parsing.
- **Contained Atomic Output Writes & Unlinks (`safe_fs`, `INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ`, `INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL`)**: Routes every static portal directory, artifact write, and stale-file unlink (`output_dir`, `assets/`, `specs/`, `index.html`, `data.json`, `favicon.svg`) exclusively through `CMP-PROJECT-RESOLVER`'s `safe_fs` primitives (`safe_mkdir`, `safe_write_bytes`, `safe_unlink`), pre-validating targets before disk mutation and refusing symlinked output directories, subdirectories, or files across both chunked and `--single-file` builds.

## Public Surface
- `compact_portal_payload(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]`
- `build_static_portal(eidos_dir: Path, output_dir: Path, single_file: bool = False) -> Path`

## Design Constraints & Operational Notes
- **Pure In-Memory Payload Compaction**: `compact_portal_payload` performs payload deduplication, per-spec chunk splitting (`specs/<chunk_name>.json` keyed identically to `body_chunk`), frontmatter normalization, and historical delta mutation compaction without mutating caller data or touching disk; `build_static_portal` delegates chunked payload splitting directly to it.
- **100% Static & Network-Silent (`INV-PORTAL-STATIC-SCALABILITY`)**: Emitted static builds contain pre-computed graph edges and validation diagnostics, requiring zero backend API servers or external CDN requests.
