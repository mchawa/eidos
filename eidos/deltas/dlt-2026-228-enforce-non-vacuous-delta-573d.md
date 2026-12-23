---
type: delta/mutation
id: DLT-2026-228-ENFORCE-NON-VACUOUS-DELTA-573D
title: "Enforce Non-Vacuous Delta Postconditions, Unified Apply Guard, and Fixed-Point Drift Closures"
status: applied
intent:
  kind: enabler
  motivation: "Close five verified functional defects in SpecDelta verification/state transitions and Git drift coverage (vacuous empty-list expect.frontmatter, rejected-to-applied status bypass, unresolved delta-relative ../ targets in drift Stages 2 and 4, nonexistent file_path/path lookups on tech/contract neighbors, and alphabetical-order-dependent single-pass UIC-* implements closure) via a canonical delta-target resolver, unified apply-precondition guard, schema-backed contract path lookup, and fixed-point graph closure."
mutations:
  - operation: modify
    target: CMP-DELTA-ENGINE
    details: "Expose canonical resolve_delta_target_path(raw_target, delta_rel_path, *, eidos_rel_prefix='eidos') -> str | None in src/eidos/core/lifecycle/delta_verifier.py (re-exported on delta_engine.py, zero eidos.vcs.* imports), fail closed in _evaluate_declarative_postcondition when expect.frontmatter.<field>: [] is asserted against a non-empty list, and route both apply_delta and set_delta_status(..., 'applied') through one shared apply-precondition check rejecting direct rejected -> applied transitions."
    expect:
      body:
        contains:
          - "resolve_delta_target_path("
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Adopt resolve_delta_target_path across drift_stages.py Stages 2 and 4 and snapshot.py:_canonicalize_delta_target so delta-relative ../ targets resolve uniformly, replace ad-hoc ('file_path', 'path') lookups in structural.py:_collect_1hop_spec_targets with schema-backed tech/contract specification_file resolution, convert structural.py:_collect_design_subgraph UIC-* implements expansion to a deterministic fixed-point loop while keeping structural.py, drift_stages.py, and snapshot.py strictly < 1,200 LOC, and record DEC-VCS-FIXED-POINT-CLOSURE-AND-SCHEMA-ACCESSORS."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-VCS-FIXED-POINT-CLOSURE-AND-SCHEMA-ACCESSORS"
      body:
        contains:
          - "resolve_delta_target_path"
          - "specification_file"
          - "DEC-VCS-FIXED-POINT-CLOSURE-AND-SCHEMA-ACCESSORS"
  - operation: modify
    target: CAP-SPEC-DELTA-MUTATIONS
    details: "Bump CAP-SPEC-DELTA-MUTATIONS from 2.7.0 to 2.8.0 and bind INV-DELTA-EMPTY-LIST-AND-STATE-GUARD."
    expect:
      frontmatter:
        version: "2.8.0"
        technical.invariants.id:
          - "INV-DELTA-EMPTY-LIST-AND-STATE-GUARD"
      body:
        contains:
          - "INV-DELTA-EMPTY-LIST-AND-STATE-GUARD"
  - operation: add
    target: INV-DELTA-EMPTY-LIST-AND-STATE-GUARD
    details: "Bind INV-DELTA-EMPTY-LIST-AND-STATE-GUARD on CAP-SPEC-DELTA-MUTATIONS to tests/test_delta_state_and_postcondition_guardrails.py::test_inv_delta_empty_list_and_state_guard."
    expect:
      frontmatter:
        rule: "expect.frontmatter"
        test_binding: "tests/test_delta_state_and_postcondition_guardrails.py::test_inv_delta_empty_list_and_state_guard"
  - operation: modify
    target: CAP-DRIFT-DETECTION
    details: "Bump CAP-DRIFT-DETECTION from 1.22.0 to 1.23.0 and bind INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY."
    expect:
      frontmatter:
        version: "1.23.0"
        technical.invariants.id:
          - "INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY"
      body:
        contains:
          - "INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY"
  - operation: add
    target: INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY
    details: "Bind INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY on CAP-DRIFT-DETECTION to tests/test_drift_structural_guardrails.py::test_inv_drift_fixed_point_and_delta_target_parity."
    expect:
      frontmatter:
        rule: "resolve_delta_target_path"
        test_binding: "tests/test_drift_structural_guardrails.py::test_inv_drift_fixed_point_and_delta_target_parity"
