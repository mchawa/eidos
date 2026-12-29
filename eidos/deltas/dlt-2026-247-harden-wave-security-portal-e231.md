---
type: delta/mutation
id: DLT-2026-247-HARDEN-WAVE-SECURITY-PORTAL-E231
title: "Harden Wave 2 Security, Portal, Parsers, Sync, VCS, and CLI"
status: applied
intent:
  kind: bug
  motivation: "Remediate all 71 verified Wave 2 findings plus four architectural mini-refactors across Tracks A–F: lexical-first symlink containment across workspace/CLI/SQLite chokepoints (SEC-1..14, CLI-X1, Mini-Refactor #1), explicit CSS tokenizer and Mermaid secure/image/timeout/quote-state hardening plus Hypothesis-fuzzed draft frontmatter coercion and SSE/Windows-chunk fixes (PORTAL-1..9, Mini-Refactor #2), unified CommonMark container-stack scanning and fail-closed SQL/DSL/RPC/REST/delta/memory hardening (PARSE-1..14, Mini-Refactor #4a), polyglot co-change window rollover, symlink lexical/SHA-256 incremental sync equivalence, AST scope-filtered structural members, and honest LanguageAdapter capability truth (LANG-1..11, VCS-4/LANG-8, Mini-Refactor #4c), SQLite active_entities/active_invariants view unification across boundary/FTS/semantic/traversal/drift/catalog, shared barrel wildcard delegation, qualified find_references_in_db, explicit docs/ opt-in precedence, and bounded context source_path compaction (VCS-1..12, Mini-Refactors #3 & #4b), and UTF-8 surrogate-safe CLI JSON, manual 1..MAX_SAFE_CLI_INT bounds, bare/unreadable doctor checks, EOF-unclosed AGENTS.md fence rejection, and disjoint spec/memory/delta/changelog guards (CLI-1..13)."
  bug_classification: spec_gap
  severity: critical
