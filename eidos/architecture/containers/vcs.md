---
type: tech/container
id: CNT-EIDOS-VCS
title: "Eidos Git Drift & Lifecycle Engine"
status: active
container_type: "library"
runtime: "Python 3.12 / Git CLI / AST / orjson"
source_path: "src/eidos/vcs"

domain: DOM-VCS-LIFECYCLE
tier: core

contracts:
  provides: []
  consumes: []

decisions:
  - id: DEC-VCS-STATIC-INVARIANT-TRACEABILITY
    title: "Static Reference Traceability Only for Invariant Test Bindings"
    decision: "Verify INV-* test_binding strictly via static AST/token reference traceability (confirming the bound test file and function/Class::method exist and explicitly reference the INV-* ID), without executing test suites or inspecting runtime/AST assert statements."
    rationale: "Eidos is a fast, deterministic, language-runner-agnostic architectural governance engine, not a test runner. Delegating runtime assertion execution to native CI test runners (pytest, vitest, go test, cargo test, JUnit) keeps eidos validate and eidos drift sub-second, stateless, and decoupled from project virtualenvs, build toolchains, and external test fixtures."
    rejected_alternatives:
      - option: "Execute bound tests inside eidos drift / eidos validate"
        reason_rejected: "Couples Eidos to polyglot runtime environments, databases, and build toolchains, turning a sub-second static gate into a slow, stateful test runner."
      - option: "Inspect AST assert statements inside test bodies"
        reason_rejected: "Brittle across custom assertion helpers, framework-specific matchers, and polyglot DSLs while still unable to prove runtime behavioral correctness without test execution."
  - id: DEC-VCS-STRICT-UI-CONTRACT-DESIGN-DRIFT
    title: "Require Design Subgraph Coverage for Both Token and UI-Contract Frontend Changes"
    decision: "Require both token and ui_contract frontend modifications on containers or components bound to a CLT-* or DS-* design subgraph to substantively update a specification inside that bound design subgraph (tokens.json, DS-*, UIC-*, CLT-*, SCR-*, FLOW-*) or be declared in an active SpecDelta targeting the design subgraph, removing the owner_specs_by_file bypass for ui_contract changes."
    rationale: "Allowing CNT-*/CMP-* technical spec edits to satisfy ui_contract changes caused coding agents to skip UIC-*, SCR-*, FLOW-*, and CLT-* updates whenever React/Vue/Svelte props, CSS selectors, or screen routes changed. Containers without bound CLT-*/DS-* entities remain exempt."
    rejected_alternatives:
      - option: "Allow owning CNT-*/CMP-* technical spec edits to satisfy ui_contract drift"
        reason_rejected: "Silently bypasses UIC-*, SCR-*, FLOW-*, and CLT-* co-evolution on frontend prop, event, and route modifications."
    graduated_from: DLT-2026-125-SURFACE-DOMAINS-114F
  - id: DEC-VCS-UNIFIED-TEST-BINDING-SEMANTICS
    title: "Enforce Uniform file::symbol Test Bindings on Active Specs and Commit-Tree Evaluation on --base/--head Drift"
    decision: "Require every invariant on a status: active specification (CAP-*, POL-*, CNT-*, CMP-*, and UIC-*) to declare a concrete file::symbol test_binding across SpecValidator, invariants.py, delta.schema.yaml, and eidos-plan/SKILL.md (permitting TBD only while a spec is draft/planned or a SpecDelta is proposed/in_review/approved), evaluate specifications and invariants from the --head Git tree when --base/--head are passed without --uncommitted, and automatically run verify_delta_mutations plus _spec_coverage_verdict when a SpecDelta transitions to applied."
    rationale: "Allowing validator.py to skip N/A, TBD, NONE, and bare file paths on active specs while invariants.py flags N/A as uncovered creates a three-way contradiction with POL-INVARIANT-TEST-ENFORCEMENT. Likewise, validating dirty working-tree files during 'eidos drift --base A --head B' or skipping coverage checks via planned-mode 'continue' allows unverified mutations and stale specs to pass CI."
    rejected_alternatives:
      - option: "Exempt test_binding: N/A on status: active specifications"
        reason_rejected: "Violates POL-INVARIANT-TEST-ENFORCEMENT, which mandates that every technical invariant specify a concrete automated test binding."
      - option: "Inspect AST assert statements inside test bodies to filter weak tests"
        reason_rejected: "Violates DEC-VCS-STATIC-INVARIANT-TRACEABILITY and DEC-POL-STATIC-TRACEABILITY-BOUNDARY; Eidos filters only disabled test modifiers (.skip, .todo, .fixme) and non-test suite wrappers (describe) at symbol extraction time."
    graduated_from: DLT-2026-134-FIX-SHALLOW-9FAD
  - id: DEC-VCS-EXECUTABLE-IMPORT-RATCHET
    title: "Enforce Snapshot-Isolated Import Boundary Violations and Non-Blocking Ratchet Tightening Hints in detect_drift"
    decision: "Evaluate ARCH-*.import_boundaries and CNT-*/CMP-*.import_boundary once per detect_drift pass against snapshot-synced code_couplings (ast_import and ast_http), failing closed (is_clean=False, drift_detected=True) on boundary_violations (forbidden couplings or observed_imports > ratchet_baseline[].max_imports) while emitting non-blocking ratchet_shrink_candidates whenever observed_imports < max_imports."
    rationale: "Evaluating synced code_couplings against the --head snapshot prevents dirty working-tree files from contaminating commit-range CI gates, blocks architectural erosion immediately, and nudges teams to ratchet down legacy coupling ceilings without breaking clean builds when debt is paid down."
    rejected_alternatives:
      - option: "Fail eidos drift when observed_imports < max_imports until ratchet_baseline is manually lowered"
        reason_rejected: "Punishes developers with failing CI builds for paying down legacy coupling debt in refactoring PRs."
      - option: "Reuse copied working-tree index.db rows without syncing against the --head snapshot"
        reason_rejected: "Leaks uncommitted working-tree imports into --base/--head commit-range drift runs, violating INV-DRIFT-SHALLOW-AND-COMMIT-TREE-FIDELITY."
    graduated_from: DLT-2026-137-ADD-STATIC-FRONTEND-TO-A4CB
  - id: DEC-VCS-UNTOUCHED-CONSUMERS-ADVISORY
    title: "Surface Polyglot Untouched Sibling Consumers as Strictly Non-Blocking Drift Advisories Without Coverage-Report Parsing"
    decision: "Compute untouched_consumers inside CMP-DRIFT-DETECTOR (src/eidos/vcs/consumers.py) solely from SQLite-indexed polyglot AST imports (code_symbols), file_tokens_fts, and diff-changed/removed/body-modified symbols (including 1-hop re-export barrels/facades and deleted targets), emitting them as strictly non-blocking advisories in DriftCheckResult, JSON, and Rich terminal outputs that never fail is_clean or --fail-on-warnings (Markdown reports subsequently removed by DEC-VCS-DROP-DRIFT-MARKDOWN-REPORT), while keeping language-specific test coverage report parsing (coverage.json, LCOV, Cobertura) outside eidos drift."
    rationale: "Exposing exact untouched file:line consumers gives every AI coding harness—including those without subagents—deterministic caller-review coverage across all indexed languages in milliseconds. Keeping untouched_consumers non-blocking prevents false CI failures on backwards-compatible helper edits, and excluding coverage-report parsers preserves Eidos's polyglot architectural focus instead of reinventing diff-cover."
    rejected_alternatives:
      - option: "Fail eidos drift or --fail-on-warnings whenever untouched_consumers is non-empty"
        reason_rejected: "Backwards-compatible refactors and bug fixes legitimately leave callers unchanged; failing CI on valid untouched callers creates chronic noise."
      - option: "Add a --coverage flag parsing Python coverage.json or multi-format LCOV/Cobertura inside eidos drift"
        reason_rejected: "Couples Eidos's architecture gate to language-specific test coverage formats already served by dedicated tools and repo CI scripts."
    graduated_from: DLT-2026-177-SURFACE-UNTOUCHED-3F20
  - id: DEC-VCS-DROP-DRIFT-MARKDOWN-REPORT
    title: "Remove Redundant --markdown Flag and summary_markdown Renderer from eidos drift"
    decision: "Remove the --markdown / -m option from eidos drift (CTR-EIDOS-CLI 2.0.0), drop DriftCheckResult.summary_markdown and the Markdown table builder in src/eidos/vcs/report.py (renaming build_drift_remediation_and_summary to build_drift_remediation), and remove --markdown \"$GITHUB_STEP_SUMMARY\" from the scaffolded GitHub Actions workflow template."
    rationale: "CI drift checks are consumed programmatically via --json by AI coding agents or via standard terminal output; maintaining a third standalone Markdown table renderer duplicated every new drift signal across report.py, CLI flags, and tests without serving agent-first CI workflows."
    rejected_alternatives:
      - option: "Retain --markdown alongside --json and Rich terminal output"
        reason_rejected: "Requires updating and testing a third drift formatting surface on every new diagnostic field while remaining unused by AI coding agents and Eidos's own CI pipeline."
    graduated_from: DLT-2026-181-REMOVE-REDUNDANT-MARKDOWN-REPORT-C97C
