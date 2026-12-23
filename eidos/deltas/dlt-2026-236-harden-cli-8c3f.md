---
type: delta/mutation
id: DLT-2026-236-HARDEN-CLI-8C3F
title: "Harden CLI Workspace Containment, Diff Flags, and JSON Error Boundaries"
status: applied
intent:
  kind: enabler
  motivation: "Remediate all 8 verified Wave 2 CLI Command Layer & Workspace Resolution findings (B1-B8) by eliminating CWD fallback on missing -p parents, rejecting non-directory files and non-spec sibling directories without leaking root eidos/ or creating spurious .cache/index.db, enforcing require_exists across read/inspect CLI commands, unifying Git diff flag validation and storage/IO --json error boundaries, normalizing CWD-relative globs in memory add/update, and enforcing CLI option bounds."
mutations:
  - operation: modify
    target: CMP-CLI-APP
    details: "Eliminate CWD fallback in resolve_cli_repo_root, harden resolve_cli_workspace against regular files and non-spec sibling directories, add is_cli_param_explicit/validate_git_diff_flags/cli_error_boundary to _shared.py, record DEC-CLI-STRICT-EXPLICIT-PATH-AND-UNIFORM-ERROR-BOUNDARIES, and bind INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES."
    expect:
      body:
        contains:
          - DEC-CLI-STRICT-EXPLICIT-PATH-AND-UNIFORM-ERROR-BOUNDARIES
          - INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES
          - validate_git_diff_flags
          - cli_error_boundary
  - operation: modify
    target: CMP-CLI-PORTAL-COMMANDS
    details: "Validate effective port bounds (0..65535) and catch ValueError/OverflowError/OSError in eidos portal serve."
    expect:
      body:
        contains:
          - "0..65535"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Open ArchitecturalIndex uniformly via _open_cli_index(ws) with explicit (repo_root, eidos_dir) inside cli_error_boundary, validate --model/--depth/--max-tokens, and enforce validate_git_diff_flags in affected-tests."
    expect:
      body:
        contains:
          - _open_cli_index
          - cli_error_boundary
          - validate_git_diff_flags
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
    details: "Enforce validate_git_diff_flags and wrap index queries in cli_error_boundary."
    expect:
      body:
        contains:
          - validate_git_diff_flags
          - cli_error_boundary
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
    details: "Enforce validate_git_diff_flags(..., allow_standalone_head=True) to reject conflicting --uncommitted + --base/--head."
    expect:
      body:
        contains:
          - validate_git_diff_flags
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
    details: "Require existing spec directories on read/lifecycle commands, wrap storage calls in cli_error_boundary, validate delta list --status, and reject conflicting --stdout + --output/--docs in delta changelog."
    expect:
      body:
        contains:
          - cli_error_boundary
          - VALID_DELTA_STATUSES
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
    details: "Require existing spec directories on spec list/show/delete and catch OSError in spec list."
    expect:
      body:
        contains:
          - require_exists=True
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
    details: "Require existing spec directories across read/update memory subcommands and pass allow_cwd_glob_fallback=True in memory add/update."
    expect:
      body:
        contains:
          - allow_cwd_glob_fallback=True
          - require_exists=True
  - operation: modify
    target: CMP-CLI-CONFIG-COMMANDS
    details: "Fail closed when explicit --path / global -p is missing, a regular file, or a non-spec sibling directory in eidos config show."
    expect:
      body:
        contains:
          - non-spec sibling directory
  - operation: modify
    target: CMP-CLI-DOCTOR-COMMANDS
    details: "Fail closed when explicit --path / global -p (without symlink issues) does not exist or is not a directory."
    expect:
      body:
        contains:
          - fail_cli
vcs:
  branch: feat/dlt-2026-236-cli-workspace-and-error-boundaries
  base_commit: 95e2913c111e19343e7f6c252cd6caa587ffe199
---
# SpecDelta: Harden CLI Workspace Containment, Diff Flags, and JSON Error Boundaries

## Problem Statement
Wave 2 deep auditing of `CNT-EIDOS-CLI` uncovered 8 verified functional and containment bugs (B1–B8):

