---
title: "Beyond SWE-bench: What 44 Live 1v1 Coding Agent Runs Taught Us About Living Specifications vs. Static AGENTS.md"
published: false
description: "We ran 36 deterministic discovery tasks and 44 head-to-head coding agent trajectories across Eidos, Textualize/rich, and pytest-dev/pytest (1.4M+ tokens). Here is what happens when agents pass unit tests while silently breaking your architecture—and how Living Specs + AST indexing fix it."
tags: ai, python, architecture, opensource
---

If you maintain a production codebase and use AI coding agents, you have probably noticed an uncomfortable gap between **benchmark leaderboards** and **real-world pull requests**.

Standard benchmarks like SWE-bench ask a single question: *Did the agent make the failing unit test pass?*

In a real engineering organization, passing a localized unit test is the bare minimum. An agent can make `pytest` green on Turn 1 while simultaneously:
1. **Violating an architectural decision (`DEC-*`) or boundary policy (`POL-*`)**—for example, hardcoding a deprecation warning inline instead of registering it in the repository's central deprecation module.
2. **Breaking cross-module contracts (`CTR-*`)**—changing a function signature or CLI option without updating all downstream callers, `__all__` exports, or golden contract tests.
3. **Mutating core behavior without invariant test traceability (`INV-*`)**—shipping behavior changes that leave undocumented landmines for the next contributor.
4. **Burning 40,000+ tokens on `grep` + `read_file` loops**—or tripping over a stale file path in a handwritten `AGENTS.md` that rotted three refactors ago.

To measure how **Living Specifications** and **AST/Graph Indexing** impact real agent trajectories, we built an automated A/B evaluation harness and ran **36 deterministic discovery tasks** and **44 live 1v1 head-to-head coding agent runs** across three Python codebases totaling **1.7 million source tokens**:
- **Phase I (`EXP-2026-010`)**: Our own repository, **Eidos** (`60` Python files, `290,553` tokens).
- **Phase II (`EXP-2026-011`)**: Two iconic open-source Python libraries—**`Textualize/rich`** (`213` Python files, `421,786` tokens) and **`pytest-dev/pytest`** (`274` Python files, `985,600` tokens)—comprising **1,407,386 tokens** and **4,659 AST symbols** combined.

Even better: when the first brownfield run exposed friction in our own tool, we used the telemetry to optimize Eidos (`v0.21.0` -> `v0.21.1`) and re-ran the benchmark out-of-the-box with zero custom prompt coaching.

Here is the complete breakdown of the methodology, the exact numbers, where static `AGENTS.md` files failed, and where Eidos paid for itself on the very first task.

---

## Experimental Setup: A Fair Fight

A common failure mode in vendor benchmarks is crippling the baseline. If you compare your tool against an agent given *zero* instructions, any structured context will look like magic.

Instead, we designed a strict **two-arm comparison** running identical models, identical temperatures, and identical task prompts inside isolated, history-stripped Git worktrees (`git checkout --orphan` at base commit `C_0`, so neither agent could cheat via `git log` or `git blame`):

```mermaid
flowchart LR
    subgraph Baseline["Arm A: Realistic Baseline"]
        A1["Handwritten ~50-line AGENTS.md"]
        A2["Standard Shell + Grep + File Read/Edit"]
        A3["Unit Test Verification (pytest)"]
    end

    subgraph Treatment["Arm B: Eidos v0.21.1 (Out-of-the-Box)"]
        B1["eidos plugin install project"]
        B2["Living Specs (eidos/*.adoc)"]
        B3["SQLite AST + Call-Graph Index (.eidos/index.db)"]
        B4["Unified Completion Gate (eidos drift --uncommitted)"]
    end
```

### Arm A (Realistic Baseline)
- Equipped with a realistic, well-structured **~50-line handwritten `AGENTS.md`** summarizing the repository architecture, package layout, and test commands (mirroring what a senior engineer writes by hand today).
- Full access to `grep`/`ripgrep`, file reads/edits, and `pytest`.

