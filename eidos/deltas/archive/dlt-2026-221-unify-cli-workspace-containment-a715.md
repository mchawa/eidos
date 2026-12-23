---
type: delta/mutation
id: DLT-2026-221-UNIFY-CLI-WORKSPACE-CONTAINMENT-A715
title: Unify CLI Workspace Containment Behind Fail-Closed CliWorkspace and Hostile Matrix Tests
status: applied
intent:
  kind: enabler
  motivation: "Replace piecemeal per-command CLI symlink patches with containment by construction: individual Typer subcommands currently stitch together require_cli_eidos_dir, reject_symlinked_cli_eidos_dir, resolve_cli_repo_root, _resolve_cli_config_roots, load_cli_repo_config, and load_repo_config_with_errors over bare Path values, repeatedly causing symlink containment omissions (context, init, portal _resolve_portal_roots) and resolved-vs-unresolved Path mismatches on valid non-git projects beneath benign mount symlinks."
vcs:
  branch: main
  base_commit: 07f5d8bec3bea1ef985a6615eb77412cc386e1ad
mutations:
  - operation: modify
    target: CMP-CLI-APP
  - operation: add
    target: INV-CLI-WORKSPACE-CHOKEPOINT-ENFORCEMENT
  - operation: add
    target: INV-CLI-HOSTILE-WORKSPACE-MATRIX
---
# SpecDelta: Unify CLI Workspace Containment Behind Fail-Closed CliWorkspace and Hostile Matrix Tests
