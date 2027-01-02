---
name: eidos
description: "Core Eidos workflow for repositories with eidos/: context slicing, AST code-graph discovery, Direct vs. Planned mode, drift checks, and CLI/workspace self-setup (references/setup.md). Load at the start of every task in a repo with eidos/ (including questions, bug fixes, and small edits) or when installing Eidos."
license: MIT
metadata:
  author: mchawa
  version: "6.2.0"
  min_cli_version: "1.0.0"
---
# Eidos: Master Architecture & Engineering Orchestrator

This repo uses **Eidos** to keep `eidos/` specs, code, and tests synchronized.

## 1. Constitutional Guardrails

1. **Single Source of Truth**: Specs live in `eidos/` as strict Eidos Markdown (`.md`) files with YAML frontmatter.
2. **Zero ADRs**: Never create standalone ADRs (`ADR-*.md`). Record trade-offs in owning `decisions:` blocks and govern architectural changes via SpecDeltas (`eidos/deltas/dlt-*.md`).
3. **Dual Workflow Mode**: Pick Direct or Planned Mode *before* writing code (§3).
4. **Invariant-Test Traceability**: Every `INV-*` declares `test_binding: path/to/test_file::test_function`, and the bound test mentions its `INV-*` ID.
5. **Right-Tool Discovery & Scaffolding**: Use `eidos context` / `eidos index` (`--json`) where grep is weak (§2); use `rg` / `git grep` freely for literal strings, paths, CLI flags, configs, docs, prose, and uncommitted edits. Scaffold specs via `eidos spec create <type> <ID> --title "..."` or `eidos delta create --title "..." --kind <kind>` (opt-in `--slug`), and inspect keys via `eidos spec schema <type> [--json]`.
6. **Subagent Context Propagation**: Pass `eidos context --json` slices to architectural, SpecDelta, or spec co-evolution subagents and trust summaries for unchanged specs (read `.md` files directly when editing or inspecting full `DEC-*`/`INV-*` text). Keep read-only code-bug auditors free of component design slices, passing the **Operating Envelope & Non-Goals** card via `eidos context --envelope --uncommitted --json` (`eidos/security.md` / `SEC-*`, falling back to `eidos/system.md` / `DLT-*`); withhold prompt/conversational author rationale from SpecDelta and diff reviewers (not in-repo `DEC-*`/`intent.motivation`) so audits verify independently within scope.
7. **Zero Unreconciled Drift**: Never finish with failing schemas or drift (§5, Stage 1).
8. **Mandatory Adversarial Diff Review**: Audit `git diff` adversarially (prefer a fresh-context read-only subagent on multi-file/contract/SpecDelta edits), judge findings against `eidos/security.md` (`SEC-*`), and resolve material findings before applying a SpecDelta or responding (§5, Stage 2).

## 2. Step 1: Discovery & Code Graph (`eidos context` & `eidos index`)

Eidos's local SQLite + AST graph (`eidos/.cache/index.db`) resolves spec ownership, AST symbols, call sites, and cross-layer impact in milliseconds. In **multi-`eidos/` monorepos**, pass `-p <subproject>/eidos` (or run inside `<subproject>`) for `index`, `spec`, `delta`, `memory`, and `drift` (`context -f`, `blast-radius <path>`, `affected-tests`, and `drift --uncommitted` auto-route from root).

### 2.1 Tool Routing Matrix

| Need | Eidos command | Why |
| :--- | :--- | :--- |
| Cold-start repo orientation | `eidos index repo-map --max-tokens 1500` | Compact AST outline of containers and modules. |
| Overloaded symbol definitions | `eidos index find-symbol "<SymbolName>" --json` | Exact `location.file` + `line_start`..`line_end` (for `read_file`) and owning `CNT-*`/`CMP-*`. |
| Overloaded symbol callers | `eidos index find-references "<SymbolName>" --json` | Exact AST `file:line_num` call sites, `caller_symbol`, and owning `CMP-*`/`CNT-*`. |
| Searching `eidos/` specs & decisions | `eidos index search "<keywords>" --json` | BM25 + synonym search (optional `--semantic`) over specs, `DEC-*`, and `INV-*`. |
| Governance (once per task/subsystem, batched) | `eidos context -f a,b --json` *(or `-f "<glob>"` / `-c <ID>` / `-t "<task>"`)* | Owning `CNT-*`/`CMP-*`, `DOM-*`, `CAP-*`, `POL-*`, `SEC-*`, `design`, `INV-*`, `DEC-*`, `CTR-*`, `co_changed_files` (`--no-cochange`), and `provenance_tags`. Trust for unchanged specs; read `.md` files when editing or checking full `DEC-*`/`INV-*` text. |
| Auditor security envelope (diff/code review) | `eidos context --envelope --uncommitted --json` *(or bare `--envelope`)* | Isolated `SEC-*` operating envelope, crossed `TB-*`, `TRUST-*`, `OOS-*`, and bound `POL-*`/`INV-*` (zero component design prose). |
| Cross-layer impact | `eidos index blast-radius <SYMBOL_OR_PATH> --depth 2 --min-confidence derived --json` | K-hop dependents filtered by certainty (`observed`, `derived`, or default `inferred` incl. `git_cochange`). |
| Fast inner-loop test selection | `eidos index affected-tests --uncommitted --format pytest` *(or `vitest`/`go`/`paths`/`--json`)* | 4-tier test targets (`INV-*`, AST imports, downstream `INV-*`, co-change). Supplements—never replaces—1:1 or full-suite runs. |

