---
type: agent/memory
id: MEM-ABSOLUTIZE-RELATIVE-PATHS-BEFORE-OS-6641
title: Absolutize relative paths before OS-root tmp/var/etc symlink exemptions
category: feedback
status: active
summary: "When walking parent directories for symlink containment checks with an OS-root exemption for /tmp, /var, or /etc (macOS private symlinks), always anchor relative paths against Path.cwd() without resolving symlinks and..."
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
verified_at: "2026-12-11"
verified_commit: e35862aae6c3ffc64554dea33c8e1f9f7ec3832e
---
# Memory: Absolutize relative paths before OS-root tmp/var/etc symlink exemptions

## Guidance

When validating symlink containment before config loading or file writes: (1) never call .resolve() on eidos_dir (or recompute repo_root from a dereferenced path) before symlink/containment checks; (2) anchor relative paths against Path.cwd() without resolving symlinks and require anc.is_absolute() before applying OS-root /tmp, /var, /etc exemptions; (3) check BOTH uncollapsed raw_abs (catching sym_dir/../real) AND os.path.normpath(raw_abs) (catching nonexist/../symlink/target before mkdir); and (4) check trusted stop_ancestors (HOME/TMPDIR/cwd) before anc.is_symlink().

## Why

In pathlib, Path('tmp').parent == Path(Path('tmp').anchor) is True so relative ./tmp symlinks bypass ancestor walks; lstat on nonexist/../tmp/eidos returns ENOENT and misses the ./tmp symlink until mkdir creates nonexist/; and pre-resolving eidos_dir strips all symlink segments before load_repo_config_with_errors() runs.
