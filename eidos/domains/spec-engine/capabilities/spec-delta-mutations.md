---
type: product/capability
id: CAP-SPEC-DELTA-MUTATIONS
title: "SpecDelta Semantic Mutation Engine"
domain: DOM-SPEC-ENGINE
status: active
version: "2.9.0"

business:
  personas:
    - eidos/personas/software-architect.md
    - eidos/personas/software-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/invariant-test-enforcement.md

technical:
  containers:
    - "CNT-EIDOS-CORE"
    - "CNT-EIDOS-CLI"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-MUTATION-REVERSIBILITY
      rule: "Applying a SpecDelta (apply_delta defaulting to verify=True) must require non-empty mutations, enforce declarative mutation verification across all composable operations (add, modify, remove, deprecate) before application, reject unsupported operations, update top-level YAML scalars without corrupting multiline quoted strings, and validate the updated SpecDelta via SpecValidator prior to committing status: applied to disk."
      test_binding: "tests/test_delta_engine.py::test_delta_execute_and_verify_lifecycle"
    - id: INV-REMOVAL-TOMBSTONE
      rule: "Removing a capability via SpecDelta must archive the spec with a tombstone entry rather than silently deleting history."
      test_binding: "tests/test_audit.py::test_delta_audit_tombstone_exemption"
    - id: INV-DELTA-DELETION-AUDIT
      rule: "SpecDeltas with deletion or deprecation mutations must pass index-driven, spec-scoped blast-radius auditing via index.db (file_tokens_fts and indexed_files) with word-bounded multi-term token matching, doc_type-based leak classification across governed specification, source_path, and test files, polyglot negative-test classification, fail-loud graph foreign-key verification, and zero unacknowledged active leaks."
      test_binding: "tests/test_audit.py::test_delta_deletion_audit_clean"
    - id: INV-DELTA-CHANGELOG-GENERATION
      rule: "eidos delta changelog must compile an auditable, SpecDelta-backed changelog partitioned by git release tags via batched Git ancestry queries, verifying status: applied strictly inside parsed YAML frontmatter (excluding proposed, draft, and rejected deltas), deduplicating Unreleased and branch delta commits by full canonical ID without prefix collisions, rendering project titles dynamically from SYS-*, and emitting zero hallucinated mutations."
      test_binding: "tests/test_changelog.py::test_delta_changelog_generation"
    - id: INV-DELTA-VERIFY-MODIFICATION-EVIDENCE
      rule: "'eidos delta verify' must reject empty mutations, evaluate expect post-conditions across add, modify, remove, and deprecate mutations (including null dotted-key deletion assertions and exact test_binding string matching), and report modify mutations as verified only on positive evidence of change to the targeted entity alongside a CRLF-normalized content digest differing from the shallow-clone-safe Git-history / vcs.base_commit baseline via _resolve_git_baseline_sha, never on entity existence or filesystem modification time alone."
      test_binding: "tests/test_delta_engine.py::test_delta_verify_requires_modification_evidence"
    - id: INV-DELTA-EXPLORATION-ARCHIVE-LEDGER
      rule: "'eidos delta archive' must retain all active SpecDeltas (proposed, in_review, approved) and Explorations (proposed, in_progress) plus the most recent keep_recent (default 15) terminal SpecDeltas and Explorations in hot directories, while moving older terminal artifacts into eidos/deltas/archive/ and eidos/explorations/archive/ as schema-valid .md files preserving full multi-line section bodies and '===' subsections, stripped expect blocks, and Git-resolved changelog integrity."
      test_binding: "tests/test_delta_engine.py::test_delta_and_exploration_archive_lifecycle"
    - id: INV-DELTA-CLI-INSPECTION
      rule: "'eidos delta show <ID>' must resolve both active (eidos/deltas/) and archived (eidos/deltas/archive/) SpecDeltas by full ID, unambiguous prefix, or path and emit complete frontmatter, mutations, and body output in Rich and --json modes."
      test_binding: "tests/test_delta_engine.py::test_delta_show_active_and_archived_cli"
    - id: INV-DELTA-AUTHORING-GUARDRAILS
      rule: "ChangelogGenerator must sanitize raw Markdown file extensions in rendered SpecDelta summaries so compiled CHANGELOG.md output never leaks broken raw file links, while verify_delta_mutations and SpecValidator must detect duplicate DEC-* declarations spanning a SpecDelta's decisions frontmatter and a target specification or expect.frontmatter.decisions.id with targeted remediation guidance."
      test_binding: "tests/test_delta_engine.py::test_delta_authoring_guardrails_changelog_hygiene_and_duplicate_dec_hint"
    - id: INV-DELTA-PARALLEL-CONFLICT-DETECTION
      rule: "detect_delta_conflicts and 'eidos delta conflicts' must compare all open non-terminal SpecDeltas (proposed, in_review, approved) to detect direct mutations[].target conflicts (high severity for remove/deprecate vs modify, medium for concurrent modify) and optional 1-hop blast-radius overlaps, exiting with code 1 under --strict when direct conflicts exist."
      test_binding: "tests/test_delta_engine.py::test_delta_parallel_target_and_blast_radius_conflicts"
    - id: INV-LIFECYCLE-AND-DELTA-HARDENING
      rule: "Lifecycle catalog, scaffolder, design, memory, audit, and SpecDelta engines must preserve YAML keys when plain scalars contain apostrophes or quotes in _set_frontmatter_scalar, reject path traversal and symlinks outside eidos_dir in create_spec and archive helpers while protecting root directories on rollback/delete, normalize baseline INV-* dicts via InvariantModel and preserve 0-byte Git blobs in _resolve_git_baseline_sha, require non-empty expect assertions and pure /{4,} Markdown block-comment delimiters in verify_delta_mutations, resolve active specs ahead of archived specs using relative paths, and match normalized tombstone allowed_reasons paths on exact or directory boundaries."
      test_binding: "tests/test_bug_hunt_wave1_spec_lifecycle.py::test_inv_lifecycle_and_delta_hardening"
    - id: INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP
      rule: "Workspace, Lifecycle, and Plugin operations must enforce symlink rejection (including symlinked target roots), preserve existing file permissions (or apply umask-compatible 0o666 defaults instead of 0o600) across atomic writes to AGENTS.md/CLAUDE.md and eidos/eidos.yaml, resolve Git worktree/HEAD/shallow state in CNT-EIDOS-CORE without upward imports into CNT-EIDOS-VCS, handle ambiguous SpecDelta prefixes cleanly in AuditEngine.audit_delta without uncaught ValueError, and parse SKILL.md frontmatter via canonical SpecParser primitives."
      test_binding: "tests/test_dedup_wave1_core_plugin.py::test_inv_lifecycle_plugin_atomic_and_archive_dedup"
    - id: INV-DELTA-EMPTY-LIST-AND-STATE-GUARD
      rule: "CMP-DELTA-ENGINE must fail closed in _evaluate_declarative_postcondition when expect.frontmatter asserts an empty list [] against a non-empty target list, route both apply_delta and set_delta_status(..., 'applied') through one shared precondition check rejecting direct rejected -> applied transitions and empty mutations: [], and expose canonical resolve_delta_target_path on delta_verifier.py/delta_engine.py with zero eidos.vcs.* imports."
      test_binding: "tests/test_delta_state_and_postcondition_guardrails.py::test_inv_delta_empty_list_and_state_guard"
    - id: INV-LIFECYCLE-MEMORY-CONFIG-HARDENING
      rule: "Lifecycle, memory, plugin onboarding, and config engines must order --merged HEAD changelog tags by commit ancestry with SemVer tie-breaking, resolve merge-commit applied deltas via -m and strip only SemVer v-prefixes; detect small-corpus duplicate memories and spec overlaps via corpus-size-independent lexical Dice/coverage alongside BM25; unify CommonMark fence opening on match_markdown_fence_open rejecting inline ~~~...~~~ spans; honor claude-import opt-out ahead of malformed markers; enforce semantic test leak auditing without hardcoded test_audit.py filename exemptions; exclude eidos/memory/** during --from-diff monorepo routing; discover companion-only Eidos skills for doctor skew checks; rewrite bare sibling .md refs on archival; fail closed on invalid EIDOS_NO_UPDATE_CHECK even under EIDOS_FORCE_UPDATE_CHECK=1; and reject post-prefix empty slugs in build_design_spec."
      test_binding: "tests/test_lifecycle_memory_config_hardening.py::test_inv_lifecycle_memory_config_hardening"
