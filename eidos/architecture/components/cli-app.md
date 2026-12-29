---
type: tech/component
id: CMP-CLI-APP
title: CliApp
container: CNT-EIDOS-CLI
status: active
source_path:
  - src/eidos/cli/main.py
  - src/eidos/cli/_shared.py
  - src/eidos/cli/_workspace.py
decisions:
  - id: DEC-CLI-LAZY-SUBCOMMAND-DISPATCH
    title: "Lazy TyperGroup Subcommand Dispatch Over Persistent Daemons"
    decision: "Mount LAZY_SUBCOMMANDS and LAZY_ROOT_COMMANDS via LazyTyperGroup(TyperGroup) using help stubs and PEP 562 deferred package exports."
    rationale: "Cuts cold CLI startup latency 4-5x with 0 MB idle RSS (EXP-2026-007) while preserving CliRunner and CTR-EIDOS-CLI parity."
    rejected_alternatives:
      - option: "Persistent stdio daemon"
        reason_rejected: "Holds ~76 MB VmRSS and was rejected in EXP-2026-007."
    graduated_from: DLT-2026-206-ACCELERATE-CLI-STARTUP-VIA-86B8
  - id: DEC-CLI-FAIL-CLOSED-WORKSPACE-CHOKEPOINT
    title: "Single Fail-Closed CliWorkspace Chokepoint"
    decision: "Route all CLI workspace discovery, symlink containment, portal ascent, and repo-config loading through resolve_cli_workspace and route_git_diff_workspaces in src/eidos/cli/_workspace.py."
    rationale: "Enforces fail-closed symlink containment and mount-parent alignment by construction across all 11 CLI command modules while keeping _shared.py < 800 LOC and lazy startup intact."
    rejected_alternatives:
      - option: "Per-subcommand opt-in symlink guards"
        reason_rejected: "Allowed individual commands to omit symlink or Path-resolution checks."
      - option: "Process-global os.chdir"
        reason_rejected: "Unsafe under concurrent CliRunner runs and breaks relative diagnostics."
      - option: "Keeping workspace code inside _shared.py"
        reason_rejected: "Bloated _shared.py past 1,100 LOC."
    graduated_from: DLT-2026-221-UNIFY-CLI-WORKSPACE-CONTAINMENT-A715
  - id: DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT
    title: "Split CliWorkspace into Explicit spec_root and target_dir with Marker-Gated Discovery"
    decision: "Expose explicit spec_root (governing living specification root assigned to eidos_dir for workspace-level commands) and target_dir (optional scoped subdirectory used strictly by eidos validate <subdir>) on frozen CliWorkspace, gate resolve_cli_eidos_dir child eidos/ early-returns on has_eidos_markers or eidos.yaml so non-spec directories like src/eidos/ are never hijacked, and expand brace globs before monorepo hint routing and prefix stripping."
    rationale: "Prevents subdirectory invocations (e.g., -p eidos/architecture) from spawning stray .cache/index.db or eidos.yaml files outside the governing spec root, eliminates non-spec eidos/ directory hijacking, and enforces monorepo single-subproject guardrails across brace-glob --file hints while keeping raw_eidos_dir and custom spec dir semantics intact."
    rejected_alternatives:
      - option: "Overload CliWorkspace.eidos_dir to mean both governing spec root and validation target subdirectory"
        reason_rejected: "Caused workspace commands like doctor, context, index, and config init to create stray caches and configs inside spec subdirectories."
    graduated_from: DLT-2026-227-SPLIT-CLIWORKSPACE-SPEC-ROOT-953D
invariants:
  - id: INV-CLI-LAZY-SUBCOMMAND-STARTUP
    rule: "Importing eidos or eidos.cli.main and running --version/--help must not eagerly import unselected CLI modules, git describe, or importlib.metadata; LazyTyperGroup preserves ROOT_COMMAND_ORDER, help panels, and CTR-EIDOS-CLI parity."
    test_binding: tests/test_cli_lazy_startup.py::test_cli_lazy_subcommand_dispatch_and_deferred_version
  - id: INV-CLI-WORKSPACE-CHOKEPOINT-ENFORCEMENT
    rule: "All CLI command modules must route workspace and config resolution exclusively through resolve_cli_workspace or route_git_diff_workspaces in _workspace.py."
    test_binding: tests/test_cli_hostile_workspace_matrix.py::test_inv_cli_workspace_chokepoint_ast_guardrail
  - id: INV-CLI-HOSTILE-WORKSPACE-MATRIX
    rule: "Every auto-discovered workspace CLI command must return exit_code == 1 with symlink diagnostics on symlinked eidos/ and loops while succeeding on mount symlinks and custom spec dirs."
    test_binding: tests/test_cli_hostile_workspace_matrix.py::test_inv_cli_hostile_workspace_matrix
  - id: INV-CLI-SAFE-FS-CHOKEPOINT
    rule: "Every CLI module under src/eidos/cli/ outside _shared.py safe wrappers MUST avoid raw Path/os.path filesystem checks and writes, routing workspace discovery and containment through _workspace.py and safe_fs.py."
    test_binding: "tests/test_phase1_cli_uniformity.py::test_inv_cli_safe_fs_chokepoint_guardrail"
  - id: INV-CLI-UNIFORM-JSON-ERROR-HARNESS
    rule: "Every workspace CLI command MUST declare uniform None/readable=False path options via workspace_path_option() and emit valid structured JSON error envelopes under --json across hostile filesystem, symlink, and invalid config states."
    test_binding: "tests/test_phase1_cli_uniformity.py::test_inv_cli_uniform_json_error_and_hostile_harness"
