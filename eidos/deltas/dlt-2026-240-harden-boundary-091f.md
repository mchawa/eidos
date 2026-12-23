---
type: delta/mutation
id: DLT-2026-240-HARDEN-BOUNDARY-091F
title: "Harden boundary ratchets, delta verifier, test bindings, design validation, and schemas"
status: applied
intent:
  kind: enabler
  motivation: "Remediate Wave 3 deep-audit findings S1-S11 (plus changelog diff.relative isolation) across boundary ratchet evaluation, SpecDelta deprecation/body verification, polyglot test_binding extraction, W3C DTCG and active-client validation, tombstone annotations, polyglot repo initialization, and v1 JSON Schemas."
mutations:
  - target: CMP-DELTA-ENGINE
    operation: modify
    details: "Require existing deprecated/retired spec targets for operation: deprecate (fail with MISSING on absent targets) and avoid double frontmatter stripping on bodies starting with '---'."
    expect:
      body:
        contains:
          - "failing with `MISSING` on absent targets"
          - "calling `strip_asciidoc_comments` directly on already-extracted spec bodies"
  - target: INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY
    operation: add
    details: "Bind Track 3C boundary, delta, test_binding, design validation, audit, initializer, schema, and changelog parity invariant to automated tests."
    expect:
      frontmatter:
        test_binding: tests/test_delta_bindings_boundary_and_schema_hardening.py::test_inv_delta_bindings_boundary_and_schema_parity
  - target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    operation: modify
    details: "Unify mixed (CNT-*, CMP-*) / (CMP-*, CNT-*) / (CMP-*, CMP-*) / (CNT-*, CNT-*) ratchet_baseline evaluation and true observed shrink candidate counting."
    expect:
      body:
        contains:
          - "partitioning cross-container couplings across the most specific matching"
  - target: CMP-SPEC-VALIDATOR
    operation: modify
    details: "Delegate test_binding parsing to canonical parse_test_binding, support pytest parametrize suffixes, reject null/root W3C DTCG $value, require active design/client for active screens, and harden delta/system v1 schemas."
    expect:
      body:
        contains:
          - "canonical `parse_test_binding`-based `test_binding` parsing"
          - "root-level and null `$value` rejection"
          - "at least one active `design/client`"
  - target: CMP-AST-SYMBOL-INDEXER
    operation: modify
    details: "Add Rust mod_item to enclosing_class_name, emit enclosing JS/TS describe suite spans, and strip pytest parametrize suffixes in matches_bound_test_symbol."
    expect:
      body:
        contains:
          - "Rust `mod_item` for module-qualified cargo test bindings"
          - "_enclosing_ts_describe_names"
  - target: CMP-DELTA-AUDITOR
    operation: modify
    details: "Recognize polyglot inline comment prefixes (#, //, /*, --, <!--) for eidos:tombstone and eidos:allow-retired annotations."
    expect:
      body:
        contains:
          - "polyglot inline exemption annotations"
  - target: CMP-REPO-INITIALIZER
    operation: modify
    details: "Expand polyglot project-root manifest markers (Maven, Gradle, Bundler, CMake, Composer, Mix, setuptools, .NET) so non-Git roots named eidos are not misclassified as spec directories."
    expect:
      body:
        contains:
          - "without misclassifying polyglot roots named `eidos`"
  - target: CMP-CHANGELOG-GENERATOR
    operation: modify
    details: "Pass -c diff.relative=false on uncommitted delta diff inspection so user diff.relative=true config never corrupts paths."
    expect:
      body:
        contains:
          - "diff.relative=false"
vcs:
  branch: feat/dlt-2026-240-delta-bindings-boundary-and-schema-hardening
  base_commit: 922ab7286dd95340c04e4ffa18ec7e27f38686c8
---
# SpecDelta: Harden boundary ratchets, delta verifier, test bindings, design validation, and schemas

## Problem Statement
Wave 3 deep auditing uncovered 11 functional defects across SpecDelta verification, boundary ratchet enforcement, polyglot `test_binding` parsing/extraction, W3C DTCG token and design client ownership validation, tombstone inline comments, polyglot repository initialization, and v1 JSON Schemas (plus `diff.relative` sensitivity in `ChangelogGenerator`).

## Proposed Specification Changes
Co-evolve `CMP-DELTA-ENGINE`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, `CMP-SPEC-VALIDATOR`, `CMP-AST-SYMBOL-INDEXER`, `CMP-DELTA-AUDITOR`, `CMP-REPO-INITIALIZER`, and `CMP-CHANGELOG-GENERATOR`, and add `INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY` bound to `tests/test_delta_bindings_boundary_and_schema_hardening.py::test_inv_delta_bindings_boundary_and_schema_parity`.

## Implementation Plan
1. Unify cross-container and mixed `CNT-*`/`CMP-*` ratchet bucketing and shrink-count queries in `boundary_validator.py`.
2. Separate `operation: deprecate` from `operation: remove` and strip AsciiDoc comments directly on extracted bodies in `delta_verifier.py`.
3. Align `delta.schema.yaml` `expect.frontmatter` types with `delta_verifier.py` and tighten `system.schema.yaml` `tokens.manifest`.
4. Add Rust `mod_item` and TS/JS `describe` suite qualification in `test_spans.py`, delegate `validate_test_bindings` to `parse_test_binding`, and normalize pytest parametrize suffixes in `test_bindings.py` and `preprocess.py`.
5. Reject root-level and null `$value` without short-circuiting child groups and require active `design/client` ownership in `design_validation.py`.
6. Support polyglot inline tombstone comment prefixes in `audit.py`, polyglot root markers in `initializer.py`, and `-c diff.relative=false` in `changelog.py`.
