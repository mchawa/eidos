---
type: delta/mutation
id: DLT-2026-245-HARDEN-V1-SECURITY-GOVERNANCE-2414
title: "Harden v1.3.1 Security, Governance, Index, Portal, and CLI Parity"
status: applied
intent:
  kind: bug
  motivation: "Remediate all 81 verified v1.3.1 bug-hunt findings across Waves A-D (A1-A13, B1-B23, C1-C25, D1-D20): outermost-.git symlink containment, index.db/sidecar symlink rejection, Mermaid SVG/sentinel XSS & portal HTTP same-site/Origin isolation, ReDoS & AST recursion crashers, read-only cache fallback & CLI error/integer/path-default hardening, multi-level & head-ref monorepo drift/submodule isolation, non-empty delta expect schema & correlated list-of-dicts verification, contract/DDL/GFM/boundary parity, active-status filtering across FTS/semantic/memory/scaffolder, solution-style tsconfig & co-change fidelity, polyglot barrel/namespace consumer precision, CommonMark managed-block masking, safe_fs rollback/pruning, and CLI validate -p/--path parity."
  bug_classification: spec_gap
  severity: critical
mutations:
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.3.0 for eidos validate -p/--path parity, None path defaults on spec/delta/memory subcommands, eidos.yaml integer bounds, monorepo 6-field drift JSON aggregation, GitResolutionError warn_only semantics, delta status requested_status preservation, config init uninitialized guard, and portal build --out bounds."
    expect:
      frontmatter:
        version: "4.3.0"
      body:
        contains:
          - "eidos validate [PATH] [--path PATH]"
          - "9007199254740991"
          - "requested_status"
  - operation: modify
    target: CTR-EIDOS-PORTAL
    details: "Bump CTR-EIDOS-PORTAL to 1.3.1 for tightened Sec-Fetch-Site (same-site + cross-site) and Origin/Host isolation, coerced string YAML scalars, and SYS-001 empty-catalog fallback."
    expect:
      frontmatter:
        version: "1.3.1"
      body:
        contains:
          - "Sec-Fetch-Site: same-site"
          - "SYS-001"
  - operation: modify
    target: CNT-EIDOS-CORE
    details: "Document delta.schema.yaml minProperties: 1 on expect blocks, eidos-config.v1.schema.yaml integer maximum bounds, and safe_rmtree rollback in init_repository."
    expect:
      body:
        contains:
          - "minProperties: 1"
          - "maximum: 9007199254740991"
          - "safe_rmtree"
  - operation: modify
    target: CLT-WEB-PORTAL
    details: "Co-evolve Web Portal client spec for hydrateDeltaMutations lazy chunk mutation hydration and Mermaid SVG/sentinel strict sanitization."
    expect:
      body:
        contains:
          - "hydrateDeltaMutations"
          - "entity-sentinel decoding"
  - operation: modify
    target: CMP-CLI-APP
    details: "Expose MAX_SAFE_CLI_INT, cli_error_boundary(..., passthrough=()), echo_json stdlib fallback for >64-bit ints, and discover_workspace_eidos_dirs(..., head_ref=...)."
    expect:
      body:
        contains:
          - "MAX_SAFE_CLI_INT"
          - "passthrough: tuple[type[BaseException], ...] = ()"
          - "head_ref: str | None = None"
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
    details: "Default --path/-p to None across delta subcommands, bound --keep-recent to MAX_SAFE_CLI_INT, wrap archive/changelog in cli_error_boundary, and preserve on-disk status + requested_status on rejected transitions."
    expect:
      body:
        contains:
          - "requested_status"
          - "MAX_SAFE_CLI_INT"
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
    details: "Default --path/-p to None across all 9 memory subcommands, bound memory search --limit to MAX_SAFE_CLI_INT, and wrap storage calls in cli_error_boundary."
    expect:
      body:
        contains:
          - "1..MAX_SAFE_CLI_INT"
          - "cli_error_boundary"
  - operation: modify
    target: CMP-CLI-PORTAL-COMMANDS
    details: "Wrap portal serve/build in cli_error_boundary and reject empty/whitespace and repository-root --out paths in build_site_cmd."
    expect:
      body:
        contains:
          - "_parse_out_dir"
          - "cli_error_boundary"
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
    details: "Add -p/--path parity and positional conflict rejection on eidos validate, default spec subcommand --path to None, wrap validate/spec list in cli_error_boundary, fail closed on unreadable/corrupt specs, and bind INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT."
    expect:
      frontmatter:
        invariants.id:
          - "INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT"
      body:
        contains:
          - "INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT"
          - "path: Path | None = None"
  - operation: add
    target: INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT
    details: "Bind INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT on CMP-CLI-SPEC-COMMANDS to tests/test_bug_hunt_wave_d_cli.py::test_d19_validate_path_option_parity_and_conflict_rejection."
    expect:
      frontmatter:
        rule: "eidos validate MUST support -p/--path"
        test_binding: "tests/test_bug_hunt_wave_d_cli.py::test_d19_validate_path_option_parity_and_conflict_rejection"
  - operation: modify
    target: CMP-CLI-DRIFT-COMMANDS
    details: "Wrap detect_drift in cli_error_boundary with GitResolutionError passthrough, honor valid config/env warn_only on GitResolutionError, and aggregate all 6 top-level monorepo JSON fields."
    expect:
      body:
        contains:
          - "passthrough=(GitResolutionError,)"
          - "aggregating all six prefixed top-level fields"
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
    details: "Add extract_js_ts_cjs_and_default_symbols, extract Java/C# constructor_declaration signatures, and harden comment/PHP extraction iteratively against recursion blowup."
    expect:
      body:
        contains:
          - "extract_js_ts_cjs_and_default_symbols"
          - "constructor_declaration"
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
    details: "Add active_only: bool = False filtering and limit <= 0 short-circuit on execute_fts_query."
    expect:
      body:
        contains:
          - "active_only: bool = False"
          - "limit <= 0"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Add active_only: bool = False on query_semantic_embeddings, corrupt/truncated model verification, L2 vector normalization, and accepted-hit semantic_rank RRF increments."
    expect:
      body:
        contains:
          - "active_only: bool = False"
          - "model_ready=True"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Add git_repo_root/head_ref snapshot co-change parameters on sync_index/is_cochange_dirty/sync_git_cochange, TsConfigContext.package_imports_by_dir, isolated solution tsconfig baseUrl/rootDirs, symlinked tsconfig tracking, .git/shallow & count-1 co-change fidelity, parent status propagation to invariants, unreadable/TOCTOU file resilience, and bind INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION."
    expect:
      frontmatter:
        invariants.id:
          - "INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION"
      body:
        contains:
          - "INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION"
          - "TsConfigContext.package_imports_by_dir"
          - "git_repo_root: Path | None = None, head_ref: str | None = None"
  - operation: add
    target: INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION
    details: "Bind INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION on CMP-INCREMENTAL-SYNC-ENGINE to tests/test_bug_hunt_wave_c_sync.py::test_c6_solution_tsconfig_isolates_sibling_reference_baseurl_and_rootdirs."
    expect:
      frontmatter:
        rule: "Solution-style tsconfig.json references MUST isolate"
        test_binding: "tests/test_bug_hunt_wave_c_sync.py::test_c6_solution_tsconfig_isolates_sibling_reference_baseurl_and_rootdirs"
  - operation: modify
    target: CMP-MEMORY-ENGINE
    details: "Enforce is_active_entity_status in infer_memory_entities_for_paths and resolve_promotion_target, harden Markdown sanitization for nested generics/HTML/tildes, and fall back to BM25 on stale embeddings."
    expect:
      body:
        contains:
          - "is_active_entity_status"
          - "nested generics"
  - operation: modify
    target: CMP-LIFECYCLE-SCAFFOLDER
    details: "Add require_existing_parent: bool = False to create_spec skipping deprecated/retired parents, and harden discover_repository_blueprint manifest parsing."
    expect:
      body:
        contains:
          - "require_existing_parent: bool = False"
          - "skipping tool-only configs"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Record DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT, bind INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT, add recursive: bool = False on discover_nested_subproject_roots, prune nested Git submodules, harden chmod-000/ENAMETOOLONG checks, and support ESM/CJS tests and mixed route-bracket globs."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT"
        invariants.id:
          - "INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT"
      body:
        contains:
          - "DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT"
          - "INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT"
          - "recursive: bool = False"
  - operation: add
    target: INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT
    details: "Bind INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT on CMP-PROJECT-RESOLVER to tests/test_bug_hunt_wave_a_security.py::test_a1_pwd_cwd_symlink_bypass_blocked_in_git_repo."
    expect:
      frontmatter:
        rule: "In-repo symlinks strictly below an enclosing non-symlink .git root MUST fail closed"
        test_binding: "tests/test_bug_hunt_wave_a_security.py::test_a1_pwd_cwd_symlink_bypass_blocked_in_git_repo"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Document outermost-.git symlink containment, eidos-config.v1.schema.yaml integer maximum bounds, and drift.base_ref option-like/whitespace ref rejection."
    expect:
      body:
        contains:
          - "DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT"
          - "maximum: 9007199254740991"
          - "rejects option-like leading"
  - operation: modify
    target: CMP-DELTA-ENGINE
    details: "Reject nonexistent SYS-*/ARCH-* modify targets, enforce correlated list-of-dicts expect.frontmatter matching, strict bool vs int equality, delta.schema.yaml minProperties: 1, parent-vs-child INV-* conflict detection, and bind INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH."
    expect:
      frontmatter:
        invariants.id:
          - "INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH"
      body:
        contains:
          - "INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH"
          - "single correlated element"
          - "parent-spec removal/modification vs. child `INV-*`"
  - operation: add
    target: INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH
    details: "Bind INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH on CMP-DELTA-ENGINE to tests/test_bug_hunt_wave_b_delta.py::test_b4_bool_vs_int_strict_equality_and_empty_expect_schema."
    expect:
      frontmatter:
        rule: "delta.schema.yaml MUST enforce minProperties: 1"
        test_binding: "tests/test_bug_hunt_wave_b_delta.py::test_b4_bool_vs_int_strict_equality_and_empty_expect_schema"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Export hydrateDeltaMutations in specChunks.ts and harden Mermaid SVG/sentinel strict sanitization in mermaid.ts."
    expect:
      body:
        contains:
          - "hydrateDeltaMutations"
          - "post-render SVG DOM/CSS/media/DOM-clobbering sanitization"
  - operation: modify
    target: CMP-PORTAL-SERVER
    details: "Reject Sec-Fetch-Site: same-site alongside cross-site and enforce Origin vs bound host:port verification."
    expect:
      body:
        contains:
          - "Sec-Fetch-Site: same-site"
          - "_origin_matches_host"
  - operation: modify
    target: CMP-PORTAL-BUILDER
    details: "Prune stale specs/*.json and assets/portal-*.{js,css} via safe_unlink in _prune_stale_portal_files and inline /favicon.ico as a data:image/svg+xml URI on --single-file builds."
    expect:
      body:
        contains:
          - "_prune_stale_portal_files"
          - "safe_unlink"
          - "data:image/svg+xml"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Add git_repo_root/source_ref filtering on find_untouched_consumers, polyglot wildcard/barrel/namespace consumer precision, commit-range snapshot co-change threading, planned-mode unmapped coverage, and path-referenced deleted spec cross-layer nudges."
    expect:
      body:
        contains:
          - "_expand_polyglot_wildcard_reexports"
          - "git_repo_root: Path | None = None, source_ref: str | None = None"
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
    details: "Add nested_prefixes parameter on get_git_diff_files for multi-level & head-ref monorepo scoping and extend POLYGLOT_TEST_PATTERNS with ESM/CJS extensions."
    expect:
      body:
        contains:
          - "nested_prefixes: tuple[str, ...] | None = None"
          - "ESM/CJS `.mts`/`.cts`/`.mjs`/`.cjs`"
  - operation: modify
    target: CMP-AGENT-ONBOARDING
    details: "Upgrade managed_block.py to full CommonMark MarkdownIt block masking with ^ {0,3} markers and hand-edited full-removal protection, scan secondary .*/skills/ client directories in check_plugin_version_status, and handle non-UTF-8/directory AGENTS.md/CLAUDE.md gracefully."
    expect:
      body:
        contains:
          - "4-space/tab-indented code blocks"
          - "secondary `.*/skills/` client directories"