### Arm B (Eidos Living Specs + Index + Drift Gate)
- Provisioned solely by running `eidos plugin install project` out-of-the-box—**zero custom benchmark coaching in the agent definition**.
- Access to a compact **12-spec brownfield Eidos specification suite** per repo (`1` system, `3` domains, `1` container, `6` components, `1` cross-cutting policy) extracted at `C_0` **blind to the benchmark tasks**, plus `.eidos/index.db` (`eidos index sync`).
- Standard Eidos workflow: `eidos context`, `eidos index find-symbol` / `blast-radius`, and the `eidos drift --uncommitted --json` completion gate.

### Defeating Pre-Training Memorization (`Track H` vs. `Track N`)
When testing agents on popular open-source repos like `rich` and `pytest`, how do you know the LLM didn't just memorize the GitHub PR during pre-training?

We split the external benchmark **50/50**:
- **Track H (Historical Post-`C_0` Upstream PRs & Zero-Hint GitHub Issues)**: Real merged upstream PRs (`pytest` `#15285`, `#15298`, `#15296`; `rich` `#3941`, `#4076`) and raw GitHub bug reports (`pytest` `#15290`, `#15201`) where the prompt contained **only the user's bug report and stack trace**—zero file names or function hints.
- **Track N (Novel Architecture-Anchored Tasks at `C_0`)**: Newly authored feature and refactoring tasks anchored to `C_0` invariants that **never existed in public GitHub history**.

### The 4-Gate Composite Rubric (`Pass@1_Composite`)
Every completed worktree was graded by an automated harness across four independent gates. A run only achieved **`Pass@1_Composite = 1`** if it passed **all four**:

```text
Pass@1_Composite = I(Tests Pass) * I(Zero Drift) * I(Zero Architecture Violations) * I(Zero Contract Regressions)
```

---

## Finding 1: Sub-Second Indexing & `50.6x` Discovery Compression (`96.7%`–`98.6%` Token Reduction)

Before an agent writes a single line of code, it has to locate the owning module, understand its architectural constraints, and map the blast radius of callers.

First, we measured the cold and incremental cost of building the Eidos AST/call-graph index (`eidos index sync`) across all `487` Python files (`1.41M` tokens) in `rich` and `pytest`:

| Repository | Python Files | Source Tokens | AST Symbols | Cold Index Time (`ms`) | Incremental Sync (`ms`) | `.eidos/index.db` Size |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`Textualize/rich`** (`ee8378c`) | `213` | `421,786` | `1,592` | **`614.3 ms`** | **`1.01 ms`** | `1.14 MB` |
| **`pytest-dev/pytest`** (`4abdff3`) | `274` | `985,600` | `3,067` | **`803.5 ms`** | **`1.35 ms`** | `2.39 MB` |
| **Combined External Corpus** | **`487`** | **`1,407,386`** | **`4,659`** | **`1,417.8 ms`** | **`2.36 ms`** | **`3.53 MB`** |

Indexing nearly a million tokens of `pytest` takes **0.8 seconds cold** and **1.35 milliseconds** on incremental check.

Next, we compared deterministic context discovery across `20` tasks in Eidos (`EXP-2026-010`) and `16` tasks (`8` Track H + `8` Track N) across `rich` and `pytest` (`EXP-2026-011`):

| Metric | Phase I: Eidos (`291k` tok, `20` tasks) | Phase II: `rich` (`422k` tok, `8` tasks) | Phase II: `pytest` (`986k` tok, `8` tasks) | Phase II Combined (`1.41M` tok, `16` tasks) |
| :--- | :---: | :---: | :---: | :---: |
| **`Arm A` Naive `grep` Matched File Tokens** | `43,254` | `39,405` | `91,551` | `65,478` |
| **`Arm A` Top-3 `grep` + `AGENTS.md` Tokens** | `43,254` | `35,610` | `43,782` | `39,696` |
| **`Arm B` Eidos `context` + `find-symbol` Tokens** | **`609`** | **`1,264`** | **`1,372`** | **`1,318`** |
| **Discovery Token Reduction (`Arm B` vs. `Arm A`)** | **`98.6%`** | **`96.5%`** | **`96.9%`** | **`96.7%`** |
| **`Grep_Fanout_Ratio` (`grep` tokens / Eidos tokens)** | **`71.1x`** | **`44.96x`** | **`56.29x`** | **`50.62x`** |
| **Target File Recall (`Arm A` Top-3 vs. `Arm B`)** | `100%` (bounded) | `62.5%` vs. **`85.4%`** | `42.7%` vs. **`85.4%`** | `52.6%` vs. **`85.4%`** |
| **Cross-Package Blast-Radius Recall (`Arm A` vs. `Arm B`)** | — | `70.8%` vs. **`100.0%`** | `50.0%` vs. **`100.0%`** | `60.4%` vs. **`100.0%`** |
| **Mean Eidos SQLite Query Latency** | `111.7 ms` (CLI) | **`2.42 ms`** (SQLite) | **`3.63 ms`** (SQLite) | **`3.02 ms`** (SQLite) |

