# AI Agent Integration

Eidos is **agent-agnostic** and **model-agnostic**. It provides a cohesive **5-skill Agent Skills catalog** (`skills/eidos/`, `skills/eidos-spec/`, `skills/eidos-plan/`, `skills/eidos-ops/`, and `skills/eidos-memory/`, with `skills/eidos/references/setup.md` for one-off setup) conforming to **[agentskills.io](https://agentskills.io)** and distributed via **`npx skills add mchawa/eidos`** or **`uvx npx-skills add mchawa/eidos`** (supporting Google Antigravity, Claude Code, Cursor, GitHub Copilot, OpenAI Codex, Windsurf, Roo Code, Cline, Kilo Code, OpenCode, Gemini CLI, and every other `skills.sh` coding harness) alongside a canonical root `AGENTS.md` managed block projected by `eidos init`—so agents can understand, query, and mutate your living specifications safely.

```
                    ┌─────────────────────────────────────────┐
                    │          AI Coding Assistant            │
                    │ (Google Antigravity, Claude, Cursor, …) │
                    └────────────────────┬────────────────────┘
                                         │
                    Direct CLI / Skills  │   Rules & Guidelines
                    (eidos validate, …)  │   (root AGENTS.md block)
                                         ▼
                    ┌─────────────────────────────────────────┐
                    │           Eidos Agent Skills            │
                    │           (agentskills.io)              │
                    └────────────────────┬────────────────────┘
                                         │
                    Inspect Architecture │   Scaffold & Apply
                    & Invariants         │   SpecDeltas (DLT-*)
                                         ▼
                    ┌─────────────────────────────────────────┐
                    │          Living Specifications          │
                    │      (eidos/*.md in Git repo)         │
                    └─────────────────────────────────────────┘
```

---

## The CLI-First Architecture for AI Agents

Modern AI coding agents (Claude Code, Cursor Composer, Google Antigravity, GitHub Copilot, OpenAI Codex, Cline, Kilo Code, OpenCode, Aider) operate inside terminal-capable sandboxes, subshells, and Docker containers. Eidos is built **CLI-first**:

* **Zero Daemon Flakiness**: No long-running background stdio server processes to crash, disconnect, deadlock, or require manual port management.
* **Universal Cloud & Sandbox Portability**: Works out-of-the-box in GitHub Codespaces, remote SSH sessions, CI/CD runners, and ephemeral cloud devboxes where local stdio daemon connections are unreliable.
* **Deterministic `--json` Contracts**: Every inspection, validation, and drift check command supports `--json` output, providing deterministic schemas that agents can parse programmatically without regex or LLM hallucination.
* **Token-Efficient Progressive Disclosure**: Through `eidos context`, agents extract targeted architectural slices (~140 to ~1,500 tokens) rather than dumping thousands of lines of documentation into the context window.
* **Strict Exit Code Semantics**: Commands return standard Unix exit codes (`0` for success/clean, `1` for validation errors or drift), enabling automated tool loops and pre-commit hooks to halt instantly on failure.

---

## Two-Step Setup

1. **Initialize Eidos specs and the root `AGENTS.md` managed block**:

```bash
eidos init --title "My System"
```

2. **Install the 5 Eidos Agent Skills via `npx skills` (Node) or `uvx npx-skills` (Python)** (includes `eidos/references/setup.md` for self-setup; pass `--all` to install all 5 without prompting, or `--skill` to select specific ones):

```bash
# Node.js
npx skills add mchawa/eidos --all

# Python (no Node required)
uvx npx-skills add mchawa/eidos --all
```

### Repository Update-Check Configuration (`eidos/eidos.yaml`)

Teams can control PyPI CLI update checks inside optional `eidos/eidos.yaml` (explicit CLI flags and `EIDOS_*` env vars always take precedence):

```yaml
version: 1
doctor:
  updates_check: true              # set false to disable network PyPI checks in `eidos doctor`
```

* Scaffold a commented starter config with `eidos config init`, and inspect effective settings with `eidos config show`.
* `eidos doctor` validates `eidos/eidos.yaml` under `checks.repo_config` (failing closed on invalid files) and checks installed `eidos/SKILL.md` for bidirectional CLI-to-skill version skew (`outdated`, `newer`, `cli_too_old`, `invalid`, `not_installed`, `up_to_date`).

### Version Control (`.gitignore`) Guidance

Commit the installed skills directory and root `skills-lock.json` alongside root `AGENTS.md` so every teammate and CI runner gets the exact pinned skills and truthful `eidos doctor` checks without extra setup. If your repository ignores agent dot-directories by default, un-ignore the skills explicitly:

```gitignore
# Track Eidos Agent Skills; ignore unrelated local tool state
.agents/*
!.agents/skills/

# For Claude Code teams using .claude/:
# .claude/*
# !.claude/skills/
```

### The Root `AGENTS.md` Block

`eidos init` writes one shared Eidos block into your repository's root `AGENTS.md`, the cross-tool instruction file supported assistants load. Eidos owns **only** the text between its markers; everything else in `AGENTS.md` stays yours:

```markdown
# Acme Billing Service
Run `pnpm test` before committing.          <- yours, never touched

<!-- eidos:begin agents-md sha256:3f9a1c0b7e2d · managed by `eidos init`; edits inside this block are overwritten -->
## Eidos Living Specifications
...short guardrails, key eidos commands, monorepo sub-project paths, and eidos skill pointer...
<!-- eidos:end agents-md -->

## Team notes                                 <- yours, never touched
```

* **Coexists with your content**: Eidos appends the block if it is missing and afterwards updates it in place, wherever you move it. Line endings and encoding are preserved.
* **Monorepo sub-project listing**: Running `eidos init packages/api` automatically updates the root `AGENTS.md` block with discovered sub-project `eidos/` paths.
* **Your edits are protected**: the `sha256:` stamp detects hand edits inside the block. Eidos leaves hand-edited blocks untouched unless you pass `eidos init --force`, and never overwrites malformed markers even with `--force`.
* **Opt out**: pass `--no-agents-md` to `eidos init`, or add `<!-- eidos:agents-md off -->` anywhere in `AGENTS.md` (or `<!-- eidos:claude-import off -->` in `CLAUDE.md`).
* **Conditional Claude Code bridge**: When `CLAUDE.md` or `.claude/` is present at the repository root, `eidos init` also projects a one-line `@AGENTS.md` import block into `CLAUDE.md` (skipped if `CLAUDE.md` already imports `@AGENTS.md` or is a symlink to `AGENTS.md`).
* **Symlinks are respected**: Eidos never writes through a symlinked `AGENTS.md` or `CLAUDE.md`; it reports a warning instead.

---

## Assistant Integration Guides

Select your AI coding assistant below for step-by-step setup instructions and configuration examples:

=== "Google Antigravity"

    Google Antigravity natively discovers Agent Skills adhering to **[agentskills.io](https://agentskills.io)** inside `.agents/skills/`.

    ### 1. Installation

    Run in your repository root:

    ```bash
    eidos init --title "My System"
    npx skills add mchawa/eidos --all          # Node.js
    uvx npx-skills add mchawa/eidos --all      # Python (no Node required)
    ```

    This creates the following structure inside your project:

    ```text
    skills-lock.json                  # vercel-labs/skills lockfile (preserves third-party skills)
    AGENTS.md                         # Canonical root Eidos managed block
    .agents/
    └── skills/
        ├── eidos/
        │   ├── SKILL.md              # Master orchestrator, context slicing & continuous drift detection
        │   └── references/
        │       └── setup.md          # Self-setup: CLI install, init, eidos.yaml, skills & doctor
        ├── eidos-spec/
        │   └── SKILL.md              # Product, Arc42/C4 architecture, design systems & invariants (NO ADRs)
        ├── eidos-plan/
        │   └── SKILL.md              # Technical spikes (EXP-*), SpecDeltas (DLT-*) & Staff Architect review
        ├── eidos-ops/
        │   └── SKILL.md              # Greenfield init, brownfield extraction & Living Web Portal
        └── eidos-memory/
            └── SKILL.md              # Git-native team operational memory (eidos/memory/mem-*.md)
    ```

    ### 2. How Antigravity Uses Eidos

    * **Master Engineering Skill (`eidos`)**: Antigravity indexes `.agents/skills/eidos/SKILL.md` to guide agent decision-making, strictly enforcing the 8 Constitutional Guardrails alongside `eidos context`, `eidos index`, `eidos memory`, and `eidos drift` (with `references/setup.md` for first-time CLI/repo setup).
    * **Specialized Companion Skills (`eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`)**: Antigravity natively discovers and triggers `eidos-spec` when authoring living specs, schemas (`eidos spec schema`), and invariants; `eidos-plan` for explorations, SpecDeltas, and 5-Dimension Staff reviews; `eidos-ops` for repository initialization, brownfield extraction, index ops, and Web Portal operations; and `eidos-memory` for shared team operational memories (`eidos memory`).
    * **Root `AGENTS.md`**: The shared Eidos block in the repository's root `AGENTS.md` is loaded as a project rule.

=== "Claude Code"

    Claude Code (Anthropic's agentic CLI) discovers project-scoped skills inside `.claude/skills/` and loads root `CLAUDE.md` as project memory.

    ```bash
    npx skills add mchawa/eidos -a claude-code          # Node.js
    uvx npx-skills add mchawa/eidos -a claude-code      # Python (no Node required)
    eidos init --title "My System"
    ```

    When `CLAUDE.md` or `.claude/` exists at the repository root, `eidos init` also projects a one-line import block into `CLAUDE.md` (skipped if your `CLAUDE.md` already imports `@AGENTS.md`):

    ```markdown
    <!-- CLAUDE.md (your own content above/below is preserved) -->
    <!-- eidos:begin claude-import sha256:336cc4fbf19b · managed by `eidos init`; edits inside this block are overwritten -->
    @AGENTS.md
    <!-- eidos:end claude-import -->
    ```

=== "Cursor, GitHub Copilot, OpenAI Codex & Other skills.sh Clients"

    All `skills.sh`-supported coding assistants (Cursor, GitHub Copilot, OpenAI Codex, Windsurf, Roo Code, Cline, Kilo Code, OpenCode, Gemini CLI, Goose, Continue, etc.) install the skill via `npx skills add mchawa/eidos` (Node) or `uvx npx-skills add mchawa/eidos` (Python without Node) and read project instructions from the root `AGENTS.md` projected by `eidos init`:

    ```bash
    eidos init --title "My System"
    npx skills add mchawa/eidos          # Node.js
    uvx npx-skills add mchawa/eidos      # Python (no Node required)
    ```

    Any terminal-capable AI coding assistant can also operate directly against Eidos living specifications by reading root `AGENTS.md` and running CLI commands:

    ```bash
    # Check specification validity
    eidos validate --json

    # Inspect spec-to-code drift
    eidos drift --uncommitted --json
    ```

---

## CLI Automation Commands for AI Agents

AI agents execute Eidos CLI commands directly from terminal / subshell tools. All core commands support machine-readable `--json` output:

| CLI Command | Flags / Options | Description |
| :--- | :--- | :--- |
| `eidos context` | `-f <file>`, `-c <id>`, `-t <task>`, `--tier <tier>`, `--json` | Slices a compact architectural context subgraph (`anchor`, `guardrails`, `deep`). |
| `eidos index repo-map` | `--max-tokens <n>`, `--json` | Generates an AST-compressed structural repository map (~98% token reduction). |
| `eidos index find-symbol` | `<query>`, `--limit <n>`, `--json` | Resolves classes, functions, and methods to exact file/line coordinates and owning specs. |
| `eidos index search` | `"<query>"`, `--limit <n>`, `--json` | Performs two-tier column-weighted BM25 full-text search across living spec titles, rules, and invariants. |
| `eidos index blast-radius` | `<symbol>`, `--depth 2`, `--json` | Computes transitive dependency and governance blast radius for a symbol or spec path. |
| `eidos index status` | `--json` | Reports index health, cache size, AST telemetry, entity/edge counts, and auto-sync freshness. |
| `eidos index sync` | `--force` | Incrementally synchronizes or force-rebuilds the architectural knowledge graph. |
| `eidos memory add` | `--title`, `--category`, `[--summary]`, `--guidance`, `--file`, `--from-diff`, `--json` | Creates a schema-validated Git-native team memory (`MEM-*`) under `eidos/memory/` with optional auto-derived summary and automatic `CMP-*`/`CNT-*` entity anchoring. |
| `eidos memory update` | `<id_or_path>`, `--guidance`, `--file`, `--replace-targets`, `--json` | Updates an active or draft team memory in place and re-stamps `verified_at`/`verified_commit`. |
| `eidos memory audit` | `--json` | Runs a non-blocking audit across freshness, duplicates, and formal spec overlaps. |
| `eidos drift` | `--uncommitted`, `--base <ref>`, `--json` | Inspects spec-to-code drift, boundary-aware spec anchoring, and polyglot `INV-*` test bindings. |
| `eidos validate` | `[PATH]`, `--json` | Validates all living specifications against their bundled v1 JSON Schemas, `x-eidos-ref` links, and bidirectional contract parity. |
| `eidos doctor` | `--path <path>`, `--json` | Runs workspace health diagnostics across optional `eidos/eidos.yaml` (`checks.repo_config`), CLI binary, root `AGENTS.md`, living specs, index, and bidirectional installed Agent Skill skew (`checks.agent_plugin`). |
| `eidos config init` | `--force`, `--path <path>`, `--json` | Scaffolds a commented, schema-validated starter `eidos/eidos.yaml` file. |
| `eidos config show` | `--path <path>`, `--json` | Inspects effective repository configuration (`eidos/eidos.yaml` + `EIDOS_*` env vars) with per-key source attribution. |
| `eidos config schema` | `--json` | Inspects all valid `eidos/eidos.yaml` v1 schema keys, defaults, and `EIDOS_*` env vars offline. |
| `eidos info` | | Returns current engine version, loaded v1 schemas, and supported platforms. |
| `eidos spec list` | `--type <type>`, `--status <status>`, `--include-archived`, `--json` | Lists living specifications across all 15 blueprint types. |
| `eidos spec show` | `<id_or_path>` | Displays frontmatter metadata and preview of a specification document. |
| `eidos spec schema` | `[type]`, `--json` | Inspects bundled v1 YAML frontmatter schemas, required/optional keys, nested sub-schemas, and valid templates. |
| `eidos spec create` | `<type> <id> --title <title> [--path <path>]` | Scaffolds a minimal draft blueprint across all 15 living specification types. |
| `eidos spec delete` | `<id_or_path> [--force]` | Safely deletes a living specification with cross-reference safety checks. |
| `eidos delta create` | `[id] --title <title> [--kind <feature\|enabler\|bug>] [--slug]` | Scaffolds a new collision-free SpecDelta mutation document (`DLT-*`) for Planned Mode. |
| `eidos delta list` | `--status <status>`, `--include-archived`, `--json` | Lists SpecDeltas in flat `eidos/deltas/` (and `archive/` when requested). |
| `eidos delta show` | `<id>`, `--json` | Displays any active or archived SpecDelta's frontmatter, composable `mutations`, and Markdown body. |
| `eidos delta status` | `[id] [new_status]`, `--json` | Displays SpecDelta status summary or transitions a delta's lifecycle status. |
| `eidos delta verify` | `<id>`, `--json` | Verifies that all declared mutations and closed-schema `expect:` post-conditions (including dot-paths) hold in the spec catalog. |
| `eidos delta audit` | `<id>`, `--strict`, `--json` | Audits removed/deprecated entities via `file_tokens_fts` for dangling references vs. approved tombstones. |
| `eidos delta apply` | `<id>`, `--verify/--no-verify`, `--json` | Verifies declared mutations by default (`--verify`), validates the SpecDelta, and reconciles it in-place (`status: applied`). |
| `eidos delta archive` | `--keep-recent <n>`, `--dry-run`, `--json` | Partitions and slims older terminal SpecDeltas and Explorations into `archive/` subdirectories. |
| `eidos delta changelog` | `--stdout`, `--output <file>` | Compiles Keep a Changelog release notes from Git tags and applied SpecDeltas. |
| `eidos init` | `[PATH]`, `--title <title>`, `--force` | Bootstraps a repository with the 12-directory Eidos specification skeleton (including `memory/`), `eidos/.gitignore`, and `eidos/system.md`. |

---

### Machine-Readable JSON Output Reference

When agents pass `--json`, Eidos outputs structured JSON payloads designed for programmatic consumption:

#### 1. Specification Validation (`eidos validate --json`)
```json
{
  "is_clean": true,
  "total_docs": 62,
  "valid_docs": 62,
  "schema_errors": {},
  "broken_references": []
}
```
* **Exit code**: `0` when all documents are valid (`is_clean: true`), `1` when any schema or cross-reference error is detected.

#### 2. Drift Detection (`eidos drift --uncommitted --json`)
```json
{
  "is_clean": true,
  "drift_detected": false,
  "workflow_mode": "planned",
  "code_files": ["src/eidos/cli/main.py"],
  "spec_files": ["eidos/architecture/containers/cli.md"],
  "delta_files": ["eidos/deltas/dlt-2026-016.md"],
  "test_files": ["tests/test_cli_json.py"],
  "touched_components": ["CNT-EIDOS-CLI"],
  "unmapped_code_files": [],
  "valid_specs": 62,
  "total_specs": 62,
  "validation_errors": [],
  "uncovered_invariants": [],
  "orphan_invariants": [],
  "remediation_suggestions": [],
  "trivially_covered_files": []
}
```
* **Exit code**: `0` when clean, `1` when unmanaged code changes, trivial comment-only spec edits, or broken test bindings exist.

#### 3. Context Slicing (`eidos context -f src/eidos/cli/main.py --json`)
```json
{
  "tier": "guardrails",
  "components": [
    {
      "id": "CNT-EIDOS-CLI",
      "title": "Eidos Command-Line Interface",
      "type": "tech/container",
      "source_path": "src/eidos/cli"
    }
  ],
  "contracts": [
    {
      "id": "CTR-EIDOS-CLI",
      "protocol": "cli_args",
      "container": "CNT-EIDOS-CLI"
    }
  ],
  "capabilities": [
    {
      "id": "CAP-AGENT-ADAPTER",
      "title": "Agent Adapter & Context Engine",
      "domain": "DOM-AGENT-INTELLIGENCE"
    }
  ],
  "invariants": [
    {
      "id": "INV-AGENT-GRAPH-INDEX-FRESHNESS",
      "rule": "Every CLI query lazily checks dirty status via SHA-256 and mtime hashing.",
      "has_test_coverage": true,
      "test_binding": "tests/test_graph_index.py::test_spike_b_incremental_dirty_check_and_lazy_sync"
    }
  ],
  "policies": [
    {
      "id": "POL-GIT-SOURCE-OF-TRUTH",
      "title": "Git Repository as the Single Source of Truth"
    }
  ]
}
```

---

## The 8 Constitutional Guardrails

Eidos embeds eight non-negotiable architectural guardrails in its master skill `skills/eidos/SKILL.md`. When working in an Eidos repository, every AI assistant is instructed to obey them:

### 1. Single Source of Truth
All product domains, capabilities, personas, C4 architecture containers/components, interface contracts, design systems, and policies live inside `eidos/` as structured Markdown (`.md`) files with YAML frontmatter.

### 2. Zero ADRs
Standalone Architecture Decision Records (`docs/adr/`, `eidos/adr/`, or `ADR-*.md`) are strictly prohibited. Current architectural state lives in `eidos/architecture/`, durable design rationale and rejected alternatives are recorded in-place under the `decisions:` (`DEC-*`) frontmatter block of the owning specification, and transitions are governed by **SpecDeltas** (`eidos/deltas/dlt-*.md`).

### 3. Dual Workflow Mode Selection
Every task operates in either **Direct Mode** (fast, in-place co-evolution of code, tests, and owning specs for localized edits) or **Planned Mode** (formal SpecDelta `DLT-*` lifecycle for cross-container or breaking changes). Agents classify the workflow mode *before* writing code.

### 4. Mandatory Invariant-Test Traceability
Every capability invariant (`INV-*`) must declare a concrete `test_binding` (`path/to/test_file::test_function` or `path/to/test_file::TestClass::test_method`), and the bound test function must explicitly reference the `INV-*` ID.

### 5. Right-Tool Discovery & Scaffolding
Eidos CLI commands are 100% deterministic local operations with zero external AI/LLM runtime calls. Agents use `eidos context` / `eidos index` (`--json`) for governance, AST symbol/caller resolution, spec search, and blast radius—using `rg` / `git grep` freely for literal strings, paths, CLI flags, configs, docs, Markdown prose, and uncommitted edits—scaffold via `eidos spec create` / `eidos delta create`, and inspect v1 schemas via `eidos spec schema <type> [--json]`.

### 6. Subagent Context Propagation
Pass relevant `eidos context --json` slices to architectural, SpecDelta authoring, or spec co-evolution subagents and instruct them to trust summaries for unchanged specs (reading `.md` files directly when editing specs or inspecting full `DEC-*`/`INV-*` text). Keep read-only code-bug auditors free of component design slices, but pass a brief **Operating Envelope & Non-Goals** card (deployment model, trust boundary, scale bounds, explicit non-goals from `eidos/system.md` / `DLT-*`); withhold prompt/conversational author rationale from SpecDelta and diff reviewers (not in-repo `DEC-*`/`intent.motivation`) so audits verify independently within project scope.

### 7. Zero Unreconciled Drift
No task may conclude with failing specification schemas (`eidos validate eidos`) or unmanaged code-to-spec drift (`eidos drift --uncommitted`).

### 8. Mandatory Adversarial Diff Review
Before applying a SpecDelta (`eidos delta apply`) or concluding a task, inspect `git diff` untruncated and run an adversarial review. On multi-file (`>=3`), contract/schema, or SpecDelta edits, prefer delegating this read-only audit (passing the project's **Operating Envelope & Non-Goals** card, without prompt/conversational author rationale; fall back to an explicit fresh self-review pass if subagents are unavailable) to a fresh-context subagent (`git diff`, `eidos drift --uncommitted --json`, plus `eidos context --uncommitted --json` / `dlt-*.md` / `eidos delta verify` / `eidos delta audit --strict` for spec or delta compliance; on large Planned Mode diffs, run two parallel auditors: a code-bug auditor without component design slices, and a compliance auditor with `dlt-*.md`, `eidos drift --uncommitted --json`, `eidos context --uncommitted --json`, `eidos delta verify`, and `eidos delta audit --strict`). Require a **concrete, reachable trigger path** within the operating envelope for every `[BLOCKER]` or `[WARNING]`—`0` findings (`APPROVED`) is a valid outcome on a clean diff (read-only reviewers may also emit an optional `Suggested Memory` note). Triage findings by severity in the author/builder context (fresh fixer only after 2–3 failed loops or context bloat): fix every `[BLOCKER]`; fix reachable `[WARNING]`s or dismiss out-of-scope ones with explicit spec/non-goal evidence (recording recurring false positives as `DEC-*` `rejected_alternatives` or `feedback`/`project` `MEM-*`); treat `[NIT]`s as optional. After fixes, re-run tests, `eidos drift --uncommitted --json`, and (Planned Mode) `eidos delta verify` / `eidos delta audit --strict` (on removals/deprecations), then re-review `BLOCKER` fixes fresh. In Planned Mode, run `eidos delta apply` followed by a final post-apply `eidos drift --uncommitted --json` before reporting `clean` and an explicit `Memory:` status line.

---

## Eidos Multi-Skill Catalog (`skills/`)

Installing `mchawa/eidos` via `npx skills add mchawa/eidos --all` or `uvx npx-skills add mchawa/eidos --all` deploys 5 cohesive `agentskills.io` skills so coding harnesses auto-trigger specialized workflows natively without relying on secondary reference reads:

* **`eidos` (`skills/eidos/SKILL.md` + `references/setup.md`)**: Master workflow orchestrator (Direct vs. Planned Mode), token-efficient architectural context slicing (`eidos context`), continuous spec-to-code drift detection (`eidos drift`), and on-demand `references/setup.md` for end-to-end CLI/workspace self-setup.
* **`eidos-spec` (`skills/eidos-spec/SKILL.md`)**: Unified authoring reference for Product domains (`DOM-*`), capabilities (`CAP-*`), personas (`PER-*`), Arc42/C4 architecture (`CNT-*`, standalone `CMP-*`, `CTR-*`, embedded `decisions:`), Multi-Design Systems (`DS-*`, W3C Design Tokens, `UIC-*`, `CLT-*`, `SCR-*`, `FLOW-*`), and system policies/invariants (`POL-*`, `INV-*` with polyglot `file::func` test bindings).
* **`eidos-plan` (`skills/eidos-plan/SKILL.md`)**: Technical feasibility spikes (`EXP-*`), the SpecDelta mutation lifecycle (`DLT-*`, `create`, `verify`, `audit`, `apply`, `changelog`), and 5-dimension Staff Systems Architect reviews.
* **`eidos-ops` (`skills/eidos-ops/SKILL.md`)**: Greenfield repository initialization (`eidos init`), systematic reverse-engineering of brownfield codebases into living specifications, index health/eval/semantic operations, and Living Web Portal operations (`eidos portal serve`, `eidos portal build`).
* **`eidos-memory` (`skills/eidos-memory/SKILL.md`)**: Shared Git-native team operational memory (`eidos/memory/mem-*.md`) — immediate mid-task capture with search-before-add, narrow path/entity anchoring, explicit `Memory:` disclosure, squash-merge/rebase-aware freshness verification, non-blocking audits, and promotion into formal `DEC-*`/`INV-*`/`POL-*` specs (`eidos memory`).

---

## Skill Skew Diagnostics (`eidos doctor`)

`eidos doctor` inspects installed skills (`eidos/SKILL.md` plus any installed sibling companion `eidos-*` skills) for bidirectional version skew, comparing `metadata.version` and optional `metadata.min_cli_version` against the CLI's expected decoupled skill version (`assets/onboarding/VERSION`, which only bumps when skill guidance changes):

```bash
eidos doctor
eidos doctor --json
```

* **`outdated`** (`installed < expected`, blocking in `eidos doctor`): run `npx skills update` / `uvx npx-skills update` (or `npx skills add mchawa/eidos` / `uvx npx-skills add mchawa/eidos`).
* **`cli_too_old`** (`cli < min_cli_version`, blocking in `eidos doctor`): run `uv tool upgrade eidos-ai`.
* **`newer`** (`installed > expected`, non-blocking warning): run `uv tool upgrade eidos-ai` when ready.
* **`invalid`** (malformed `metadata.version` or `metadata.min_cli_version`, blocking in `eidos doctor`): repair or reinstall the skill via `npx skills add mchawa/eidos` or `uvx npx-skills add mchawa/eidos`.
