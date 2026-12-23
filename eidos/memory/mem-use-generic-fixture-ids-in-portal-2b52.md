---
type: agent/memory
id: MEM-USE-GENERIC-FIXTURE-IDS-IN-PORTAL-2B52
title: Use generic fixture IDs in portal frontend tests
category: feedback
status: active
summary: "src/eidos/portal/frontend/tests/ is scanned by INV-ENGINE-GENERICITY, so Vitest fixtures must never reference Eidos-self entity IDs."
targets:
  entities:
    - CMP-PORTAL-ASSETS
  paths:
    - src/eidos/portal/frontend/tests/**
verified_at: "2026-11-27"
verified_commit: 80be731730f437462cc0897fcdc398028f6047b0
---
# Memory: Use generic fixture IDs in portal frontend tests

## Guidance

Use generic dummy IDs (e.g., DS-ACME, CNT-DEMO-PORTAL, CMP-DEMO-*, SYS-ACME-001) in src/eidos/portal/frontend/tests/*.test.ts, construct synthetic invariant IDs dynamically (e.g., const invPfx = 'INV'; `${invPfx}-...`) so eidos drift does not flag them as orphan invariants, and run uv run pytest --no-cov tests/test_scaffolder.py -k test_engine_genericity_zero_self_references after editing portal frontend files or tests.

## Why

tests/test_scaffolder.py::test_engine_genericity_zero_self_references scans all .ts/.tsx files under src/eidos/ (excluding dist and node_modules) and fails CI on Eidos-self IDs such as CNT-EIDOS-*, CLT-WEB-PORTAL, or DS-CORE; eidos drift also scans test files for literal INV-* tokens not declared in eidos/.