vcs:
  branch: fix/bug-hunt-v131-hardening
  base_commit: 4c50dcbe5600b13b303526888e8bb8f82edab272
---
# SpecDelta: Harden v1.3.1 Security, Governance, Index, Portal, and CLI Parity

## Problem Statement
Four coordinated bug-hunt audit waves (Waves A–D) against `v1.3.1` (`main@4c50dcb`) uncovered 81 verified defects across security/containment, crashers/DoS, governance/drift/delta integrity, SQLite/AST/index/context/memory correctness, Living Web Portal rendering/security, plugin/onboarding hygiene, and CLI UX parity:

- **Wave A (`A1`–`A13`, Security, Containment & Crashers)**: `$PWD`/`cwd` ambient-stop symlink bypass below `.git` roots, `.cache`/`index.db`/sidecar symlink escapes, Mermaid SVG HTML/CSS/media/DOM-clobbering XSS and internal `12.4.1` entity sentinel bypasses, `same-site`/mismatched `Origin` CSRF on the portal HTTP server, $O(N^2)$ ReDoS in `markdown_dialect.py`, `RecursionError` crashers on deep TS/PHP/comment nesting, unguarded `PermissionError`/TOCTOU failures in index sync, read-only SQLite cache mount crashes and missing `cli_error_boundary` coverage, eager Click `./eidos` `stat` across 23 subcommands, `ENAMETOOLONG`/symlink-loop crashes, missing `eidos.yaml`/CLI integer bounds, and context glob symlink synthesis.
- **Wave B (`B1`–`B23`, Governance, Drift, Delta & Monorepo Integrity)**: 2-level nested and `--head`-ref monorepo drift blind spots, Git submodule pruning, root-level `*.tf`/`**/*.tf` glob indexing, `delta audit --strict` active-spec rationale leaks, `delta verify` nonexistent `SYS-*`/`ARCH-*` fallback, cross-element `expect.frontmatter` mismatches, `bool` vs `int` equality and empty `expect` schema gaps, `delta changelog` branch/tag collisions and side-branch merges, SQL DDL / GFM escaped-pipe / OpenAPI / polyglot single-command CLI / retired-tier boundary parity, `delta conflicts` parent vs child `INV-*` overlaps, commit-range snapshot co-change fidelity, `eidos/product/` invariant scanning, `linguist-generated` consumer/boundary filtering, planned-mode unmapped code coverage, wildcard re-export body-only classification, ESM/CJS test patterns, mixed route-bracket globs, option-like `drift.base_ref` rejection, path-referenced deleted-spec cross-layer review, and monorepo 6-field drift JSON aggregation.
- **Wave C (`C1`–`C25`, Index, AST, Context, Memory & Semantic Search)**: Context token-budget clamping, active-status filtering across FTS/semantic/context/memory/invariants, `blast-radius` & `context -c CTR-*/DOM-*` expansion, memory Markdown sanitization, solution-style `tsconfig` per-reference isolation, symlinked `tsconfig.json` dirty tracking, `.git/shallow` & count-1 co-change fidelity, manifest-change co-change reprojection, Java/C# constructors, JS/TS CommonJS/`export namespace`/anonymous default symbols, polyglot barrel/wildcard/same-package consumer precision, `package.json` `#imports` & Vite query/hash/PHP relative resolution, stale-embedding BM25 fallback, corrupt model detection, L2 normalization & RRF accepted-hit ranks, and case-insensitive incoming references / `limit <= 0` FTS guard.
- **Wave D (`D1`–`D20`, Portal, Plugin, Scaffolder & CLI UX)**: YAML scalar string coercion, `hydrateDeltaMutations` chunked delta hydration, CommonMark managed-block masking and hand-edited full-removal protection, secondary `.*/skills/` skew checks, Markdown headings on terminal SpecDeltas, stale static portal build pruning via `safe_unlink`, frontend view/navigation/search/C4 node fixes, in-memory `init_repository` prevalidation & `safe_rmtree` rollback, `create_spec` active parent resolution, Markdown/Mermaid dialect edge cases, brownfield manifest hygiene, `GitResolutionError` `warn_only` parity, `config init` uninitialized workspace guard, `portal build` empty/repo-root `--out` rejection, non-UTF-8/directory `AGENTS.md`/`CLAUDE.md` resilience, unreadable/corrupt spec & rejected `delta status` reporting, `eidos validate -p/--path` parity, and single-file inline SVG favicon + flow step collision fixes.

