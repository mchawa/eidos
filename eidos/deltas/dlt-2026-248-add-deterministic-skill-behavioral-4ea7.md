---
type: delta/mutation
id: DLT-2026-248-ADD-DETERMINISTIC-SKILL-BEHAVIORAL-4EA7
title: "Add Deterministic Offline Skill Behavioral Eval Suite"
status: proposed
vcs:
  branch: feat/skill-review-lenses-and-behavioral-evals
  base_commit: b455de4a86a665fe31a57d2330c9540a7a4978f7
intent:
  kind: feature
  motivation: "Prevent prompt regressions across all 5 canonical Eidos Agent Skills (eidos, eidos-spec, eidos-plan, eidos-ops, eidos-memory) via a 100% offline, zero-LLM behavioral scenario eval suite in pytest that verifies required workflow sequences, command ordering, negative guardrails, and live SKILL.md anchor parity."
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
    details: "Record DEC-PLUGIN-OFFLINE-SKILL-BEHAVIORAL-EVALS in CNT-EIDOS-PLUGIN decisions: and update Quality Attributes & Operational Policies to document the offline skill behavioral eval suite (tests/skill_evals/scenarios.yaml and tests/test_behavioral_evals.py) alongside tests/test_plugin.py conformance checks."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PLUGIN-OFFLINE-SKILL-BEHAVIORAL-EVALS"
      body:
        contains:
          - "DEC-PLUGIN-OFFLINE-SKILL-BEHAVIORAL-EVALS"
          - "tests/test_behavioral_evals.py"
          - "tests/skill_evals/scenarios.yaml"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER from 3.3.0 (post-DLT-2026-247) to 3.4.0, register INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS under technical.invariants, and cite it under Key Responsibilities."
    expect:
      frontmatter:
        version: "3.4.0"
        technical.invariants.id:
          - "INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS"
      body:
        contains:
          - "INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS"
  - operation: add
    target: INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS
    details: "Bind INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS on CAP-AGENT-ADAPTER to tests/test_behavioral_evals.py::test_skill_behavioral_eval_scenarios."
    expect:
      frontmatter:
        rule: "tests/skill_evals/scenarios.yaml"
        test_binding: "tests/test_behavioral_evals.py::test_skill_behavioral_eval_scenarios"
  - operation: modify
    target: CNT-EIDOS-DOCS
    details: "Document tests/test_behavioral_evals.py in docs/contributing.md alongside the contributor skill verification command (POL-CONTINUOUS-DOCUMENTATION-SYNC)."
    expect:
      body:
        contains:
          - "contributing.md"
          - "test_behavioral_evals.py"
---
# SpecDelta: Add Deterministic Offline Skill Behavioral Eval Suite

## Problem Statement

Eidos enforces strict static conformance on its 5 bundled Agent Skills (`INV-PLUGIN-SKILL-SIZE-CEILING`, `INV-PLUGIN-SKILL-CLI-PARITY`, and `.agents/skills/` mirror parity in `tests/test_plugin.py`), but static word-ceiling and CLI-flag checks do not verify whether edits to `skills/*/SKILL.md` preserve end-to-end workflow protocols, step ordering, and negative guardrails across all 5 skills (`eidos`, `eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`). Adding a deterministic, zero-LLM behavioral scenario eval suite in `pytest` closes that regression gap while strictly honoring `POL-ZERO-AI-CALL-DEPENDENCY`.

## Proposed Specification Changes

