---
type: delta/mutation
id: DLT-2026-238-HARDEN-VCS-2733
title: "Harden VCS Drift Containment, Subproject Diff, Barrel Consumers, and AST Diff"
status: applied
intent:
  kind: enabler
  motivation: "Remediate Wave 3 Domain 1 findings (V1-V9): enforce commit-range outside-repo eidos_dir containment, prevent monorepo diff.relative=true path loss, block uncommitted/onboarding symlink escapes, propagate class/struct/trait method edits across 2-hop named barrels, harden snapshot symlink fallback and fail-closed materialization, exclude zero-content-diff edits from --strict drift, guard UTF-8 decoding in delta commit lookup, and classify indented .sass tokens, data-URI CSS custom properties, and wildcard barrel re-exports structurally."
mutations:
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Bind INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY and enforce commit-range outside-repo eidos_dir containment, fail-closed HEAD snapshot materialization, symlink-safe onboarding governance, 2-hop named barrel member propagation, zero-content-diff filtering under --strict, and UTF-8 delta commit lookup."
    expect:
      body:
        contains:
          - "INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY"
          - "_barrel_reexport_tokens"
          - "fail_loudly=True"
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
    details: "Pass -c diff.relative=false on all git diff invocations, exclude untouched copy sources from porcelain parsing, and enforce repo-contained symlink-safe uncommitted version reading."
    expect:
      body:
        contains:
          - "diff.relative=false"
          - "os.readlink"
          - "untouched copy sources"
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
    details: "Capture Python/TS/JS/Rust wildcard barrel re-exports in boundary_symbol_map and scan CSS/Sass/SCSS/Less tokens with quote/paren awareness and indented .sass support."
    expect:
      body:
        contains:
          - "wildcard barrel re-exports"
          - "indented `.sass`"
          - "quote- and parenthesis-aware"
vcs:
  branch: feat/dlt-2026-238-vcs-drift-and-ast-diff-hardening
  base_commit: 922ab7286dd95340c04e4ffa18ec7e27f38686c8
---
# SpecDelta: Harden VCS Drift Containment, Subproject Diff, Barrel Consumers, and AST Diff

## Problem Statement
Wave 3 deep audit of `CNT-EIDOS-VCS` and `CMP-AST-DIFF-CLASSIFIER` surfaced 9 verified functional and containment bugs (V1–V9): commit-range `detect_drift` rebinding outside-repo `eidos_dir` into `snap_root / eidos_rel_prefix`, `get_git_diff_files` dropping 100% of monorepo subproject changes when `diff.relative=true`, uncommitted version reading and onboarding governance following external symlinks, named 2-hop barrels missing class/struct/trait method edits, indented `.sass` variables and data-URI CSS custom properties misclassified as `body_only`, wildcard barrel re-exports dropped/colliding in Python/TS/JS/Rust, missing `OSError` fallback and silent working-tree fallback on snapshot materialization failures, zero-content-diff files failing `--strict` drift, and unguarded UTF-8 decoding in `_find_delta_apply_commit`.

## Proposed Specification Changes
Co-evolve `CMP-DRIFT-DETECTOR`, `CMP-GIT-DIFF-INSPECTOR`, and `CMP-AST-DIFF-CLASSIFIER` with explicit post-conditions and bind `INV-VCS-DRIFT-CONTAINMENT-AND-AST-PARITY` to `tests/test_vcs_drift_and_ast_diff_hardening.py::test_inv_vcs_drift_containment_and_ast_parity`.

## Implementation Plan
1. Harden `src/eidos/vcs/{drift,drift_stages,diff,snapshot,consumers}.py` and `src/eidos/core/index/ast_diff.py` for V1–V9.
2. Add comprehensive regression suite `tests/test_vcs_drift_and_ast_diff_hardening.py` covering every finding and edge case.
3. Verify `ruff`, `ty`, targeted + regression `pytest` suites with `>90%` coverage, `eidos delta verify` + `apply`, `eidos validate --fail-on-warnings`, `eidos drift`, and fresh-context adversarial diff review before opening PR.
