---
type: agent/memory
id: MEM-PRESERVE-VENV-BIN-DIRECTORY-WITHOUT-26BF
title: Preserve .venv/bin directory without dereferencing sys.executable symlink
category: feedback
status: active
summary: "When prepending the active virtualenv bin/ or Scripts/ directory to PATH for test subprocesses, use Path(sys.executable).parent.resolve() rather than Path(sys.executable).resolve().parent so .venv/bin/python symlinks..."
targets:
  paths:
    - tests/skill_evals/**
verified_at: "2026-12-30"
verified_commit: 3c2efbf9d38195dd99495b95a7ada599e96775b0
---
# Memory: Preserve .venv/bin directory without dereferencing sys.executable symlink

## Guidance

When prepending the active virtualenv bin/ or Scripts/ directory to PATH for test subprocesses, use Path(sys.executable).parent.resolve() rather than Path(sys.executable).resolve().parent so .venv/bin/python symlinks do not jump to the base interpreter directory where console scripts like eidos are absent.

## Why

On pyenv/uv checkouts, .venv/bin/python symlinks to the base Python binary; dereferencing it drops .venv/bin/eidos from PATH in isolated /tmp sandboxes.
