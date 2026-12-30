---
type: delta/mutation
id: DLT-2026-249-DECOMPOSE-INDEX-E914
title: "Decompose Index CLI Commands and Drift SpecDelta Stages"
status: applied
intent:
  kind: enabler
  motivation: "Decompose the remaining 1,401-LOC eidos index CLI monolith (src/eidos/cli/index_commands.py) into four strictly acyclic < 650 LOC modules with 100% CLI tree, AST contract, and facade monkeypatch parity, and extract SpecDelta drift-stage verification and staging out of src/eidos/vcs/drift_stages.py (1,199 LOC) into an acyclic < 800 LOC leaf module (src/eidos/vcs/drift_deltas.py) with exact facade identity and safe_fs snapshot staging."
mutations:
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Register all four decomposed src/eidos/cli/index_*.py modules in source_path, record DEC-CLI-INDEX-COMMAND-DECOMPOSITION, bind INV-CLI-INDEX-COMMAND-DECOMPOSITION, and document index_query_app and index_analytics_app in Public Surface."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/cli/index_commands.py"
          - "src/eidos/cli/index_helpers.py"
          - "src/eidos/cli/index_query_commands.py"
          - "src/eidos/cli/index_analytics_commands.py"
        decisions.id:
          - "DEC-CLI-INDEX-COMMAND-DECOMPOSITION"
        invariants.id:
          - "INV-CLI-INDEX-COMMAND-DECOMPOSITION"
      body:
        contains:
          - "DEC-CLI-INDEX-COMMAND-DECOMPOSITION"
          - "INV-CLI-INDEX-COMMAND-DECOMPOSITION"
          - "index_query_app"
          - "index_analytics_app"
  - operation: add
    target: INV-CLI-INDEX-COMMAND-DECOMPOSITION
    details: "Bind INV-CLI-INDEX-COMMAND-DECOMPOSITION on CMP-CLI-INDEX-COMMANDS to tests/test_cli_index_decomposition.py::test_inv_cli_index_command_decomposition."
    expect:
      frontmatter:
        rule: "four strictly acyclic modules under src/eidos/cli/"
        test_binding: "tests/test_cli_index_decomposition.py::test_inv_cli_index_command_decomposition"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Register src/eidos/vcs/drift_deltas.py in source_path and document the acyclic < 800 LOC SpecDelta stage extraction, exact identity re-exports on drift_stages.py, and safe_fs-backed _staged_snapshot_delta_ref."
    expect:
      frontmatter:
        source_path:
          - "src/eidos/vcs/drift_deltas.py"
      body:
        contains:
          - "drift_deltas.py"
          - "_staged_snapshot_delta_ref"
vcs:
  branch: refactor/decompose-index-cli-and-drift-deltas
  base_commit: 18f0029453cfd68d1c7b6bb3c4dd5923f9e96520
---
# SpecDelta: Decompose Index CLI Commands and Drift SpecDelta Stages

## Problem Statement
Two core modules approached or exceeded maintainability ceilings while carrying unrelated responsibilities in a single file:

1. `src/eidos/cli/index_commands.py` (1,401 LOC) combined shared workspace/index/glob/progress helpers, read-only query subcommands (`search`, `blast-radius`, `repo-map`, `find-symbol`, `find-references`), analytics/governance/semantic subcommands (`semantic`, `health`, `eval`, `affected-tests`), and the top-level `index_app` (`status`, `sync`).
2. `src/eidos/vcs/drift_stages.py` (1,199 LOC) sat one line below the `< 1,200` LOC ceiling (`INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES`) because Stage 2/4 SpecDelta extraction, newly applied delta verification, ready-to-apply detection, and snapshot delta staging lived inline alongside code classification, coverage evaluation, and invariant traceability.