> **Key Insight — Discovery compression scales with repository size:** As the codebase more than doubled from `rich` (`422k` tokens) to `pytest` (`986k` tokens), `Arm A`'s `grep` noise more than doubled (`39.4k` -> `91.6k` tokens) and its top-3 file recall dropped from `62.5%` to `42.7%`. Meanwhile, `Arm B`'s Eidos query payload stayed virtually constant at **`~1,318` tokens** in **`3.02 ms`**, lifting `Grep_Fanout_Ratio` from **`44.96x` to `56.29x`** and maintaining **`100.0%` recall** on cross-package blast radius.

And what about pre-training memorization?
- **Track H (Historical post-`C_0` PRs)**: `50.76x` fanout ratio, `96.9%` token reduction, `89.6%` recall.
- **Track N (Novel `C_0` tasks)**: `50.48x` fanout ratio, `96.5%` token reduction, `81.2%` recall.

The retrieval compression is virtually identical (`50.76x` vs. `50.48x`), confirming that the gain comes from **structural AST/spec indexing**, not LLM memorization.

---

## Finding 2: `100%` (`22/22`) Composite Pass Rate vs. Silent Architectural & Contract Failures in `Arm A`

Across all **22 distinct head-to-head task evaluations** (`6` on Eidos + `16` across two 8-task runs on `rich` and `pytest`, totaling `44` live subagent trajectories), **both arms passed unit tests (`100%`)**, yet their **composite engineering quality (`Pass@1_Composite`) diverged sharply**:

| Benchmark Cohort | `Arm A` (`AGENTS.md`) Unit Tests | `Arm A` `Pass@1_Composite` | `Arm B` (Eidos) Unit Tests | `Arm B` `Pass@1_Composite` | Primary `Arm A` Failure Mode |
| :--- | :---: | :---: | :---: | :---: | :--- |
| **Phase I: `EXP-2026-010` (`Eidos`, `6` tasks)** | `100%` (`6/6`) | **`66.7%` (`4/6`)** | `100%` (`6/6`) | **`100.0%` (`6/6`)** | Broke `cli_command_tree.json` contract (`T2_1`); unspec'd public surface (`T4_1`) |
| **Phase II Run 1: `EXP-2026-011` (`rich` + `pytest`, `8` tasks)** | `100%` (`8/8`) | **`87.5%` (`7/8`)** | `100%` (`8/8`) | **`100.0%` (`8/8`)** | Violated `DEC-PYTEST-DEPRECATED-INI-OPTIONS` on Issue `#15290` (`T7`) |
| **Phase II Run 2: `EXP-2026-011` (`rich` + `pytest`, `8` tasks, `v0.21.1`)** | `100%` (`8/8`) | **`87.5%` (`7/8`)** | `100%` (`8/8`) | **`100.0%` (`8/8`)** | Violated `DEC-PYTEST-DEPRECATED-INI-OPTIONS` on Issue `#15290` (`T7`) again |
| **Total Across All Runs (`22` task pairs / `44` agents)** | **`100%` (`22/22`)** | **`81.8%` (`18/22`)** | **`100%` (`22/22`)** | **`100.0%` (`22/22`)** | **`18.2%` silent architectural/contract failures despite green unit tests** |