---
# Capability: SpecDelta Semantic Mutation Engine

## Job To Be Done (JTBD)
Define, review, and apply explicit composable mutations (`add`, `modify`, `remove`, `deprecate`) to features and invariants without leaving stale documentation.

## Intent
Replaces traditional essay-style RFCs with declarative, machine-verifiable mutations. When a feature is added, changed, or removed, a `SpecDelta` specifies the precise composable mutations and impacted invariants. Upon PR merge, the mutations are verified against the living specification catalog and the SpecDelta is transitioned to `status: applied`.

## Key Responsibilities
- **Orthogonal Composable Scope (`mutations[].operation` + `target`)**: Establishes non-empty composable `mutations[].operation` (`add` | `modify` | `remove` | `deprecate`, rejecting vacuous `mutations: []`) and prefix-resolved `mutations[].target` (determining the target entity kind across all 14 Eidos prefixes) as the single source of truth for SpecDelta scope and `x-eidos-ref` cross-reference validation, while 0-hop `affects` and k-hop `blast_radius` (including `invariants_to_enforce`) are derived dynamically from the living specification graph.
- **Standalone Blueprint Creation, Collision-Free Delta IDs & CLI Inspection (`create_delta`, `generate_collision_free_delta_id`, `eidos delta show`)**: Scans local `eidos/deltas/`, `eidos/deltas/archive/`, and visible Git branch delta refs to derive a mandatory title `<SLUG>` and engine-computed `<4HEX>` hash suffix (`DLT-YYYY-NNN-<SLUG>-<4HEX>`), enforces unambiguous prefix resolution in `find_spec_by_id_or_path` (rejecting bare year-only prefixes), exposes first-class `eidos delta show <ID> [--json]` inspection across active and archived SpecDeltas (`INV-DELTA-CLI-INSPECTION`), and tracks the 5 canonical `delta_status` states (`proposed`, `in_review`, `approved`, `applied`, `rejected`).
- **Default-Verified Application & Unified State Guard (`eidos delta apply [--verify/--no-verify]`, `INV-DELTA-EMPTY-LIST-AND-STATE-GUARD`)**: Enforces declarative mutation verification by default (`verify=True` unless `--no-verify` is explicitly supplied), routes both `apply_delta` and `set_delta_status(..., "applied")` through shared apply preconditions rejecting direct `rejected -> applied` transitions and empty `mutations: []`, verifies all composable `(operation, target_prefix)` pairs, updates YAML scalars safely via `_set_frontmatter_scalar`, and validates the updated `status: applied` SpecDelta via `SpecValidator` prior to committing to disk (`INV-MUTATION-REVERSIBILITY`).
- **Modification-Evidence Verification & Authoring Guardrails (`eidos delta verify`, `INV-DELTA-AUTHORING-GUARDRAILS`, `INV-LIFECYCLE-AND-DELTA-HARDENING`, `INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP`, `INV-DELTA-EMPTY-LIST-AND-STATE-GUARD`)**: Evaluates closed-schema non-vacuous declarative `expect:` post-conditions across `add`, `modify`, `remove`, and `deprecate` mutations (matching pure `/{4,}` Markdown block-comment delimiters, failing closed when `expect.frontmatter.<field>: []` is asserted against a non-empty list, treating empty `expect` sub-dicts as non-assertions, and supporting `null` dotted-key deletion assertions and exact `test_binding` matching) alongside CRLF-normalized, shallow-clone-safe baseline digest verification (normalizing baseline `INV-*` dicts through `InvariantModel` and preserving 0-byte Git blobs per `INV-DELTA-VERIFY-MODIFICATION-EVIDENCE`), preserves YAML keys containing plain-scalar apostrophes in `_set_frontmatter_scalar`, catches duplicate `DEC-*` declarations spanning a SpecDelta's `decisions` frontmatter and `expect.frontmatter.decisions.id` early with targeted authoring guidance, and sanitizes raw Markdown file references when compiling `CHANGELOG.md`.
- **Parallel SpecDelta Conflict Detection (`eidos delta conflicts`, `INV-DELTA-PARALLEL-CONFLICT-DETECTION`)**: Compares all open non-terminal SpecDeltas (`proposed`, `in_review`, `approved`) for direct `mutations[].target` collisions (high severity for destructive vs. modify pairs, medium for concurrent modifies) and 1-hop graph blast-radius overlaps.
- **Subdirectory Archive Partitioning & Multi-Line Exploration Preservation (`eidos delta archive [--keep-recent 15]`, `archive_explorations`)**: Retains all active SpecDeltas and Explorations plus the most recent `keep_recent` (default `15`) terminal artifacts in hot directories while moving older terminal SpecDeltas and Explorations into `archive/` subdirectories with full multi-line section preservation and Git-resolved changelog provenance (`INV-DELTA-EXPLORATION-ARCHIVE-LEDGER`).
- **Index-Driven Spec-Scoped Deletion Auditing (`eidos delta audit`)**: Pre-filters governed candidate files via the SQLite FTS5 `file_tokens_fts` inverted token table in `eidos/.cache/index.db`, honors `path` and `pattern` `tombstone.allowed_reasons` exemptions, resolves historical `delta/mutation` and `product/exploration` statuses in $O(1)$ from `entities`, and classifies leaks by `indexed_files.doc_type` and container `source_path` ownership (`INV-DELTA-DELETION-AUDIT`).
