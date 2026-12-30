---
type: delta/mutation
id: DLT-2026-251-ADD-ZERO-REPO-COMPREHENSION-9658
title: "Add Zero-Repo Comprehension and YAGNI Zoom-Out Lenses to SpecDelta Reviews"
status: applied
vcs:
  branch: feat/skill-review-lenses-and-behavioral-evals
  base_commit: 2d69794a94a73b5937a2a8c758fb35c599d8b9a5
intent:
  kind: feature
  motivation: "Close two blind spots in Eidos Planned Mode SpecDelta reviews—ambiguity hidden by codebase familiarity and over-engineering introduced during design or review revisions—by adding an opt-in Zero-Repo Comprehension Check and a pre-draft/post-revision YAGNI Zoom-Out Gate to skills/eidos-plan/SKILL.md and skills/eidos/SKILL.md within existing INV-PLUGIN-SKILL-SIZE-CEILING budgets."
mutations:
  - operation: modify
    target: CNT-EIDOS-PLUGIN
    details: "Record DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES in CNT-EIDOS-PLUGIN decisions:, update skills/eidos-plan/SKILL.md (tightened in place <= 1,650 body words) and skills/eidos/SKILL.md (<= 2,050 body words) with the opt-in Zero-Repo Comprehension Check and pre-draft/post-revision YAGNI Zoom-Out Gate, and bump assets/onboarding/VERSION plus all 5 skills/*/SKILL.md metadata.version fields from 6.0.1 to 6.1.0."
    expect:
      frontmatter:
        decisions.id:
          - "DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES"
      body:
        contains:
          - "DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES"
          - "Zero-Repo Comprehension"
          - "YAGNI"
  - operation: modify
    target: CAP-AGENT-ADAPTER
    details: "Bump CAP-AGENT-ADAPTER from 3.2.0 to 3.3.0, register INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT under technical.invariants, and document the Zero-Repo Comprehension Check and YAGNI Zoom-Out Gate under Key Responsibilities."
    expect:
      frontmatter:
        version: "3.3.0"
        technical.invariants.id:
          - "INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT"
      body:
        contains:
          - "INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT"
          - "Zero-Repo Comprehension"
  - operation: add
    target: INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT
    details: "Bind INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT on CAP-AGENT-ADAPTER to tests/test_plugin.py::test_eidos_plan_skill_comprehension_and_zoom_out_lenses."
    expect:
      frontmatter:
        rule: "Zero-Repo Comprehension"
        test_binding: "tests/test_plugin.py::test_eidos_plan_skill_comprehension_and_zoom_out_lenses"
  - operation: modify
    target: CMP-DOCS-CORE-CONCEPTS
    details: "Document the opt-in Zero-Repo Comprehension Check and pre-draft/post-revision YAGNI Zoom-Out Gate alongside the 5-Dimension SpecDelta review in docs/concepts/specdeltas.md (POL-CONTINUOUS-DOCUMENTATION-SYNC)."
    expect:
      body:
        contains:
          - "specdeltas.md"
          - "Zero-Repo Comprehension"
---
# SpecDelta: Add Zero-Repo Comprehension and YAGNI Zoom-Out Lenses to SpecDelta Reviews

## Problem Statement

Eidos's 5-Dimension Staff Systems Architect review in `skills/eidos-plan/SKILL.md` already delegates SpecDelta reviews to a fresh read-only subagent without conversational author rationale, grounded by the project's Operating Envelope & Non-Goals. However, that reviewer always inspects the live repository and `eidos context` slices, and its 5 dimensions audit blast-radius correctness, parity, policy compliance, verification rigor, and spec purity—leaving two recurring architectural review blind spots:

1. **Codebase-masked ambiguity**: A reviewer with live repository access silently fills gaps in a `DLT-*` using familiar code context, letting unstated assumptions, undefined edge cases, and implicit rules slip through to a fresh implementation builder.
2. **Unchallenged scope and revision bloat**: None of the 5 dimensions explicitly tests necessity (*"Should we build this at all, or can an existing component/library solve it?"*) before drafting or audits whether addressing critic findings introduced speculative complexity before presentation.

## Proposed Specification Changes

