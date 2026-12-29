---
type: tech/component
id: CMP-DELTA-ENGINE
title: DeltaEngine
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/lifecycle/delta_engine.py
  - src/eidos/core/lifecycle/delta_verifier.py
  - src/eidos/core/lifecycle/delta_baseline.py
  - src/eidos/core/lifecycle/delta_expectations.py
  - src/eidos/core/lifecycle/archiver.py
invariants:
  - id: INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY
    rule: "Mixed CNT/CMP boundary ratchets, delta deprecate/body/schema expect parity, polyglot test_binding resolution (Rust mod_item, TS describe, pytest parametrize, title colons), W3C DTCG token and active-client checks, polyglot tombstone annotations, initializer markers, and changelog diff.relative isolation must hold deterministically."
    test_binding: tests/test_delta_bindings_boundary_and_schema_hardening.py::test_inv_delta_bindings_boundary_and_schema_parity
  - id: INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH
    rule: "delta.schema.yaml MUST enforce minProperties: 1 on expect, expect.body, and expect.frontmatter; verify_delta_mutations MUST reject nonexistent SYS-*/ARCH-* modify targets, require a single matching element for correlated list-of-dicts expect.frontmatter assertions, and enforce strict bool vs int equality."
    test_binding: "tests/test_bug_hunt_wave_b_delta.py::test_b4_bool_vs_int_strict_equality_and_empty_expect_schema"
---
# Component: DeltaEngine

## Responsibility
Manages the end-to-end SpecDelta (`DLT-*`) lifecycle across five cohesive submodules: CRUD & state-machine orchestration (`delta_engine.py`), verification facade & conflict detection (`delta_verifier.py`), stateless Git-baseline & target-path resolution (`delta_baseline.py`), declarative `expect:` post-condition matching (`delta_expectations.py`), and lossless two-tier archive partitioning (`archiver.py`).

## Key Responsibilities & Collaborators
- **Blueprint Authoring & Lifecycle State Machine (`delta_engine.py`, `INV-LIFECYCLE-AND-DELTA-HARDENING`, `INV-DELTA-EMPTY-LIST-AND-STATE-GUARD`)**: Allocates cross-branch collision-free `DLT-YYYY-NNN-<SLUG>-<4HEX>` identifiers (`generate_collision_free_delta_id`, inspecting local, archived, and Git branch refs resolved via `resolve_git_dirs` alongside `slug_suffix`), scaffolds files (`create_delta`) with auto-detected `vcs.branch` / `vcs.base_commit`, enforces shared verify-gated apply preconditions across both `set_delta_status(..., "applied")` and `apply_delta` (via `_check_delta_apply_preconditions` and `_transition_delta_status`, rejecting direct `rejected -> applied` transitions and vacuous empty `mutations: []` lists), delegates reference-checked unlinking and empty-parent pruning to `unlink_spec_with_ref_check_and_prune_parent` during `delete_delta`, and exposes backward-compatible facade exports for verifier (`resolve_delta_target_path`) and archiver functions.
- **Git-Baseline, Canonical Target Path Resolution & Declarative Post-Condition Verification (`delta_verifier.py`, `delta_baseline.py`, `delta_expectations.py`, `INV-DELTA-BINDINGS-BOUNDARY-AND-SCHEMA-PARITY`, `INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH`)**: Exposes canonical `resolve_delta_target_path(raw_target, delta_rel_path, *, eidos_rel_prefix="eidos") -> str | None` (strictly inside `CNT-EIDOS-CORE` with zero `eidos.vcs.*` imports, joining only explicit `./`/`../` targets against the delta directory and clamping inside `eidos_rel_prefix`), evaluates non-empty `mutations[]` across all four composable operations (`add`, `modify`, `remove`, `deprecate` — rejecting nonexistent `SYS-*`/`ARCH-*` modify targets instead of falling back to existing system/architecture specs, requiring `deprecate` targets to exist with `deprecated`/`retired` status and failing with `MISSING` on absent targets rather than `ABSENT_AS_EXPECTED`) against CRLF-normalized, shallow-clone-safe Git baseline blobs (`_resolve_git_baseline_sha`, accepting explicit `head_ref`/`base_ref` so commit-range `eidos drift --base <base> --head <ref>` snapshots resolve delta creation and fallback baselines against `head_ref`/`base_ref` rather than checked-out `HEAD`, resolving `HEAD` and shallow-clone state via `read_git_head_sha` and `is_shallow_git_repository` in `CMP-PROJECT-RESOLVER` with zero upward `CNT-EIDOS-VCS` imports, caching Git delta-creation probes, normalizing baseline `INV-*` dicts through `InvariantModel`, preserving 0-byte Git blobs, and unifying `modify` digest checks via `_verify_modify_target_digest`) and non-vacuous structured `expect.body` / `expect.frontmatter` assertions (`verify_delta_mutations`, paired with `delta.schema.yaml` `minProperties: 1` on `expect`, `expect.body`, and `expect.frontmatter`, calling `strip_markdown_comments` directly on already-extracted spec bodies so bodies starting with `---` are never double-stripped, evaluating multi-key `expect.frontmatter` assertions under a shared list-of-dicts prefix against a single correlated element, enforcing strict `bool` vs `int`/`float` equality, failing closed when `expect.frontmatter.<field>: []` is asserted against a non-empty list, treating empty `expect` sub-dicts as non-assertions, and supporting `null` deletion and substring list checks in parity with `delta.schema.yaml`), exposes `is_delta_ready_to_apply` (shared by `CMP-DRIFT-DETECTOR` and `CMP-CLI-DOCTOR-COMMANDS` to enforce full `apply_delta` preconditions: active non-archived status, zero schema errors on the delta document, non-empty mutations, and 100% verified post-conditions), flags duplicate `DEC-*` authoring conflicts when a SpecDelta declares the same decision ID in both its own `decisions` frontmatter and a mutation's `expect.frontmatter.decisions.id` (`INV-DELTA-AUTHORING-GUARDRAILS`), and analyzes open non-terminal SpecDeltas (`proposed`, `in_review`, `approved`) for direct target collisions (including parent-spec removal/modification vs. child `INV-*` mutation conflicts) and 1-hop graph blast-radius overlaps via `detect_delta_conflicts` (`INV-DELTA-PARALLEL-CONFLICT-DETECTION`, querying `min_confidence = "derived"` so historical inferred `git_cochange` edges never trigger false-positive conflict warnings).
- **Lossless Two-Tier Archive Partitioning (`archiver.py`)**: Moves older terminal (`applied`/`rejected`) SpecDeltas and (`adopted`/`discarded`) Explorations into `eidos/deltas/archive/` and `eidos/explorations/archive/` (`archive_deltas`, `archive_explorations` via shared `_archive_spec_collection`, lazy `SpecValidator` instantiation, `resolve_safe_archive_dest`, and `extract_markdown_section_summary`), refusing symlinked archive directories or destinations, enforcing archive-root containment, and disambiguating colliding destination filenames while preserving full multi-line paragraph and `===` subsection content before unlinking archived explorations.

