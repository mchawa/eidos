---
type: agent/memory
id: MEM-TEST-REAL-SUBPROCESS-AND-EXTERNAL-512C
title: Test real subprocess and external boundaries without silent swallows
category: feedback
status: active
summary: Never embed multi-statement control flow in python -c strings (call an importable function); never pass stderr=subprocess.DEVNULL to subprocess.Popen (log to eidos/.cache/*.log and surface errors in status/doctor)...
targets:
  entities:
    - CMP-SEMANTIC-EMBEDDING-ENGINE
  paths:
    - src/eidos/core/index/semantic/__init__.py
    - tests/smoke_wheel_e2e.py
    - tests/test_validator.py
    - ".github/workflows/ci.yml"
verified_at: "2026-12-05"
verified_commit: 8bd59a00f5c38ab61a1fd47dc1c4516c0696169c
---
# Memory: Test real subprocess and external boundaries without silent swallows

## Guidance

Never embed multi-statement control flow in python -c strings (call an importable function); never pass stderr=subprocess.DEVNULL to subprocess.Popen (log to eidos/.cache/*.log, flush stderr BEFORE releasing lockfiles, and surface errors in status/doctor); never use silent except Exception: pass or contextlib.suppress(Exception) outside __del__; pair mocked process/IO/CLI boundary unit tests with at least one unmocked subprocess or wheel E2E test (tests/smoke_wheel_e2e.py) and await Popen.wait() before mutating shared worker log files.

## Why

A SyntaxError inside a python -c string literal bypassed 91%+ statement coverage for a month because subprocess.Popen was mocked and stderr went to DEVNULL; enforced by tests/test_validator.py::test_no_silent_broad_except_or_devnull_worker_subprocesses and CI wheel-e2e.
