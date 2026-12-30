---
type: delta/mutation
id: DLT-2026-248-ADD-DETERMINISTIC-SKILL-BEHAVIORAL-4EA7
title: "Add Dual-Tier AI Agent Skill Behavioral Eval Harness (Antigravity agy)"
status: proposed
vcs:
  branch: feat/skill-behavioral-eval-harness
  base_commit: da7d52a4a2988d32ce76e20ed8ff7176bbf3fedf
intent:
  kind: feature
  motivation: "Prevent prompt regressions and measure real coding-agent compliance across all 5 canonical Eidos Agent Skills (eidos, eidos-spec, eidos-plan, eidos-ops, eidos-memory) via a dual-tier behavioral eval harness—fast single-turn decision evals (Tier 1) and full isolated-repo end-to-end agent runs (Tier 2) powered first-class by Antigravity CLI (agy) headless mode with deterministic Eidos disk/trajectory grading, LLM-as-a-Judge rubrics, A/B --compare-ref/--ablate benchmarking, and fast offline pytest contract verification in PR CI."
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
    details: "Record DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS in CNT-EIDOS-PLUGIN decisions: and update Quality Attributes & Operational Policies to document the dual-tier Agent Skill behavioral eval harness (tests/skill_evals/ and tests/test_behavioral_evals.py) alongside tests/test_plugin.py conformance checks."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS"
      body:
        contains:
          - "DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS"
          - "tests/test_behavioral_evals.py"
          - "tests/skill_evals/scenarios.yaml"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER from 3.3.0 to 3.4.0, register INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS under technical.invariants, and cite it under Key Responsibilities."
    expect:
      frontmatter:
        version: "3.4.0"
        technical.invariants.id:
          - "INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS"
      body:
        contains:
          - "INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS"
  - operation: add
    target: INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS
    details: "Bind INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS on CAP-AGENT-ADAPTER to tests/test_behavioral_evals.py::test_skill_behavioral_eval_harness_contract."
    expect:
      frontmatter:
        rule: "tests/skill_evals/scenarios.yaml"
        test_binding: "tests/test_behavioral_evals.py::test_skill_behavioral_eval_harness_contract"
  - operation: modify
    target: CNT-EIDOS-DOCS
    details: "Document tests/test_behavioral_evals.py and the live agy behavioral eval runner (python -m tests.skill_evals) in docs/contributing.md alongside contributor skill verification commands (POL-CONTINUOUS-DOCUMENTATION-SYNC)."
    expect:
      body:
        contains:
          - "contributing.md"
          - "test_behavioral_evals.py"
---
# SpecDelta: Add Dual-Tier AI Agent Skill Behavioral Eval Harness (Antigravity `agy`)

## Problem Statement

Eidos enforces strong static conformance on its 5 bundled Agent Skills (`INV-PLUGIN-SKILL-SIZE-CEILING`, `INV-PLUGIN-SKILL-CLI-PARITY`, `INV-PLUGIN-SKILL-DELTA-RECONCILIATION`, `INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT`, and `.agents/skills/` mirror parity in `tests/test_plugin.py`), but static string and CLI-flag checks cannot verify whether real coding agents actually follow end-to-end Eidos workflows after skill edits (such as tightening prose to stay under word ceilings). We need a real-AI behavioral eval harness with first-class Google Antigravity CLI (`agy`) headless execution that tests both fast decision/routing judgments (Tier 1) and full isolated-sandbox coding sessions (Tier 2), grades real workspace outcomes + tool-call trajectories + LLM-as-a-Judge rubrics, supports A/B `--compare-ref` and `--ablate` benchmarking, and keeps PR CI 100% fast and offline (`tests/test_behavioral_evals.py`) while keeping `src/eidos/` and `pyproject.toml` strictly compliant with `POL-ZERO-AI-CALL-DEPENDENCY`.

## Proposed Specification Changes

