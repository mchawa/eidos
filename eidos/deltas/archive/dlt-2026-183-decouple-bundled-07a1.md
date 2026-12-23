---
type: delta/mutation
id: DLT-2026-183-DECOUPLE-BUNDLED-07A1
title: Decouple Bundled Agent Plugin Version from CLI Engine Releases
status: applied
intent:
  kind: enabler
  motivation: "Eliminate forced per-release .eidos-manifest.json bumps and false 'outdated' eidos doctor failures in downstream repositories after CLI-only releases by giving assets/plugin_reference/ its own independent SemVer 2.0.0 file (VERSION, starting at 1.0.0) while keeping uvx hook pinning bound to the PyPI eidos-ai CLI release version."
vcs:
  branch: main
  base_commit: e4f4d44c58b4a350d7d98416cceedbe0d78feadb
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CMP-PLUGIN-VALIDATOR
  - operation: modify
    target: CMP-HOOK-MANAGER
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-PLUGIN-INSTALL-TRUTHFULNESS
---
# SpecDelta: Decouple Bundled Agent Plugin Version from CLI Engine Releases