---
# Component: CliApp

## Responsibility
Root Typer CLI application (`src/eidos/cli/main.py`), shared presentation/path utilities (`src/eidos/cli/_shared.py`), and fail-closed workspace containment module (`src/eidos/cli/_workspace.py`) that mount all subcommand modules, handle `--version` / `eidos info` (reporting the 17 loaded v1 schemas and the `agentskills.io` standard installed via `npx skills add mchawa/eidos` or `uvx npx-skills add mchawa/eidos`), enforce uniform `workspace_path_option` / CLI safe-FS chokepoints (`INV-CLI-SAFE-FS-CHOKEPOINT`, `INV-CLI-UNIFORM-JSON-ERROR-HARNESS`), and resolve the governing `eidos/` specification directory and repository configuration through a single chokepoint.

## Key Responsibilities & Collaborators
- **Lazy Root Command Dispatch & Global `--path` Option (`LazyTyperGroup`, `DEC-CLI-LAZY-SUBCOMMAND-DISPATCH`, `INV-CLI-LAZY-SUBCOMMAND-STARTUP`)**: Mounts `info` eagerly and resolves the 6 subcommand groups (`LAZY_SUBCOMMANDS`: `config`, `index`, `memory`, `spec`, `delta`, `portal`) and 5 root commands (`LAZY_ROOT_COMMANDS`: `doctor`, `init`, `validate`, `drift`, `context`) strictly on demand via `LazyTyperGroup(TyperGroup)` in deterministic `ROOT_COMMAND_ORDER` five-panel layout (`CTR-EIDOS-CLI`), rendering `--help` with lightweight `TyperCommand` stubs without importing unselected command modules, accepting a root-level global `--path` / `-p` option on `main()` (propagated via `get_global_cli_path()` with subcommand `--path` / positional `PATH` taking precedence), and deferring heavy `eidos.core.workspace.config`, `eidos.core.workspace.project`, and `eidos.vcs.*` imports inside `_workspace.py` and `_shared.py` into function bodies.
- **Fail-Closed `CliWorkspace` Chokepoint, `spec_root` vs. `target_dir` Split & Sub-Project Routing (`_workspace.py`, `DEC-CLI-FAIL-CLOSED-WORKSPACE-CHOKEPOINT`, `DEC-CLI-SPEC-ROOT-VS-TARGET-DIR-SPLIT`, `DEC-CLI-STRICT-EXPLICIT-PATH-AND-UNIFORM-ERROR-BOUNDARIES`, `INV-CLI-WORKSPACE-CHOKEPOINT-ENFORCEMENT`, `INV-CLI-HOSTILE-WORKSPACE-MATRIX`, `INV-CLI-SAFE-FS-CHOKEPOINT`, `INV-CLI-UNIFORM-JSON-ERROR-HARNESS`, `INV-CLI-WORKSPACE-SPEC-ROOT-AND-CONTAINMENT`, `INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`)**: Centralizes workspace discovery, symlink containment, benign mount-parent recognition, portal subdirectory ascent, permission-safe (`chmod 000` / `ENAMETOOLONG` safe) marker-gated child `eidos/` discovery (`has_eidos_markers` or `eidos.yaml` required so non-spec directories like `src/eidos/` are never hijacked), non-CWD `resolve_cli_repo_root` fallback (returning `resolved_eidos.parent` instead of `find_repo_root(None)` when target and parent do not exist), explicit non-directory file and non-spec sibling directory rejection (preventing root `eidos/eidos.yaml` leaks or spurious `.cache/index.db` creation), brace-glob hint expansion, `--head`-aware monorepo sub-project discovery (`discover_workspace_eidos_dirs(..., head_ref=...)`, supporting multi-level sub-project hierarchies and pruning nested Git submodules), and repository configuration loading behind the frozen `CliWorkspace` dataclass (`CliWorkspace.spec_root` as the governing living specification root assigned to `eidos_dir` for workspace-level commands, `CliWorkspace.target_dir` as the optional scoped subdirectory used strictly by `eidos validate <subdir>`, and un-dereferenced `raw_eidos_dir`), `resolve_cli_workspace(...)` (with typed `strict_config`, `require_eidos`, `allow_portal_ascent`, `reject_symlinks`, `require_exists`, and `spec_target` modes), and `route_git_diff_workspaces(...)` (single- and multi-project monorepo routing), while keeping backwards-compatible PEP 562 identity re-exports on `_shared.py` (`resolve_cli_eidos_dir`, `require_cli_eidos_dir`, `reject_symlinked_cli_eidos_dir`, `resolve_cli_repo_root`, `resolve_eidos_rel_prefix`, `resolve_cli_spec_target_and_dir`, `has_eidos_markers`, `resolve_hint_eidos_dirs`, `ensure_single_subproject_hints`, `discover_workspace_eidos_dirs`, `format_rel_eidos_paths`, `resolve_uncommitted_workspace_eidos_dirs`, `resolve_git_diff_workspace_eidos_dirs`, `route_git_diff_subproject`, `load_cli_repo_config`, `load_cli_repo_config_with_sources`).
- **Uniform Path Options, CLI-Over-Config Precedence, Pure JSON Emission & Structured Error Handling (`_shared.py`, `INV-CLI-SAFE-FS-CHOKEPOINT`, `INV-CLI-UNIFORM-JSON-ERROR-HARNESS`)**: Exposes `MAX_SAFE_CLI_INT` (`9007199254740991`), `DEFAULT_WORKSPACE_PATH_HELP`, and `workspace_path_option(...)` (standardized `None`/`readable=False` Typer `--path`/`-p` option factory preventing eager Click `stat()` calls across every CLI subcommand), `echo_json(payload: Any) -> None` to emit pure UTF-8 `orjson` output (`OPT_INDENT_2 | OPT_NON_STR_KEYS`, falling back cleanly to stdlib `json.dumps` for arbitrary-precision integers exceeding 64-bit bounds) via `typer.echo` free of Rich ANSI escape codes even under `FORCE_COLOR=1` or PTY shells, `fail_cli` to emit indented `--json` error envelopes (`{"error": ..., **(extra_json or {})}`) or `rich.markup.escape`-protected soft-wrapped Rich errors (preserving literal `[id]` route segments and character-class globs) before raising `typer.Exit`, `cli_error_boundary(..., passthrough=())` to convert storage/`sqlite3.Error`/IO/`OverflowError`/runtime exceptions uniformly via `fail_cli` (while re-raising `typer.Exit`, `typer.Abort`, and caller-specified `passthrough` exception classes), `is_cli_param_explicit` and `validate_git_diff_flags` to reject conflicting `--uncommitted`/`--base`/`--head` and standalone `--head` combinations, `resolve_param_from_config` using active Typer/Click execution context (`ParameterSource.COMMANDLINE`, preserving `cli_value` when invoked programmatically without an active CLI context), `normalize_cli_repo_paths` (expanding brace globs for sub-project prefix stripping and preserving contained intra-repo lexical symlinks), `normalize_cli_spec_target`, `prefix_project_item`, `prefix_project_path`, and `is_explicit_cli_path`.

