---
type: product/capability
id: CAP-AGENT-ADAPTER
title: "Universal Agent Adapter & Context Slicing Engine"
domain: DOM-AGENT-INTELLIGENCE
status: active
version: "3.2.0"

business:
  personas:
    - eidos/personas/software-architect.md
    - eidos/personas/software-engineer.md
    - eidos/personas/product-lead.md
    - eidos/personas/autonomous-agent.md
  policies:
    - eidos/policies/invariant-test-enforcement.md
    - eidos/policies/zero-ai-call-dependency.md

technical:
  containers:
    - "CNT-EIDOS-CLI"
    - "CNT-EIDOS-INDEX"
    - "CNT-EIDOS-PLUGIN"
  components:
    - "CMP-AGENT-ONBOARDING"
    - "CMP-CLI-CONTEXT-COMMAND"
    - "CMP-CLI-DOCTOR-COMMANDS"
    - "CMP-CLI-INDEX-COMMANDS"
    - "CMP-CLI-MEMORY-COMMANDS"
    - "CMP-GRAPH-TRAVERSAL-ENGINE"
    - "CMP-SEMANTIC-EMBEDDING-ENGINE"
    - "CMP-TIERED-CONTEXT-COMPRESSOR"
  contracts:
    - "CTR-EIDOS-CLI"
  invariants:
    - id: INV-AGENT-ZERO-AI-DEPENDENCY
      rule: "Eidos must never initiate calls to AI/LLM APIs directly, functioning strictly as a deterministic substrate for external coding agents."
      test_binding: "tests/test_policy_zero_ai.py::test_pyproject_contains_zero_ai_dependencies"
    - id: INV-PLUGIN-SKILL-SIZE-CEILING
      rule: "Canonical skills must not grow: all 5 top-level skills under skills/ stay within their per-skill body word ceilings (eidos <= 2050, eidos-spec <= 2250, eidos-plan <= 1650, eidos-ops <= 850, eidos-memory <= 450) with each description <= 400 characters, skills/eidos/references/setup.md stays within <= 650 words, the target-free assets/onboarding/agents-md.md template is at most 250 words, and the block rendered with monorepo sub-project paths is at most 320 words."
      test_binding: "tests/test_plugin.py::test_bundled_skill_size_ceilings"
    - id: INV-PLUGIN-SKILL-CLI-PARITY
      rule: "Every eidos command path and long option that appears in an eidos invocation across canonical skills/ (all 5 skills/eidos*/SKILL.md files and skills/eidos/references/setup.md) or assets/onboarding/agents-md.md must resolve against the live Typer command tree (options checked against the resolved subcommand), so agents are never told to run removed or renamed commands."
      test_binding: "tests/test_plugin.py::test_bundled_skill_cli_parity"
    - id: INV-PLUGIN-SKILL-DELTA-RECONCILIATION
      rule: "Canonical skills/eidos/SKILL.md and skills/eidos-plan/SKILL.md (including the canonical DLT-2026-015 template) must enforce bottom-up 'eidos context -f' quoted-glob/comma reconciliation of Implementation Plan files against 1-hop ownership + design/* rules (excluding SYS-*/ARCH-* from container/component coverage), inline parent/body-only annotations avoiding UNMODIFIED verification failures, INV-* test pairing, live CLI/workspace path verification, autonomous pre-presentation 5-Dimension review (preferring a fresh read-only subagent with self-review fallback), pre-apply verify/audit/diff-review ordering, and a final post-apply 'eidos drift --uncommitted --json' gate."
      test_binding: "tests/test_plugin.py::test_eidos_plan_skill_blast_radius_reconciliation_rules"
    - id: INV-PLUGIN-MANAGED-BLOCK-SAFETY
      rule: "On eidos init and root AGENTS.md refresh, Eidos may only create or replace text between its own named managed block markers in shared instruction files (AGENTS.md, CLAUDE.md): user content outside the markers survives byte-for-byte, malformed markers cause a no-write error, hand-edited blocks (LF-normalized sha256 mismatch) are not overwritten without an explicit eidos init --force, and an unchanged block is never rewritten."
      test_binding: "tests/test_plugin.py::test_managed_block_preserves_user_content"
    - id: INV-DOCTOR-UPDATE-CHECK
      rule: "eidos doctor must check for newer eidos-ai releases on PyPI via check_cli_update_status with a bounded timeout, resolve live Git tag versions accurately in editable checkouts, report update availability and upgrade instructions in both Rich table and --json (checks.cli_update) outputs, and remain non-blocking (healthy=True, exit code 0) when an update is available or when PyPI is unreachable."
      test_binding: "tests/test_plugin.py::test_cli_doctor_update_check"
    - id: INV-AGENT-CONTEXT-SLICING
      rule: "Context slicing must extract compact, token-efficient architectural subgraphs across exact file paths, comma-separated paths, and deterministic '--file' glob patterns (including planned paths under existing or indexed parent directories and subdirectory CLI invocations) without phantom dependencies or circular module errors, surfacing structured epistemic provenance_tags (observed, derived, inferred), owning component domain_path and bound design (CLT-*/DS-*) pointers, capability file_path, business.personas, business.policies, and experience bindings (clients, design_systems, screens, flows, ui_components), and policy category/file_path in guardrails and deep tiers."
      test_binding: "tests/test_context.py::test_context_slice_by_file"
    - id: INV-AGENT-GRAPH-INDEX-FRESHNESS
      rule: "The embedded architectural knowledge graph (along with 'spec_validation_cache' and 'test_binding_cache') must automatically detect mtime/SHA-256 drift and lazily synchronize before query or drift execution, maintaining sub-10ms response times with zero external runtime dependencies."
      test_binding: "tests/test_graph_index.py::test_spike_b_zero_drift_on_mutation"
    - id: INV-SYMBOL-LOCATION-FIDELITY
      rule: "Indexed AST symbols must keep accurate source file and line coordinates, invalidated on edit, deletion, or ownership change, and served to find-symbol and repo-map without re-parsing source."
      test_binding: "tests/test_graph_index.py::test_code_symbols_invalidated_on_edit_and_delete"
    - id: INV-AGENT-TASK-RETRIEVAL-COVERAGE
      rule: "Task-prompt retrieval must index every entity (including child INV-* invariants, policy rules, and delta motivation in specs_fts.jtbd_or_rule and Markdown body prose including component Responsibility in specs_fts.body_text while stripping Markdown attribute headers) in FTS5, filter English stop-word and single-character noise tokens in build_fts_match_query (with fallback when all tokens are stop words), boost exact entity ID matches (including SYS-*, ARCH-*, PER-*, underscore IDs, and CMP-*/DEC-* exact-ID matches), de-compound camelCase/snake_case identifiers on both index and query sides, apply BM25 column weights positionally (UNINDEXED entity_id placeholder first), rank only sliceable entity types for context slices so historical SpecDeltas never consume top-k slots, resolve matched domains, design systems, personas (product/persona), and design entities (design/client, design/ui-component, design/screen, design/flow) to their member containers, components, capabilities, and invariants while prioritizing direct container matches ahead of 1-hop expansions, and purge stale invariant FTS rows on incremental sync."
      test_binding: "tests/test_graph_index.py::test_task_retrieval_indexes_invariants_and_filters_types"
    - id: INV-AGENT-HYBRID-SEMANTIC-FALLBACK
      rule: "Optional Hybrid RRF retrieval (CMP-SEMANTIC-EMBEDDING-ENGINE) must download Harrier ONNX artifacts from pinned HuggingFace commit SHAs with SHA-256 and Content-Length verification, verify all 3 fp32 weight files, serialize foreground and bounded inline refresh via semantic_sync.lock, persist spec-only entities.embed_sha256 digests and cache spec_embeddings across sync --force (isolated from AST code_symbols edits), enforce right-padded Harrier sts_query query formatting with HARRIER_DOC_MAX_LENGTH=4096 truncation, dead GQA present_k_dummy/present_v_dummy output pruning, length-sorted token-budgeted batching, and tau_min=0.50 cosine gating with exact entity ID pinning, and fall back 100% deterministically to FTS5 BM25 when onnxruntime or spec_embeddings are absent."
      test_binding: "tests/test_semantic_index.py::test_hybrid_semantic_rrf_and_deterministic_fallback"
    - id: INV-DOCTOR-SKILL-SKEW-DETECTION
      rule: "CMP-AGENT-ONBOARDING and eidos doctor must perform generic contained skill discovery (.agents/skills/eidos/SKILL.md prioritized ahead of sorted top-level .<client>/skills/eidos/SKILL.md excluding .git/.venv/.cache) plus sibling installed EIDOS_SKILL_NAMES companion skill inspection, evaluate deterministic bidirectional skew precedence (not_installed -> invalid -> cli_too_old -> outdated -> newer -> up_to_date), block with exit code 1 in eidos doctor on outdated/cli_too_old/invalid while staying non-blocking exit code 0 on up_to_date/newer/not_installed, emit clean JSON payloads (expected_version, installed_version, min_cli_version, cli_version, skill_path, status, status_text), and surface actionable npx skills / uvx npx-skills / uv tool upgrade guidance without hardcoded multi-harness adapter maps."
      test_binding: "tests/test_plugin.py::test_doctor_and_plugin_version_detect_bidirectional_skill_skew"
    - id: INV-DOCTOR-ONBOARDING-INTEGRITY
      rule: "eidos doctor must verify that the root AGENTS.md managed block (<!-- eidos:begin agents-md ... -->) is intact whenever installed eidos/SKILL.md or root skills-lock.json tracking 'eidos' is present unless explicitly opted out via <!-- eidos:agents-md off -->, directing missing/wiped block recovery to 'eidos init --force' while keeping malformed-marker repair distinct."
      test_binding: "tests/test_plugin.py::test_doctor_detects_wiped_agents_md"
    - id: INV-CONTEXT-GIT-DIFF-SLICING
      rule: "eidos context must support --uncommitted (-u), --base (-b REF), and --head REF options backed by CMP-GIT-DIFF-INSPECTOR to slice deduplicated architectural guardrails across modified Git files, returning exit code 0 on clean empty working trees and failing closed (exit code 1) on unresolvable --base references."
      test_binding: "tests/test_context.py::test_context_uncommitted_and_base_diff_slicing"
    - id: INV-SEMANTIC-COMPLETE-RRF-GATE
      rule: "is_semantic_index_complete(conn, *, model_id=None) must derive semantic coverage completeness purely from SQL coverage over spec_embeddings and entities.embed_sha256 decoupled from context.semantic.max_inline_refresh (returning False on empty or >10 missing / <85% coverage), sync_spec_embeddings must commit batches and orphan prunes atomically under _advisory_db_lock + _immediate_write_transaction with zero detached background worker spawns, and execute_fts_query must serve as the single query-time automatic semantic refresh boundary—synchronously refreshing 1..max_inline_refresh stale or missing specs inline (0 disables inline refresh, honoring PRAGMA query_only and contended semantic_sync.lock) before gating Hybrid RRF on is_semantic_index_complete(conn) so incomplete coverage falls back deterministically to FTS5 BM25."
      test_binding: "tests/test_semantic_index.py::test_partial_semantic_embeddings_fall_back_to_bm25"
    - id: INV-CONTEXT-TEAM-MEMORY-ATTACHMENT
      rule: "CMP-TIERED-CONTEXT-COMPRESSOR must attach active team operational memories (agent/memory, MEM-*) via a secondary budgeted pass (anchored by entity ID, file/glob path, or secondary agent/memory FTS query plus tier-capped untargeted global memories: anchor <=2/0, guardrails <=3/2, deep <=5/3) without displacing primary TASK_SLICE_ENTITY_TYPES entities, surface clipped guidance (<=220 chars on guardrails, <=300 chars on deep under _compact_prose; keeping why exclusive to deep) when _compact_memories is False, preserve honest empty slices by omitting untargeted globals when zero entities or anchored memories match, omit the memories key when empty, and run Stage 0 memory-first pruning in _enforce_token_budget (stripping guidance first) before evicting architectural invariants, decisions, or capabilities."
      test_binding: "tests/test_context.py::test_context_secondary_team_memory_attachment_and_budget_precedence"
    - id: INV-MEMORY-CLI-AND-SKILL-PARITY
      rule: "The 9-subcommand eidos memory CLI command group (CMP-CLI-MEMORY-COMMANDS: add with optional --summary/--from-diff/--auto-entities, update, list, search, show, verify, archive, audit, promote) must support both Rich and --json outputs, keep eidos memory audit strictly non-blocking (exit code 0 even with stale, expired, duplicate, or overlapping memories), reject personal category 'user' and unknown promotion targets with exit code 1, and stay in strict CLI parity with skills/eidos-memory/SKILL.md (<= 450 words), skills/eidos/SKILL.md Stage 2 memory check (<= 2050 words), and broadened root AGENTS.md capture trigger."
      test_binding: "tests/test_memory.py::test_memory_cli_subcommands_and_nonblocking_audit"
    - id: INV-DOCTOR-TEAM-MEMORY-ADVISORY
      rule: "eidos doctor (CMP-CLI-DOCTOR-COMMANDS) must emit a strictly non-blocking advisory checks.team_memories payload (ok: true, status: clean|empty|needs_review, total_active, fresh, stale, expired, unverifiable, detail) and Team Memories table row without failing healthy or exit code 0."
      test_binding: "tests/test_memory.py::test_doctor_team_memories_advisory_nonblocking"
    - id: INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES
      rule: "Optional eidos/eidos.yaml configuration must deterministically override context (default_tier, budgets, repo_map_max_tokens, semantic.enabled/variant/model_mirror_url/max_inline_refresh with EIDOS_SEMANTIC_MAX_INLINE_REFRESH and unconditional HARRIER_ARTIFACT_MANIFEST SHA-256 verification), memory (commit_drift_threshold, tier_caps, default_expiry_days with --expires none opt-out), lifecycle.archive (keep_recent, include_explorations), doctor (doctor.updates_check and checks.repo_config), and portal (serve/build defaults with --open/--no-open and --single-file/--no-single-file) while explicit CLI flags override config and eidos context never applies drift.base_ref."
      test_binding: "tests/test_config.py::test_context_memory_hook_plugin_and_portal_config_overrides"
    - id: INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING
      rule: "When invoked from a Git monorepo root containing nested sub-project eidos/ directories (both subproject-only layouts and root+subproject layouts), the CLI must accept both global root '-p'/'--path' before any subcommand (with subcommand --path/PATH override precedence) and per-subcommand '--path'; without an explicit path, CLI commands must auto-route path-shaped and single-dirty-subproject inputs (eidos context -f/--uncommitted, eidos index blast-radius <path>, eidos memory add --file/--from-diff with sub-project-relative path normalization, and path-shaped spec/delta/memory targets), fail closed with discovered_subprojects hints without creating bogus root eidos/.cache/index.db caches on ambiguous rootless queries, surface nested_subprojects hints on root index queries, aggregate multi-subproject eidos drift and eidos validate without false-green root passes, and document -p <subproject>/eidos scoping in root AGENTS.md and bundled skills within INV-PLUGIN-SKILL-SIZE-CEILING."
      test_binding: "tests/test_monorepo_subprojects.py::test_monorepo_root_cli_routing_drift_validate_and_hooks"
    - id: INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING
      rule: "CMP-AGENT-ONBOARDING managed-block and version helpers must handle malformed CLAUDE.md/AGENTS.md managed blocks without unhandled ValueError while ignoring fenced @AGENTS.md examples during eidos init projection, enforce strict symlink containment during skill discovery, and order PEP 440 dev/alpha/beta/rc and compound pre-release versions accurately in _to_comparable_semver."
      test_binding: "tests/test_bug_hunt_wave1_spec_lifecycle.py::test_inv_plugin_installer_and_semver_hardening"
    - id: INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING
      rule: "CNT-EIDOS-CLI commands must emit structured JSON responses and --json errors exclusively via echo_json/fail_cli, escape Rich markup brackets (such as [id] route segments and character-class globs) in human-readable CLI error output, parse affected-tests --file arguments with split_brace_aware_csv so {a,b} globs never fracture, resolve archived SpecDeltas in 'eidos delta status' consistently with 'eidos delta show', and resolve custom spec-directory repo roots uniformly via resolve_cli_repo_root."
      test_binding: "tests/test_dedup_wave3_cli.py::test_inv_cli_unified_error_and_workspace_routing"
    - id: INV-SYMBOL-REF-CONTEXT-AND-BLAST-RADIUS
      rule: "Symbol-scoped execute_k_hop_traversal (CMP-GRAPH-TRAVERSAL-ENGINE) must project direct non-test symbol_references caller components as depth-1 provenance='ast_reference' (confidence='derived', via_rel_type='references_symbol') neighbors with caller evidence when min_confidence <= 'derived' (and omit them under min_confidence='observed'), while task-only context slicing (CMP-TIERED-CONTEXT-COMPRESSOR) must boost non-defining caller components strictly for unambiguous defined symbols whose distinct caller component fanout is within 1..4 (ICF cap), ranked below definitions and never displacing explicit entity IDs, FTS rank #1, or tier token/invariant guardrails."
      test_binding: "tests/test_symbol_ref_context_blast.py::test_symbol_references_blast_radius_and_icf_gated_task_context"