mutations:
  - operation: modify
    target: CTR-EIDOS-CLI
    details: "Bump CTR-EIDOS-CLI to 4.4.1 for surrogate-safe UTF-8 JSON output, manual 1..9007199254740991 bounds with exit 1 JSON errors, rootless-monorepo env validation, bare/unreadable doctor guards, EOF-unclosed AGENTS.md fence rejection, agent/memory rejection in spec show, marker-gated spec discover, and empty/whitespace delta status/changelog rejection."
    expect:
      frontmatter:
        version: "4.4.1"
      body:
        contains:
          - "surrogate-safe structured JSON error envelopes"
          - "bare/`.git/` repository paths"
          - "rejecting explicit empty-string `\"\"` positional args"
  - operation: modify
    target: CTR-EIDOS-PORTAL
    details: "Bump CTR-EIDOS-PORTAL to 1.4.1 for CSS tokenizer allowlist (`>`), fixed-point `%%...%%` and `@{ ... img ... }` stripping, Mermaid `secure` lockdown, Hypothesis-verified draft coercion, SSE `?once=1&max_events=0` precedence, and Windows reserved dotted stem chunk prefixing."
    expect:
      frontmatter:
        version: "1.4.1"
      body:
        contains:
          - "INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA"
          - "CSS tokenizer allowlist sanitization"
          - "preserving `max_events=1` when `once=1`"
  - operation: modify
    target: CMP-PROJECT-RESOLVER
    details: "Co-evolve CMP-PROJECT-RESOLVER for Mini-Refactor #1 lexical-first symlink containment, SEC-4 linear glob collapse, SEC-6/14 safe_fs mount/long-filename/NUL guards, SEC-9 RepoFileFilter Path widening and pathspec magic preservation, SEC-13 resolve_git_dirs guards, and bind INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT."
    expect:
      frontmatter:
        invariants.id:
          - "INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT"
      body:
        contains:
          - "INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT"
          - "_find_lexical_symlink_escape"
          - "is_dir_excluded(rel_dir: str | Path)"
  - operation: add
    target: INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT
    details: "Bind INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT on CMP-PROJECT-RESOLVER to tests/test_wave2_sec_containment.py::test_sec1_in_repo_ancestor_symlink_rejected_across_all_chokepoints."
    expect:
      frontmatter:
        rule: "Workspace, CLI, and SQLite cache containment chokepoints"
        test_binding: "tests/test_wave2_sec_containment.py::test_sec1_in_repo_ancestor_symlink_rejected_across_all_chokepoints"
  - operation: modify
    target: CMP-PORTAL-GENERATOR
    details: "Co-evolve CMP-PORTAL-GENERATOR for unconditional draft frontmatter coercion (PORTAL-5/6), fixed-point `%%...%%` and `@{ ... img ... }` stripping, quote-state parity (PORTAL-2/3/7), and bind INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA."
    expect:
      frontmatter:
        invariants.id:
          - "INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA"
      body:
        contains:
          - "INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA"
          - "fixed-point `%%...%%` directive/comment stripping"
  - operation: add
    target: INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA
    details: "Bind INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA on CMP-PORTAL-GENERATOR to tests/test_wave2_portal_hardening.py::test_hypothesis_malformed_draft_frontmatter_always_validates_against_portal_schema."
    expect:
      frontmatter:
        rule: "get_portal_data() and design_payload.py MUST strictly coerce arbitrary malformed draft frontmatter"
        test_binding: "tests/test_wave2_portal_hardening.py::test_hypothesis_malformed_draft_frontmatter_always_validates_against_portal_schema"
  - operation: modify
    target: CMP-ARCHITECTURE-BOUNDARY-VALIDATOR
    details: "Co-evolve CMP-ARCHITECTURE-BOUNDARY-VALIDATOR for Mini-Refactor #3 active_entities SQL view contract authorization and is_active_entity_status filtering (VCS-1), and bind INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL."
    expect:
      frontmatter:
        invariants.id:
          - "INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL"
      body:
        contains:
          - "INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL"
          - "joining SQLite `active_entities` across contracts"
  - operation: add
    target: INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL
    details: "Bind INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL on CMP-ARCHITECTURE-BOUNDARY-VALIDATOR to tests/test_wave2_vcs_graph.py::test_mini_refactor_3_ast_guardrail_active_entity_views_and_json_valid."
    expect:
      frontmatter:
        rule: "Governance boundary, FTS, semantic, and k-hop traversal SQL queries"
        test_binding: "tests/test_wave2_vcs_graph.py::test_mini_refactor_3_ast_guardrail_active_entity_views_and_json_valid"
  - operation: modify
    target: CMP-AST-DIFF-CLASSIFIER
    details: "Co-evolve CMP-AST-DIFF-CLASSIFIER for Mini-Refactor #4c shared AST scope filtering (VCS-4/LANG-8), Rust tuple-struct visibility, label deduplication (VCS-2), per-extension effective_capabilities and honest adapter registry (LANG-9), and bind INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH."
    expect:
      frontmatter:
        invariants.id:
          - "INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH"
      body:
        contains:
          - "INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH"
          - "FUNCTION_SCOPE_NODE_KINDS"
          - "JVM_STRUCTURAL_MEMBER_EXTS"
          - "LanguageAdapterSpec.effective_capabilities"
  - operation: add
    target: INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH
    details: "Bind INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH on CMP-AST-DIFF-CLASSIFIER to tests/test_wave2_lang_sync.py::test_lang9_adapter_capability_truth_and_per_extension_effective_capabilities."
    expect:
      frontmatter:
        rule: "LanguageAdapterSpec extensions, structural_member_extensions, and effective_capabilities()"
        test_binding: "tests/test_wave2_lang_sync.py::test_lang9_adapter_capability_truth_and_per_extension_effective_capabilities"
  - operation: modify
    target: CMP-SPEC-PARSER
    details: "Co-evolve CMP-SPEC-PARSER for Mini-Refactor #4a unified CommonMark container-stack scanning in markdown_blocks.py, <= 3 column indent enforcement on is_matching_fence_close, and parser.py delegation onto markdown_blocks.py (PARSE-11, PARSE-12)."
    expect:
      body:
        contains:
          - "max_indent: int | None = 3"
          - "container-stack inline tilde neutralization"
          - "delegates `parse_markdown_tokens`"
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
    details: "Co-evolve CMP-TIERED-CONTEXT-COMPRESSOR for VCS-12 project_source_path and 2-stage _compact_source_paths token budget compaction."
    expect:
      body:
        contains:
          - "project_source_path"
          - "_compact_source_paths"
  - operation: modify
    target: CMP-GRAPH-TRAVERSAL-ENGINE
    details: "Co-evolve CMP-GRAPH-TRAVERSAL-ENGINE for Mini-Refactor #3 active_only: bool = True on execute_k_hop_traversal and active-filtered compute_delta_impact_in_db (VCS-2, VCS-10)."
    expect:
      body:
        contains:
          - "active_only: bool = True"
          - "active-filtered transitive `blast_radius`"
  - operation: modify
    target: CMP-INVARIANT-TRACEABILITY-VERIFIER
    details: "Co-evolve CMP-INVARIANT-TRACEABILITY-VERIFIER for VCS-10 active-only get_living_specs_catalog(..., include_inactive: bool = False) and active_only=True recommendations."
    expect:
      body:
        contains:
          - "include_inactive: bool = False"
          - "active_only=True"
  - operation: modify
    target: CMP-PORTAL-ASSETS
    details: "Co-evolve CMP-PORTAL-ASSETS for Mini-Refactor #2 CSS tokenizer, Mermaid secure lockdown, @{ img } neutralization, timeoutMs render guard, quote-state parity, <math>/<desc>/<title> sanitization, and React draft guards (PORTAL-1..8)."
    expect:
      body:
        contains:
          - "renderMermaidSvg"
          - "timeoutMs"
          - "explicit character/token CSS tokenizer"
  - operation: modify
    target: CMP-CLI-DELTA-COMMANDS
    details: "Co-evolve CMP-CLI-DELTA-COMMANDS for CLI-6 explicit is not None empty-string positional rejection and CLI-12 changelog --output whitespace/NUL validation."
    expect:
      body:
        contains:
          - "explicit `is not None` checks"
          - "custom `--output` parser rejecting empty, whitespace-only, and NUL-byte paths"
  - operation: modify
    target: CMP-CLI-INDEX-COMMANDS
    details: "Co-evolve CMP-CLI-INDEX-COMMANDS for CLI-7..10 manual 1..MAX_SAFE_CLI_INT JSON bounds, rootless-monorepo env validation, and empty --file/semantic action rejection."
    expect:
      body:
        contains:
          - "manual `1..MAX_SAFE_CLI_INT` bounds"
          - "rejecting empty/whitespace/comma-only `--file` inputs fail-closed"
  - operation: modify
    target: CMP-CLI-MEMORY-COMMANDS
    details: "Co-evolve CMP-CLI-MEMORY-COMMANDS for CLI-7 manual 1..MAX_SAFE_CLI_INT validation on memory search --limit."
    expect:
      body:
        contains:
          - "validates `memory search --limit` manually against `1..MAX_SAFE_CLI_INT`"
  - operation: modify
    target: CMP-DRIFT-DETECTOR
    details: "Co-evolve CMP-DRIFT-DETECTOR for Mini-Refactor #4b barrel wildcard delegation (VCS-8), active-entity drift filtering (VCS-2), sibling method vs top-level separation (VCS-5), private ESM/Rust barrel precision (VCS-6/7), and snapshot symlink/UTF-8 guards (SEC-5/11)."
    expect:
      body:
        contains:
          - "consumers_barrels.py:_expand_polyglot_wildcard_reexports"
          - "_extract_rust_pub_wildcard_keys"
          - "distinguishing qualified `Parent.method` symbols from bare top-level functions"
  - operation: modify
    target: CMP-FTS-QUERY-ENGINE
    details: "Co-evolve CMP-FTS-QUERY-ENGINE for Mini-Refactor #3 active_entities/active_invariants views (VCS-3) and qualified Parent.method reference filtering in find_references_in_db (VCS-11)."
    expect:
      body:
        contains:
          - "_active_entities_join_and_clause"
          - "_filter_qualified_reference_rows"
  - operation: modify
    target: CMP-SEMANTIC-EMBEDDING-ENGINE
    details: "Co-evolve CMP-SEMANTIC-EMBEDDING-ENGINE for Mini-Refactor #3 active_entities/active_invariants view filtering and parse_json_dict corrupt JSON resilience (VCS-3)."
    expect:
      body:
        contains:
          - "SQLite `active_entities`/`active_invariants` views"
          - "parse_json_dict"
  - operation: modify
    target: CMP-INCREMENTAL-SYNC-ENGINE
    details: "Co-evolve CMP-INCREMENTAL-SYNC-ENGINE for LANG-1..7, 9..11 co-change window rollover, symlink lexical & SHA-256 sync equivalence, parametrized test_binding pruning, and honest adapter-driven analysis_coverage."
    expect:
      body:
        contains:
          - "sliding-window rebuild"
          - "_prune_stale_synthetic_assert_edges"
          - "INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH"
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
    details: "Co-evolve CMP-CONTRACT-PARITY-VALIDATOR for PARSE-1,2,4,5,6,7,13 MySQL/T-SQL SQL lexer, shared DSL lexical/balance guard, fail-closed Python MCP/polyglot REST, tRPC variable mergeRouters, and negated auth precedence."
    expect:
      body:
        contains:
          - "_check_dsl_lexical_and_balance_errors"
          - "BEGIN TRY / END TRY BEGIN CATCH"
          - "not AllowAnonymous"
  - operation: modify
    target: CMP-DELTA-ENGINE
    details: "Co-evolve CMP-DELTA-ENGINE for PARSE-9 add-target UTF-8/YAML frontmatter verification and PARSE-10 scalar-list selector correlation and element-wise null projections."
    expect:
      body:
        contains:
          - "binary/non-UTF-8/unclosed-YAML frontmatter on `add` path targets"
          - "correlated single scalar-list selectors"
  - operation: modify
    target: CMP-DELTA-AUDITOR
    details: "Co-evolve CMP-DELTA-AUDITOR for PARSE-8 fail-closed mutations list-of-dicts validation."
    expect:
      body:
        contains:
          - "validates that `mutations` is a list of dicts fail-closed"
  - operation: modify
    target: CMP-CLI-APP
    details: "Co-evolve CMP-CLI-APP for SEC-2 lexical-first symlink guard and CLI-1/7/8 UTF-8 surrogate sanitization, shared positive-int validator, and env config validator."
    expect:
      body:
        contains:
          - "lone surrogate `U+D800..U+DFFF`"
          - "_validate_positive_cli_int"
          - "_validate_cli_env_config"
  - operation: modify
    target: CMP-CLI-DOCTOR-COMMANDS
    details: "Co-evolve CMP-CLI-DOCTOR-COMMANDS for CLI-2..5 bare/.git worktree checks, unreadable/file eidos/ detection, and EOF-unclosed AGENTS.md fence diagnostics."
    expect:
      body:
        contains:
          - "_detect_eidos_dir_access_issue"
          - "failing closed with exit code `1` inside bare repos and `.git/` directories"
  - operation: modify
    target: CMP-CLI-SPEC-COMMANDS
    details: "Co-evolve CMP-CLI-SPEC-COMMANDS for CLI-11 marker-gated discover and CLI-13 agent/memory rejection in spec show + 17 schemas help."
    expect:
      body:
        contains:
          - "rejecting `agent/memory` in `spec_show_cmd`"
          - "gating spec-directory parent resolution strictly on `has_eidos_markers`"
  - operation: modify
    target: CMP-CLI-CONTEXT-COMMAND
    details: "Co-evolve CMP-CLI-CONTEXT-COMMAND for CLI-8 fail-closed EIDOS_* env validation ahead of clean rootless-monorepo early returns."
    expect:
      body:
        contains:
          - "validates `EIDOS_*` env vars fail-closed prior to clean rootless-monorepo early returns"
  - operation: modify
    target: CMP-AGENT-ONBOARDING
    details: "Co-evolve CMP-AGENT-ONBOARDING for CLI-2 inaccessible dot-dir skipping and CLI-3 EOF-unclosed fence BlockStatus.MALFORMED protection."
    expect:
      body:
        contains:
          - "EOF-unclosed top-level fence detection"
          - "_is_symlink_or_inaccessible"
  - operation: modify
    target: CMP-MEMORY-ENGINE
    details: "Co-evolve CMP-MEMORY-ENGINE for PARSE-14 1-2 char Setext underlines, 4-column visual tab indent, and opening-fence-aware max_indent."
    expect:
      body:
        contains:
          - "1–2 char Setext underlines"
          - "4-column visual-width tab-expanded indented code blocks"
  - operation: modify
    target: CMP-REPO-CONFIG
    details: "Co-evolve CMP-REPO-CONFIG for SEC-12/CLI-X1 pre-int() bounds on EIDOS_SEMANTIC_MAX_INLINE_REFRESH and SEC-14 NUL-byte symlink helper guards."
    expect:
      body:
        contains:
          - "bounding digit length `<= 16` before `int()`"
          - "suppressing `ValueError` on NUL-byte paths cleanly"
  - operation: modify
    target: CMP-GRAPH-STORAGE
    details: "Co-evolve CMP-GRAPH-STORAGE for SEC-1 validate_cache_db tainted_git/tainted_pwd precedence and SEC-10 get_cached_spec_document symlink-loop/NUL safety."
    expect:
      body:
        contains:
          - "evaluating `tainted_git`/`tainted_pwd` in-repo ancestor symlinks strictly ahead of `containment_root`"
          - "cyclic symlinks or NUL bytes"
  - operation: modify
    target: CMP-PORTAL-SERVER
    details: "Co-evolve CMP-PORTAL-SERVER for PORTAL-9 SSE once=1 preserving max_events=1 even alongside max_events=0."
    expect:
      body:
        contains:
          - "preserving `max_events=1` whenever `once=1` is passed"
  - operation: modify
    target: CMP-PORTAL-BUILDER
    details: "Co-evolve CMP-PORTAL-BUILDER for PORTAL-9 Windows reserved dotted stem prefixing (CON.v1 -> spec_CON.v1.json)."
    expect:
      body:
        contains:
          - "prefixing Windows reserved device stems including dotted forms"
  - operation: modify
    target: CMP-GIT-DIFF-INSPECTOR
    details: "Co-evolve CMP-GIT-DIFF-INSPECTOR for VCS-9 explicit docs/-scoped governed opt-in precedence preserving INV-DRIFT-IAC-CONFIG-STRUCTURAL wildcard docs/** exclusion."
    expect:
      body:
        contains:
          - "allowing explicit `docs/`-scoped `drift.structural_globs` or leaf `owned_yaml_patterns` opt-ins"
  - operation: modify
    target: CMP-MERMAID-VALIDATOR
    details: "Co-evolve CMP-MERMAID-VALIDATOR for PORTAL-7 quote-state-safe split_mermaid_statements parity with mermaid.ts."
    expect:
      body:
        contains:
          - "ignoring single quotes and falling back when a double quote has no matching closer"
