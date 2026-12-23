---
type: tech/component
id: CMP-CLI-SPEC-COMMANDS
title: SpecCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/spec_commands.py
---
# Component: SpecCommands

## Responsibility
Implements `eidos validate` and the `eidos spec` subcommand group (`list`, `show`, `schema`, `create`, `delete`, `discover`) for inspecting, validating, discovering, scaffolding, and deleting living catalog specifications across all 15 non-delta specification types.

## Key Responsibilities & Collaborators
- **Root Validation (`eidos validate`)**: Resolves `target_path` through `resolve_cli_eidos_dir` (`CMP-CLI-APP`) or aggregates all discovered monorepo `eidos/` projects (`discover_workspace_eidos_dirs`, prefixing cross-project diagnostics via `prefix_project_item` / `prefix_project_path` and emitting `monorepo_projects` via `echo_json` in `--json`) when invoked at a monorepo root without an explicit `target_path`, resolves `--fail-on-warnings/--no-fail-on-warnings` against `drift.fail_on_warnings` in optional `eidos/eidos.yaml` via `resolve_param_from_config` (explicit CLI flags always override config/env), invokes `CMP-SPEC-VALIDATOR` (`SpecValidator.validate_directory`), and shares `_render_validation_report` and `_build_validation_json_payload` across single-project and monorepo modes to render Rich validation tables (including yellow advisory `warnings` when present) or indented `echo_json` JSON reports (`--json`, listing only failing documents in `documents` alongside `schema_errors`, `broken_references`, non-blocking `warnings`, and `warning_count` while preserving exit code `0` when `is_clean` is `True` unless effective `fail_on_warnings` escalates non-empty warnings to exit code `1`).
- **Living Catalog Management & Brownfield Discovery (`eidos spec`)**: Routes `--path` discovery and path-shaped `show`/`delete` targets through `resolve_cli_workspace(..., require_exists=True)` (failing closed on missing paths, regular files, and non-spec sibling directories and catching `(ValueError, OSError)` in `spec list` so `--json` never degrades to unhandled `NotADirectoryError` tracebacks; auto-routing targets to their owning monorepo sub-project and failing closed with `discovered_subprojects` hints at rootless monorepos; guiding users toward non-numbered semantic living-spec IDs and exposing `--client` / `-c`, required when creating a `screen` specification, plus optional `--design-system` / `-d` for targeting a specific `DS-*` design system on `ui-component` and `client` blueprints), plus `discover` (`eidos spec discover [--path PATH] [--json]`, falling back to `get_global_cli_path()` when `--path` is omitted and delegating to `discover_repository_blueprint` in `CMP-LIFECYCLE-SCAFFOLDER` to emit deterministic candidate containers, contracts, test roots, and unmapped source_path gaps) while enforcing a strict disjoint boundary from `eidos delta` (`_fail_is_spec_delta`).

## Public Surface
- `register(app: typer.Typer) -> None`, `spec_app: typer.Typer`
- `validate(target_path: Path | None, fail_on_warnings: bool = False, json_output: bool = False) -> None`
- `spec_list_cmd(...)`, `spec_show_cmd(...)`, `spec_schema_cmd(...)`, `spec_create_cmd(...)`, `spec_delete_cmd(...)`, `spec_discover_cmd(...)`

## Design Constraints & Operational Notes
- **Disjoint Delta Rejection**: Rejects `delta/mutation` (`DLT-*`) in `eidos spec list --type delta`, `show` (directing callers specifically to `eidos delta show <ID>`), `create`, and `delete`, keeping `eidos spec` and `eidos delta` cleanly separated.