### Anatomy of a Silent Architectural Failure: `pytest` Issue `#15290` (`T7`)
To see why SWE-bench-style unit test grading isn't enough, look at what happened in **`T7_PYTEST_ISSUE_15290`** across **both** Run 1 and Run 2.

The agent was given only the raw user bug report from `pytest-dev/pytest#15290`:
> *"Registering an ini option as deprecated allows setting the version in which it moves to an error or is removed... As far as I can see, `deprecated` is not taken into account in `Config.getini` / `_getini`..."*

In `pytest`, there is an architectural convention (`DEC-PYTEST-DEPRECATED-INI-OPTIONS` in `cmp-pytest-config.adoc`): **all deprecation warning templates using `UnformattedWarning(PytestRemovedIn10Warning, ...)` must be centralized in `src/_pytest/deprecated.py`** and imported into `src/_pytest/config/__init__.py`.

- **What `Arm A` (`AGENTS.md`) did in BOTH runs**: It grepped for `addini`, opened `src/_pytest/config/__init__.py`, and hardcoded `PytestRemovedIn10Warning` inline inside `_getini()`. Its new unit test passed (`Pass@1_Test = 100%`), so `Arm A` declared victory—while violating `pytest`'s deprecation architecture (`Pass@1_Composite = 0%`).
- **What `Arm B` (Eidos) did in BOTH runs**: It ran `eidos context -f src/_pytest/config/__init__.py --json`, immediately saw `DEC-PYTEST-DEPRECATED-INI-OPTIONS` and `CTR-PYTEST-CONFIG-API`, defined `DEPRECATED_INI_OPTION = UnformattedWarning(...)` in `src/_pytest/deprecated.py`, wired it into `src/_pytest/config/__init__.py`, and bound the invariant test in `testing/deprecated_test.py` (`Pass@1_Composite = 100%`).

### Autonomous Self-Healing via `eidos drift` (`33.3%` Rescue Rate in Phase I)
In Phase I (`EXP-2026-010`), we also observed how the `eidos drift` gate rescues agents mid-flight:
- On **`T2_1`** (adding a `--limit` CLI flag), `Arm A` updated the Typer CLI and unit tests, ran `pytest tests/test_cli.py` (which passed), and stopped—leaving the golden CLI contract `tests/contracts/cli_command_tree.json` broken. `Arm B` made the exact same mistake initially, but when it ran `eidos drift`, the contract check flagged the mismatch and `Arm B` autonomously updated the contract before finishing.
- On **`T3_1`**, `Arm A` trusted its handwritten `AGENTS.md`, which referenced `src/eidos/Validator.py`—a file that had been split into `src/eidos/validation/` in an earlier refactor—causing a `file does not exist` tool error on Turn 1. `Arm B`'s `eidos context` resolved the live owning component on the first call.

---

## Finding 3: Where Eidos Beats `Arm A` on Speed & Tokens Today

A natural question is: *Does running Eidos commands add overhead compared to just editing the file?*

The answer depends on whether the task is a **1-file localized bug fix** or a **multi-file refactor / zero-hint issue**.

### 1. Multi-File Blast-Radius Refactors (`T2` + `T8`: 4-File `CallInfo` / `_pytest.timing` Migration)
When a change spans `4` files across package boundaries (`src/_pytest/runner.py`, `src/_pytest/timing.py`, `testing/test_runner.py`, `testing/test_reports.py`), `Arm A` has to run iterative `grep` searches to discover every caller and test site. `Arm B` resolves the entire call graph in one `eidos index blast-radius` / `find-symbol` query.

On the multi-file `pytest` tasks (`T2` + `T8`) with Eidos `v0.21.1` (out-of-the-box, zero prompt coaching):

