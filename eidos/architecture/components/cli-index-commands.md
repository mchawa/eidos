---
type: tech/component
id: CMP-CLI-INDEX-COMMANDS
title: IndexCommands
container: CNT-EIDOS-CLI
status: active
source_path: src/eidos/cli/index_commands.py
decisions:
  - id: DEC-CLI-STRICT-EXPLICIT-PATH-AND-UNIFORM-ERROR-BOUNDARIES
    title: "Fail-Closed Explicit Path Containment, Shared Git Diff Flag Validation, and Uniform JSON Error Boundaries"
    decision: "Eliminate CWD fallback in resolve_cli_repo_root when both target and parent are absent, reject non-directory files and non-spec sibling directories inside governed repositories without leaking root eidos/eidos.yaml, enforce require_exists=True across read/inspect CLI commands (plus explicit -p existence/directory checks in doctor and config show), and centralize Git diff flag validation (validate_git_diff_flags) and storage/IO exception envelopes (cli_error_boundary) in src/eidos/cli/_shared.py."
    rationale: "Prevents missing or non-spec -p arguments from overwriting CWD CHANGELOG.md, crashing with NotADirectoryError, spawning spurious .cache/index.db directories, or returning false-green exit 0, while guaranteeing deterministic JSON error envelopes under --json without mutating tests/fixtures/cli_command_tree.json."
    rejected_alternatives:
      - option: "Use Click IntRange(min=1) / IntRange(0, 65535) constraints on Typer options"
        reason_rejected: "Click validation failures print plain stderr text and exit code 2, breaking structured --json error envelopes and mutating tests/fixtures/cli_command_tree.json."
    graduated_from: DLT-2026-236-HARDEN-CLI-8C3F
invariants:
  - id: INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES
    rule: "CLI workspace resolution must never fall back to CWD Git root when explicit -p and its parent are missing, must reject non-directory files and non-spec sibling directories inside governed repos without leaking root eidos/ or creating spurious .cache/index.db, must fail closed on missing explicit --path across read/inspect/doctor/config commands, must reject conflicting/standalone Git diff flags and invalid port/model/depth/max-tokens/status/stdout options, must normalize CWD-relative globs in memory add/update, and must emit structured JSON errors under --json on storage/IO failures."
    test_binding: tests/test_cli_workspace_and_error_hardening.py::test_inv_cli_workspace_containment_and_error_boundaries
---
# Component: IndexCommands

## Responsibility
Implements the `eidos index` subcommand group (`status`, `sync`, `search`, `blast-radius`, `repo-map`, `find-symbol`, `find-references`, `semantic`, `pull`, `embed-worker`, `health`, `eval`, `affected-tests`) for inspecting, pulling remote snapshots, running the persistent stdio Harrier embedding worker, evaluating, and querying the embedded SQLite knowledge graph, polyglot AST symbol and reference index, optional Harrier ONNX semantic embedding index, architecture governance health scorecard, and diff-scoped affected test selection.

## Key Responsibilities & Collaborators
- **Knowledge Graph CLI Adapter**: Routes `--path` discovery and workspace root resolution across all `eidos index` subcommands through `resolve_cli_workspace(..., strict_config=True, require_exists=True)` (`CMP-CLI-APP`, failing closed on symlinked `eidos/`, missing paths, regular files, and non-spec sibling directories so `.cache/index.db` is never written outside the governing spec root), opens `ArchitecturalIndex` uniformly via `_open_cli_index(ws)` with explicit `(repo_root, eidos_dir)` inside `cli_error_boundary` so storage/SQLite/IO errors emit structured `--json` error envelopes, validates `--model` (`quantized`/`fp32`/`fp16`) and passes optional `--model-dir` in `index semantic` and `index embed-worker`, validates `--depth >= 1` in `index blast-radius`, `--max-tokens >= 1` in `index repo-map`, `--repo-id >= 1` in `index pull` via `fail_cli`, `min=1` on `--limit`, and conflicting/standalone Git diff flags via `validate_git_diff_flags` in `index affected-tests`, auto-routes path-shaped `blast-radius` targets to their owning sub-project with sub-project-relative normalization, attaches `nested_subprojects` hints (and shared `_print_nested_subproject_tip` banners) on root `search`, `find-symbol`, `find-references`, and `repo-map` queries in hybrid monorepos, resolves `context.semantic.enabled`, `context.repo_map_max_tokens`, and `context.semantic.variant` defaults from optional `eidos/eidos.yaml` via `resolve_param_from_config` (explicit CLI flags take precedence), delegates remote snapshot pulls (`index_pull_cmd` for `eidos index pull [--sha SHA] [--remote-url URL] [--repo-id ID] [--force] [--path PATH] [--json]`) to `CMP-REMOTE-INDEX-CLIENT` (`pull_remote_index_snapshot`), delegates persistent stdio JSON-lines Harrier embedding (`index_embed_worker_cmd` for `eidos index embed-worker [--model-dir DIR] [--model VARIANT] [--path PATH]`) to `CMP-SEMANTIC-EMBEDDING-ENGINE` (`run_embed_worker_stdio`), delegates index synchronization (`index_sync_cmd` with `--force`, `--semantic/--no-semantic` allowing explicit CLI override of `context.semantic.enabled: false` and threading explicit `progress_cb` via shared `_run_with_semantic_progress` while strictly structural `sync_index` never spawns background ONNX workers and surfacing foreground semantic sync errors in both Rich and `--json` output) and status telemetry to `CMP-GRAPH-STORAGE` and `CMP-INCREMENTAL-SYNC-ENGINE`, BM25 lexical and Hybrid RRF search (`--semantic/--no-semantic`), symbol resolution, and repo-map generation to `CMP-FTS-QUERY-ENGINE` and `CMP-SEMANTIC-EMBEDDING-ENGINE`, and target-resolved recursive `k`-hop impact analysis, governance health scorecards (`index_health_cmd`), deterministic read-only Git-history retrieval evaluation (`index_eval_cmd`), and 4-tier diff-scoped affected test selection (`index_affected_tests_cmd`) to `CMP-GRAPH-TRAVERSAL-ENGINE` and `CMP-RETRIEVAL-EVAL-HARNESS`.

## Public Surface
- `index_app: typer.Typer`
- `index_status_cmd(...)`, `index_sync_cmd(...)`, `index_search_cmd(...)`, `index_blast_radius_cmd(symbol_or_path: str, ...)`, `index_repo_map_cmd(...)`, `index_find_symbol_cmd(...)`, `index_find_references_cmd(symbol: str, ...)`, `index_semantic_cmd(...)`, `index_pull_cmd(...)`, `index_embed_worker_cmd(...)`, `index_health_cmd(...)`, `index_eval_cmd(...)`, `index_affected_tests_cmd(...)`

## Design Constraints & Operational Notes
- **Deterministic Agent Telemetry**: Supports `--json` (`orjson`) across `status`, `sync`, `search`, `blast-radius`, `repo-map`, `find-symbol`, `find-references`, `semantic`, `pull`, `health`, `eval`, and `affected-tests` (including structured `--json` error envelopes via `cli_error_boundary`), while `embed-worker` communicates via newline-delimited JSON-lines over stdin/stdout.
