---
type: tech/component
id: CMP-INVARIANT-TRACEABILITY-VERIFIER
title: InvariantTraceabilityVerifier
container: CNT-EIDOS-VCS
status: active
source_path: src/eidos/vcs/invariants.py
---
# Component: InvariantTraceabilityVerifier

## Responsibility
Verifies static polyglot `INV-*` `test_binding` traceability (`POL-INVARIANT-TEST-ENFORCEMENT`) across `policies/`, `domains/`, `architecture/`, and `design/` (`UIC-*`) specifications (`extract_invariants_and_verify`), detects undeclared orphan invariant IDs in test suites (`detect_orphan_invariants`), and recommends candidate `INV-*` bindings for unbound tests (`recommend_invariants_for_unbound_tests`).

## Key Responsibilities & Collaborators
- **Static Multi-Root Invariant Verification & Config-Aware Test Discovery (`invariants.py`, `DEC-VCS-STATIC-INVARIANT-TRACEABILITY`, `DEC-VCS-UNIFIED-TEST-BINDING-SEMANTICS`, `INV-VCS-DRIFT-AND-WORKSPACE-HARDENING`)**: Scans `policies/`, `domains/`, `architecture/`, and `design/` (`UIC-*`) roots to verify exact-bounded `INV-*` `test_binding` (`file::func` or `file::Class::method`) coverage against non-skipped polyglot test symbols backed by `test_binding_cache` in `CMP-GRAPH-STORAGE` using `is_test_binding_path_allowed` and `matches_bound_test_symbol`, delegates polyglot test-file discovery in `_load_or_update_test_binding_cache` to `discover_polyglot_test_files` and `discover_container_package_paths` (preserving `.NET` `is_dotnet_bin_dir` pruning alongside `workspace.exclude`, `workspace.tests.{include,exclude}`, and commit-range snapshot `.gitattributes` `linguist-generated`/`linguist-vendored` filtering via optional `git_repo_root` and `source_ref` across both Git-tracked and non-Git trees so test classification matches `CMP-GIT-DIFF-INSPECTOR`), strips TS/JS disabled test blocks (`test.skip`/`todo`/`fixme`, `describe.skip`, `xit`/`xtest` and skipped `describe`) and `describe` suite header titles with full line/block comment awareness in `_strip_ts_disabled_and_suite_calls`, and blanks commented-out code blocks and disabled preprocessor sections before token extraction.
- **Orphan Detection & Active-Filtered Unbound Test Recommendations (`INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL`)**: Flags undeclared `INV-*` tokens in test suites (`detect_orphan_invariants`, honoring optional `repo_config` and excluding pure-numeric invoice identifiers and pre-apply SpecDelta invariants), reconstructs the living spec catalog (`get_living_specs_catalog(..., include_inactive: bool = False)`, excluding deprecated/retired/archived specs by default unless explicitly requested), and ranks candidate active `INV-*` targets for unbound tests via `recommend_invariants_for_unbound_tests` (routing FTS retrieval strictly with `active_only=True`).

## Public Surface
- `InvariantTrace`
- `extract_invariants_and_verify(eidos_dir: Path, repo_root: Path, *, cached_tests: dict[str, _CachedTestFile] | None = None, repo_config: EidosConfig | None = None, git_repo_root: Path | None = None, source_ref: str | None = None) -> list[InvariantTrace]`
- `detect_orphan_invariants(repo_root: Path, known_invariant_ids: set[str], all_tests_content: dict[str, str] | None = None, eidos_dir: Path | None = None, *, cached_tests: dict[str, _CachedTestFile] | None = None, repo_config: EidosConfig | None = None, git_repo_root: Path | None = None, source_ref: str | None = None) -> list[tuple[str, str]]`
- `get_living_specs_catalog(eidos_dir: Path, repo_root: Path | None = None, *, include_inactive: bool = False) -> dict[str, list[dict]]`
- `recommend_invariants_for_unbound_tests(index_or_repo_root: Any, unbound_tests: list[str | dict[str, Any]] | None = None, *, eidos_dir: Path | None = None, top_k: int = 3, use_semantic: bool = True) -> dict[str, list[dict[str, Any]]]`

## Design Constraints & Operational Notes
- **Static-Only Traceability (`POL-INVARIANT-TEST-ENFORCEMENT`, `DEC-VCS-STATIC-INVARIANT-TRACEABILITY`)**: Confirms test symbol existence and explicit `INV-*` token references without executing project test runners or inspecting AST assertion statements; enforces strict enabled-only PHPUnit/Pest matching for `.php` test files without loose suffix fallback over ambiguous or disabled tests.