vcs:
  branch: fix/dlt-2026-228-non-vacuous-delta-drift
  base_commit: b18b58d60a555eca1a6ad2ae623d860992ab4c7f
---
# SpecDelta: Enforce Non-Vacuous Delta Postconditions, Unified Apply Guard, and Fixed-Point Drift Closures

## Problem Statement

A full-codebase functional bug hunt independently reproduced **5 functional bugs** across `CMP-DELTA-ENGINE` and `CMP-DRIFT-DETECTOR`:

1. **Vacuous empty-list postcondition (`delta_verifier.py:820-832`)**: `expect.frontmatter.<field>: []` evaluates `[item for item in exp_v if ...]` and returns `True` even when the target spec still has a non-empty list (e.g., `depends_on: [CNT-LEGACY]`), allowing `apply_delta` to mark an unfulfilled SpecDelta `applied`.
2. **`rejected -> applied` bypass (`delta_engine.py:580-590`)**: `set_delta_status(..., "applied")` duplicates `verify_delta_mutations` but omits `apply_delta`'s `current_status == "rejected"` guard, allowing direct `rejected -> applied` transitions.
3. **Unresolved delta-relative `../` targets in drift Stages 2 & 4 (`drift_stages.py:282-332,983-995`)**: `_collect_active_delta_targets` and `_find_ready_to_apply_deltas` do not resolve `../` or `./` targets against `posixpath.dirname(delta_rel)`, triggering false-positive Uncovered Delta Drift and omitting valid deltas from `ready_to_apply_deltas`.
4. **Hardcoded wrong frontmatter keys on `tech/contract` (`structural.py:889-892`)**: `_collect_1hop_spec_targets` checks nonexistent `("file_path", "path")` instead of `tech/contract.specification_file`, causing false-positive spec-to-code drift when a contract's `specification_file` inside `eidos/` (e.g., `eidos/architecture/contracts/openapi.yaml`) is updated alongside code.
5. **Alphabetical-order-dependent single-pass `UIC-*` `implements` closure (`structural.py:1162-1192`)**: `_collect_design_subgraph` scans `design_entities` once, so `uic-acme-button.adoc` implementing `UIC-CORE-BUTTON` fails with `drift_detected=True` while renaming the identical file to `uic-zebra-button.adoc` passes cleanly.

## Proposed Specification Changes

### 1. Canonical Delta Target Path Resolver, Non-Vacuous Empty-List Check & Unified Apply Guard (`CMP-DELTA-ENGINE`, `CAP-SPEC-DELTA-MUTATIONS` `2.8.0`)
- Add `resolve_delta_target_path(raw_target: str, delta_rel_path: str, *, eidos_rel_prefix: str = "eidos") -> str | None` to `src/eidos/core/lifecycle/delta_verifier.py` (strictly inside `CNT-EIDOS-CORE` with zero `eidos.vcs.*` imports, honoring `ARCH-EIDOS.import_boundaries`, and re-exported on `delta_engine.py`):
  * Returns a normalized **repo-relative** POSIX path (handling `eidos_rel_prefix == ""` for repo-root specs and custom prefixes such as `"docs/specs"`).
  * Returns `None` for entity IDs (e.g., `CMP-FOO` without path separators or `.adoc` suffix) and for any path escaping outside `eidos_rel_prefix` (e.g., `../../src/foo.py`, matching `_lexical_eidos_rel_path`).
  * Joins **only** explicit `./`- or `../`-prefixed targets against `posixpath.dirname(delta_rel_path)`; collapses `eidos/...` and top-level spec paths directly without prepending `eidos/deltas/` (preserving exact `_canonicalize_delta_target` behavior pinned by `tests/test_bounded_audit_regressions.py:205-251`).
- Update `_evaluate_declarative_postcondition` in `delta_verifier.py` so when `isinstance(actual, list) and isinstance(exp_v, list)` and `exp_v == []` while `actual` is non-empty, it records a diagnostic and returns `False`.
- Extract a shared private `_check_delta_apply_preconditions` helper in `delta_engine.py` invoked by both `apply_delta` (preserving its 3-tuple return) and `set_delta_status(..., "applied")` (preserving its 4-tuple return), rejecting direct `rejected -> applied` transitions and empty `mutations: []`.
- Bind `INV-DELTA-EMPTY-LIST-AND-STATE-GUARD` on `CAP-SPEC-DELTA-MUTATIONS` (`2.8.0`).

