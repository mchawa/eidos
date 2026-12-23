---
type: tech/component
id: CMP-CLI-DRIFT-COMMANDS
title: DriftCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/drift_commands.py
---
# Component: DriftCommands

## Responsibility
Exposes the `eidos drift` CLI command for verifying zero specification-to-code drift, schema validity, and static invariant test-binding coverage across uncommitted working trees or Git commit ranges.

## Key Responsibilities & Collaborators
- **Drift Gate CLI Adapter & Monorepo Multi-Subproject Routing (`INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING`, `INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`)**: Rejects conflicting `--uncommitted` + `--base` or `--uncommitted` + `--head` combinations via `validate_git_diff_flags(..., allow_standalone_head=True)` while preserving standalone `--head` against auto-detected default base, resolves repository, monorepo sub-project, and specification roots via `CMP-CLI-APP` (`resolve_cli_workspace`, `route_git_diff_workspaces`, `fail_cli`); when invoked from a monorepo root without an explicit `--path`, auto-routes to the single dirty sub-project (annotating `project_root` / `eidos_dir`) or aggregates all dirty (or discovered rootless) projects under `monorepo_projects` so nested sub-project drift never produces a false-green root pass; loads optional `eidos/eidos.yaml` defaults (strictly from `--head` on commit-range runs, or working tree on `--uncommitted` runs) and resolves `--strict/--no-strict`, `--warn-only/--no-warn-only`, and `--fail-on-warnings/--no-fail-on-warnings` via `resolve_param_from_config` so explicit CLI flags override `EIDOS_*` env vars and config values, invokes `CMP-DRIFT-DETECTOR` (`detect_drift` with effective strict enforcement, which synthesizes remediation via `build_drift_remediation`), and renders Rich terminal diagnostics (distinguishing `structural_code_files` and `body_only_code_files`, listing `schema_errors` and `broken_references`, and surfacing blocking `boundary_violations` alongside advisory `ratchet_shrink_candidates`, non-blocking `validation_warnings`, diff-scoped `ready_to_apply_deltas`—escalating all non-empty `validation_warnings` and `ready_to_apply_deltas` to exit code `1` when effective `fail_on_warnings` is set without effective `warn_only`—and strictly non-blocking advisory `untouched_consumers`, 1-hop `cross_layer_review` spec ripple nudges, diff-scoped `affected_memories`, and diff-scoped `affected_tests` hints that never fail exit code `0` or `--fail-on-warnings`) or `echo_json` JSON payloads (`--json`, including `"validation_warnings"`, `"ready_to_apply_deltas"`, `"untouched_consumers"`, `"cross_layer_review"`, `"affected_memories"`, `"affected_tests"`, and `"monorepo_projects"` aggregating prefixed items, `cross_layer_review`, and `affected_tests` via `prefix_project_item` and `prefix_project_path` when multiple monorepo projects are evaluated).

## Public Surface
- `register(app: typer.Typer) -> None`
- `drift_cmd(base: str | None, head: str, uncommitted: bool, path: Path | None, warn_only: bool, fail_on_warnings: bool, strict: bool, json_output: bool) -> None`

## Design Constraints & Operational Notes
- **Fail-Closed Exit Semantics**: Exits with code `1` whenever schema validation errors, uncovered/orphan invariants, unmapped structural code files (or uncovered `body_only_code_files` under `--strict`), unverified SpecDelta targets, conflicting `--uncommitted` + `--base`/`--head` flags, or invalid `--base` Git references (`GitResolutionError`) are encountered.
