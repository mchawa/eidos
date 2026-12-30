---
type: agent/memory
id: MEM-ABSOLUTIZE-RELATIVE-PATHS-BEFORE-OS-6641
title: Check both raw and normpath paths before resolving eidos_dir in containment
category: feedback
status: active
summary: "Never call .resolve() on eidos_dir before symlink/containment checks, and check both uncollapsed raw paths (sym_dir/../real) and os.path.normpath paths (nonexist/../sym/target) strictly below repo_root."
targets:
  entities:
    - CMP-CHANGELOG-GENERATOR
    - CMP-DELTA-ENGINE
    - CMP-AGENT-ONBOARDING
    - CMP-REPO-CONFIG
    - CMP-MEMORY-ENGINE
    - CMP-PROJECT-RESOLVER
  paths:
    - src/eidos/core/lifecycle/changelog.py
    - src/eidos/core/lifecycle/delta_engine.py
    - src/eidos/core/workspace/config.py
    - src/eidos/plugin/agents_md.py
    - src/eidos/core/lifecycle/memory/format.py
    - src/eidos/core/workspace/project.py
verified_at: "2026-12-30"
verified_commit: bad67bdecd03acd8d46c63ef78486fdf74620b84
---
# Memory: Check both raw and normpath paths before resolving eidos_dir in containment

## Guidance

When validating symlink containment before config loading or file writes: (1) never call .resolve() on eidos_dir (or recompute repo_root from a dereferenced path) before symlink/containment checks; (2) anchor relative paths against Path.cwd() without resolving symlinks and walk only segments strictly below repo_root (tolerating benign host/OS mounts above repo_root with no stop tables); and (3) check BOTH uncollapsed raw_abs (catching sym_dir/../real) AND os.path.normpath(raw_abs) (catching nonexist/../symlink/target before mkdir).

## Why

Pre-resolving eidos_dir strips symlink segments before containment runs, and lstat on nonexist/../sym returns ENOENT until mkdir creates nonexist/. Reconciled under DLT-2026-250 after retiring OS-root /tmp|/var|/etc and stop_ancestors tables.
