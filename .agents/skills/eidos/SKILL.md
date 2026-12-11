---
name: eidos
description: "Keeps code, tests, and living architecture specs (eidos/) in sync using Eidos context slicing, code graph discovery, SpecDeltas, team memory, and drift checks. Use this skill at the start of every task in any repository with eidos/, including routine questions, bug fixes, and small edits that do not mention Eidos, or when installing or onboarding Eidos in a repo."
license: MIT
metadata:
  author: mchawa
  version: "4.0.0"
  min_cli_version: "0.41.0"
---
# Eidos: Master Architecture & Engineering Orchestrator

This repo uses **Eidos** to keep `eidos/` specs, code, and tests synchronized. Follow these guardrails on every task.

---

## 1. Constitutional Guardrails (Non-Negotiable)

1. **Single Source of Truth**: Domains, capabilities, personas, C4 containers/components, contracts, design systems, and policies live in `eidos/` as `.adoc` files with YAML frontmatter (§6).
2. **Zero ADRs**: NEVER create standalone ADRs (`docs/adr/`, `eidos/adr/`, `ADR-*.md`). Record rationale and rejected alternatives in the owning spec's `decisions:` block (`CNT-*`, `CMP-*`, `CTR-*`, `CAP-*`), and govern architectural changes via SpecDeltas (`eidos/deltas/dlt-*.adoc`).
3. **Dual Workflow Mode**: Select Direct or Planned Mode *before* writing code (§3).
4. **Invariant-Test Traceability**: Every `INV-*` declares `test_binding: path/to/test_file::test_function`, and the bound test references its `INV-*` ID.
5. **CLI-First Discovery & Scaffolding**: Run Eidos discovery (§2, `--json`) *before* raw reads or `grep`/`find`. Never hand-write specs or SpecDeltas: scaffold with `eidos spec create <type> <ID> --title "..."` or `eidos delta create --title "..." --slug --kind <kind>`, and check keys via `eidos spec schema <type> [--json]`.
6. **Subagent Context Propagation**: If your harness supports subagents, pass the relevant `eidos context --json` slice in subagent prompts and instruct them to trust it without re-reading summarized `.adoc` files.
7. **Zero Unreconciled Drift**: Never finish with failing schemas or drift (§5, Stage 1).
8. **Mandatory Post-Implementation Adversarial Review**: Never finish without running `git diff` and an adversarial falsification review, fixing every finding before responding (§5, Stage 2).

---

## 2. Step 1: Discovery-First Context & Code Graph Intelligence (`eidos context` & `eidos index`)

**STOP before running blind `grep`, `find`, or reading random files.** Eidos's SQLite + AST graph (`eidos/.cache/index.db`) resolves files, symbols, specs, and dependencies in milliseconds. In **multi-`eidos/` monorepos**, pass `-p <subproject>/eidos` (or run inside `<subproject>`) for `index`, `spec`, `delta`, `memory`, and `drift` (`context -f`, `blast-radius <path>`, `affected-tests`, and `drift --uncommitted` auto-route from root).

### 2.1 Mandatory Tool Replacement Matrix

Orient, locate symbols, search specs, or assess impact with Eidos CLI **first**—even for attached `@[file]` paths (run `eidos context -f <attached_file> --json` before reading):

| Instead of doing this... | ALWAYS run this Eidos command FIRST | Why |
| :--- | :--- | :--- |
| Running `find` / `ls -R` or reading many files to orient | `eidos index repo-map --max-tokens 1500` | AST outline of all containers and modules (~85% fewer tokens). |
| Grepping source files for a class, function, method, or route | `eidos index find-symbol "<SymbolName>" --json` | Exact `location.file` and `line_start`..`line_end` (pass to `read_file` instead of reading full files), plus `CNT-*` / `CMP-*`. |
| Grepping for callers/usages of a symbol | `eidos index find-references "<SymbolName>" --json` | Exact AST `file:line_num` call sites, `caller_symbol`, and owning `CMP-*`/`CNT-*`. |
| Grepping `eidos/` for domain concepts, rules, capabilities, or spikes | `eidos index search "<keywords>" --json` | BM25 + synonym search (optional hybrid semantic via `--semantic`) over specs, `DEC-*`, and `INV-*`. |
| Editing or reviewing files/globs (including `@[file]`) without knowing governance | `eidos context -f "<path_or_glob>" --json` *(or `-f a,b` / `-t "<task>"` / `-c <ID>`)* | Owning `CNT-*`/`CMP-*`, `DOM-*`, `CAP-*`, `PER-*`, `POL-*`, `design`, `INV-*`, `DEC-*`, `CTR-*`, `co_changed_files` (`--no-cochange`), and `provenance_tags` (quote globs; trust without re-reading `.adoc`). |
| Guessing what breaks when modifying an entity, symbol, or file | `eidos index blast-radius <SYMBOL_OR_PATH> --depth 2 --min-confidence derived --json` | Upstream/downstream k-hop dependents filtered by certainty (`observed`, `derived`, or default `inferred` incl. 1-hop `git_cochange`). |
| Guessing which tests to run for your diff | `eidos index affected-tests --uncommitted --format pytest` *(or `vitest`/`go`/`paths`/`--json`)* | Deterministic 4-tier test targets (`INV-*`, AST test imports, downstream `INV-*`, co-change siblings). |

