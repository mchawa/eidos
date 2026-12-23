---
type: agent/memory
id: MEM-USE-PYTEST-NO-COV-FOR-FAST-TARGETED-2BB9
title: Use pytest --no-cov for fast targeted runs and check diff coverage
category: feedback
status: active
summary: "Use 'uv run pytest --no-cov' for fast targeted runs and run check_diff_coverage.py with --cov=src/eidos before completing code edits."
targets:
  paths:
    - pyproject.toml
    - tests/check_diff_coverage.py
verified_at: "2026-12-05"
verified_commit: 21454958c11d727699958a425756e66d2b368629
---
# Memory: Use pytest --no-cov for fast targeted runs and check diff coverage

## Guidance

Pass --no-cov to uv run pytest for fast targeted runs; before finishing edits under src/eidos/, run COVERAGE_CORE=ctrace uv run pytest -n 12 --cov=src/eidos --cov-report=json:coverage.json and uv run python tests/check_diff_coverage.py (checking both >=90% diff coverage and >90% per-file statement coverage), and append '# eidos:fixture' on every synthetic INV-* test line.

## Why

On Python 3.14 with xdist, COVERAGE_CORE=sysmon triggers CPython SystemError inside C extensions (orjson/rich), -n 12 prevents 48-worker I/O timeouts, and unannotated synthetic INV-* tokens fail live-repo orphan_invariants checks.
