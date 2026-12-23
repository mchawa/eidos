---
type: agent/memory
id: MEM-GUARD-PYTHON-3-11-3-12-PATH-RESOLVE-F969
title: Use project.py symlink-loop and trailing-/** glob helpers across Python 3.11-3.15
category: feedback
status: active
summary: "Use _safe_resolve_or_none (checks errno.ELOOP for Python 3.13+ plus RuntimeError for 3.11-3.12), _safe_rel_parts, _safe_is_file, and _glob_with_py312_recursive_star in project.py."
targets:
  entities:
    - CNT-EIDOS-CORE
    - CNT-EIDOS-VCS
    - CMP-CLI-APP
    - CMP-DRIFT-DETECTOR
    - CMP-INCREMENTAL-SYNC-ENGINE
    - CMP-PORTAL-SERVER
    - CMP-PROJECT-RESOLVER
  paths:
    - src/eidos/core/workspace/project.py
    - src/eidos/vcs/snapshot.py
    - src/eidos/cli/_shared.py
    - src/eidos/core/index/sync/__init__.py
    - src/eidos/portal/server.py
verified_at: "2026-12-13"
verified_commit: 910e323a28bb1633e49de3175f3ff28bdc9640ca
---
# Memory: Use project.py symlink-loop and trailing-/** glob helpers across Python 3.11-3.15

## Guidance

Use _safe_resolve_or_none, _safe_rel_parts, _safe_is_file, and _glob_with_py312_recursive_star from eidos.core.workspace.project instead of open-coding Path.resolve() or Path.glob(). Never rely on Path.resolve(strict=False) alone to detect symlink loops.

## Why

Python 3.11-3.12 Path.resolve() raises RuntimeError on ELOOP and Path.glob('dir/**') yields only directories, whereas Python 3.13+ Path.resolve(strict=False) silently swallows ELOOP unless stat() errno.ELOOP is checked.
