---
type: agent/memory
id: MEM-KEEP-VITEST-AND-RELEASE-WORKFLOW-02AB
title: Keep Vitest and release workflow_call permissions aligned with ci_plan.py
category: feedback
status: active
summary: "In tests/ci_plan.py and .github/workflows/ci.yml: (1) keep run_frontend_tests (Vitest) enabled for src/**, eidos/**, and assets/{schemas,mermaid}/** alongside run_validate_python because frontend tests walk every..."
targets:
  paths:
    - ".github/workflows/ci.yml"
    - ".github/workflows/release.yml"
    - tests/ci_plan.py
verified_at: "2026-12-11"
verified_commit: 979c90416e2dc4bb24742fb29f3a93697cc8bc2c
---
# Memory: Keep Vitest and release workflow_call permissions aligned with ci_plan.py

## Guidance

In tests/ci_plan.py and .github/workflows/ci.yml: (1) keep run_frontend_tests (Vitest) enabled for src/**, eidos/**, and assets/{schemas,mermaid}/** alongside run_validate_python because frontend tests walk every eidos/**/*.md and shell out to .venv Python eidos.portal.{generator,mermaid}; (2) always diff with git -c core.quotepath=false diff --name-only --no-renames -z so renames and non-ASCII paths cannot bypass path/dedup checks; (3) whenever ci.yml adds job permissions (e.g., actions: read, pull-requests: read on plan), grant matching permissions on release.yml run-ci or GitHub Actions rejects workflow_call with startup_failure.

## Why

Adversarial CI audit caught that portal Vitest suites exercise live Python Mermaid generation and Markdown hygiene across all eidos/**/*.md, default git diff --name-only drops rename sources and quotes non-ASCII paths, and reusable workflow_call jobs fail at startup if caller permissions are narrower than callee job permissions.
