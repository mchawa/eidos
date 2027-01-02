---
type: tech/component
id: CMP-CLI-INIT-COMMAND
title: InitCommand
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/init_command.py
invariants:
  - id: INV-CLI-INIT-COMMAND-IDEMPOTENCY
    rule: "eidos init (CMP-CLI-INIT-COMMAND) must enforce non-destructive re-initialization without --force, accept cache-only eidos/.cache directories without --force, normalize trailing eidos target paths to prevent nested eidos/eidos trees, preserve existing system.md on --force without --title, fail closed with exit code 1 on unsupported --ci providers, default to --agents-md projecting target-free root AGENTS.md and conditional CLAUDE.md @AGENTS.md imports (strictly when CLAUDE.md or .claude/ exists) while honoring --no-agents-md opt-out, preserving hand-edited or malformed blocks safely, and failing cleanly on read-only AGENTS.md OSError."
    test_binding: "tests/test_cli_init_delta_invariants.py::test_cli_init_command_idempotency_and_path_normalization"
---
# Component: InitCommand

## Responsibility
Exposes the `eidos init` CLI command for bootstrapping repositories with the living specification directory skeleton, baseline `system.md` descriptor, default `security.md` (`tech/security`, `status: draft`) security scope blueprint, and canonical root `AGENTS.md` (plus conditional `CLAUDE.md`) managed onboarding blocks.

## Key Responsibilities & Collaborators
- **Repository Onboarding CLI (`INV-CLI-SAFE-FS-CHOKEPOINT`)**: Parses `[PATH]` (falling back to `get_global_cli_path()` when omitted, avoiding raw filesystem calls outside safe wrappers), `--title`, `--force`, optional `--ci` (`github` | `gitlab`), and `--agents-md/--no-agents-md` (default `--agents-md`), validates workspace containment via `resolve_cli_workspace` (`CMP-CLI-APP`), delegates skeleton generation (including default `eidos/security.md`), turnkey CI workflow scaffolding, and immediate schema validation to `CMP-REPO-INITIALIZER` (`init_repository`), delegates target-free root `AGENTS.md` (with monorepo sub-project paths) and conditional `CLAUDE.md` `@AGENTS.md` projection (strictly when `CLAUDE.md` or `.claude/` exists) to `CMP-AGENT-ONBOARDING` (`project_agents_md_block`, `project_claude_import_block`, `should_project_claude_import`, `resolve_plugin_root`), emits Rich markup-escaped initialization or read-only `OSError` errors via `CMP-CLI-APP` (`fail_cli`), and prints next-step guidance referencing `eidos/system.md`, `eidos/security.md`, and `npx skills add mchawa/eidos` (or `uvx npx-skills add mchawa/eidos`) for installing the Agent Skill.

## Public Surface
- `register(app: typer.Typer) -> None`
- `init_cmd(target_path: Path | None, title: str | None, force: bool, ci: str | None = None, agents_md: bool = True) -> None`

## Design Constraints & Operational Notes
- **Safe Default Execution (`INV-CLI-INIT-COMMAND-IDEMPOTENCY`)**: Exits with code `1` if `eidos/` is already populated and `--force` is not supplied, accepts cache-only `eidos/.cache/` directories without `--force`, preserves existing `system.md` and `security.md` on `--force` without `--title`, fails closed on unsupported `--ci` providers, normalizes a target path ending in `eidos` to its parent project directory so `eidos init eidos` never nests `eidos/eidos/`, and never overwrites `BlockStatus.MALFORMED` blocks even under `--force`.