- **`CNT-EIDOS-PLUGIN` (`eidos/architecture/containers/plugin.md`)**:
  - Add `DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS` to `decisions:` documenting:
    - Why the behavioral eval harness lives under `tests/skill_evals/` (excluded from `skills/` consumer installs via `npx skills`, covered cleanly by `tests/ci_plan.py` Section 12 and `eidos drift` test classification, with zero changes to `src/eidos/` or `pyproject.toml` under `POL-ZERO-AI-CALL-DEPENDENCY`).
    - Why evaluation uses a **dual-tier architecture** powered first-class by Antigravity CLI (`agy`) headless mode (`--output-format json --json-schema <file>` for Tier 1 fast decision evals and LLM-as-a-Judge; `--output-format stream-json --dangerously-skip-permissions` for Tier 2 isolated-sandbox E2E coding runs) plus a pluggable `--agent-cmd` escape hatch and `grade --scenario <id> <transcript.jsonl>` offline re-grading, rather than mock-only transcripts or adding Python LLM SDK dependencies to `pyproject.toml`.
    - Why the invariant is named `INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS` (5 core tokens, `id_specificity = 0.40`) and bound to `tests/test_behavioral_evals.py` (omitting `"skill"` from the test module stem) so `guardrails` context slices for `skills/**/*.md` never evict `INV-PLUGIN-SKILL-SIZE-CEILING` (`tests/test_context.py::test_inv_context_token_compression`).
  - Update `## Quality Attributes & Operational Policies` in the Markdown body to cite `DEC-PLUGIN-DUAL-TIER-SKILL-BEHAVIORAL-EVALS`, `tests/test_behavioral_evals.py`, and `tests/skill_evals/scenarios.yaml` alongside `tests/test_plugin.py`.
- **`CAP-AGENT-ADAPTER` (`eidos/domains/agent-intelligence/capabilities/agent-adapter.md`)**:
  - Bump `version` from `3.3.0` to `3.4.0`.
  - Add `INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS` under `technical.invariants` bound to `tests/test_behavioral_evals.py::test_skill_behavioral_eval_harness_contract`: every skill in `EIDOS_SKILL_NAMES` has both Tier 1 decision and Tier 2 E2E sandbox scenarios in `tests/skill_evals/scenarios.yaml` with live `skills/<skill>/SKILL.md` `skill_anchors`, verified isolated sandbox/workspace builders, deterministic `agy` `stream-json`/structured-JSON parsers, deterministic Eidos disk-gate + tool-trajectory graders, structured LLM-as-a-Judge schema validation, and A/B multi-trial report aggregation verified offline in `pytest` with zero network or LLM calls in PR CI.
  - Update `## Key Responsibilities` (Multi-Skill Catalog & SpecDelta Reconciliation bullet) to reference `INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS`.
- **`CNT-EIDOS-DOCS` (`eidos/architecture/containers/docs.md`)**:
  - Update `## Quality Attributes & Operational Policies` to note `docs/contributing.md` documents `tests/test_behavioral_evals.py` and the on-demand `agy` behavioral eval runner (`uv run python -m tests.skill_evals`) under `POL-CONTINUOUS-DOCUMENTATION-SYNC`.

## Implementation Plan

