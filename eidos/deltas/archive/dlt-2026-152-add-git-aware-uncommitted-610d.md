---
type: delta/mutation
id: DLT-2026-152-ADD-GIT-AWARE-UNCOMMITTED-610D
title: Add Git-Aware Uncommitted and Base Diff Slicing to eidos context
status: applied
intent:
  kind: feature
  motivation: "Engineers and AI agents inspecting active changes currently have to run git status or git diff manually, parse modified filenames, and pass comma-separated paths to eidos context -f; adding --uncommitted and --base options directly to eidos context enables single-command deduplicated guardrails context slicing over any working tree or branch diff."
vcs:
  branch: main
  base_commit: 7106d5477b53ace59adfe4ed4b141a9bfc0ee951
mutations:
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CTR-EIDOS-CLI
  - operation: modify
    target: CMP-DOCS-USER-GUIDES
  - operation: modify
    target: CAP-AGENT-001
  - operation: add
    target: INV-CONTEXT-GIT-DIFF-SLICING
---
# SpecDelta: Add Git-Aware Uncommitted and Base Diff Slicing to eidos context