## Public Surface
- `app: typer.Typer`, `LazyTyperGroup`, `LAZY_SUBCOMMANDS`, `LAZY_ROOT_COMMANDS`, `ROOT_COMMAND_ORDER`, `MAX_SAFE_CLI_INT`, `DEFAULT_WORKSPACE_PATH_HELP`, `workspace_path_option`, `main(ctx: typer.Context, version: bool | None = None, path: Path | None = None) -> None`
- `CliWorkspace`, `CliWorkspace.spec_root`, `CliWorkspace.target_dir`, `resolve_cli_workspace(target_path: Path | None = None, *, hint_files: list[str] | None = None, spec_target: str | None = None, json_output: bool = False, param_name: str = "path", explicit_target: bool = False, strict_config: bool = True, require_eidos: bool = True, allow_portal_ascent: bool = False, reject_symlinks: bool = True, require_exists: bool = False, fallback_start: Path | None = None, extra_error_json: dict[str, Any] | None = None, error_label: str = "Error") -> CliWorkspace`
- `route_git_diff_workspaces(path: Path | None, *, base_ref: str | None = None, head_ref: str = "HEAD", uncommitted: bool = False, json_output: bool = False, strict_config: bool = False, reject_symlinks: bool = False, allow_multi: bool = False, fail_on_git_error: bool = True, param_name: str = "path", exclude_memory: bool = False) -> tuple[list[CliWorkspace], list[Path]]`
- `info() -> None`, `version_callback(value: bool) -> None`, `echo_json(payload: Any) -> None`, `fail_cli(message: str, *, json_output: bool = False, label: str = "Error", exit_code: int = 1, extra_json: dict[str, Any] | None = None) -> NoReturn`
- `is_cli_param_explicit(param_name: str) -> bool`, `validate_git_diff_flags(*, uncommitted: bool, base: str | None, head: str, allow_standalone_head: bool = False, json_output: bool = False, extra_json: dict[str, Any] | None = None) -> None`, `cli_error_boundary(*, json_output: bool = False, label: str = "Error", extra_json: dict[str, Any] | None = None, passthrough: tuple[type[BaseException], ...] = ())`, `detect_non_spec_sibling_dir_error(candidate: Path, raw_eidos: Path) -> str | None`
- `get_global_cli_path() -> Path | None`, `resolve_cli_eidos_dir(target_path: Path | None = None, hint_files: list[str] | None = None, *, param_name: str = "path", explicit_target: bool = False) -> Path`, `require_cli_eidos_dir(target_path: Path | None = None, *, hint_files: list[str] | None = None, json_output: bool = False, param_name: str = "path", explicit_target: bool = False) -> Path`, `resolve_cli_repo_root(eidos_dir: Path, fallback_start: Path | None = None) -> Path`, `resolve_eidos_rel_prefix(eidos_dir: Path, repo_root: Path) -> str`
- `normalize_cli_spec_target(target: str, eidos_dir: Path) -> str`, `reject_symlinked_cli_eidos_dir(eidos_dir: Path, *, json_output: bool = False, label: str = "Error", extra_json: dict[str, Any] | None = None) -> None`, `resolve_cli_spec_target_and_dir(target: str, path: Path | None, *, json_output: bool = False, param_name: str = "path") -> tuple[Path, str]`, `normalize_cli_repo_paths(raw_paths: list[str], repo_root: Path, *, allow_cwd_glob_fallback: bool = False) -> list[str]`, `has_eidos_markers(cand: Path) -> bool`, `is_explicit_cli_path(target_path: Path | None, param_name: str = "path") -> bool`
- `resolve_hint_eidos_dirs(hint_files: list[str] | None) -> list[Path]`, `ensure_single_subproject_hints(hint_candidates: list[str], *, json_output: bool = False, subject: str = "--file targets") -> list[Path]`, `discover_workspace_eidos_dirs(start_dir: Path | None = None, *, head_ref: str | None = None) -> list[Path]`, `format_rel_eidos_paths(eidos_dirs: list[Path], base_dir: Path | None = None) -> list[str]`, `prefix_project_item(rel_prefix: str, item: Any) -> Any`, `prefix_project_path(rel_prefix: str, path_val: str) -> str`
- `resolve_uncommitted_workspace_eidos_dirs(base_dir: Path | None = None, *, eidos_dirs: list[Path] | None = None, exclude_memory: bool = False) -> list[Path]`, `resolve_git_diff_workspace_eidos_dirs(base_dir: Path | None = None, *, base_ref: str | None = None, head_ref: str = "HEAD", uncommitted: bool = False, eidos_dirs: list[Path] | None = None, exclude_memory: bool = False) -> list[Path]`, `route_git_diff_subproject(path: Path | None, *, base_ref: str | None = None, head_ref: str = "HEAD", uncommitted: bool = False, json_output: bool = False, exclude_memory: bool = False) -> tuple[Path | None, list[Path]]`
- `resolve_param_from_config(param_name: str, cli_value: Any, config_value: Any) -> Any`
- `load_cli_repo_config(eidos_dir: Path, *, repo_root: Path | None = None, json_output: bool = False) -> EidosConfig`, `load_cli_repo_config_with_sources(eidos_dir: Path, *, repo_root: Path | None = None, json_output: bool = False) -> tuple[EidosConfig, Path | None, dict[str, str]]`

## Design Constraints & Operational Notes
- **Thin Presentation Boundary**: Contains zero domain business logic; delegates all operations to `CNT-EIDOS-CORE`, `CNT-EIDOS-INDEX`, `CNT-EIDOS-VCS`, `CNT-EIDOS-PORTAL`, and `CNT-EIDOS-PLUGIN`.