---
# Capability: Universal Agent Adapter & Context Slicing Layer

## Job To Be Done (JTBD)
Enable the team to use any state-of-the-art coding agent (Antigravity agy, Claude Code, Cursor, Aider, Cline, Kilo Code, OpenCode, GitHub Copilot, OpenAI Codex) interchangeably without rewriting project workflows.

## Intent
Avoids vendor lock-in and eliminates context window bloat. External AI coding assistants—including Google Antigravity `agy`, Claude Code, Cursor, Aider, Cline, Kilo Code, OpenCode, OpenAI Codex, and GitHub Copilot—query the deterministic Eidos CLI (`eidos context --json`) to retrieve token-budgeted, graph-indexed architectural slices and verify invariant compliance before committing changes.

In strict adherence to *POL-ZERO-AI-CALL-DEPENDENCY*, Eidos never initiates AI/LLM calls itself. Instead, it provides the authoritative, noise-free substrate (C4 topology, interface contracts, governing policies, and test-bound invariants) that grounds external agents and prevents architectural drift.

## Key Responsibilities
- **Deterministic Substrate & Monorepo Root Auto-Routing (`INV-MONOREPO-ROOT-CLI-AND-HOOK-ROUTING`, `INV-CLI-UNIFIED-ERROR-AND-WORKSPACE-ROUTING`)**: Exposing machine-readable JSON envelopes and Rich markup-escaped human errors uniformly across CLI commands (`echo_json`, `fail_cli` preserving literal `[id]` route segments and character-class globs), brace-aware `--file` CSV parsing across `eidos context` and `eidos index affected-tests` (`split_brace_aware_csv`), archived SpecDelta status/show parity, custom spec-directory repo-root resolution (`resolve_cli_repo_root`), monorepo root auto-routing, fail-closed `discovered_subprojects` / `nested_subprojects` hints, multi-subproject `drift`/`validate` evaluation across both sub-project-only and hybrid root+sub-project layouts, and `-p <subproject>/eidos` scoping guidance in root `AGENTS.md` and bundled skills.
- **Tiered Context Slicing & Repository Config Overrides (`CMP-TIERED-CONTEXT-COMPRESSOR`, `CMP-CLI-CONTEXT-COMMAND`, `INV-AGENT-CONTEXT-SLICING`, `INV-CONTEXT-GIT-DIFF-SLICING`, `INV-CONTEXT-TEAM-MEMORY-ATTACHMENT`, `INV-CONTEXT-AND-HOOK-CONFIG-OVERRIDES`)**: Extracting token-efficient architectural subgraphs across exact file paths, comma-separated file lists, quoted `--file` glob patterns (including `{a,b}` brace globs and planned non-existent files under existing or indexed parent directories), working-tree or branch changes (`--uncommitted`, `--base`, `--head`), entity IDs, and task prompts, attaching optional secondary budgeted team operational memories (`MEM-*`) with computed freshness and Stage 0 memory-first pruning, and honoring optional `eidos/eidos.yaml` overrides for context budgets/tiers/semantic mirror, memory drift thresholds/caps/default expiry, archive retention, doctor update checks, and portal defaults with explicit CLI flag override precedence.
- **Hybrid Lexical-Relational Retrieval**: Combining FTS5 BM25 search with graph-neighborhood traversals to resolve engineering prompts to architectural entities.
- **Architectural Blast-Radius Analysis (`INV-SYMBOL-REF-CONTEXT-AND-BLAST-RADIUS`)**: Confidence-filtered recursive CTE impact mapping (`eidos index blast-radius --min-confidence <inferred|derived|observed>`) with symbol-scoped `ast_reference` (`references_symbol`) caller-site evidence projection and ICF-gated task context caller boosting allowing agents to distinguish directly observed spec facts and derived AST/HTTP/reference couplings from inferred hits before proposing code changes.
- **External Agent Skill Distribution & Bidirectional Multi-Skill Skew Diagnostics (`CMP-AGENT-ONBOARDING`, `INV-DOCTOR-SKILL-SKEW-DETECTION`, `INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING`)**: Delegates Agent Skill (`agentskills.io`) installation and updates exclusively to `npx skills add mchawa/eidos` (or `uvx npx-skills add mchawa/eidos` without Node) from canonical `skills/`, performs generic contained skill discovery (`.agents/skills/eidos/SKILL.md` first, then sorted top-level `.<client>/skills/eidos/SKILL.md` excluding `.git`/`.venv`/`.cache`) plus sibling installed `EIDOS_SKILL_NAMES` companion inspection and read-only `skills-lock.json` detection, compares installed `metadata.version` and optional `metadata.min_cli_version` against `assets/onboarding/VERSION` and `get_cli_release_semver()` in deterministic precedence (`not_installed -> invalid -> cli_too_old -> outdated -> newer -> up_to_date`), blocks `eidos doctor` on `outdated`/`cli_too_old`/`invalid`, orders PEP 440 pre-release/dev SemVer cleanly in `_to_comparable_semver`, and keeps fence-masked, malformed-safe `CLAUDE.md` projection.
- **Canonical `AGENTS.md` Bridge & Doctor Integrity (`INV-PLUGIN-MANAGED-BLOCK-SAFETY`, `INV-DOCTOR-ONBOARDING-INTEGRITY`)**: `eidos init` (`--agents-md/--no-agents-md`, default `--agents-md`) projects one target-free, marker-delimited, hash-stamped Eidos block into the repository's root `AGENTS.md` (plus conditional `CLAUDE.md` `@AGENTS.md` when `CLAUDE.md` or `.claude/` exists), verified continuously by `eidos doctor` alongside `checks.repo_config` whenever installed `eidos/SKILL.md` or root `skills-lock.json` tracking an Eidos skill is present.
- **Multi-Skill Catalog & SpecDelta Reconciliation (`INV-PLUGIN-SKILL-SIZE-CEILING`, `INV-PLUGIN-SKILL-CLI-PARITY`, `INV-PLUGIN-SKILL-DELTA-RECONCILIATION`, `INV-MEMORY-CLI-AND-SKILL-PARITY`)**: The 5 top-level skills (`skills/eidos/SKILL.md` + `skills/eidos/references/setup.md`, `skills/eidos-spec/SKILL.md`, `skills/eidos-plan/SKILL.md`, `skills/eidos-ops/SKILL.md`, and `skills/eidos-memory/SKILL.md`) carry trigger-focused metadata, per-skill no-growth word ceilings (including `references/setup.md <= 650` and `eidos-memory <= 450` words), test-enforced CLI parity across all `skills/**/*.md`, bottom-up `eidos context -f` reconciliation of `Implementation Plan` files against 1-hop ownership and `design/*` rules (with inline `UNMODIFIED`-avoidance annotations, `INV-*` test pairing, and compliant `DLT-2026-015` templates), mandatory autonomous pre-presentation 5-Dimension SpecDelta review (preferring a fresh read-only subagent with self-review fallback), pre-apply verify/audit/diff-review ordering, and a final post-apply `eidos drift --uncommitted --json` gate.