- **`CNT-EIDOS-PLUGIN` (`eidos/architecture/containers/plugin.md`)**:
  - Add `DEC-PLUGIN-OFFLINE-SKILL-BEHAVIORAL-EVALS` to `decisions:` documenting:
    - Why declarative scenario fixtures live under `tests/skill_evals/scenarios.yaml` rather than inside `skills/<name>/TEST.md` (keeping consumer `npx skills` installs clean and preventing `tests/test_plugin.py::test_skills_and_installed_plugin_parity` from mirroring test fixtures into `.agents/skills/`).
    - Why evaluation runs 100% offline in `pytest` against synthetic compliant and non-compliant transcripts plus live `SKILL.md` anchor assertions rather than invoking live LLM APIs (`POL-ZERO-AI-CALL-DEPENDENCY`).
    - Why the invariant is named `INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS` (5 core tokens, `id_specificity = 0.40`) and bound to `tests/test_behavioral_evals.py` (rather than `tests/test_skill_evals.py`) so `guardrails` context slices for `skills/**/*.md` never evict `INV-PLUGIN-SKILL-SIZE-CEILING` (`tests/test_context.py::test_inv_context_token_compression`).
  - Update `## Quality Attributes & Operational Policies` in the Markdown body to cite `DEC-PLUGIN-OFFLINE-SKILL-BEHAVIORAL-EVALS`, `tests/test_behavioral_evals.py`, and `tests/skill_evals/scenarios.yaml` alongside `tests/test_plugin.py`.
- **`CAP-AGENT-ADAPTER` (`eidos/domains/agent-intelligence/capabilities/agent-adapter.md`)**:
  - Bump `version` from `3.3.0` (post-`DLT-2026-247`) to `3.4.0`.
  - Add `INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS` under `technical.invariants` bound to `tests/test_behavioral_evals.py::test_skill_behavioral_eval_scenarios`: every skill in `EIDOS_SKILL_NAMES` has offline behavioral scenarios in `tests/skill_evals/scenarios.yaml` defining `skill_anchors` (verified against live `skills/<name>/SKILL.md`), `required_patterns`, `forbidden_patterns`, `ordered_steps`, a `compliant_transcript` that passes every check, and `non_compliant_transcripts` that fail their exact targeted check with zero network or LLM calls (`POL-ZERO-AI-CALL-DEPENDENCY`).
  - Update `## Key Responsibilities` (Multi-Skill Catalog & SpecDelta Reconciliation bullet) to reference `INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS`.
- **`CNT-EIDOS-DOCS` (`eidos/architecture/containers/docs.md`)**:
  - Update `## Quality Attributes & Operational Policies` (or `## Internal Structure & Key Mechanisms`) to note `contributing.md` documents `test_behavioral_evals.py` for skill verification (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).

## Non-Goals

- No native host plugin manifests (`.claude-plugin/`, `.codex-plugin/`, `.cursor-plugin/`, root `plugin.json`) or EGM Format Module (`integrations/egm/`) — skill distribution stays exclusively via `npx skills add mchawa/eidos` / `uvx npx-skills add mchawa/eidos` (`DEC-PLUGIN-DELEGATE-SKILL-INSTALL-TO-NPX-SKILLS`).
- No edits to `skills/*/SKILL.md`, `assets/onboarding/VERSION`, `.agents/skills/`, `src/eidos/` Python runtime modules (`CMP-AGENT-ONBOARDING` stays untouched and is omitted from `mutations:` to avoid `UNMODIFIED`), `pyproject.toml`, or `tests/ci_plan.py` (Section 12 of `tests/ci_plan.py` already runs `prek`, `validate`, `validate-python`, and `pytest` for all `tests/**` changes).
- No live LLM calls, model-eval runners, or AI SDK dependencies (`POL-ZERO-AI-CALL-DEPENDENCY` / `INV-POL-ZERO-AI-CALL-DEPENDENCY`).

## Sequencing & Parallel Delta Coordination

- Sequenced **after** `DLT-2026-247` (`CAP-AGENT-ADAPTER` `3.3.0 -> 3.4.0`). Refresh `vcs.base_commit` after `DLT-2026-247` merges (or set `CAP-AGENT-ADAPTER` to `3.3.0` if applied before `DLT-2026-247`). Because `skills/` files are not modified here, `assets/onboarding/VERSION` does not need a bump.

## Implementation Plan

