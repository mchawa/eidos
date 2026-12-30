---
type: agent/memory
id: MEM-PROVISION-UV-VENV-IN-DEPENDABOT-C352
title: Provision uv venv in dependabot-portal-bundle and retry gh pr merge
category: feedback
status: active
summary: Sync Python .venv via uv before pnpm test in dependabot-portal-bundle.yml and retry gh pr merge with .merged checks in dependabot-auto-merge.yml.
targets:
  paths:
    - ".github/workflows/dependabot-portal-bundle.yml"
    - ".github/workflows/dependabot-auto-merge.yml"
    - tests/ci_plan.py
    - tests/test_ci_plan.py
verified_at: "2026-12-30"
verified_commit: 9c8397a06a7d8363ad842436a11ec944eb5a8282
---
# Memory: Provision uv venv in dependabot-portal-bundle and retry gh pr merge

## Guidance

In .github/workflows/dependabot-portal-bundle.yml, set up uv and run uv sync --frozen --python 3.15 --no-dev before pnpm test because Vitest (src/eidos/portal/frontend/tests/markdown.test.ts) shells out to .venv/bin/python for eidos.portal.generator and eidos.portal.mermaid. In .github/workflows/dependabot-auto-merge.yml, wrap gh pr merge in a bounded retry loop checking .merged state on failure so transient GitHub 504 Gateway Timeouts do not strand green Dependabot PRs.

## Why

Weekly Dependabot PRs #13 and #14 stalled on a transient GitHub API 504 during gh pr merge, and PR #15 failed Build Portal Bundle (Read-Only) with ModuleNotFoundError: No module named orjson because dependabot-portal-bundle.yml only set up Node/pnpm.