| Metric (`T2` + `T8` Multi-File Mean) | `Arm A` (`AGENTS.md`) | `Arm B` (Eidos `v0.21.1`) | Delta (`Arm B` vs. `Arm A`) |
| :--- | :---: | :---: | :---: |
| **Planner Steps** | `29.5` | **`23.0`** | **`-22.0%` (`-6.5` steps)** |
| **Total Tool Calls** | `45.0` | **`40.5`** | **`-10.0%` (`-4.5` calls)** |
| **Pre-Edit Discovery LLM Input Tokens** | `103,357` | **`87,074`** | **`-15.8%` (`-16,283` tok/task)** |
| **Total LLM Input Tokens** | `125,946` | **`106,238`** | **`-15.6%` (`-19,709` tok/task)** |
| **Wall-Clock Duration** | `472.5s` | **`342.0s`** | **`-27.6%` (`-130.5s` faster)** |
| **Composite Pass Rate (`Pass@1_Composite`)** | `100%` | **`100%`** | Tied |

> **Single-Task Amortization (`N_break-even = 1`):** Extracting the 12 brownfield specs and building the SQLite index for `pytest` is a one-time setup. On the very first multi-file task (`T2`), `Arm B` saved **25,082 LLM input tokens** (`92,418` vs. `117,500`, **`-21.3%`**) and **231 seconds** of wall-clock time (`319s` vs. `550s`, **`-42.0%`**), paying back its setup cost immediately.

### 2. Zero-Hint GitHub Bug Reports (`T7` + `T8`: Issues `#15290` & `#15201`)
When given only a user's bug report and stack trace (zero file or symbol hints in the prompt):
- `Arm B` cut **pre-edit tool output tokens by `-26.6%`** (`34,968` vs. `47,664`) and **net tool output tokens by `-28.3%`** (`-14,398` tokens/task).
- Even more importantly, `Arm B` achieved **`100%` (`4/4`) `Pass@1_Composite`** across both runs, compared to **`50%` (`2/4`)** for `Arm A`.

---

## Finding 4: Dogfooding the Benchmark—How We Cut Eidos's Own "Co-Evolution Tax" by `22%`

One of the most valuable parts of running rigorous A/B benchmarks is discovering where **your own tool** slows agents down.

In our initial brownfield run (`Run 1` on `Eidos v0.21.0`), `Arm B` achieved `100%` `Pass@1_Composite`, but on 1-file tasks (`T1`–`T6`) it averaged `24.17` planner steps vs. `18.17` for `Arm A`. Inspecting the subagent transcripts revealed four self-inflicted inefficiencies—what we called the **Co-Evolution Tax**:

1. **Redundant `.adoc` Reading After `eidos context`**: Agents ran `eidos context -f <file> --json` (which already returns the owning component, `INV-*`, `DEC-*`, and `CTR-*`), and then *still* called `read_file` on 2–3 `.adoc` spec files "just in case."
2. **Whole-File Reads After `find-symbol`**: Agents got exact `line_start`..`line_end` spans from `eidos index find-symbol --json`, and then read the entire 1,200-line Python file from line 1 anyway.
3. **Unnecessary `.adoc` Edits on Pure Bug Fixes**: Agents edited `.adoc` files even on 3-line bug fixes where no contract, decision, or invariant changed.
4. **Fragmented Post-Edit Verification**: Agents ran `eidos validate`, `eidos index sync`, and `eidos drift` as separate sequential CLI calls instead of a single gate, and tripped over `pytest`'s root `testing/` directory not being recognized as a test root.

### What We Changed in Eidos `v0.21.1`
Instead of adding hacky benchmark prompt instructions, we fixed the product itself (`v0.21.0` -> `v0.21.1`):
- **Single-Command Completion Gate**: `eidos drift --uncommitted --json` now runs validation, index freshness, and drift checks in one unified pass.
- **Line-Range & Context Guidance in the Default Skill**: Updated the shipped `eidos` skill (`eidos plugin install project`) to instruct agents to trust `eidos context --json` directly, pass `location.file` and `line_start`..`line_end` from `find-symbol` directly to `read_file`, and skip `.adoc` edits when existing `INV-*`/`CTR-*` already cover a bug fix.
- **Native `testing/` Test Root Support**: Added `"testing"` to `_ROOT_TEST_DIR_NAMES` so repositories using `testing/` (like `pytest`) classify test files accurately without false-positive `unmapped_file` warnings.