**Use `rg` / `git grep` freely** for literal strings, file paths, CLI flags, YAML/TOML/CI configs, docs, Markdown prose, and live uncommitted edits.

### 2.2 Context Slicing Tiers (`eidos context`)

| Tier | Flag | Budget | Contents | Use When |
| :--- | :--- | :--- | :--- | :--- |
| **Anchor** | `--tier anchor` | `~140 tok` | Owning `CNT-*`/`CMP-*`, runtime, `source_path`, domain, compact `DEC-*`, `CTR-*` signatures. | Single-file fixes, localized edits. |
| **Guardrails** *(Default)* | `--tier guardrails` | `~300–900 tok` | Anchor + `DEC-*` rationale, `domain_path`, `design` (`CLT-*`/`DS-*`), `CAP-*`, active `INV-*`, `POL-*`, active `SEC-*` (`operating_envelope`, `TB-*`, `OOS-*`). | Standard features, refactors, tests. |
| **Deep** | `--tier deep` | `~500–1,500 tok` | Guardrails + Level 3 components, full contracts/policies, `SEC-*` `TRUST-*` + `OOS-*` rationale, downstream dependents. | Cross-container work, SpecDeltas, reviews. |

## 3. Step 2: Select Workflow Mode

| Criteria | ⚡ Direct Mode (In-Place) | 📐 Planned Mode (SpecDelta) |
| :--- | :--- | :--- |
| **Scope** | Localized fixes, internal helpers/flags within 1 container, doc/test/UI polish. | New/removed `CNT-*`/`CMP-*`, breaking `CTR-*` changes, cross-domain features, `POL-*`/`SEC-*` boundary shifts. |
| **Mechanism** | Update `.md` specs on structural changes (skip body-only fixes). | `eidos delta create` -> implement -> `eidos delta verify` -> review -> `eidos delta apply` -> `eidos drift`. |
| **Gate** | `eidos drift --uncommitted --json` | `eidos delta verify <ID>`, `eidos delta apply <ID>`, `eidos drift --uncommitted --json` |

## 4. Step 3: Execute the Selected Workflow

### Workflow A: Direct Mode (`eidos drift`)

1. **Slice Context Once per Task/Subsystem**: Batch `eidos context -f a,b --json` (or `-c <ID>`) to resolve owning specs and `INV-*`; route symbol/literal searches per §2.1.
2. **Implement Code & Tests**: Update code and tests preserving `INV-*` references; run 1:1 tests (using `eidos index affected-tests` for fast inner-loop feedback in large suites, plus full-suite/coverage runs when required).
3. **Co-Evolve Specs on Structural Changes** (skip body-only fixes; load `eidos-spec` or run `eidos spec schema <type> [--json]`):
   * **New file/module**: Update `source_path` on owning `CNT-*`/`CMP-*` (or `eidos spec create component <ID> --title "..."`).
   * **Boundary export / contract change**: Anchor public exports (`__init__.py`, `index.ts`, `mod.rs`, `lib.rs`, `__all__`, `specification_file`) in owning `CNT-*`/`CMP-*`/`CTR-*`/`CAP-*`.
   * **Removed/renamed public symbol**: Update backticked symbols in `## Public Surface` / `CTR-*` (`stale_removed_symbol`).
   * **Internal helpers**: Cover via substantive owning-spec updates—never list private helpers in `## Public Surface` (`trivially_covered_files`).
   * **Invariants, decisions, or UX/domain shifts**: Add `INV-*` (`test_binding: file::func`) to `CAP-*` (`technical.invariants`) or `POL-*`/`CNT-*`/`CMP-*` (`invariants:`), record trade-offs in `decisions:`, and co-evolve affected `DOM-*`, `PER-*`, `POL-*`, `SEC-*`, or `design/*` specs.
