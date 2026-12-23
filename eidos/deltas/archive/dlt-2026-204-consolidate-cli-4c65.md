---
type: delta/mutation
id: DLT-2026-204-CONSOLIDATE-CLI-4C65
title: "Consolidate CLI Error Formatting, Workspace Routing, and Report Rendering"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate ~35 raw orjson/typer.echo calls bypassing echo_json, ~28 duplicated dual-mode JSON/Rich error-exit blocks (several omitting rich.markup.escape on [id] paths), duplicated repo-root and monorepo subproject routing preambles across src/eidos/cli/*.py, duplicated monorepo vs single-project eidos validate rendering, naive comma splitting in affected-tests --file, and missing include_archived=True resolution in eidos delta status."
vcs:
  branch: main
  base_commit: ecc58bd69ce5abe1aca53c4590a8bd0355a91869
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: modify
    target: CMP-CLI-CONFIG-COMMANDS
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
  - operation: modify
    target: CMP-CLI-DOCTOR-COMMANDS
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
  - operation: modify
    target: CMP-CLI-INIT-COMMAND
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
  - operation: modify
    target: CMP-CLI-PLUGIN-COMMANDS
  - operation: modify
    target: CMP-CLI-PORTAL-COMMANDS
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
  - operation: modify
    target: CAP-AGENT-ADAPTER
  - operation: add
    target: INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING
---
# SpecDelta: Consolidate CLI Error Formatting, Workspace Routing, and Report Rendering