## Public Surface
- `generate_collision_free_delta_id(eidos_dir: Path, raw_id: str | None = None, title: str = "", slug_suffix: bool = False) -> str`
- `create_delta(eidos_dir: Path, raw_id: str = "auto", title: str = "Untitled SpecDelta", kind: str = "feature", slug_suffix: bool = False) -> Path`
- `resolve_delta_target_path(raw_target: str, delta_rel_path: str, *, eidos_rel_prefix: str = "eidos") -> str | None`
- `verify_delta_mutations(eidos_dir: Path, delta_id_or_path: str, *, git_repo_root: Path | None = None, snapshot_root: Path | None = None, git_sub_prefix: str = "", head_ref: str = "HEAD", base_ref: str | None = None) -> tuple[bool, str, DeltaVerificationReport | None]`
- `is_delta_ready_to_apply(eidos_dir: Path, delta_id_or_path: str, *, delta_rel_path: str = "", delta_status: str = "proposed", schema_error_paths: list[str] | set[str] | tuple[str, ...] | None = None, git_repo_root: Path | None = None, snapshot_root: Path | None = None, git_sub_prefix: str = "", head_ref: str = "HEAD", base_ref: str | None = None) -> dict[str, Any] | None`
- `detect_delta_conflicts(eidos_dir: Path, *, include_blast_radius: bool = True) -> dict[str, Any]`
- `apply_delta(eidos_dir: Path, delta_id_or_path: str, verify: bool = True) -> tuple[bool, str, Path | None]`
- `set_delta_status(...)`, `list_deltas(...)`, `get_delta_status_summary(...)`, `delete_delta(...)`
- `archive_deltas(...)`, `archive_explorations(...)`, `normalize_delta_mutation(m: dict) -> dict`

## Design Constraints & Operational Notes
- **Stateless Git Baselines (`DEC-INDEX-STATELESS-DERIVED-CACHE`)**: Resolves pre-delta baselines strictly from Git commit history (`vcs.base_commit`) rather than local SQLite snapshot tables, including across isolated commit-range `eidos drift` snapshots.
- **Pre-Apply Document Validation**: `apply_delta` validates the updated SpecDelta via `CMP-SPEC-VALIDATOR` (`validate_document`) before marking a SpecDelta `applied`.