1. **Declarative Behavioral Eval Scenarios (`tests/skill_evals/scenarios.yaml`)**:
   - Create `tests/skill_evals/scenarios.yaml` (test fixture; outside `skills/` so consumer installs stay clean) defining structured offline scenarios for all 5 canonical skills in `EIDOS_SKILL_NAMES`:
     - `eidos`: Direct Mode (`eidos context` before edits, `eidos drift --uncommitted --json`, untruncated `git diff`, `Memory:` line; non-compliant transcripts reject skipping `eidos drift` or citing retired `eidos plugin`/`eidos hook`).
     - `eidos-spec`: scaffolding via `eidos spec create`/`eidos spec schema`, `CAP-*` `technical.invariants` placement, `INV-*` `test_binding`; non-compliant transcripts reject standalone `ADR-*.md` or top-level `invariants:` on `CAP-*`.
     - `eidos-plan`: bottom-up quoted-glob `eidos context -f`, closed `expect: { frontmatter, body }`, parent/body-only `UNMODIFIED` annotations, `verify -> audit --strict -> diff review -> apply -> post-apply drift` (plus Zero-Repo Comprehension and YAGNI Zoom-Out anchors once `DLT-2026-247` is applied); non-compliant transcripts reject `apply` before `verify` or flat `expect:` keys.
     - `eidos-ops`: brownfield `eidos spec discover --json` before extraction and zero-drift exit gate; non-compliant transcripts reject speculative architecture invented without discovery.
     - `eidos-memory`: `eidos memory search` before `add`/`update`, narrow `--file`/`--entity` anchors on multi-file PRs; non-compliant transcripts reject personal `category: user` entries.
   - Each scenario declares: `id`, `skill` (member of `EIDOS_SKILL_NAMES`), `skill_anchors` (exact strings verified present in live `skills/<skill>/SKILL.md`), `required_patterns`, `forbidden_patterns`, `ordered_steps`, `compliant_transcript`, and `non_compliant_transcripts` (each with `name`, `expected_rule`, and `transcript`).
2. **Deterministic Offline Eval Harness (`tests/test_behavioral_evals.py`)**:
   - Implement `tests/test_behavioral_evals.py::test_skill_behavioral_eval_scenarios` (referencing `INV-PLUGIN-SKILL-OFFLINE-BEHAVIORAL-EVALS`; module stem avoids `"skill"` so `leaf_tb_hits == 0` on `skills/**/*.md` slices):
     - Load `tests/skill_evals/scenarios.yaml` via `safe_load_yaml` and assert every skill in `EIDOS_SKILL_NAMES` has at least one scenario (and no unknown skill names exist).
     - Assert every scenario's `skill_anchors` exist verbatim in live `skills/<skill>/SKILL.md` so skill edits that accidentally remove a guarded protocol fail CI immediately.
     - Run a deterministic transcript evaluator (`required_patterns`, `forbidden_patterns`, and monotonic `ordered_steps` index ordering) asserting `compliant_transcript` yields zero violations and every `non_compliant_transcript` triggers its declared `expected_rule` failure (preventing vacuous assertions).
     - Guard any synthetic `INV-*` literals in Python test code with `# eidos:fixture` or string concatenation so `detect_orphan_invariants` never reports false orphan invariants.
3. **Contributor Docs, Team Memory & Living Spec Sync (`CNT-EIDOS-DOCS`, `CNT-EIDOS-PLUGIN`, `CAP-AGENT-ADAPTER`)**:
   - Update `docs/contributing.md` (`CNT-EIDOS-DOCS`) to include `tests/test_behavioral_evals.py` alongside the contributor skill verification command (`POL-CONTINUOUS-DOCUMENTATION-SYNC`).
   - Update `MEM-RUN-EIDOS-PLUGIN-UPDATE-AFTER-6E84` via `eidos memory update` so post-skill-edit verification also runs `tests/test_behavioral_evals.py`.
   - Update living specs (`eidos/architecture/containers/plugin.md`, `eidos/domains/agent-intelligence/capabilities/agent-adapter.md`, `eidos/architecture/containers/docs.md`).
4. **Verify Gates**:
   - Run `uv run pytest --no-cov tests/test_behavioral_evals.py tests/test_plugin.py tests/test_docs_sync.py && uv run pytest --no-cov tests/test_context.py -k test_inv_context_token_compression && uv run pytest --no-cov tests/test_scaffolder.py -k test_engine_genericity_zero_self_references && uv run --group docs zensical build --strict`, `eidos delta verify DLT-2026-248 --json`, adversarial `git diff` review, `eidos delta apply DLT-2026-248`, and final `eidos drift --uncommitted --json`.
