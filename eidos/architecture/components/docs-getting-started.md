---
type: tech/component
id: CMP-DOCS-GETTING-STARTED
title: GettingStartedGuides
container: CNT-EIDOS-DOCS
status: active
source_path:
  - docs/index.md
  - docs/getting-started
---
# Component: GettingStartedGuides

## Responsibility
Provides the landing page (`docs/index.md`), installation instructions (`docs/getting-started/installation.md`), and end-to-end 5-minute onboarding quickstart (`docs/getting-started/quickstart.md`).

## Key Responsibilities & Collaborators
- **Developer Onboarding & Installation**: Documents global CLI installation (`uv tool install eidos-ai`, `pipx`), declarative OCI Dev Container Feature provisioning (`ghcr.io/mchawa/eidos/eidos` with `version`, `semantic`, and `pythonVersion` options), repository initialization (`eidos init`), schema introspection (`eidos spec schema`), blueprint scaffolding (`eidos spec create`), and drift verification (`eidos drift`).

## Public Surface
- `docs/index.md`
- `docs/getting-started/installation.md`
- `docs/getting-started/quickstart.md`

## Design Constraints & Operational Notes
- **Live CLI & Schema Parity (`POL-CONTINUOUS-DOCUMENTATION-SYNC`, `INV-DOCS-SYNCHRONIZATION`)**: Every `eidos ...` command invocation and YAML frontmatter block is continuously verified against the live CLI command tree and v1 JSON Schemas.