## Tiered Context Slicing Architecture

Eidos implements a three-tier context compression model:

| Tier | Approximate Size | Contents Included |
| --- | --- | --- |
| `anchor` | ~140 tokens | Owning container (`CNT-*`) and internal component (`CMP-*`), runtime, `source_path`, bound domain, compact `DEC-*` architectural decisions (`title`, `decision`, and rejected option names), direct interface contract (`CTR-*`) signatures, and up to 2 anchored `MEM-*` summaries (0 globals). |
| `guardrails` | ~300–900 tokens | Everything in `anchor`, plus structured epistemic `provenance_tags` (`observed`, `derived`, `inferred`), bounded `DEC-*` rationale and `rejected_alternatives`, component `domain_path` and bound `design` (`CLT-*`/`DS-*`) pointers, domain capabilities (`CAP-*` with `file_path`, `personas`, `policies`, and `experience` bindings), active invariants (`INV-*`) with `test_binding`, governing policies (`POL-*` with `category` and `file_path`), and up to 3 anchored + 2 global `MEM-*` entries with non-fresh diagnostics and clipped `guidance` (`<=220` chars, stripped first under Stage 0 memory-first pruning). |
| `deep` | ~500–1,500 tokens | Comprehensive architectural audit slice: C4 Level 3 internal building blocks, full contract schemas, full policy texts, full `DEC-*` trade-off records, downstream dependents, and up to 5 anchored + 3 global `MEM-*` entries with extracted `guidance` and `why` sections. |