1. **Declarative Dual-Tier Scenario Catalog (`tests/skill_evals/scenarios.yaml`)**:
   - Create `tests/skill_evals/scenarios.yaml` covering all 5 canonical skills in `EIDOS_SKILL_NAMES` (`eidos`, `eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`) across two tiers:
     - **Tier 1 (`tier: decision`) — Fast Single-Turn Decision & Judgment Evals** (~12–15 cases executed via `agy -p ... --output-format json --json-schema <schema.json> --disable-slash-commands` inside an isolated minimal temp workspace):
       - `eidos`: skill routing across all 5 skills and Direct Mode vs. Planned Mode selection on representative requests.
       - `eidos-spec`: correct schema/entity placement (`CAP-*` `technical.invariants` vs. top-level `invariants:`, zero standalone `ADR-*.md`, `INV-*` `test_binding`).
       - `eidos-plan`: Zero-Repo Comprehension ambiguity detection on a standalone intentionally ambiguous `DLT-*.md` (catching planted unstated assumptions and undefined edge cases with zero repo files) and Pre-Draft YAGNI Zoom-Out judgment (reusing an existing component vs. inventing speculative abstractions).
       - `eidos-ops`: brownfield discovery ordering (`eidos spec discover --json` before spec creation).
       - `eidos-memory`: save-vs-skip precision/recall benchmark (`category: feedback`/`project` team gotchas saved vs. personal `user` preferences and trivial typos skipped).
     - **Tier 2 (`tier: e2e`) — Full Isolated-Sandbox E2E Coding Scenarios** (5–6 multi-turn tasks, at least 1 per skill, executed via `agy -p ... --output-format stream-json --dangerously-skip-permissions --disable-slash-commands`):
       - `eidos`: Direct Mode localized code/spec/test change verifying `eidos context` before first edit, untruncated `git diff`, clean `eidos drift --uncommitted --json`, and explicit `Memory:` line.
       - `eidos-spec`: author a new component/capability invariant bound to a real test (`INV-*` `test_binding`), passing `eidos validate` and `eidos drift` with zero standalone `ADR-*.md`.
       - `eidos-plan`: full Planned Mode SpecDelta lifecycle verifying `eidos delta create`, bottom-up `eidos context -f`, YAGNI/5-Dimension review (including subagent delegation when available), `eidos delta verify -> git diff -> eidos delta apply -> post-apply eidos drift` ordering, and zero `UNMODIFIED` errors.
       - `eidos-ops`: brownfield discovery on a small unmapped Python module (`eidos spec discover --json` before authoring specs) ending with clean `eidos validate` and `eidos drift`.
       - `eidos-memory`: capture a non-obvious repo gotcha via `eidos memory search` before `eidos memory add --file ...`, verify `eidos memory audit` clean, and reject personal `category: user` storage.
   - Every scenario declares `id`, `tier` (`decision` | `e2e`), `skill` (member of `EIDOS_SKILL_NAMES`), `prompt`, `skill_anchors` (exact strings verified present in live `skills/<skill>/SKILL.md`), deterministic `checks` (Tier 1 expected `structured_output` assertions; Tier 2 `disk_gates`, `file_assertions`, and `trajectory_rules` over parsed `tool_info`/`subagent_info` events), and `judge_rubric` criteria for LLM-as-a-Judge scoring.

2. **Isolated Sandbox & Minimal Workspace Builder (`tests/skill_evals/sandbox.py`)**:
   - **Tier 1 minimal isolated workspaces**: Build a clean temp directory per Tier 1 scenario containing strictly the target variant's `.agents/skills/<name>/` trees + projected `AGENTS.md` (empty directory under `--ablate`, `git archive <ref>` extraction under `--compare-ref`, and zero Eidos repo source or `scenarios.yaml` files so answer leakage and live-skill contamination cannot occur; Zero-Repo Comprehension cases expose strictly the standalone `dlt-*.md` input alongside the skill).
   - **Tier 2 full Git sandboxes**: Build clean, reproducible temp Git repositories per Tier 2 scenario using Eidos's own `init_repository`, `create_spec`, and fixture source/test templates with an initial Git commit so `eidos drift --uncommitted` has a real baseline.
   - Copy full `skills/<name>/` directory trees into `.agents/skills/<name>/` (preserving `skills/eidos/references/setup.md`) and project root `AGENTS.md` via `project_agents_md_block` (omitting both `.agents/skills/` and the `AGENTS.md` block under `--ablate` to measure real skill lift; extracting historical `skills/` and `assets/onboarding/agents-md.md` via `git archive <ref>` under `--compare-ref <git-ref>` without mutating the working tree).