## Proposed Specification Changes
- Co-evolve `CTR-EIDOS-CLI` (`4.3.0`), `CTR-EIDOS-PORTAL` (`1.3.1`), `CNT-EIDOS-CORE`, `CLT-WEB-PORTAL`, and all owning `CMP-*` specifications (`CMP-CLI-APP`, `CMP-CLI-DELTA-COMMANDS`, `CMP-CLI-MEMORY-COMMANDS`, `CMP-CLI-PORTAL-COMMANDS`, `CMP-CLI-SPEC-COMMANDS`, `CMP-CLI-DRIFT-COMMANDS`, `CMP-AST-SYMBOL-INDEXER`, `CMP-FTS-QUERY-ENGINE`, `CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-MEMORY-ENGINE`, `CMP-LIFECYCLE-SCAFFOLDER`, `CMP-PROJECT-RESOLVER`, `CMP-REPO-CONFIG`, `CMP-DELTA-ENGINE`, `CMP-PORTAL-ASSETS`, `CMP-PORTAL-SERVER`, `CMP-PORTAL-BUILDER`, `CMP-DRIFT-DETECTOR`, `CMP-GIT-DIFF-INSPECTOR`, `CMP-AGENT-ONBOARDING`).
- Record `DEC-WORKSPACE-OUTERMOST-GIT-SYMLINK-CONTAINMENT` on `CMP-PROJECT-RESOLVER`.
- Bind four new invariants: `INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT`, `INV-DELTA-NON-EMPTY-EXPECT-AND-CORRELATED-MATCH`, `INV-INDEX-ACTIVE-STATUS-AND-TS-ISOLATION`, and `INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT`.

## Implementation Plan
1. Land Wave A–D code and test fixes across `src/eidos/`, `assets/schemas/`, `assets/portal/bundle.html.gz`, and `tests/`.
2. Replace raw `.unlink()` calls in `initializer.py` and `portal/builder.py` with `safe_rmtree`/`safe_unlink` (`INV-SAFE-FS-ATOMIC-WRITE-GUARDRAIL`), align `test_bug_53` (CommonMark indented blocks) and `test_finding_04` case #9 (outermost-`.git` containment), and regenerate `tests/fixtures/cli_command_tree.json`.
3. Co-evolve all affected living specifications, `docs/guides/cli.md`, and bound invariants, then verify, audit, and apply `DLT-2026-245-HARDEN-V1-SECURITY-GOVERNANCE-2414`.
4. Run full verification gates: `eidos validate --fail-on-warnings`, `eidos delta verify`, `eidos delta audit --strict`, `eidos drift --base main`, `eidos index health`, `ruff`, `ty`, `pytest --cov`, `vitest`, and `build_assets.py --check`.
