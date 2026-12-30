---
type: tech/container
id: CNT-EIDOS-DOCS
title: "Eidos User Documentation System"
status: active
container_type: "web_app"
runtime: "Python 3.12 / Zensical / Markdown / GitHub Pages"
source_path: "docs"

domain: DOM-EXPERIENCE-PORTAL
tier: presentation

contracts:
  provides: []
  consumes:
    - "CTR-EIDOS-PORTAL"
---
# Container: Eidos User Documentation System (C4 Level 2 Container)

## Architectural Boundary
This container represents the public documentation site under `docs/` and its build pipeline configured by `zensical.toml`. It publishes comprehensive guides, conceptual frameworks, under-the-hood engine mechanics, 16-schema glossaries, and live-validated CLI references to GitHub Pages (`https://mchawa.github.io/eidos/`), while embedding the Eidos Living Portal (`site/portal/`).

## Internal Structure & Key Mechanisms
- **Getting Started (`docs/getting-started/`)**: Installation prerequisites (including `uv tool install`, `pipx`, and the `ghcr.io/mchawa/eidos/eidos` Dev Container Feature), workspace initialization (`eidos init`), and a 5-minute end-to-end onboarding walkthrough.
- **Core Concepts (`docs/concepts/`)**: Architectural deep-dives into How Eidos Works (including monorepo sub-project isolation), Living Specifications (Arc42 + C4 + DDD), the SQLite/FTS5 Architectural Knowledge Graph, SpecDelta mutations, Test-Bound Invariants (`POL-INVARIANT-TEST-ENFORCEMENT`, `POL-STATEMENT-TEST-COVERAGE`), Technical Explorations (`EXP-*`), Multi-Design Systems (W3C DTCG tokens), and the 16-schema glossary.
- **Operational Guides (`docs/guides/`)**: Full CLI command reference (`docs/guides/cli.md`, including `eidos init` sub-project/explicit `eidos/` path handling and `eidos doctor` PyPI release update diagnostics), AI Agent Plugin integration across 8 coding harnesses including project-native Claude Code skills and `Stop` hook setup (`docs/guides/agent-plugin.md`), and Living Web Portal operations (`docs/guides/living-portal.md`).

## Quality Attributes & Operational Policies
- **Continuous Documentation Synchronization (`POL-CONTINUOUS-DOCUMENTATION-SYNC`, `INV-DOCS-SYNCHRONIZATION`)**: Every YAML/Markdown specification example in `docs/` is validated against the live v1 JSON Schemas, every documented `eidos ...` CLI invocation is checked against the live Typer command tree, `docs/contributing.md` documents offline `tests/test_behavioral_evals.py` verification alongside on-demand `agy` behavioral eval runs (`uv run python -m tests.skill_evals`), and `zensical build --strict` enforces zero broken links or build warnings in CI.
