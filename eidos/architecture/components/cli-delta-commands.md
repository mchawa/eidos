---
type: tech/component
id: CMP-CLI-DELTA-COMMANDS
title: DeltaCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/delta_commands.py
invariants:
  - id: INV-CLI-DELTA-COMMANDS-LIFECYCLE-GUARDS
    rule: "eidos delta subcommands (CMP-CLI-DELTA-COMMANDS) must reject non-delta living specs across show/delete, inspect both active and archived SpecDeltas via show/status, gate eidos delta apply on mutation verification by default (--verify) with exit code 1 on unverified targets, and emit pure JSON error envelopes under --json."
    test_binding: "tests/test_cli_init_delta_invariants.py::test_cli_delta_commands_lifecycle_guards_and_json_envelope"
---
# Component: DeltaCommands

## Responsibility
Implements the `eidos delta` subcommand group (`status`, `list`, `show`, `create`, `verify`, `conflicts`, `audit`, `apply`, `delete`, `archive`, `changelog`) for managing and inspecting the SpecDelta (`DLT-*`) architectural mutation lifecycle.

## Key Responsibilities & Collaborators
- **SpecDelta Inspection & Lifecycle Orchestration**: Defaults `--path`/`-p` to `None` across all subcommands (preventing Click/Typer from eagerly stating an unused `./eidos` when global `-p` or monorepo auto-routing applies), routes `--path` discovery and path-shaped `show`/`verify`/`apply`/`audit`/`status`/`delete` targets through `resolve_cli_workspace(..., require_exists=True)` (`CMP-CLI-APP`, auto-routing targets to their owning monorepo sub-project and failing closed via `fail_cli` / `echo_json` on missing paths, regular files, non-spec sibling directories, or rootless monorepos), validates `--status` in `delta list` against `VALID_DELTA_STATUSES` plus `"active"`, rejects empty-string positional arguments in `delta_status_cmd` via explicit `is not None` checks (so `delta status <id> ""` and `delta status "" <status>` fail closed with exit code `1` and structured JSON rather than silently falling back to inspection/dashboard output), bounds `--keep-recent` in `delta archive` against `MAX_SAFE_CLI_INT`, wraps storage/SQLite/IO operations across `list`, `apply`, `status`, `conflicts`, `archive`, and `changelog` inside `cli_error_boundary` so `--json` always emits structured error envelopes, shares `_resolve_delta_doc_or_fail(..., include_archived=True)` across `delta_show_cmd` (`eidos delta show`) and `delta_status_cmd` (`eidos delta status`) to inspect both active (`eidos/deltas/`) and archived (`eidos/deltas/archive/`) SpecDeltas in Rich or `--json` format while failing closed on unreadable or corrupt SpecDelta files, preserving the actual on-disk `status` alongside `requested_status` when a `delta status` transition is rejected, and preserving the disjoint `spec`/`delta` boundary, exposes `delta_conflicts_cmd` (`eidos delta conflicts`) to detect parallel target and 1-hop blast-radius overlaps across open SpecDeltas (`INV-DELTA-PARALLEL-CONFLICT-DETECTION`), and delegates blueprint creation, status transitions, mutation verification, in-place application, deletion, and two-tier archive slimming to `CMP-DELTA-ENGINE`.
- **Deletion Auditing & Changelog Generation**: Delegates reverse-dependency leak auditing (`eidos delta audit`) to `CMP-DELTA-AUDITOR` and Keep a Changelog generation (`eidos delta changelog`, attaching a custom `--output` parser rejecting empty, whitespace-only, and NUL-byte paths with exit code `1` alongside rejecting conflicting `--stdout` + `--output` or explicit `--docs/--no-docs` combinations) to `CMP-CHANGELOG-GENERATOR`.

## Public Surface
- `delta_app: typer.Typer`
- `delta_status_cmd(...)`, `delta_list_cmd(...)`, `delta_show_cmd(...)`, `delta_create_cmd(...)`, `delta_verify_cmd(...)`, `delta_conflicts_cmd(...)`, `delta_audit_cmd(...)`, `delta_apply_cmd(...)`, `delta_delete_cmd(...)`, `delta_archive_cmd(...)`, `delta_changelog_cmd(...)`

## Design Constraints & Operational Notes
- **Verify-Gated Application (`INV-CLI-DELTA-COMMANDS-LIFECYCLE-GUARDS`, `INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`)**: `eidos delta apply` runs post-condition verification by default (`--verify/--no-verify`) and exits with code `1` if any declared mutation is unverified, while `show`/`delete` reject living specs, read/inspect subcommands fail closed on missing/non-spec `--path`, and `--json` errors emit pure JSON envelopes.