## Proposed Specification Changes
- **`CMP-CLI-INDEX-COMMANDS`**: Expand `source_path` to all four decomposed modules (`index_commands.py`, `index_helpers.py`, `index_query_commands.py`, `index_analytics_commands.py`), record `DEC-CLI-INDEX-COMMAND-DECOMPOSITION`, bind `INV-CLI-INDEX-COMMAND-DECOMPOSITION`, and expose `index_query_app` and `index_analytics_app` in `## Public Surface`.
- **`INV-CLI-INDEX-COMMAND-DECOMPOSITION`**: Enforce `< 650` LOC per module, Kahn acyclic import DAG + fresh-interpreter standalone/reverse-order imports, all 11 subcommands in exact Click order plus `_extract_python_cli_model` positional-argument parity, exact `is` facade re-export identity, and monkeypatch propagation through `eidos.cli.index_commands`.
- **`CMP-DRIFT-DETECTOR`**: Add `src/eidos/vcs/drift_deltas.py` to `source_path` and document the acyclic `< 800` LOC SpecDelta drift-stage extraction with exact facade re-export identity on `drift_stages.py` (and transitive identity on `drift.py`) and `safe_fs`-routed `_staged_snapshot_delta_ref`.

## Non-Goals
- No CLI command names, flags, exit codes, JSON schemas, or `tests/fixtures/cli_command_tree.json` entries change (`CTR-EIDOS-CLI` and `CNT-EIDOS-CLI` unchanged; covered via `CMP-CLI-INDEX-COMMANDS`).
- No changes to `CMP-GRAPH-STORAGE` (`storage.py`), `CMP-PORTAL-ASSETS` (`mermaid.ts`), or `CNT-EIDOS-VCS` container boundaries (`CNT-EIDOS-VCS` covered via `CMP-DRIFT-DETECTOR`).

## Implementation Plan
1. **Decompose `eidos index` CLI (`CMP-CLI-INDEX-COMMANDS`; `CNT-EIDOS-CLI` and `CTR-EIDOS-CLI` unchanged)**:
   - Extract leaf helpers and `_resolve_facade` hook into `src/eidos/cli/index_helpers.py` (`< 650` LOC, zero sibling imports).
   - Extract read-only queries (`index_query_app`) into `src/eidos/cli/index_query_commands.py` (`< 650` LOC) and analytics/semantic commands (`index_analytics_app`) into `src/eidos/cli/index_analytics_commands.py` (`< 650` LOC).
   - Keep `src/eidos/cli/index_commands.py` (`< 650` LOC) as the facade owning `index_app`, `status`, and `sync`, mounting both sub-Typers via unnamed `index_app.add_typer(...)` and re-exporting all 11 commands, helpers, and workspace hooks with exact identity.
   - Add `tests/test_cli_index_decomposition.py::test_inv_cli_index_command_decomposition` (`INV-CLI-INDEX-COMMAND-DECOMPOSITION`) and update `tests/test_cli_hostile_workspace_matrix.py::test_inv_cli_workspace_chokepoint_ast_guardrail` (`INV-CLI-WORKSPACE-CHOKEPOINT-ENFORCEMENT`) to enforce the 13-module CLI workspace chokepoint chain (`index_helpers._resolve_index_workspace` -> `resolve_cli_workspace`) with zero forbidden helpers.
2. **Decompose Drift SpecDelta Stages (`CMP-DRIFT-DETECTOR`; `CNT-EIDOS-VCS` unchanged)**:
   - Extract `_ActiveDeltaTargetsStageResult`, `_SEMVER_RE`, `_VER_FAIL_RE`, `_semver_key`, `_collect_active_delta_targets`, `_verify_newly_applied_deltas`, `_find_ready_to_apply_deltas`, and `safe_write_text`/`safe_unlink`-backed `_staged_snapshot_delta_ref` (`INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL`) into acyclic leaf `src/eidos/vcs/drift_deltas.py` (`< 800` LOC).
   - Re-export all moved symbols with exact `is` identity from `src/eidos/vcs/drift_stages.py` (`< 800` LOC, zero cycle with `drift.py`).
   - Extend `tests/test_orchestrator_decomposition.py` (`INV-ORCHESTRATOR-TYPED-PIPELINE-STAGES`) with `eidos.vcs.drift_deltas` and add `tests/test_drift_deltas_decomposition.py`.
3. **Co-Evolve Specs & Verify Quality Gates**:
   - Co-evolve `eidos/architecture/components/cli-index-commands.md` and `eidos/architecture/components/drift-detector.md`.
   - Verify `eidos delta verify DLT-2026-249 --json`, `eidos validate eidos --fail-on-warnings --json`, `eidos drift --uncommitted --fail-on-warnings --json`, `ruff`, `ty check src/`, and `pytest --cov` enforcing `POL-STATEMENT-TEST-COVERAGE` (`> 90%` per-file statement coverage across all six modified/new modules and `>= 90%` diff-line coverage).
