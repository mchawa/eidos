---
type: agent/memory
id: MEM-KEEP-HATCHLING-BUILD-BACKEND-AND-PEP-FC11
title: Keep hatchling build backend and PEP 735 dev/docs groups
category: feedback
status: active
summary: "Never migrate pyproject.toml from hatchling to uv_build; Eidos needs hatch-vcs and hatch_build.py. Keep semantic as an optional extra and dev/docs in [dependency-groups]."
targets:
  entities:
    - CMP-PORTAL-ASSETS
  paths:
    - pyproject.toml
    - src/eidos/portal/frontend/scripts/hatch_build.py
verified_at: "2026-12-04"
verified_commit: 95a49118a727aa1cadc9305d5f6cb63cb4fadb28
---
# Memory: Keep hatchling build backend and PEP 735 dev/docs groups

## Guidance

Keep hatchling as the PEP 517 build backend in pyproject.toml. Keep semantic in [project.optional-dependencies] so end users can install eidos-ai[semantic], and keep dev/docs in PEP 735 [dependency-groups] (use uv sync --all-extras --all-groups or --group docs when building docs).

## Why

Even though modern-python recommends uv_build for simple packages, Eidos relies on hatch-vcs dynamic Git-tag versioning, custom PortalAssetsBuildHook (src/eidos/portal/frontend/scripts/hatch_build.py), and wheel force-include for assets/.