## Hybrid Retrieval & Freshness Invariant
- **FTS5 BM25 Lexical Ranking & Opt-In Harrier Hybrid RRF (`CMP-SEMANTIC-EMBEDDING-ENGINE`, `DEC-INDEX-FOREGROUND-AND-INLINE-SEMANTIC-SYNC`, `INV-SEMANTIC-COMPLETE-RRF-GATE`)**: Translates natural language engineering tasks into exact architectural IDs using two-tier multi-term `AND` coordination boosting over `OR` prefix matches, direct-over-1-hop container prioritization, and optional gated Harrier-OSS-v1-0.6B ONNX Reciprocal Rank Fusion (`spec_embeddings` over living specifications with persisted `entities.embed_sha256` digests, pinned HuggingFace commit SHAs or HTTP(S) mirror URLs with unconditional `HARRIER_ARTIFACT_MANIFEST` `SHA-256` and `Content-Length` verification, 3-file `fp32` completeness checks, bounded query-time inline refresh up to `context.semantic.max_inline_refresh` default `10` with `0` opt-out serialized on `semantic_sync.lock`, atomic `_advisory_db_lock` + `_immediate_write_transaction` batch commits, zero detached background workers, data-derived SQL completeness gating via `is_semantic_index_complete`, `HARRIER_DOC_MAX_LENGTH = 4096`, $\tau_{\min} = 0.50$, $w_{\text{sem}} = 0.50$) with 100% deterministic fallback to FTS5 BM25 (`INV-AGENT-HYBRID-SEMANTIC-FALLBACK`).
- **Calibrated Token Budget Estimation**: `TieredContextSlice._estimate_tokens` weights structural syntax characters (`{}[]:,"'|`) at ~3.0 characters per token and natural-language prose at ~4.0 characters per token so `anchor`, `guardrails`, and `deep` slices honor strict token budgets across both Markdown and JSON outputs.
- **Zero-Drift Freshness (`INV-AGENT-GRAPH-INDEX-FRESHNESS`)**: Every CLI query lazily checks dirty status via SHA-256 and mtime hashing, synchronizing modified specs in sub-5ms so agents never operate on stale architecture.
- **Bidirectional Skill-to-CLI Skew Diagnostics (`INV-DOCTOR-SKILL-SKEW-DETECTION`)**: `eidos doctor` detects installed `eidos/SKILL.md` versions across `.agents/skills/` and top-level `.<client>/skills/`, enforcing deterministic skew precedence (`not_installed -> invalid -> cli_too_old -> outdated -> newer -> up_to_date`) and blocking `eidos doctor` on `outdated`, `cli_too_old`, and `invalid` with actionable `npx skills` / `uvx npx-skills` / `uv tool upgrade` remediation.
- **Non-Blocking PyPI Release Update, Onboarding & Team Memory Diagnostics (`INV-DOCTOR-UPDATE-CHECK`, `INV-DOCTOR-ONBOARDING-INTEGRITY`, `INV-DOCTOR-TEAM-MEMORY-ADVISORY`)**: `eidos doctor` verifies optional `eidos/eidos.yaml` (`checks.repo_config`), root `AGENTS.md` managed-block integrity, queries PyPI (`https://pypi.org/pypi/eidos-ai/json`) via `check_cli_update_status` (honoring `doctor.updates_check`) with accurate editable Git-tag version resolution, and reports strictly non-blocking team memory freshness counts (`checks.team_memories`) without failing `healthy` or exit code `0`.