### 2.2 Context Slicing Tiers (`eidos context`)

Choose the `--tier` flag matching your task scope:

| Tier | Flag | Budget | Contents Included | When to Use |
| :--- | :--- | :--- | :--- | :--- |
| **Anchor** | `--tier anchor` | `~140 tokens` | Owning `CNT-*` / `CMP-*`, runtime, `source_path`, bound domain, compact `DEC-*`, direct `CTR-*` signatures. | Quick single-file bug fixes, minor localized edits. |
| **Guardrails** *(Default)* | `--tier guardrails` | `~300–900 tokens` | Anchor + `DEC-*` rationale, `domain_path`, `design` (`CLT-*`/`DS-*`), capabilities (`CAP-*` with `personas`, `policies`, `experience`), active `INV-*`, and `POL-*`. | Standard feature work, refactoring, test updates. |
| **Deep** | `--tier deep` | `~500–1,500 tokens` | Guardrails + C4 Level 3 building blocks, full contract schemas, full policies, and downstream dependents. | Cross-container refactors, SpecDelta authoring, architectural reviews. |

```bash
eidos index repo-map --max-tokens 1500
eidos index find-symbol "JwtValidator" --json
eidos index find-references "JwtValidator" --json
eidos index search "authentication" --json
eidos context -f src/auth/jwt_validator.py --json
eidos context -f "apps/*/Dockerfile" --tier guardrails --json
eidos context -c CNT-AUTH-SERVICE --tier guardrails --json
eidos context -t "rate limiting and token expiration" --tier deep --json
eidos index blast-radius CNT-AUTH-SERVICE --depth 2 --json
eidos index affected-tests --uncommitted --json
```

---

## 3. Step 2: Select Your Workflow Mode

Using Step 1 ownership and dependency insights (`eidos context`, `eidos index blast-radius`), classify the request *before* writing code:

| Criteria | ⚡ Direct Mode (In-Place Co-Evolution) | 📐 Planned Mode (SpecDelta Lifecycle) |
| :--- | :--- | :--- |
| **Typical Tasks** | Bug fixes, localized refactors, adding a helper/flag within an existing container, doc/test updates, UI polish. | New/removed containers (`CNT-*`) or components (`CMP-*`), breaking contract (`CTR-*`) changes, cross-domain features, new policies (`POL-*`). |
| **Blast Radius** | Confined to 1 existing container/component (`eidos index blast-radius`); no breaking contract changes. | Spans multiple containers/domains or alters public interfaces/schemas. |
| **Spec Mechanism** | Update `.adoc` specs in `eidos/` on structural changes (new/renamed/removed public symbols, files, `INV-*`, or `DEC-*`; skip on body-only fixes). | Create a SpecDelta (`eidos delta create`), implement code + spec changes, verify (`eidos delta verify`), and reconcile (`eidos delta apply`). |
| **Verification** | `eidos drift --uncommitted --json` | `eidos delta verify <ID>`, `eidos delta apply <ID>`, `eidos drift --uncommitted --json` |

---

## 4. Step 3: Execute the Selected Workflow

### Workflow A: Direct Mode Execution (`eidos drift`)

