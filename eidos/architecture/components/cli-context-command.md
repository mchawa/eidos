---
type: tech/component
id: CMP-CLI-CONTEXT-COMMAND
title: ContextCommand
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/context_command.py
---
# Component: ContextCommand

## Responsibility
Exposes the `eidos context` CLI command for extracting token-budgeted 3-tier architectural subgraph slices (`anchor`, `guardrails`, `deep`) by file path, comma-separated paths, or quoted glob pattern, component/container ID, or natural-language task prompt.

## Key Responsibilities & Collaborators
- **Brace-Aware, Monorepo-Aware & Git-Diff Context Slice CLI Adapter (`INV-CONTEXT-GIT-DIFF-SLICING`, `INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING`, `INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING`, `INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`, `INV-CLI-SAFE-FS-CHOKEPOINT`, `INV-CLI-UNIFORM-JSON-ERROR-HARNESS`)**: Uses `workspace_path_option()` for uniform `None`/`readable=False` `--path`/`-p` defaults without raw filesystem calls, validates conflicting `--uncommitted` / `--base` / `--head` and standalone `--head` combinations via `validate_git_diff_flags` and validates `EIDOS_*` env vars fail-closed prior to clean rootless-monorepo early returns (also honoring valid `EIDOS_CONTEXT_TIER`/`EIDOS_COCHANGE_ENABLED` on empty results), parses `--file` (`-f`, splitting comma-separated values only outside `{...}` brace groups via `split_brace_aware_csv` so patterns such as `'src/**/*.{ts,tsx}'` remain intact, normalizing repo-relative paths and globs via `normalize_cli_repo_paths(..., allow_cwd_glob_fallback=True)` against `resolve_cli_repo_root`, and failing closed with `discovered_subprojects` via `ensure_single_subproject_hints` / `fail_cli` when `-f` spans multiple monorepo sub-projects), `--component`, `--task`, `--uncommitted` (`-u`), `--base` (`-b`), `--head`, `--tier`, `--semantic/--no-semantic`, `--cochange/--no-cochange`, `--json`, and `--path` options via `resolve_cli_target_files_and_workspace` and `resolve_cli_workspace(..., require_exists=True)`, auto-routes `--uncommitted`/`--base` to a single dirty monorepo sub-project via `route_git_diff_workspaces`, collects Git working-tree or branch-diff modified files via `CMP-GIT-DIFF-INSPECTOR` (`get_git_diff_files`), and delegates deduplicated subgraph extraction to `CMP-TIERED-CONTEXT-COMPRESSOR` inside `cli_error_boundary` so storage/IO errors emit structured `--json` errors.

## Public Surface
- `register(app: typer.Typer) -> None`
- `resolve_cli_target_files_and_workspace(files: list[str] | None, path: Path | None, *, json_output: bool = False) -> tuple[Path, Path, list[str] | None]`
- `context_cmd(files: list[str] | None, component: str | None, task: str | None, uncommitted: bool, base: str | None, head: str, tier: str, semantic: bool, cochange: bool, json_output: bool, path: Path | None) -> None`

## Design Constraints & Operational Notes
- **Dual Markdown / JSON Output**: Emits token-budgeted Markdown by default or `orjson`-serialized JSON when `--json` is passed.