### 2. Fixed-Point Drift Closures, Schema-Backed Contract Paths & Delta-Target Reuse (`CMP-DRIFT-DETECTOR`, `DEC-VCS-FIXED-POINT-CLOSURE-AND-SCHEMA-ACCESSORS`, `CAP-DRIFT-DETECTION` `1.23.0`)
- Delegate `drift_stages.py` (`_collect_active_delta_targets`, `_find_ready_to_apply_deltas`) and `snapshot.py` (`_canonicalize_delta_target`) to `resolve_delta_target_path` from `delta_verifier.py` (reducing LOC in `snapshot.py` [1,167 LOC] and keeping `drift_stages.py` [1,164 LOC] strictly `< 1,200` LOC).
- **LOC Budget Discipline (`MAX_DECOMPOSED_LOC = 1200`)**: `vcs/structural.py` is currently 1,192 LOC (7 lines headroom). Replace the redundant `("file_path", "path")` loop in `_collect_1hop_spec_targets` with schema-backed `specification_file` extraction (reusing `normalize_rel_path` / `eidos_rel_prefix` helpers) and convert `_collect_design_subgraph`'s `design/ui-component` `implements` check into a compact fixed-point `while changed:` loop (moving or compacting shared helper lines as needed so `structural.py` remains strictly `< 1,200` LOC under `INV-DECOMPOSED-CORE-PIPELINE-FACADES`).
- Record `DEC-VCS-FIXED-POINT-CLOSURE-AND-SCHEMA-ACCESSORS` on `CMP-DRIFT-DETECTOR` and bind `INV-DRIFT-FIXED-POINT-AND-DELTA-TARGET-PARITY` on `CAP-DRIFT-DETECTION` (`1.23.0`).
- Maintain `> 90.0%` per-file statement coverage (`POL-STATEMENT-TEST-COVERAGE`) across all modified Python modules.

## Implementation Plan

1. **Delta Target Resolver, Empty-List Postcondition & Apply Guard (`CMP-DELTA-ENGINE`)**:
   * Implement `resolve_delta_target_path` and fail-closed `exp_v == []` vs. non-empty list handling in `src/eidos/core/lifecycle/delta_verifier.py`.
   * Re-export `resolve_delta_target_path` and unify `apply_delta` / `set_delta_status(..., "applied")` preconditions in `src/eidos/core/lifecycle/delta_engine.py`.
2. **Drift Stage Target Resolution, Contract `specification_file` & Fixed-Point `UIC-*` Closure (`CMP-DRIFT-DETECTOR`)**:
   * Delegate `_canonicalize_delta_target` in `src/eidos/vcs/snapshot.py` (`< 1,200` LOC) and `_collect_active_delta_targets` / `_find_ready_to_apply_deltas` in `src/eidos/vcs/drift_stages.py` (`< 1,200` LOC) to `resolve_delta_target_path`.
   * Update `_collect_1hop_spec_targets` (for `tech/contract.specification_file`) and `_collect_design_subgraph` (fixed-point `UIC-*` `implements` loop) in `src/eidos/vcs/structural.py` while keeping `structural.py` strictly `< 1,200` LOC.
3. **Specs, Invariant Tests & Verification (`CMP-DELTA-ENGINE`, `CMP-DRIFT-DETECTOR`, `CAP-SPEC-DELTA-MUTATIONS`, `CAP-DRIFT-DETECTION`)**:
   * Add `tests/test_delta_state_and_postcondition_guardrails.py::test_inv_delta_empty_list_and_state_guard` and `tests/test_drift_structural_guardrails.py::test_inv_drift_fixed_point_and_delta_target_parity`.
   * Update `eidos/architecture/components/{delta-engine,drift-detector}.adoc`, `eidos/domains/spec-engine/capabilities/spec-delta-mutations.adoc` (`2.8.0`), and `eidos/domains/vcs-lifecycle/capabilities/drift-detection.adoc` (`1.23.0`), then run `uv run pytest --cov=src/eidos`, `uv run ruff check src/ tests/`, `uv run ty check src/`, `uv run eidos delta verify DLT-2026-228-ENFORCE-NON-VACUOUS-DELTA-573D --json`, `uv run eidos delta apply DLT-2026-228-ENFORCE-NON-VACUOUS-DELTA-573D`, and `uv run eidos drift --uncommitted --json`.
