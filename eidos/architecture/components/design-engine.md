---
type: tech/component
id: CMP-DESIGN-ENGINE
title: DesignEngine
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/lifecycle/design_engine.py
---
# Component: DesignEngine

## Responsibility
Scaffolds schema-valid draft blueprints (`build_design_spec`) and baseline W3C DTCG `tokens.json` manifests for Multi-Design Systems (`DS-*`), UI components (`UIC-*`), screens (`SCR-*`), clients (`CLT-*`), and user flows (`FLOW-*`).

## Key Responsibilities & Collaborators
- **Design Blueprint Generation**: Renders frontmatter and `.template.md` prose via `CMP-ASSET-LOCATOR` for all 5 `design/*` specification types under `eidos/design/`, requiring an explicit `client` (`CLT-*` ID, path, or slug) for `design/screen` blueprints so every screen is placed strictly under `eidos/design/clients/<client>/screens/<screen>.md`, validating non-empty alphanumeric post-prefix slugs for `ui-component`, `screen`, `client`, and `flow` blueprints (rejecting bare prefix inputs such as `UIC-`, `SCR-`, `CLT-`, or `FLOW-`), and sanitizing and validating `design_system` (`DS-*` ID, path, or slug via `_resolve_and_validate_design_system`) before directory creation for `design/ui-component` and `design/client` blueprints so path traversal, empty, or malformed slugs are rejected without creating orphan directories.
- **W3C DTCG Token Bootstrapping**: Initializes a baseline W3C Design Tokens Community Group (`tokens.json`) manifest via `orjson` when scaffolding a new `design/system` specification (`write_tokens=True`) without overwriting pre-existing or symlinked token files, while supporting `write_tokens=False` pre-validation before disk writes.

## Public Surface
- `DESIGN_SPEC_KEYS: set[str]`
- `build_design_spec(canonical_key: str, *, eidos_dir: Path, doc_id: str, slug: str, title: str, heading: str, design_system: str = "DS-CORE", client: str | None = None, write_tokens: bool = True) -> tuple[Path, Path, dict[str, Any], str]`

## Design Constraints & Operational Notes
- **Idempotent Token Manifests**: Preserves existing `tokens.json` files when re-scaffolding a `design/system` blueprint.
