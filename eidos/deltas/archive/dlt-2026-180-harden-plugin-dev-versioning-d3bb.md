---
type: delta/mutation
id: DLT-2026-180-HARDEN-PLUGIN-DEV-VERSIONING-D3BB
title: "Harden Plugin Dev Versioning, Uniform Symlink Safety, Config Clarity, and Centrality-Ranked Repo Map"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate false eidos doctor outdated failures on editable .devN checkouts, remove Eidos-only .agents/skills symlink special-casing for uniform symlink refusal, ensure POSIX trailing newlines in .eidos-manifest.json, clarify workspace.tests.exclude vs workspace.exclude and .gitignore guidance, and rank repo-map truncation by architectural centrality and public surface richness instead of alphabetical path cutoff."
vcs:
  branch: main
  base_commit: 1190a734a9ab429f224f5fb2141a58ae6ac14a4b
mutations:
  - operation: modify
    target: CMP-PLUGIN-INSTALLER
  - operation: modify
    target: CNT-EIDOS-PLUGIN
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: modify
    target: INV-PLUGIN-INSTALL-TRUTHFULNESS
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: modify
    target: INV-INDEX-AI-REPO-MAP-BUDGET
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
---
# SpecDelta: Harden Plugin Dev Versioning, Uniform Symlink Safety, Config Clarity, and Centrality-Ranked Repo Map
