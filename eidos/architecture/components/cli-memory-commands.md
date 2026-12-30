---
type: tech/component
id: CMP-CLI-MEMORY-COMMANDS
title: MemoryCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/memory_commands.py
---
# Component: MemoryCommands

## Responsibility
Implements the 9-subcommand `eidos memory` CLI group (`add`, `update`, `list`, `search`, `show`, `verify`, `archive`, `audit`, `promote`) as a thin Typer presentation adapter over `CMP-MEMORY-ENGINE` (with `--from-diff` uncommitted file collection via `CMP-GIT-DIFF-INSPECTOR`) with Rich tables/panels and machine-readable `--json` outputs (`CTR-EIDOS-CLI`, `INV-MEMORY-CLI-AND-SKILL-PARITY`).

## Key Responsibilities & Collaborators
- **Team Memory CRUD & Lifecycle Presentation**: Routes workspace and target resolution through `CMP-CLI-APP` (`resolve_cli_workspace` with `require_exists=True` across read/update/lifecycle subcommands `list`, `search`, `show`, `update`, `verify`, `archive`, `audit`, `promote`, `normalize_cli_repo_paths(..., allow_cwd_glob_fallback=True)` in `add` and `update` so CWD-relative `--file` globs normalize cleanly from subdirectories, `ensure_single_subproject_hints`, `route_git_diff_workspaces` with `exclude_memory=True` on `--from-diff` so uncommitted memory files in another root never cause false multi-subproject routing errors, `echo_json`, and `fail_cli`—auto-routing `--file`, `--from-diff`, and path-shaped `show`/`update`/`verify`/`archive`/`promote` targets to their owning monorepo sub-project with sub-project-relative path normalization and failing closed with `discovered_subprojects` hints when spanning multiple sub-projects or invoked at a rootless monorepo), shares `_print_memory_write_summary` across `add` and `update`, and delegates memory creation (`add`, with optional `--summary`, `--auto-entities/--no-auto-entities` default `true`, and `--from-diff` resolving existing non-memory uncommitted files via `CMP-GIT-DIFF-INSPECTOR`), in-place updating (`update`, supporting partial frontmatter/body edits, `--replace-targets`, `--auto-entities/--no-auto-entities`, `--expires`/`--clear-expires`, and `--status`), filtered listing (`list`), BM25/Hybrid search (`search`), inspection (`show`), freshness re-verification (`verify`), archival (`archive`), non-blocking auditing (`audit`, always exit code `0`), and verified graduation (`promote`) to `CMP-MEMORY-ENGINE`.
- **Consistent CLI Ergonomics**: Defaults `--path`/`-p` to `None` across all 9 `eidos memory` subcommands (so global `-p` and monorepo auto-routing never stat an unused `./eidos`), uses `--file`/`-f` for target file paths/globs and `--entity`/`-e` for target Eidos entity IDs while reserving `--path`/`-p` for the governing `eidos/` specifications directory across every subcommand, validates `memory search --limit` manually against `1..MAX_SAFE_CLI_INT` (replacing Click `min=1` so `<= 0` and overflowing values emit exit code `1` with structured `--json` error envelopes rather than Click exit code `2`), and wraps storage/SQLite/IO calls via `cli_error_boundary` so `--json` error envelopes never degrade to raw tracebacks.

## Public Surface
- `memory_app: typer.Typer`
- `memory_add_cmd(...)`, `memory_update_cmd(...)`, `memory_list_cmd(...)`, `memory_search_cmd(...)`, `memory_show_cmd(...)`
- `memory_verify_cmd(...)`, `memory_archive_cmd(...)`, `memory_audit_cmd(...)`, `memory_promote_cmd(...)`

## Design Constraints & Operational Notes
- **Strictly Non-Blocking Audit Exit Code**: `eidos memory audit` always returns exit code `0` even when stale, expired, duplicate, or overlapping memories exist so memory staleness never blocks CI pipelines.
