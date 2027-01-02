---
type: tech/component
id: CMP-CLI-SPEC-COMMANDS
title: SpecCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/spec_commands.py
invariants:
  - id: INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT
    rule: "eidos validate MUST support -p/--path alongside positional PATH with override precedence over global -p and fail-closed rejection when both positional PATH and --path are supplied; all spec/delta/memory subcommands MUST default path to None so Click never stats an unused ./eidos."
    test_binding: "tests/test_cli_invariants.py::test_d19_validate_path_option_parity_and_conflict_rejection"
---
# Component: SpecCommands

## Responsibility
Implements `eidos validate` and the `eidos spec` subcommand group (`list`, `show`, `schema`, `create`, `delete`, `discover`) for inspecting, validating, discovering, scaffolding, and deleting living catalog specifications across all 16 non-delta living specification types (including singleton `security` / `tech/security`).

## Key Responsibilities & Collaborators
- **Root Validation (`eidos validate`, `INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT`)**: Accepts both optional positional `PATH` and `-p`/`--path` (`path: Path | None = None`, overriding global `eidos -p` and failing closed via `fail_cli` when both positional `PATH` and `--path` are passed), resolves the effective target through `resolve_cli_eidos_dir` (`CMP-CLI-APP`) or aggregates all discovered monorepo `eidos/` projects (`discover_workspace_eidos_dirs`, prefixing cross-project diagnostics via `prefix_project_item` / `prefix_project_path` and emitting `monorepo_projects` via `echo_json` in `--json`) when invoked at a monorepo root without an explicit target path, resolves `--fail-on-warnings/--no-fail-on-warnings` against `drift.fail_on_warnings` in optional `eidos/eidos.yaml` via `resolve_param_from_config` (explicit CLI flags always override config/env), wraps `SpecValidator.validate_directory` inside `cli_error_boundary` so `sqlite3.Error`/`OSError` never leak raw tracebacks under `--json`, and shares `_render_validation_report` and `_build_validation_json_payload` across single-project and monorepo modes to render Rich validation tables (including yellow advisory `warnings` when present) or indented `echo_json` JSON reports (`--json`, listing only failing documents in `documents` alongside `schema_errors`, `broken_references`, non-blocking `warnings`, and `warning_count` while preserving exit code `0` when `is_clean` is `True` unless effective `fail_on_warnings` escalates non-empty warnings to exit code `1`).
- **Living Catalog Management & Brownfield Discovery (`eidos spec`)**: Defaults `--path`/`-p` to `None` across `spec list`, `show`, `create`, and `delete`, routes `--path` discovery and path-shaped `show`/`delete` targets through `resolve_cli_workspace(..., require_exists=True)` inside `cli_error_boundary` (failing closed on missing paths, regular files, unreadable/corrupt spec files, and non-spec sibling directories so `--json` never degrades to unhandled tracebacks; auto-routing targets to their owning monorepo sub-project and failing closed with `discovered_subprojects` hints at rootless monorepos; supporting all 16 creatable living specification types including singleton `security` in `spec list --type` and `spec create`, guiding users toward non-numbered semantic living-spec IDs and exposing `--client` / `-c`, required when creating a `screen` specification, plus optional `--design-system` / `-d` for targeting a specific `DS-*` design system on `ui-component` and `client` blueprints), plus `discover` (`eidos spec discover [--path PATH] [--json]`, falling back to `get_global_cli_path()` when `--path` is omitted, gating spec-directory parent resolution strictly on `has_eidos_markers` or `eidos.yaml` so uninitialized directories scan themselves rather than their parent, and delegating to `discover_repository_blueprint` in `CMP-LIFECYCLE-SCAFFOLDER` to emit deterministic candidate containers, contracts, test roots, and unmapped source_path gaps) while enforcing strict disjoint boundaries from `eidos delta` (`_fail_is_spec_delta`) and `eidos memory` (rejecting `agent/memory` in `spec_show_cmd` directing callers to `eidos memory show <ID>`), and documenting all 18 bundled v1 schemas (including `security`) in `spec schema --help`.

## Public Surface
- `register(app: typer.Typer) -> None`, `spec_app: typer.Typer`
- `validate(target_path: Path | None, path: Path | None = None, fail_on_warnings: bool = False, json_output: bool = False) -> None`
- `spec_list_cmd(...)`, `spec_show_cmd(...)`, `spec_schema_cmd(...)`, `spec_create_cmd(...)`, `spec_delete_cmd(...)`, `spec_discover_cmd(...)`

## Design Constraints & Operational Notes
- **Disjoint Delta & Memory Rejection**: Rejects `delta/mutation` (`DLT-*`) in `eidos spec list --type delta`, `show` (directing callers specifically to `eidos delta show <ID>`), `create`, and `delete`, and rejects `agent/memory` (`MEM-*`) in `show`, `create`, and `delete` (directing callers to `eidos memory`), keeping `eidos spec`, `eidos delta`, and `eidos memory` cleanly separated.
