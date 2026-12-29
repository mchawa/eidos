---
type: tech/component
id: CMP-CLI-PORTAL-COMMANDS
title: PortalCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/portal_commands.py
---
# Component: PortalCommands

## Responsibility
Implements the `eidos portal` subcommand group (`serve`, `build`) for launching the interactive local Living Architecture Web Portal or compiling a self-contained static site bundle.

## Key Responsibilities & Collaborators
- **Portal Server & Builder Dispatch**: Resolves the `eidos/` directory via `CMP-CLI-APP` (`resolve_cli_workspace(..., allow_portal_ascent=True)`, emitting Rich markup-escaped missing-directory errors via `fail_cli`), loads optional `eidos/eidos.yaml` defaults for `portal.serve.{host,port,open_browser}` (exposing `--open/--no-open` on `eidos portal serve`, validating effective `port` within `0..65535`, and catching `ValueError`/`OverflowError`/`OSError`/`sqlite3.Error` errors via `cli_error_boundary`) and `portal.build.{out_dir,single_file}` (exposing `--single-file/--no-single-file` on `eidos portal build`, rejecting empty/whitespace `--out` values via `_parse_out_dir` and rejecting repository-root `--out` directories via `fail_cli` before writing, and wrapping builds inside `cli_error_boundary`) via `resolve_param_from_config` so explicit CLI options always override config values, and delegates live HTTP/SSE serving (`eidos portal serve`) to `CMP-PORTAL-SERVER` and chunked or `--single-file` static compilation (`eidos portal build`) to `CMP-PORTAL-BUILDER`.

## Public Surface
- `portal_app: typer.Typer`
- `serve_cmd(target_path: Path | None, host: str, port: int, open_browser: bool) -> None`
- `build_site_cmd(target_path: Path | None, out_dir: Path, single_file: bool) -> None`

## Design Constraints & Operational Notes
- **Zero-Node Runtime Execution (`INV-PORTAL-ZERO-NODE-DEP`)**: Both `serve` and `build` run strictly from pre-compiled assets via `CMP-PORTAL-ASSETS` without requiring Node.js at runtime.