- **`CNT-EIDOS-PLUGIN` (`eidos/architecture/containers/plugin.md`)**:
  - Add `DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES` to `decisions:` documenting why Eidos adopts an **opt-in** Zero-Repo Comprehension Check (for large, cross-container, breaking-contract, or high-ambiguity `DLT-*`s) and a compact **pre-draft + post-revision** YAGNI Zoom-Out Gate directly inside `skills/eidos-plan/SKILL.md` (with a compact hook in `skills/eidos/SKILL.md`), rejecting both mandatory multi-stage 10-subagent pipelines (excessive token/latency cost) and pull-based external reference files (per `DEC-PLUGIN-MULTI-SKILL-CATALOG`).
  - Update `## Internal Structure & Key Mechanisms` to mention `DEC-PLUGIN-COMPREHENSION-AND-ZOOM-OUT-LENSES`, `"Zero-Repo Comprehension"`, `"YAGNI"`, and the `6.1.0` skill catalog bump.
- **`CAP-AGENT-ADAPTER` (`eidos/domains/agent-intelligence/capabilities/agent-adapter.md`)**:
  - Bump `version` from `3.2.0` to `3.3.0`.
  - Add `INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT` under `technical.invariants` requiring `skills/eidos-plan/SKILL.md` and `skills/eidos/SKILL.md` to enforce:
    - **Zero-Repo Comprehension Check** *(opt-in for large, cross-container, breaking-contract, or high-ambiguity `DLT-*`s)*: pass strictly the `dlt-*.md` file alone to a fresh read-only subagent with **zero repo files, zero `eidos context` slices, and zero conversation history** to paraphrase intended behavior and list every unstated assumption, undefined edge case, and ambiguous term (with a zero-context self-read fallback when subagents are unavailable).
    - **YAGNI / Zoom-Out Gate** *(pre-draft necessity check and post-revision anti-bloat pass after resolving 5-Dimension critic findings)*: explicitly evaluate whether the change is needed at all, whether an existing `CNT-*`/`CMP-*` or library already solves it, and whether critic-driven revisions added speculative complexity; prune bloat or record rejected options in `decisions[].rejected_alternatives` / `## Non-Goals`.
    - Strict preservation of existing `INV-PLUGIN-SKILL-SIZE-CEILING` budgets (`eidos-plan <= 1,650`, `eidos <= 2,050`, descriptions `<= 400` chars) and all `INV-PLUGIN-SKILL-DELTA-RECONCILIATION` rules.
  - Bound to `tests/test_plugin.py::test_eidos_plan_skill_comprehension_and_zoom_out_lenses`.
  - Update `## Key Responsibilities` (Multi-Skill Catalog & SpecDelta Reconciliation bullet) to cite `INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT`, the opt-in Zero-Repo Comprehension Check, and the pre-draft/post-revision YAGNI Zoom-Out Gate.
- **`CMP-DOCS-CORE-CONCEPTS` (`eidos/architecture/components/docs-core-concepts.md`)**:
  - Update `## Key Responsibilities & Collaborators` to note that `specdeltas.md` documents the opt-in Zero-Repo Comprehension Check and pre-draft/post-revision YAGNI Zoom-Out Gate alongside the 5-Dimension SpecDelta review.

## Non-Goals

- No runtime CLI changes, new CLI subcommands/flags, or Python runtime modifications under `src/eidos/` (`CMP-AGENT-ONBOARDING` stays unchanged and is intentionally excluded from `mutations:` to avoid `UNMODIFIED`).
- No runtime LLM API calls or AI SDK dependencies (`POL-ZERO-AI-CALL-DEPENDENCY` / `INV-POL-ZERO-AI-CALL-DEPENDENCY`).
- No increase to any `INV-PLUGIN-SKILL-SIZE-CEILING` word ceiling (`skills/eidos-plan/SKILL.md` currently sits at 1,625 / 1,650 body words and `skills/eidos/SKILL.md` at 1,912 / 2,050 body words; prose in `eidos-plan` §1–§3 must be tightened in place to absorb the new rules within `<= 1,650` words).
- No mandatory multi-stage 10-subagent review pipeline on routine or small SpecDeltas; the Zero-Repo Comprehension Check remains explicitly opt-in for high-ambiguity or cross-container deltas, and the YAGNI Zoom-Out Gate stays lightweight.

## Sequencing & Parallel Delta Coordination

- Apply before any stacked skill-evaluation SpecDelta targeting `CNT-EIDOS-PLUGIN` and `CAP-AGENT-ADAPTER` so `CAP-AGENT-ADAPTER` (`3.2.0 -> 3.3.0`) and `assets/onboarding/VERSION` (`6.0.1 -> 6.1.0`) land cleanly first.