1. **Slice Context & Locate Symbols**: Run `eidos context -f "<touched_file_or_glob>" --json` (plus `find-symbol` / `search` as needed) to resolve owning `CNT-*`/`CMP-*` and `INV-*`.
2. **Implement Code & Tests**: Modify source code, update or add tests preserving `INV-*` references, and run targeted tests from `eidos index affected-tests`.
3. **Co-Evolve Living Specs on Structural Changes** (skip on body-only fixes with no public symbol, file, contract, `INV-*`, or `DEC-*` change; see [references/spec.md](references/spec.md) or `eidos spec schema <type> [--json]`):
   * **New internal module or file**: Update `source_path` in the owning `CNT-*` / `CMP-*` spec (or scaffold via `eidos spec create component <ID> --title "..."`).
   * **New package/contract boundary export** (`__init__.py`, `index.ts`, `mod.rs`, `lib.rs`, `__all__`, or `specification_file`): Anchor the export or route in the owning/neighbor spec (`CNT-*`, `CMP-*`, `CTR-*`, or `CAP-*`).
   * **Removed or renamed public symbol**: Remove or rename backticked symbol references in the owning `CNT-*`, `CMP-*` (`== Public Surface`), or `CTR-*` spec body (`stale_removed_symbol`).
   * **Module-internal helper function**: Covered by a substantive update to the owning `CNT-*` / `CMP-*` spec—never pollute C4 specs with helper names (`trivially_covered_files`).
   * **New invariant or design trade-off**: Add `INV-*` (`test_binding: file::func`) to `CAP-*` (`technical.invariants`) or top-level `invariants:` (`POL-*`/`CNT-*`/`CMP-*`), or add `DEC-*` under `decisions:`.
   * **Domain vocabulary, persona, policy, or UI/design change**: Co-evolve bound `DOM-*` (`ubiquitous_language`), `PER-*`, `POL-*`, or `design/*` (`DS-*`, `UIC-*`, `CLT-*`, `SCR-*`, `FLOW-*`, `tokens.json`) specs surfaced by `eidos context`.
4. **Verify Zero Drift**: Run `eidos drift --uncommitted --json` (`--strict` also requires 1-hop spec or bound test co-evolution on body-only edits).

### Workflow B: Planned Mode Execution (Read `references/plan.md`)

When introducing/removing containers or components, making breaking contract changes, or spanning domains, read [references/plan.md](references/plan.md):

1. **Discover Scope & Blast Radius**:
   ```bash
   eidos context -t "<feature or architectural change>" --tier deep --json
   eidos index blast-radius <TARGET-ENTITY-ID> --depth 2 --json
   ```
2. **Scaffold SpecDelta** (auto-generates ID, slug, and 4-hex suffix; commands accept short prefixes like `DLT-YYYY-NNN`):
   ```bash
   eidos delta create --title "..." --kind <feature|enabler|bug>
   ```
3. **Declare Mutations, Reconcile Plan & Self-Review**: Populate `mutations:` (`operation`, `target`, `expect: { body, frontmatter }`; `eidos spec schema delta`—never `affects:`/`blast_radius:`) and `== Problem Statement` / `== Proposed Specification Changes` / `== Implementation Plan`. Slice every planned file or **quoted** glob (`eidos context -f "<path_or_glob>" --tier guardrails --json` or `-f a,b`) to declare 1-hop owners (`CMP-*`, parent `CNT-*`, `CTR-*`, `CAP-*`) + `design/*` (`SYS-*`/`ARCH-*` cover only unmapped files), annotate unchanged parent/non-structural files inline (`(covered via parent CNT-*)` / `(body-only; no spec mutation)`) to avoid `UNMODIFIED`, pair tests with `INV-*` (`expect.frontmatter: { rule, test_binding }`), verify live CLI flags/paths/symlinks, and run `references/plan.md` §3's 5-Dimension Review autonomously before presenting.
4. **Implement Code, Specs & Tests**: Apply changes across code, `eidos/`, and `tests/`.
5. **Verify & Apply**:
   ```bash
   eidos delta verify <DLT-ID> --json
   eidos delta apply <DLT-ID>
   ```

---

## 5. Step 4: Pre-Completion Gate & Adversarial Gap Self-Review

Before finishing, complete both verification stages:

### Stage 1: Deterministic Engine Gate (`eidos drift`)

```bash
eidos drift --uncommitted --json
```

* **`eidos drift`** runs `eidos validate` internally (v1 schemas, `x-eidos-ref`, `source_path`/`specification_file`, `import_boundaries`, `== Public Surface`, bidirectional contract parity) plus Git diff ownership, workflow mode, substantive diff, `stale_removed_symbol`, `--strict` body drift, polyglot `INV-*` `test_binding`, and advisory `affected_tests`. (Use `eidos validate eidos --json` outside Git.)
* **If `is_clean: false` or `drift_detected: true`**: Follow `remediation_suggestions`, `boundary_violations` (remove forbidden imports/HTTP calls or adjust `ratchet_baseline` via SpecDelta), and `validation_errors` until exit `0` (`ratchet_shrink_candidates` and `affected_tests` are advisory).

### Stage 2: Mandatory Post-Implementation Adversarial Diff Review