---
# Container: Eidos Git Drift & Lifecycle Engine (C4 Level 2 Container)

## Architectural Boundary
This container represents the Git-native drift detection and specification reconciliation engine under `src/eidos/vcs/`. It inspects Git commit ranges (isolating `--base`/`--head` evaluation to the `--head` commit tree) and uncommitted working-tree diffs, performs structural AST symbol comparison, verifies static invariant test bindings (`file::func`, including `design/` `UIC-*` invariants), enforces `verify_delta_mutations` on newly applied SpecDeltas, enforces declarative `import_boundaries` and `ratchet_baseline` ceilings (`boundary_violations` and advisory `ratchet_shrink_candidates`), evaluates 1-hop knowledge graph neighborhoods to detect specification-to-code drift, and renders actionable remediation suggestions and agent prompts. It never executes project test runners or mutates Git history.

## Internal Structure & Key Mechanisms
- **Git Diff & Blob Inspection (`CMP-GIT-DIFF-INSPECTOR`: `src/eidos/vcs/diff.py`)**: Detects shallow repositories across standard checkouts and linked Git worktrees via `git rev-parse --is-shallow-repository` (failing closed on `fetch-depth: 1` single-commit diffs), parses uncommitted working-tree changes via NUL-delimited `git status --porcelain=v1 -z -uall`, classifies executable files under `docs/` as governed code and onboarding artifacts (`AGENTS.md`, `CLAUDE.md`, and generic top-level dot-directory `.*/skills/**/SKILL.md` paths excluding `.git`/`.venv`/`.cache`) for integrity checks, and batch-reads historical revisions via `git cat-file --batch`.
- **Snapshot Isolation, Structural Reconciliation, Untouched Consumers & Boundary Ratchet (`CMP-DRIFT-DETECTOR`: `src/eidos/vcs/drift.py`, `src/eidos/vcs/snapshot.py`, `src/eidos/vcs/structural.py`, `src/eidos/vcs/consumers.py`, `src/eidos/vcs/report.py`, `DEC-VCS-STRICT-UI-CONTRACT-DESIGN-DRIFT`, `DEC-VCS-UNIFIED-TEST-BINDING-SEMANTICS`, `DEC-VCS-EXECUTABLE-IMPORT-RATCHET`, `DEC-VCS-UNTOUCHED-CONSUMERS-ADVISORY`, `DEC-VCS-DROP-DRIFT-MARKDOWN-REPORT`)**: Isolates `--base`/`--head` evaluation and onboarding checks in `snapshot.py`, maps modified source files to owning `CMP-*`/`CNT-*` specs, filters intra-component symbol relocations across sibling `source_path` files out of `stale_removed_symbol`, detects non-blocking advisory `untouched_consumers` across reverse imports and 1-hop re-export barrels in `consumers.py`, enforces `verify_delta_mutations` and `_spec_coverage_verdict` on newly applied SpecDeltas, evaluates `import_boundaries` / `ratchet_baseline` constraints (`boundary_violations` and non-blocking `ratchet_shrink_candidates`), enforces bound design subgraph co-evolution, and formats actionable remediation suggestions and agent prompts (`report.py`).
- **Static Invariant Traceability (`CMP-INVARIANT-TRACEABILITY-VERIFIER`: `src/eidos/vcs/invariants.py`, `DEC-VCS-STATIC-INVARIANT-TRACEABILITY`, `DEC-VCS-UNIFIED-TEST-BINDING-SEMANTICS`)**: Scans `policies/`, `domains/`, `architecture/`, and `design/` (`UIC-*`) to verify that every active `INV-*` `test_binding` (`file::func` or `file::Class::method`) resolves to a non-skipped polyglot test symbol explicitly referencing the exact `INV-*` token.

## Quality Attributes & Operational Policies
- **Fail-Closed Git Ref Resolution (`INV-DRIFT-FAIL-CLOSED-ON-GIT-ERROR`)**: Unresolvable `--base` Git references immediately raise a `DriftError` rather than silently reporting a clean tree.
- **Static-Only Verification (`POL-INVARIANT-TEST-ENFORCEMENT`, `DEC-VCS-STATIC-INVARIANT-TRACEABILITY`)**: Never executes project test runners or external toolchains during `eidos drift`, maintaining sub-second, deterministic verification across polyglot repositories.