1. `resolve_cli_repo_root` fell back to `find_repo_root(None)` (CWD Git root) when both `-p` and its parent were absent, causing `eidos delta changelog -p /tmp/nonexistent/specs` to overwrite the CWD repository's `CHANGELOG.md` and exit `0`.
2. Regular files (`-p /etc/hosts`, `-p pyproject.toml`) crashed `eidos spec list --json` with unhandled `NotADirectoryError`, while non-spec sibling directories (`-p docs`) inside a governed repository silently leaked root `eidos/` across 10 `index` subcommands and `config show`, or spawned spurious `docs/.cache/index.db` in `context` and `index affected-tests`.
3. Missing `--path` exited `0` (false green) across `spec list`, `delta list/status/conflicts/changelog/archive`, `memory list/search/audit`, `config show`, and `doctor`.
4. `eidos portal serve` lacked `0..65535` port bounds and exception handling for `OverflowError`/`OSError`/`socket.gaierror`.
5. Conflicting `--uncommitted --base`/`--head` flags and standalone `--head` in `context` and `affected-tests` were silently ignored.
6. `memory add`/`update -f` omitted `allow_cwd_glob_fallback=True` when normalizing CWD-relative globs.
7. Uncaught `sqlite3.Error`/`OSError`/`RuntimeError` exceptions across `index *`, `context`, `spec list`, and `delta *` broke `--json` structured output with raw tracebacks.
8. Invalid `--model` on `index semantic`, `--depth < 1` on `index blast-radius`, `--max-tokens < 1` on `index repo-map`, invalid `--status` on `delta list`, and conflicting `--stdout` + `--output`/`--docs` on `delta changelog` were unvalidated or silently ignored.

## Proposed Specification Changes
- **`CMP-CLI-APP`**: Record `DEC-CLI-STRICT-EXPLICIT-PATH-AND-UNIFORM-ERROR-BOUNDARIES`, bind `INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`, fix `resolve_cli_repo_root` CWD fallback, harden `resolve_cli_workspace` against regular files and non-spec sibling directories, and add `is_cli_param_explicit`, `validate_git_diff_flags`, and `cli_error_boundary` to `src/eidos/cli/_shared.py`.
- **`CMP-CLI-PORTAL-COMMANDS`**, **`CMP-CLI-INDEX-COMMANDS`**, **`CMP-CLI-CONTEXT-COMMAND`**, **`CMP-CLI-DRIFT-COMMANDS`**, **`CMP-CLI-DELTA-COMMANDS`**, **`CMP-CLI-SPEC-COMMANDS`**, **`CMP-CLI-MEMORY-COMMANDS`**, **`CMP-CLI-CONFIG-COMMANDS`**, **`CMP-CLI-DOCTOR-COMMANDS`**: Co-evolve CLI command contracts to enforce `require_exists=True` (plus explicit `-p` checks in `doctor` and `config show`), uniform `_open_cli_index(ws)` + `cli_error_boundary`, shared `validate_git_diff_flags`, CWD-relative glob normalization in `memory add`/`update`, and fail-closed option validation while keeping `tests/fixtures/cli_command_tree.json` unchanged.

## Implementation Plan
1. Harden `src/eidos/cli/_shared.py` and `src/eidos/cli/_workspace.py` (`CMP-CLI-APP`, staying strictly `< 800` and `< 1,200` LOC).
2. Update `src/eidos/cli/{portal,index,context,drift,delta,spec,memory,config,doctor}_command*.py` (`CNT-EIDOS-CLI` covered via their respective `CMP-CLI-*` components).
3. Add bound invariant regression tests in `tests/test_cli_workspace_and_error_hardening.py` (`INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES`) and update `tests/test_validator.py` empty-specs fixture setup.
4. Co-evolve all 10 owning `eidos/architecture/components/cli-*.adoc` specs, verify and apply `DLT-2026-236-HARDEN-CLI-8C3F`, and run `ruff`, `ty`, `pytest`, `eidos validate --fail-on-warnings`, and `eidos drift`.