4. **Verify**: Run `eidos drift --uncommitted --json` (`--strict` also requires 1-hop spec or test co-evolution on body-only edits).

### Workflow B: Planned Mode (Load `eidos-plan`)

1. **Scope & Blast Radius**: Run `eidos context -t "<change>" --tier deep --json` and `eidos index blast-radius <TARGET-ENTITY-ID> --depth 2 --json`.
2. **Scaffold SpecDelta** (auto-generates `DLT-YYYY-NNN` ID + 4-hex suffix; opt-in `--slug`; commands accept short `DLT-YYYY-NNN` prefixes):
   ```bash
   eidos delta create --title "..." --kind <feature|enabler|bug>
   ```
3. **Declare Mutations & Reconcile Plan** (full rules in `eidos-plan` §2.2–§3): Populate `mutations:` (`eidos spec schema delta`), batch-slice planned files and quoted globs (`eidos context -f "apps/*/Dockerfile" --tier guardrails --json`) to map 1-hop owners (`SYS-*`/`ARCH-*` cover unmapped files only), annotate unchanged/non-structural files inline as `(covered via parent CNT-*)` or `(body-only; no spec mutation)` to avoid `UNMODIFIED`, pair tests with `INV-*` (`expect.frontmatter: { rule, test_binding }`), and run the 5-Dimension Review autonomously before presenting (prefer a fresh-context read-only subagent, passing `dlt-*.md` without prompt rationale; loop findings back to the delta author). Run a pre-draft and post-revision YAGNI Zoom-Out Gate to prune speculative bloat, and run the opt-in Zero-Repo Comprehension Check (`dlt-*.md` alone, zero repo/context/history) on large or high-ambiguity deltas (`eidos-plan` §3.1).
4. **Implement, Verify & Apply**: Implement code, `eidos/`, and `tests/` changes (prefer a fresh builder context from the approved `DLT-*` + `eidos context` slices; keep unit/`INV-*` tests with the builder). Run `eidos delta verify <DLT-ID> --json`, `eidos delta audit <DLT-ID> --strict --json` (on removals/deprecations), and §5 (Stage 1 + Stage 2 review & fixes) *before* `eidos delta apply <DLT-ID>`, then run a final post-apply `eidos drift --uncommitted --json`.

## 5. Step 4: Pre-Completion Gate & Adversarial Diff Review

### Stage 1: Deterministic Engine Gate

```bash
eidos drift --uncommitted --json
```

`eidos drift` runs `eidos validate` internally (v1 schemas, `x-eidos-ref`, `source_path`/`specification_file`, `markdown_dialect`, `import_boundaries`, `## Public Surface`, bidirectional contract parity) plus AST diff ownership, `stale_removed_symbol`, `--strict` checks, polyglot `INV-*` `test_binding`, and advisory `affected_tests` / `security_impact`. Fix `remediation_suggestions`, `boundary_violations`, and `validation_errors` until exit `0` (use `eidos validate eidos --json` outside Git).

### Stage 2: Mandatory Adversarial Diff Review

Inspect `git diff -- <file>` untruncated before responding—never rely on memory. On multi-file (`>=3`), contract/schema, or SpecDelta edits, prefer delegating this read-only audit to a fresh-context subagent with the project's **Operating Envelope & Non-Goals** card (`eidos context --envelope --uncommitted --json` from `eidos/security.md` / `SEC-*`, or `eidos/system.md` / `DLT-*`) and **without prompt rationale** (`git diff`, `eidos drift --uncommitted --json`, plus `eidos context --uncommitted --json` / `dlt-*.md` / `eidos delta verify` / `eidos delta audit --strict` when auditing spec/delta compliance; if subagents are unavailable, perform an explicit fresh self-review pass without rationalizing). On large Planned Mode diffs, run two parallel auditors: a code-bug auditor on `git diff` + callers + `eidos context --envelope --uncommitted --json` (no component design slices), and a compliance auditor on `git diff` + `dlt-*.md` + `eidos drift --uncommitted --json` + `eidos context --uncommitted --json` + `eidos delta verify` / `eidos delta audit --strict`:

1. **Completeness**: Zero `TODO`s, stubs, or partial paths.
2. **Adversarial Falsification (Materiality & Reachability Bar)**: Silently probe assumptions—emit a `[BLOCKER]` or `[WARNING]` only with a **concrete, reachable trigger path** within the project's operating envelope; **0 findings (`APPROVED`)** is a valid outcome on a clean diff. Check:
   * *Security `TB-*` Citation & `[ENVELOPE-CHALLENGE]`*: Every security `[BLOCKER]` or `[WARNING]` MUST cite the exact in-scope `TB-*` ID from `eidos/security.md` (`eidos context --envelope`) with a concrete, reachable trigger path crossing that boundary; threats covered by active `TRUST-*` or `OOS-*` MUST NOT be filed as `[BLOCKER]`/`[WARNING]`. If a diff invalidates a `TRUST-*` precondition or exposes a surface masked by `OOS-*`, emit a strictly non-blocking `[ENVELOPE-CHALLENGE]` note naming that `TRUST-*`/`OOS-*` ID and recommending an `eidos/security.md` update.
   * *Heuristics & preconditions*: Regex/substring misfires on comments, prose, case, or dot-paths (`.github/`, `.agents/`), or skipped preconditions.
   * *Sibling callers & shared state*: Check `untouched_consumers` from `eidos drift` plus callers (`eidos index find-references` or `rg`) of touched helpers, schemas, or tables.
   * *Boundaries & fallbacks*: Empty/`None`/unmatched inputs, `IN (...)` batching, inheritance, and multi-container edge cases.
3. **Contracts & Surface (`CTR-*`, `CMP-*`)**: Sync flags, routes, schemas, `## Public Surface`, docs, and SemVer.
4. **Invariants & Tests (`INV-*`)**: Cover new diff branches and edge cases, verify tests fail without the fix (no vacuous `isinstance`/loose `exit_code != 0` assertions or dead monkeypatches), and bind every `INV-*` (`test_binding: file::func`).
5. **Decisions & Layers (`DEC-*`, `DOM-*`, `PER-*`, `POL-*`, `SEC-*`, `design/*`)**: Record trade-offs in `decisions:` and co-evolve affected specs.
6. **Team Memory (`eidos-memory`)**: Capture user corrections or non-obvious build/test/CI/tooling traps **immediately** mid-task—run `eidos memory search` first, then `eidos memory add` (prefer narrow `--file`/`--entity` anchors on multi-file PRs; reserve `--from-diff` for focused 1–3 file fixes) or `eidos memory update`; read-only reviewers may emit an optional `Suggested Memory` note for the author/builder to persist; reconcile `stale`/`expired` `affected_memories` and promote/archive notes enforced by `DEC-*`/`INV-*`.

Triage findings by severity in the author/builder context (spawn a fresh fixer only after 2–3 failed loops or context bloat): fix every `[BLOCKER]`; fix reachable `[WARNING]`s or dismiss out-of-scope ones with explicit spec/non-goal evidence (capture recurring false positives as `DEC-*` `rejected_alternatives` or `feedback`/`project` `MEM-*`); treat `[NIT]`s as optional (zero-risk only). After fixes, re-run tests, `eidos drift --uncommitted --json`, and (Planned Mode) `eidos delta verify` / `eidos delta audit --strict` (on removals/deprecations), then re-review `BLOCKER` fixes fresh. In Planned Mode, run `eidos delta apply` followed by a final post-apply `eidos drift --uncommitted --json`, then report gate status (`clean`) plus an explicit `Memory:` line (`added/updated MEM-*` or `none needed`).

## 6. Companion Skills & Setup Guide

Load specialized Eidos skills on demand (and read `references/setup.md` for first-time CLI/repo setup):
* **`eidos-spec`**: Creating/editing `.md` specs under `eidos/` (layout, 18 v1 schemas incl. `SEC-*`, Eidos Markdown dialect, `## Public Surface`) and binding `INV-*` to tests (`eidos spec`).
* **`eidos-plan`**: Planned Mode: `EXP-*` spikes, `DLT-*` SpecDeltas (`eidos delta`), `expect:` post-conditions, `tombstone:` audits, and 5-Dimension reviews.
* **`eidos-ops`**: Greenfield/brownfield extraction (`eidos init`, `eidos spec discover`), index health/hotspots/semantic ops, and `eidos portal`.
* **`eidos-memory`**: Corrections/gotchas, reconciling stale/expired memories, and auditing/promoting team notes (`eidos memory`).
* **[references/setup.md](references/setup.md)**: Installing `eidos`, `eidos init`, `eidos/eidos.yaml` (`eidos config`), `npx skills` / `uvx npx-skills`, and `eidos doctor`.
