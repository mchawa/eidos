---
type: tech/component
id: CMP-ASSET-LOCATOR
title: AssetLocator
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/workspace/assets.py
---
# Component: AssetLocator

## Responsibility
Resolves packaged JSON/YAML specification schemas, Markdown prose templates (`*.template.md`), standalone compressed Mermaid parser assets (`assets/mermaid/mermaid.min.js.gz`), and bundled expected skill `VERSION` and root `AGENTS.md` managed-block templates (`assets/onboarding/`) across installed Python wheels, editable repository checkouts, and working directories.

## Key Responsibilities & Collaborators
- **Multi-Root Asset Discovery**: Probes ordered candidate asset directories (`_iter_assets_roots`) spanning wheel package data, repository ancestors, and `Path.cwd()` to locate verified Eidos asset trees (`schemas/`, `onboarding/`, `portal/`, `mermaid/`).
- **Template, Schema, Config Schema & Mermaid Bundle Resolution**: Maps canonical and short specification types (including `tech/security` / `security` -> `tech/security.template.md` and `agent/memory` / `memory` -> `agent/memory.template.md`) to their corresponding `.template.md` blueprints and v1 schema directories for `CMP-LIFECYCLE-SCAFFOLDER` and `CMP-SPEC-VALIDATOR`, resolves `assets/schemas/config/eidos-config.v1.schema.yaml` via `get_config_schema_path()` for `CMP-REPO-CONFIG`, and resolves `assets/mermaid/mermaid.min.js.gz` via `get_mermaid_bundle_path()` for `CMP-MERMAID-VALIDATOR`.

## Public Surface
- `get_assets_root() -> Path`, `get_assets_path(subpath: str) -> Path`
- `get_schemas_dir() -> Path`, `get_v1_schemas_dir() -> Path`, `get_config_schema_path() -> Path`
- `get_onboarding_assets_dir() -> Path`, `get_mermaid_bundle_path() -> Path`
- `get_spec_template_path(doc_type: str) -> Path`, `render_spec_template(doc_type: str, **context: object) -> str`

## Design Constraints & Operational Notes
- **Zero-Config Packaging Parity**: Works identically whether invoked from an editable Git checkout or an isolated `uv tool` / `pipx` wheel installation.
- **Fail-Fast Lookup**: Raises `FileNotFoundError` or `ValueError` immediately when a requested asset subpath or template type is unregistered.
