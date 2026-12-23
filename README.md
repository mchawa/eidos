# Eidos

[![CI](https://github.com/mchawa/eidos/actions/workflows/ci.yml/badge.svg)](https://github.com/mchawa/eidos/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/eidos-ai.svg)](https://pypi.org/project/eidos-ai/)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue.svg)](https://pypi.org/project/eidos-ai/)
[![Documentation](https://img.shields.io/badge/docs-zensical-blue.svg)](https://mchawa.github.io/eidos/)
[![Living Portal](https://img.shields.io/badge/portal-c4--explorer-green.svg)](https://mchawa.github.io/eidos/portal/)
[![skills.sh](https://skills.sh/b/mchawa/eidos)](https://skills.sh/mchawa/eidos)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

Eidos keeps living architecture specs, tests, and AI coding agents in sync inside Git. It builds a local SQLite + AST knowledge graph over your codebase and specs, serves compact architectural context to coding agents on demand, and catches spec-to-code drift locally and in CI with zero API keys or runtime LLM calls.

This repository uses Eidos to govern itself. Browse the live [Interactive C4 Portal](https://mchawa.github.io/eidos/portal/) or read the [documentation](https://mchawa.github.io/eidos/).

## Why teams use Eidos

Static agent files like `CLAUDE.md` grow stale and bloated as a codebase expands, ADR folders fall behind the code, and coding agents break contracts or unwritten invariants they never saw.

Eidos replaces scattered docs and oversized prompt files with machine-checked specs in `eidos/`:

```text
                ┌─────────────────────────────────────┐
                │    Living Specifications (eidos/)   │
                │  DOM/CAP/INV │ C4/CTR │ DLT │ MEM   │
                └──────────────────┬──────────────────┘
                                   │
                ┌──────────────────┴──────────────────┐
                ▼ (SQLite + AST Graph)                ▼ (eidos portal)
      ┌───────────────────┐                 ┌───────────────────┐
      │  AI Coding Agents │                 │  Human Engineers  │
      │  (eidos context   │                 │   (C4 Explorer    │
      │   & Agent Skill)  │                 │  & Blast Radius)  │
      └─────────┬─────────┘                 └─────────┬─────────┘
                │                                     │
                └──────────────────┬──────────────────┘
                                   ▼
                ┌─────────────────────────────────────┐
                │   Codebase & Polyglot Test Suite    │
                │      Verified by: eidos drift       │
                └─────────────────────────────────────┘
```

### Living specs and declarative SpecDeltas

Product domains (`DOM-*`), capabilities (`CAP-*`), C4 containers and components (`CNT-*`, `CMP-*`), contracts (`CTR-*`), design systems (`DS-*`, `UIC-*`, `SCR-*`, `FLOW-*`), and inline architectural decisions (`DEC-*`) live in Git as strict portable Markdown (`.md`) files with YAML frontmatter validated against 17 JSON Schemas and a deterministic dialect linter. Multi-component changes move through declarative SpecDeltas (`DLT-*`) that `eidos delta verify` and `eidos delta audit` check against the live spec graph.

### Drift detection, contract parity, and test-bound invariants

Invariants (`INV-*`) bind directly to automated test functions (`path::test_func`). `eidos drift` combines AST structural diffing, architecture boundary and public-surface checks, contract parity (OpenAPI, REST, GraphQL, Protobuf, AsyncAPI, tRPC, MCP, JSON-RPC, CLI, SQL DDL, Avro, WSDL, and WebSocket), and invariant test verification into one deterministic check for local pre-commit workflows and CI.

### Git-native team memory

Shared repository gotchas, debugging rules, and environment notes live under `eidos/memory/` (`MEM-*`). Relevant memories appear automatically in `eidos context` slices with Git-verified freshness (`fresh`, `stale`, or `expired`), non-blocking overlap audits (`eidos memory audit`), and promotion into formal `DEC-*`, `INV-*`, or `POL-*` specs (`eidos memory promote`).

### Air-gapped C4 portal and monorepo support

`eidos portal serve` and `eidos portal build` turn `eidos/` into a single-file static web app for browsing C4 diagrams, component specs, contracts, blast radius, SpecDelta boards, and team memory freshness. Monorepos with multiple `eidos/` sub-projects are supported natively via `-p <subproject>/eidos` and automatic root `AGENTS.md` routing.

## Quickstart

### 1. Install the CLI

```bash
# Recommended: install globally with uv
uv tool install eidos-ai

# Or install with pipx
pipx install eidos-ai

# Or run without installing
uvx --from eidos-ai eidos --help
```

### 2. Install the Eidos Agent Skills

The 5 Eidos skills (`eidos`, `eidos-spec`, `eidos-plan`, `eidos-ops`, `eidos-memory`) work with any `agentskills.io`-compatible coding agent (Antigravity, Claude Code, Cursor, Codex, GitHub Copilot, Windsurf, Cline, Roo Code, OpenCode, Gemini CLI, and others):

```bash
npx skills add mchawa/eidos --all      # Node.js
uvx npx-skills add mchawa/eidos --all  # Python (no Node.js required)
```

### 3. Initialize and verify your repository

```bash
# Scaffold eidos/ and write the managed root AGENTS.md block
eidos init

# Build the local SQLite + AST knowledge graph
eidos index sync

# Check CLI health, specs, index, AGENTS.md, and skill/CLI version alignment
eidos doctor
```

If `CLAUDE.md` exists in your repository root, `eidos init` also ensures it imports `@AGENTS.md`. Pass `--no-agents-md` to skip root onboarding file updates.

## Local code and spec index

Eidos maintains an incremental local SQLite knowledge graph at `eidos/.cache/index.db` powered by SQLite FTS5 BM25, recursive CTE graph traversal, Git co-change mining, and `ast-grep` parsing across 17 languages (Python, TypeScript, TSX, JavaScript, JSX, Go, Rust, Java, Kotlin, C, C++, C#, Ruby, PHP, Swift, Vue, and Svelte).

Every sync indexes specs, `x-eidos-ref` links, source files, AST symbols, imports, call and inheritance references, HTTP route-to-caller edges, and test bindings locally in milliseconds with zero external API calls.

```bash
# Sync and inspect the local SQLite + AST index
eidos index sync
eidos index status

# Generate a token-budgeted structural repo map for agents
eidos index repo-map --max-tokens 1500

# Search specs, symbols, call sites, and transitive blast radius
eidos index search "rate limiting"
eidos index find-symbol "TokenService" --json
eidos index find-references "verify_token" --json
eidos index blast-radius "CMP-AUTH"

# Select deterministic tests affected by your current Git diff
eidos index affected-tests --uncommitted

# Inspect governance health and benchmark retrieval accuracy against Git history
eidos index health
eidos index eval
```

`eidos context` reads directly from this index to assemble compact `anchor`, `guardrails`, or `deep` context slices for any file, component, task, or Git diff, enriched with Git co-change hints and fresh team memories.

### Optional local semantic search (Hybrid RRF)

By default, Eidos runs with zero model weights using SQLite FTS5 BM25, architectural synonym expansion, and recursive CTE graph traversal (`< 4ms`). To fuse lexical BM25 with local dense embeddings (`microsoft/harrier-oss-v1-0.6b` ONNX, 100% offline):

> **Python version note:** `onnxruntime` currently publishes prebuilt wheels for Python 3.11 to 3.14 (`python_version < '3.15'`). If your default interpreter is Python 3.15, pass `--python 3.14` when installing the `[semantic]` extra. On Python 3.15, Eidos falls back to lexical FTS5 BM25 retrieval automatically.

```bash
# 1. Install the optional ONNX Runtime + Tokenizers + NumPy extra
uv tool install --python 3.14 "eidos-ai[semantic]"   # or: uv sync --python 3.14 --extra semantic

# 2. Download Harrier ONNX weights into eidos/.cache/models/harrier-oss-v1-0.6b/
eidos index semantic setup                           # --model quantized (default INT8, 706 MB) | fp16 | fp32

# 3. Sync embeddings and inspect semantic status
eidos index sync
eidos index semantic status
```

Once provisioned, `eidos context -t "<task>"`, `eidos index search "<query>"`, `eidos index eval`, and `eidos drift` fuse FTS5 BM25 and Harrier cosine similarity automatically. Pass `--no-semantic` to force lexical retrieval.

## Day-to-day workflow

### Before editing code

Pull owning components, contracts, invariants, decisions, and anchored team memories before touching a file:

```bash
eidos context -f src/auth/tokens.py
eidos context -t "authentication and token refresh"
```

### Planning architectural changes and team memory

```bash
# Inspect v1 frontmatter schema constraints and templates for any spec type
eidos spec schema capability

# Propose, verify, and reconcile a cross-component SpecDelta
eidos delta create --title "Add rate-limit middleware"
eidos delta verify DLT-2026-001
eidos delta apply DLT-2026-001

# Capture a non-obvious repo gotcha and check memory health
eidos memory add --title "Use isolated test database" --category feedback --summary "Point integration tests at the ephemeral test container, never shared staging." --file "tests/**"
eidos memory audit
```

### Before committing and in CI

```bash
# Validate all living specs against v1 schemas and cross-references
eidos validate eidos

# Check for spec-to-code drift, contract parity, and invariant test bindings
eidos drift --uncommitted

# Launch the interactive C4 architecture, SpecDelta, and Team Memory portal
eidos portal serve --path eidos --port 8080
```

## Dev Container feature

Use the official OCI Dev Container Feature (`ghcr.io/mchawa/eidos/eidos:1`) in `.devcontainer/devcontainer.json` for VS Code Dev Containers and GitHub Codespaces:

```json
{
  "features": {
    "ghcr.io/mchawa/eidos/eidos:1": {
      "version": "latest",
      "semantic": true,
      "pythonVersion": "3.14"
    }
  }
}
```

## How Eidos compares

| Area | Typical coding setup | With Eidos |
| :--- | :--- | :--- |
| **Agent context** | Large static `CLAUDE.md` / `AGENTS.md` files loaded wholesale | Compact root `AGENTS.md` plus on-demand `eidos context` slices scoped to the files or task |
| **Code & spec indexing** | Repeated raw grep passes per agent turn | Persistent local SQLite + FTS5 + 17-language AST graph with blast radius, references, and optional ONNX Hybrid RRF |
| **Architecture docs** | Wikis and separate ADR folders that drift after merges | Versioned YAML + strict Markdown specs in Git with inline `DEC-*` decisions and `eidos validate` |
| **Change governance** | Informal PR descriptions or narrative RFCs | Declarative `SpecDelta` mutations verified against specs and audited for dangling references |
| **Shared agent memory** | Local per-developer notes outside version control | Git-tracked `MEM-*` notes with Git-verified freshness, surfaced in `eidos context` and promotable to specs |
| **Agent lock-in** | Tied to a single editor or LLM provider | Works with any `agentskills.io` agent via CLI and `npx skills` / `uvx npx-skills` |
| **Runtime model** | Cloud services or API keys required | 100% local deterministic engine (SQLite + `ast-grep` + JSON Schema) |

## Documentation and license

* [User documentation](https://mchawa.github.io/eidos/)
* [Interactive Living Architecture Portal](https://mchawa.github.io/eidos/portal/)
* [Agent Skill guide](https://mchawa.github.io/eidos/guides/agent-plugin/)
* [CLI reference](https://mchawa.github.io/eidos/guides/cli/)
* [PyPI package](https://pypi.org/project/eidos-ai/)

<details>
<summary>Explore Eidos's own living specifications in <code>eidos/</code></summary>

* **System definition**: [`eidos/system.md`](eidos/system.md)
* **Product domains**:
  * [`Spec Engine Domain`](eidos/domains/spec-engine/domain.md)
  * [`Agent Intelligence Domain`](eidos/domains/agent-intelligence/domain.md)
  * [`VCS Lifecycle Domain`](eidos/domains/vcs-lifecycle/domain.md)
  * [`Experience Portal Domain`](eidos/domains/experience-portal/domain.md)
* **Policies**:
  * [`POL-GIT-SOURCE-OF-TRUTH`](eidos/policies/git-source-of-truth.md)
  * [`POL-INVARIANT-TEST-ENFORCEMENT`](eidos/policies/invariant-test-enforcement.md)
  * [`POL-CONTINUOUS-DOCUMENTATION-SYNC`](eidos/policies/continuous-documentation-sync.md)
  * [`POL-ZERO-AI-CALL-DEPENDENCY`](eidos/policies/zero-ai-call-dependency.md)
  * [`POL-STATEMENT-TEST-COVERAGE`](eidos/policies/statement-test-coverage.md)
* **Architecture & changes**:
  * [`System Architecture`](eidos/architecture/system-architecture.md)
  * [`Containers`](eidos/architecture/containers/) | [`Components`](eidos/architecture/components/) | [`Contracts`](eidos/architecture/contracts/)
  * [`Design`](eidos/design/) | [`Explorations`](eidos/explorations/) | [`SpecDeltas`](eidos/deltas/) | [`Team Memory`](eidos/memory/)

</details>

Licensed under the [MIT License](LICENSE).
