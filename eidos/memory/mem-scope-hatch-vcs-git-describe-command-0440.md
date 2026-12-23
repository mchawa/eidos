---
type: agent/memory
id: MEM-SCOPE-HATCH-VCS-GIT-DESCRIBE-COMMAND-0440
title: "Scope hatch-vcs git_describe_command to v[0-9]* release tags in pyproject.toml"
category: feedback
status: active
summary: "Keep --match v[0-9]* in [tool.hatch.version.raw-options].git_describe_command so non-release DevContainer Feature tags (feature_eidos_*) never crash hatch-vcs builds."
targets:
  entities:
    - CNT-EIDOS-CORE
  paths:
    - pyproject.toml
verified_at: "2026-12-13"
verified_commit: 910e323a28bb1633e49de3175f3ff28bdc9640ca
---
# Memory: Scope hatch-vcs git_describe_command to v[0-9]* release tags in pyproject.toml

## Guidance

Keep git_describe_command = ["git", "describe", "--dirty", "--tags", "--long", "--match", "v[0-9]*"] under [tool.hatch.version.raw-options] in pyproject.toml.

## Why

setuptools-scm defaults to --match *[0-9]*, which matches DevContainer Feature tags such as feature_eidos_1.0.2 and raises ValueError: Can't parse version from tag during wheel/sdist builds and CI.
