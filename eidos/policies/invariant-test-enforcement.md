---
type: product/policy
id: POL-INVARIANT-TEST-ENFORCEMENT
title: "Mandatory Invariant Test Binding"
status: active
category: testing
severity: blocking
invariants:
  - id: INV-POL-INVARIANT-TEST-ENFORCEMENT
    rule: "Every technical invariant declared in a Capability, Policy, Container, Component, UI Component (UIC-*), or applied SpecDelta must specify a concrete file::func test_binding (rejecting empty, N/A, TBD, or bare file paths on status: active specifications, and rejecting disabled .skip/.todo/.fixme tests). A PR cannot merge if any bound test fails or is missing."
    test_binding: "tests/test_validator.py::test_validate_eidos_specifications"
decisions:
  - id: DEC-POL-STATIC-TRACEABILITY-BOUNDARY
    title: "Separation of Static Invariant Traceability from Test Execution"
    decision: "Scope Eidos invariant verification strictly to static bidirectional reference traceability (file::func existence + explicit INV-* token presence); Eidos is intentionally not responsible for executing tests or inspecting AST assertions."
    rationale: "Running test suites and evaluating assertions is the responsibility of the repository's native test runner in CI/local workflows, whereas Eidos enforces the structural link between architectural invariants and test symbols."
    rejected_alternatives:
      - option: "Run test suites or enforce AST assert heuristics inside Eidos"
        reason_rejected: "Violates single-responsibility boundaries by duplicating native test runners and introduces language-specific runtime coupling and false positives on custom assertion helpers."
---
# Policy: Mandatory Invariant Test Binding

## Rationale
Specifications without verifiable test bindings are merely aspirations. By binding every system invariant (e.g. "Guests cannot delete projects") to an automated test, the system ensures that AI agents cannot claim completion without providing green regression tests.

## Polyglot Test Verification
Eidos drift detection scans test directories across polyglot ecosystems:
- **Python**: `*.py` with pytest docstrings, marks, or function/class-qualified (`Class::test_method`) identifiers.
- **TypeScript / JavaScript**: `*.test.ts`, `*.spec.ts`, `*.test.tsx`, `*.spec.tsx` with Jest, Vitest, or Playwright.
- **Go**: `*_test.go` with `t.Log("INV-...")` or test identifiers.
- **Rust**: `tests/*.rs`, `*_test.rs` with doc comments.
- **Java / Kotlin**: `*Test.java`, `*Test.kt` with JUnit `@DisplayName` or `@Tag`.

## Verification Scope (Traceability vs. Runtime Assertions)
Eidos verifies invariant test bindings across `CAP-*`, `POL-*`, `CNT-*`, `CMP-*`, and `UIC-*` (`design/ui-component`) specifications strictly by **static bidirectional reference traceability**—confirming that every `status: active` specification declares a concrete `file::func` (or `file::Class::method`) `test_binding` (permitting `TBD` strictly on `draft`/`planned` specs and unapplied SpecDeltas, and rejecting `N/A` or disabled `.skip`/`.todo`/`.fixme` tests) and that the bound test symbol explicitly references the `INV-*` identifier in its docstring, comment, decorator, or test title. Eidos intentionally does **not** verify invariants by inspecting AST `assert` statements inside the test body; executing assertions and verifying runtime behavior is the responsibility of the native test runner (`pytest`, `vitest`, `go test`, `cargo test`, `junit`) in CI.
