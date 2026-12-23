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
- **Chunked Local Static Export & Payload Deduplication (`DEC-PORTAL-PAYLOAD-DEDUP-AND-CLIENT-BFS`, `DEC-PORTAL-STRICT-SANITIZATION-AND-SSE-CHUNKING`, `INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING`)**: Deduplicates prose strings in exported JSON payloads (including `memories`) and by default (`single_file=False`) externalizes local `./assets/*` JS/CSS bundles and per-entity `./specs/<id>.json` body chunks via length-bounded, collision-counter-unique `_spec_chunk_filename` naming (capped at `<= 120` base chars with SHA-256 hash suffixes to prevent `ENAMETOOLONG` and case/duplicate overwrites) alongside compact `index.html` and `data.json` files (while supporting `--single-file` / `single_file=True` to inline all assets and spec bodies into a single standalone `index.html` for `file://` archives).
- **Safe Inline Script Embedding**: Escapes `<!--` as `\u003c!--` alongside `</` (`\u003c/`), `U+2028`, and `U+2029` when embedding `window.__EIDOS_DATA__` so HTML comments inside specification prose never corrupt script-data parsing.
- **Contained Atomic Output Writes (`safe_fs`, `INV-PORTAL-SAFE-BUILD-AND-MERMAID-FUZZ`)**: Routes every static portal directory and artifact write (`output_dir`, `assets/`, `specs/`, `index.html`, `data.json`, `favicon.svg`) exclusively through `CMP-PROJECT-RESOLVER`'s `safe_fs` primitives (`safe_mkdir`, `safe_write_bytes`), pre-validating targets before disk mutation and refusing symlinked output directories, subdirectories, or files across both chunked and `--single-file` builds.

## Public Surface
- `build_static_portal(eidos_dir: Path, output_dir: Path, single_file: bool = False) -> Path`

## Design Constraints & Operational Notes
- **100% Static & Network-Silent (`INV-PORTAL-STATIC-SCALABILITY`)**: Emitted static builds contain pre-computed graph edges and validation diagnostics, requiring zero backend API servers or external CDN requests.