### The Re-Run Result (`Run 1` -> `Run 2`, Out-of-the-Box `v0.21.1`)
We wiped the worktrees, installed Eidos `v0.21.1` out-of-the-box (`eidos plugin install project`) with **zero custom prompt coaching**, and re-ran all 16 trajectories (`T1`–`T8`, `Arm A` vs. `Arm B`):

| Metric (`Arm B` Cohort 1 `T1`–`T6` Mean) | Run 1 (`v0.21.0`) | Run 2 (`v0.21.1` Out-of-the-Box) | Improvement |
| :--- | :---: | :---: | :---: |
| **`Arm B` Planner Steps** | `24.17` | **`18.83`** | **`-22.1%` (`-5.34` steps)** |
| **`Arm B` Total LLM Input Tokens** | `98,905` | **`86,798`** | **`-12.2%` (`-12,107` tok/task; lower on `6/6` tasks)** |
| **`Arm B` Spec `.adoc` Edits / Task** | `1.33` | **`0.50`** (`0` on all 4 body-only tasks) | **`-62.5%`** |
| **`Arm B` Gate Verification Calls / Task** | `3.17` | **`2.17`** (`1` call on `T4`–`T6`) | **`-31.6%`** |
| **`Arm B` Mean Wall-Clock Duration (`T1`–`T6`)** | `322.2s` | **`272.0s`** | **`-15.6%` (`-50.2s` faster)** |
| **Overall 8-Task Wall-Clock (`Arm B` vs. `Arm A`)** | `357.1s` vs. `330.2s` | **`328.0s` vs. `330.2s`** | **`Arm B` is now `-0.7%` faster overall than `Arm A`** |
| **`Arm B` `Pass@1_Composite` (`T1`–`T8`)** | `100%` (`8/8`) | **`100%` (`8/8`)** | **Maintained `100%` composite accuracy** |

By eliminating redundant `.adoc` reads/edits and collapsing verification into a single `eidos drift --uncommitted --json` call, `Arm B` dropped its token consumption on **all 6 out of 6** Cohort 1 tasks, closed the wall-clock gap completely across the full 8-task suite (`328.0s` vs. `330.2s`), and maintained **`100%` (`16/16`) composite pass rate** across both runs.

---

## Key Takeaways for Engineering Teams

1. **Unit tests are necessary, but not sufficient, for grading coding agents.** Across 22 head-to-head task evaluations, our baseline agent (`Arm A` with a handwritten `AGENTS.md`) passed `100%` of unit tests (`22/22`) while silently failing **18.2% (`4/22`)** of composite engineering checks—breaking CLI contracts, leaving public APIs ungoverned, or violating repository deprecation conventions (`DEC-PYTEST-DEPRECATED-INI-OPTIONS`).
2. **Static `AGENTS.md` files rot; Living Specs fail closed.** Handwritten markdown instructions inevitably drift when files are split or renamed, sending agents on wild goose chases on Turn 1. Because `eidos drift` binds specs to AST symbols, file mappings (`files:`), and executable tests (`test_binding:`), stale architectural metadata fails the build immediately.
3. **AST + Call-Graph indexing beats `grep` by `50.6x` on large brownfield repos—and scales with repo size.** On `1.41M` tokens of `rich` and `pytest`, `eidos context` + `eidos index find-symbol` reduced discovery payloads by **`96.7%`** (`1,318` tokens vs. `39,696`–`65,478` tokens) in **`3.02 ms`** while boosting cross-package blast-radius recall from **`60.4%` to `100.0%`**.
4. **Multi-file refactors and zero-hint issues are where structured context shines brightest.** On 4-file `pytest` refactors (`T2` + `T8`), out-of-the-box Eidos `v0.21.1` beat `Arm A` across every single dimension: **`-22.0%` fewer planner steps**, **`-15.6%` fewer LLM input tokens** (`-19,709` tokens/task), and **`-27.6%` faster wall-clock execution**.

---

*All benchmark specifications, task prompts, grading scripts, and normalized telemetry are documented in our repository under `eidos/explorations/exp-2026-010.adoc` and `eidos/explorations/exp-2026-011.adoc`.*