## Implementation Plan

1. **Tighten and Extend `skills/eidos-plan/SKILL.md` (`CNT-EIDOS-PLUGIN`)**:
   - Tighten verbose prose in §1–§3 to free ~80–120 words of budget under the `1,650`-word ceiling (`INV-PLUGIN-SKILL-SIZE-CEILING`) while preserving every required phrase, command ordering, and the §3 preamble between `"## 3. Staff Systems Architect 5-Dimension Review"` and the first ```` ```bash ```` fence verified by `tests/test_plugin.py::test_eidos_plan_skill_blast_radius_reconciliation_rules`.
   - Add a **Pre-Draft YAGNI / Zoom-Out** check to §2.2 (confirming no existing `CNT-*`/`CMP-*` or library already solves the problem and scoping `## Non-Goals` before writing mutations).
   - Extend §3 with:
     - **Opt-In Zero-Repo Comprehension Check** (for large, cross-container, breaking-contract, or high-ambiguity `DLT-*`s): fresh read-only subagent receiving strictly `dlt-*.md` alone (no repo files, no `eidos context`, no conversation history) to paraphrase behavior and flag unstated assumptions/edge cases (plus zero-context self-read fallback).
     - **Post-Revision YAGNI / Zoom-Out Pass** (after addressing 5-Dimension critic findings): audit only the newly added complexity/abstractions to prune speculative bloat or document trade-offs in `decisions[].rejected_alternatives` / `## Non-Goals`.
     - Compact optional `Comprehension & Zoom-Out` summary line in the §3 Review Report Template.
2. **Add Workflow Pointer in `skills/eidos/SKILL.md` and Bump Skill Catalog Version (`CNT-EIDOS-PLUGIN`)**:
   - Add a concise 1-sentence pointer in `skills/eidos/SKILL.md` Workflow B Step 3 referencing the pre-draft/post-revision YAGNI Zoom-Out Gate and opt-in Zero-Repo Comprehension Check in `eidos-plan` §3 (keeping body `<= 2,050` words and description `<= 400` chars).
   - Bump `assets/onboarding/VERSION` and `metadata.version` across all 5 canonical `skills/{eidos,eidos-spec,eidos-plan,eidos-ops,eidos-memory}/SKILL.md` files from `6.0.1` to `6.1.0` (preserving `min_cli_version: "1.0.0"`).
   - Sync `.agents/skills/eidos*/SKILL.md` byte-for-byte with `skills/` (`.agents/skills/**` ignored by `drift.ignore_paths`; mirror-verified by `tests/test_plugin.py::test_skills_and_installed_plugin_parity`).
3. **Update User Documentation (`CMP-DOCS-CORE-CONCEPTS`)**:
   - Update `docs/concepts/specdeltas.md` to document the opt-in Zero-Repo Comprehension Check and pre-draft/post-revision YAGNI Zoom-Out Gate alongside the 5-Dimension SpecDelta review (`CNT-EIDOS-DOCS` covered via child `CMP-DOCS-CORE-CONCEPTS`; verified by `zensical build --strict` and `tests/test_docs_sync.py` under `POL-CONTINUOUS-DOCUMENTATION-SYNC`).
4. **Add Invariant Test Binding and Verify Gates**:
   - Add `tests/test_plugin.py::test_eidos_plan_skill_comprehension_and_zoom_out_lenses` referencing `INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT` and asserting both lenses, strict zero-repo isolation rules, self-read fallback, pre-draft/post-revision YAGNI pruning, existing `INV-PLUGIN-SKILL-DELTA-RECONCILIATION` continuity, and `INV-PLUGIN-SKILL-SIZE-CEILING` (`<= 1,650` / `<= 2,050`).
   - Update living specifications (`eidos/architecture/containers/plugin.md`, `eidos/domains/agent-intelligence/capabilities/agent-adapter.md`, `eidos/architecture/components/docs-core-concepts.md`).
   - Run `uv run pytest --no-cov tests/test_plugin.py tests/test_docs_sync.py && uv run pytest --no-cov tests/test_scaffolder.py -k test_engine_genericity_zero_self_references && uv run pytest --no-cov tests/test_context.py -k test_inv_context_token_compression && uv run --group docs zensical build --strict`, `eidos delta verify DLT-2026-251 --json`, adversarial `git diff` review, `eidos delta apply DLT-2026-251`, and final `eidos drift --uncommitted --json`.