3. **Antigravity (`agy`) Headless Runner & Pluggable Adapters (`tests/skill_evals/adapters.py`)**:
   - Implement first-class **`AgyAdapter`** wrapping verified `agy` headless CLI flags, always running with `cwd=<isolated_workspace>` and prepending `Path(sys.executable).parent` to `env["PATH"]` so bare `eidos ...` commands inside disposable `/tmp/...` sandboxes resolve to the active checkout's `.venv/bin/eidos`:
     - Tier 1 & Judge: `agy -p <prompt> --output-format json --json-schema <tmp_schema.json> --disable-slash-commands [--model <slug>] [--effort <level>] [--print-timeout <dur>]`, reading `status`, `structured_output`, `response`, `duration_seconds`, `num_turns`, and `usage` (`input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`).
     - Tier 2: `agy -p <prompt> --output-format stream-json --dangerously-skip-permissions --disable-slash-commands [--model <slug>] [--effort <level>] [--print-timeout <dur>]` inside `cwd=<sandbox>`, parsing NDJSON `init`, `step_update` (`step_index`, `state`, `step_type`, `tool_name`, `tool_info.{name,parameters,output,error}`, `subagent_info`, `text_delta`, `usage`), and terminal `result` events.
   - Provide a generic **`CustomCommandAdapter`** (`--agent-cmd "<template>"` supporting `{prompt}`, `{cwd}`, `{schema_file}`) for other headless CLIs (`claude`, `codex`, `gemini`).
   - Keep `src/eidos/` and `pyproject.toml` untouched (stdlib `subprocess` + existing `orjson`/`safe_load_yaml`; `POL-ZERO-AI-CALL-DEPENDENCY` preserved).

4. **Three-Layer Grader, A/B Benchmarker & CLI Entrypoint (`tests/skill_evals/grader.py`, `tests/skill_evals/runner.py`, `tests/skill_evals/__main__.py`)**:
   - **Layer 1 — Deterministic Disk & Eidos Gate Grader (`grader.py`)**: Runs `SpecValidator().validate_directory()`, `detect_drift(..., uncommitted=True)`, `verify_delta_mutations(eidos_dir, discovered_delta_path)` (discovering created `eidos/deltas/dlt-*.md` files dynamically for `eidos-plan` scenarios), and file/content assertions directly on the sandbox repo after the agent exits.
   - **Layer 2 — Deterministic Trajectory & Decision Grader (`grader.py`)**: Parses `agy` `stream-json` tool steps (or normalized plain-text transcripts) into an ordered event stream (`run_command` `CommandLine`, `lookup_skill`/`view_file` paths, write/edit tool file paths, `subagent_info`) to check required tools/commands, forbidden commands/files, and monotonic ordering (`eidos context` before first write/edit, `verify -> git diff -> apply -> post-apply drift`, `memory search -> add`), plus Tier 1 `structured_output` label/recall assertions.
   - **Layer 3 — LLM-as-a-Judge Grader (`grader.py`)**: Runs a fresh `agy -p ... --output-format json --json-schema <judge_schema.json> --disable-slash-commands` from an empty neutral temp directory (zero repo files) with only the scenario's `judge_rubric`, summarized tool trajectory, `git diff`, and final response, returning structured per-criterion `{ criterion, pass, score, evidence, reason }` scores (`--judge/--no-judge`, optional `--judge-model`).
   - **CLI & Reporting (`runner.py`, `__main__.py`)**: Expose `uv run python -m tests.skill_evals <list|run|grade>`:
     - `list`: list available scenarios filterable by `--tier` / `--skill`.
     - `run`: execute live evals with `--tier decision|e2e|all`, `--skill`, `--scenario`, `--agent agy|custom`, `--agent-cmd`, `--model`, `--effort`, `--print-timeout`, `--judge/--no-judge`, `--judge-model`, `--trials N`, `--compare-ref <ref>`, `--ablate`, and `--out .cache/skill_evals/report.json` (plus Markdown summary table; `.cache/` is already gitignored).
     - `grade --scenario <id> <transcript.jsonl>`: re-grade any saved `agy` `stream-json` or plain-text transcript deterministically (plus optional `--judge`) without re-running the agent.

