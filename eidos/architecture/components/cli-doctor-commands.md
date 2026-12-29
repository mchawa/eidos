---
type: tech/component
id: CMP-CLI-DOCTOR-COMMANDS
title: DoctorCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/doctor_commands.py
---
# Component: DoctorCommands

## Responsibility
Exposes `eidos doctor` (including root `AGENTS.md` onboarding governance verification) for workspace environment, PyPI CLI release currency, Git, SQLite index, and Agent Skills health diagnostics.

## Key Responsibilities & Collaborators
- **Workspace, Skew & Onboarding Diagnostics (`eidos doctor`, `INV-CLI-SAFE-FS-CHOKEPOINT`, `INV-CLI-UNIFORM-JSON-ERROR-HARNESS`)**: Uses `workspace_path_option()` for uniform `None`/`readable=False` `--path`/`-p` defaults and routes all filesystem checks and workspace root resolution through `resolve_cli_workspace` (`CMP-CLI-APP`), failing closed via `fail_cli` when an explicit `--path` / global `-p` (without symlink issues) does not exist or is not a directory (while still allowing uninitialized repository directories to report `UNINITIALIZED` living specs), emits `--json` payloads via `echo_json`, inspects optional `eidos/eidos.yaml` via `CMP-REPO-CONFIG` (`checks.repo_config`, reporting `absent` or `valid` as OK and `invalid` as a blocking exit code `1` failure), verifies Python runtime, non-blocking PyPI CLI release update status (`check_cli_update_status` honoring `doctor.updates_check` via `allow_network`), Git binary availability, `eidos/` specification validity (`CMP-SPEC-VALIDATOR`, surfacing `invalid_docs`, `schema_error_count`, `broken_reference_count`, `warning_count`, and an actionable `detail` hint to run `eidos validate` on failures), SQLite index synchronization (`CMP-GRAPH-STORAGE`), non-blocking semantic index health (`checks.semantic_index` via `_check_semantic_index`, surfacing config-aware `max_inline_refresh` `stale` or `incomplete` advisories without failing `healthy` or exit code `0`), root `AGENTS.md` managed-block integrity (`checks.agents_md` via `CMP-AGENT-ONBOARDING` `read_managed_block` whenever `skills-lock.json` tracks `"eidos"` or installed Agent Skills exist, directing missing/wiped recovery to `eidos init --force` and malformed markers to manual repair), non-blocking open SpecDelta verification readiness (`checks.open_deltas`, delegating to `CMP-DELTA-ENGINE` `is_delta_ready_to_apply` with `SpecValidator` `schema_errors` exclusion to flag schema-valid open `proposed`/`in_review`/`approved` deltas whose mutations are already verified on disk as `ready_to_apply`), non-blocking team operational memory health (`checks.team_memories` via `_check_team_memories` delegating to `CMP-MEMORY-ENGINE` `list_memories`, reporting `clean` / `empty` / `needs_review` with `total_active`, `fresh`, `stale`, `expired`, and `unverifiable` counts without failing `healthy` or exit code `0`), and bidirectional Agent Skill skew (`checks.agent_plugin` via `CMP-AGENT-ONBOARDING` `check_plugin_version_status` emitting clean keys `expected_version`, `installed_version`, `min_cli_version`, `cli_version`, `skill_path`, `status`, `status_text`, blocking with exit code `1` on `outdated`, `cli_too_old`, and `invalid`, and staying non-blocking with exit code `0` on `up_to_date`, `newer`, and `not_installed` while advising `npx skills` / `uvx npx-skills` / `uv tool upgrade eidos-ai`).

## Public Surface
- `register(app: typer.Typer) -> None`
- `doctor_cmd(path: Path | None, json_output: bool) -> None`