vcs:
  branch: fix/wave2-hardening-and-71-bugs
  base_commit: b455de4a86a665fe31a57d2330c9540a7a4978f7
---
# SpecDelta: Harden Wave 2 Security, Portal, Parsers, Sync, VCS, and CLI

## Problem Statement
Adversarial Wave 2 audits across all six subsystems of Eidos (Security & Containment, Portal & Mermaid, Parsers & Contracts, Language Adapters & Incremental Sync, VCS Drift & Knowledge Graph, and CLI & Plugin Onboarding) identified 71 verified bugs alongside four cross-cutting architectural opportunities requiring single-chokepoint unification and test-bound invariants.

## Proposed Specification Changes
1. **Security & Containment (Mini-Refactor #1, SEC-1..14, CLI-X1)**: Enforce lexical-first symlink containment across `CMP-PROJECT-RESOLVER`, `CMP-CLI-APP`, `CMP-GRAPH-STORAGE`, and `CMP-REPO-CONFIG` (`INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT`), collapse exponential glob backtracking, guard NUL bytes and long filenames in `safe_fs.py`, widen `RepoFileFilter` for absolute paths and pathspec magics, and bound `EIDOS_SEMANTIC_MAX_INLINE_REFRESH` before `int()`.
2. **Portal & Mermaid Defense-in-Depth (Mini-Refactor #2, PORTAL-1..9)**: Bump `CTR-EIDOS-PORTAL` to `1.4.1`, replace regex CSS sanitization with an explicit linear-time CSS tokenizer allowing `>`, enforce fixed-point `%%...%%` and `@{ ... img ... }` neutralization, Mermaid `secure` lockdown, render timeout, quote-state parity (`CMP-MERMAID-VALIDATOR`), `<math>`/`<desc>`/`<title>` sanitization, Hypothesis-fuzzed draft coercion (`INV-PORTAL-DRAFT-FRONTMATTER-FUZZ-SCHEMA`), SSE `once=1` precedence, and Windows reserved dotted stem chunk prefixing.
3. **Parsers, Contracts & Lifecycle (Mini-Refactor #4a, PARSE-1..14)**: Migrate `parser.py` onto `markdown_blocks.py` with container-stack `neutralize_inline_tilde_spans` and `<= 3` column `is_matching_fence_close`, harden SQL/DSL/RPC/REST fail-closed parity and auth negation in `CMP-CONTRACT-PARITY-VALIDATOR`, fail closed on malformed audit/add/expect inputs in `CMP-DELTA-ENGINE` / `CMP-DELTA-AUDITOR`, and harden Setext/tab/fence sanitization in `CMP-MEMORY-ENGINE`.
4. **Language Adapters & Incremental Sync (Mini-Refactor #4c, LANG-1..11, VCS-4/LANG-8)**: Bind `INV-LANGUAGE-ADAPTER-CAPABILITY-TRUTH` on `CMP-AST-DIFF-CLASSIFIER`, add AST scope filtering (`FUNCTION_SCOPE_NODE_KINDS`, `has_ancestor_kind`, `is_in_function_scope`) and per-extension `effective_capabilities()`, and harden co-change window rollover, symlink lexical/SHA-256 sync equivalence, parametrized `test_binding` pruning, and honest polyglot `analysis_coverage` in `CMP-INCREMENTAL-SYNC-ENGINE`.
5. **VCS Drift, Active Views & Context Compression (Mini-Refactors #3 & #4b, VCS-1..12)**: Bind `INV-ACTIVE-ENTITY-SQL-VIEW-GUARDRAIL` on `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, unify `active_entities`/`active_invariants` across `CMP-FTS-QUERY-ENGINE`, `CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-DRIFT-DETECTOR`, and `CMP-INVARIANT-TRACEABILITY-VERIFIER`, delegate barrel wildcard expansion acyclically, tighten qualified `find_references_in_db`, honor explicit `docs/` governed opt-ins in `CMP-GIT-DIFF-INSPECTOR` without relaxing wildcard `docs/**` exclusion, and bound component `source_path` rendering via `project_source_path` in `CMP-TIERED-CONTEXT-COMPRESSOR`.
6. **CLI & Plugin Onboarding (CLI-1..13)**: Bump `CTR-EIDOS-CLI` to `4.4.1`, sanitize lone surrogates in JSON output, replace Click `min=1` with manual `1..MAX_SAFE_CLI_INT` JSON bounds, fail closed on bare/`.git/` repos, unreadable `eidos/`, EOF-unclosed `AGENTS.md` fences, empty `--file`/semantic/delta/changelog inputs, and `agent/memory` in `spec show`.

## Implementation Plan
1. Land all 71 Wave 2 fixes and 4 mini-refactors with targeted unit, Hypothesis property, AST guardrail, and frontend Vitest regressions across `tests/test_wave2_*.py` and `src/eidos/portal/frontend/tests/wave2-portal-hardening.test.ts`.
2. Rebuild and verify the air-gapped portal bundle (`assets/portal/bundle.html.gz`), co-evolve all 33 affected living specs and bind 4 new invariants, then verify and apply `DLT-2026-247-HARDEN-WAVE-SECURITY-PORTAL-E231`.
3. Validate end-to-end with `eidos validate --fail-on-warnings`, `eidos drift --base main --fail-on-warnings`, `eidos doctor`, full pytest (`> 90%` per-file and diff coverage), frontend Vitest, `ruff`, `ty`, and `typos`.