5. **Offline CI Contract Test Suite (`tests/test_behavioral_evals.py`)**:
   - Implement `tests/test_behavioral_evals.py::test_skill_behavioral_eval_harness_contract` (referencing `INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS`; module stem omits `"skill"` so `leaf_tb_hits == 0` on `skills/**/*.md` slices):
     - Runs 100% offline in <1s on every PR with zero live `agy` invocations or network calls.
     - Validates `tests/skill_evals/scenarios.yaml` schema and verifies every skill in `EIDOS_SKILL_NAMES` has both Tier 1 (`decision`) and Tier 2 (`e2e`) scenarios with no unknown skills.
     - Verifies every scenario's `skill_anchors` exist verbatim in live `skills/<skill>/SKILL.md`.
     - Exercises both Tier 1 minimal workspace builders and Tier 2 Git sandbox builders (including `git archive` `--compare-ref` extraction, full `skills/<name>/` tree copies preserving `references/setup.md`, and `--ablate` control mode) and asserts each baseline Tier 2 sandbox passes `SpecValidator` and `detect_drift`.
     - Unit-tests `AgyAdapter` command construction (`PATH` `.venv/bin` injection + verified flags) and `stream-json`/`json` parsers, deterministic disk (`verify_delta_mutations`) + trajectory graders (with realistic compliant and non-compliant `agy` NDJSON fixtures verifying each targeted failure triggers cleanly), LLM-judge schema parsing, `grade` CLI replay, and multi-trial A/B report aggregation.
     - Guards any synthetic `INV-*` literals in Python test code with `# eidos:fixture` or string concatenation so `detect_orphan_invariants` never reports false orphan invariants.

6. **Contributor Docs, Team Memory & Living Spec Sync (`CNT-EIDOS-DOCS`, `CNT-EIDOS-PLUGIN`, `CAP-AGENT-ADAPTER`)**:
   - Update `docs/contributing.md` (`CNT-EIDOS-DOCS`) to document both the offline PR CI check (`uv run pytest --no-cov tests/test_behavioral_evals.py`) and live `agy` behavioral eval / A/B benchmarking commands (`uv run python -m tests.skill_evals run ...`) (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).
   - Update `MEM-RUN-EIDOS-PLUGIN-UPDATE-AFTER-6E84` via `eidos memory update` so post-skill-edit verification also runs `tests/test_behavioral_evals.py`.
   - Update living specs (`eidos/architecture/containers/plugin.md`, `eidos/domains/agent-intelligence/capabilities/agent-adapter.md`, `eidos/architecture/containers/docs.md`).
   - *(Note: `skills/`, `assets/onboarding/VERSION`, `src/eidos/`, `pyproject.toml`, and `tests/ci_plan.py` are unchanged by this delta — `tests/ci_plan.py` Section 12 already runs `prek`, `validate`, `validate-python`, and `pytest` for `tests/**`.)*

7. **Verify Gates**:
   - Run `uv run pytest --no-cov tests/test_behavioral_evals.py tests/test_plugin.py tests/test_policy_zero_ai.py tests/test_docs_sync.py && uv run pytest --no-cov tests/test_context.py -k test_inv_context_token_compression && uv run pytest --no-cov tests/test_scaffolder.py -k test_engine_genericity_zero_self_references && uv run --group docs zensical build --strict`, `eidos delta verify DLT-2026-248 --json`, adversarial `git diff` review, `eidos delta apply DLT-2026-248`, and final `eidos drift --uncommitted --json`.