**Before responding**, inspect your actual diff adversarially—never rely on memory:

```bash
git diff -- <file>   # inspect each modified file untruncated
```

On multi-file (`>=3`) or contract/schema edits, prefer delegating this read-only audit (`git diff`, `eidos context --uncommitted --json`, `eidos drift --uncommitted --json`) to a fresh-context subagent; **otherwise audit untruncated per-file diffs directly**:

1. **Requirements Completeness**: Verify every requirement is met with zero `TODO`s, stubs, or partial paths.
2. **Adversarial Falsification**: Break at least 2 assumptions in your diff:
   * *Heuristics & preconditions*: Could regex/substring checks misfire on comments, prose, case, or dot-paths (`.github/`, `.agents/`), or skip downstream preconditions?
   * *Sibling consumers & shared state*: Inspect `untouched_consumers` from `eidos drift` plus callers/usages (`eidos index find-references`) of touched helpers, schemas, or tables.
   * *Boundaries & fallbacks*: Check empty/`None`/unmatched inputs, `IN (...)` batching, parent↔child inheritance, and multi-container edge cases.
3. **Contract & Public Surface (`CTR-*`, `CMP-*`)**: Sync flags, routes, schemas, `== Public Surface`, and coupled clauses (exit codes, docs, SemVer).
4. **Invariant & Diff-Line Tests (`INV-*`)**: Verify tests cover **newly added diff branches** and edge cases, binding every `INV-*` (`test_binding: file::func`).
5. **Decisions & Co-Evolution (`DEC-*`, `DOM-*`, `PER-*`, `POL-*`, `design/*`)**: Record trade-offs in `decisions:` and co-evolve affected domain, persona, policy, or design specs.
6. **Team Memory (`references/memory.md`)**: Check whether any non-obvious build/test/runtime/UI/tooling gotcha or bug root cause should be saved/updated via `eidos memory add --from-diff` / `eidos memory update`, and reconcile `stale`/`expired` `affected_memories`.

**Autonomous Remediation**: Fix every finding, re-run tests and `eidos drift --uncommitted --json`, then report gate status (`clean`) and verified edge cases.

---

## 6. Living Specification Directory Layout & Progressive Reference Guides

```text
eidos/
├── system.adoc                          # C4 Level 1 System Context (SYS-*)
├── architecture/
│   ├── system-architecture.adoc         # Arc42 Sections 1-12 & C4 Level 2 Topology (ARCH-*)
│   ├── containers/                      # C4 Level 2 Containers (CNT-*)
│   ├── components/                      # Standalone C4 Level 3 Components (CMP-*)
│   └── contracts/                       # Interface Contracts: OpenAPI, Protobuf, GraphQL, CLI (CTR-*)
├── domains/<domain-slug>/
│   ├── domain.adoc                      # Bounded Context & Ubiquitous Language (DOM-*)
│   └── capabilities/                    # Functional Capabilities, JTBD & Invariants (CAP-*)
├── design/                              # Optional Multi-Design Systems & Client UX
│   ├── systems/<slug>/                  # Design Systems (DS-*), tokens.json & UI Components (UIC-*)
│   ├── clients/<app>/                   # Client Apps (CLT-*) & Screen State Machines (SCR-*)
│   └── flows/                           # User Interaction Flows (FLOW-*)
├── personas/                            # Actor Personas (PER-*)
├── policies/                            # System-wide Governance & NFR Policies (POL-*)
├── memory/                              # Shared Team Operational Memories (MEM-*)
├── explorations/                        # Technical Spikes & Feasibility Discovery (EXP-*)
└── deltas/                              # SpecDelta Mutations (DLT-*)
```

Read the matching reference file on demand:
* **[references/setup.md](references/setup.md)**: Installing `eidos`, `eidos init`, `eidos/eidos.yaml` (`eidos config`), `npx skills` / `uvx npx-skills`, and `eidos doctor`.
* **[references/spec.md](references/spec.md)**: Creating/editing `.adoc` specs under `eidos/` or binding `INV-*` to tests (`eidos spec`).
* **[references/plan.md](references/plan.md)**: Planned Mode: `EXP-*` spikes, `DLT-*` SpecDeltas (`eidos delta`), `expect:` post-conditions, and 5-Dimension reviews.
* **[references/ops.md](references/ops.md)**: Greenfield/brownfield extraction (`eidos init`, `eidos spec discover`), index health/hotspots/semantic ops, and `eidos portal`.
* **[references/memory.md](references/memory.md)**: Corrections/gotchas, reconciling stale/expired memories, and auditing/promoting team notes (`eidos memory`).
