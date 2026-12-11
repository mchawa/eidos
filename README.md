# Eidos: Git-Native AI Software Development Ecosystem

[![CI](https://github.com/mchawa/eidos/actions/workflows/ci.yml/badge.svg)](https://github.com/mchawa/eidos/actions/workflows/ci.yml)
[![PyPI](https://img.shields.io/pypi/v/eidos-ai.svg)](https://pypi.org/project/eidos-ai/)
[![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14%20%7C%203.15-blue.svg)](https://pypi.org/project/eidos-ai/)
[![Documentation](https://img.shields.io/badge/docs-zensical-blue.svg)](https://mchawa.github.io/eidos/)
[![Living Portal](https://img.shields.io/badge/portal-c4--explorer-green.svg)](https://mchawa.github.io/eidos/portal/)
[![skills.sh](https://skills.sh/b/mchawa/eidos)](https://skills.sh/mchawa/eidos)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

Eidos is an open, Git-native, agent-agnostic development framework designed to unify product definition, architectural invariants, and autonomous coding agents under executable living specifications.

This repository dogfoods the **Eidos Specification Standard** to define Eidos itself.

### Why Eidos?

When working with AI coding agents (Claude Code, Cursor, Antigravity, Copilot, Aider, Cline) on growing codebases, static instruction files like `CLAUDE.md` get large and hard to maintain, traditional ADRs go out of date, and architectural boundaries can silently drift.

Eidos takes an opinionated approach built on **Spec-Driven Development**, **Domain-Driven Design (DDD)**, **Arc42 & the C4 Model**, **TDD**, and a **Kanban SpecDelta lifecycle**—with **Git as the single source of truth** and **100% local execution (zero API keys or external LLM calls required)**:

* **Living Architecture in Git (DDD + Arc42/C4 + Kanban)**: Codifies bounded domains (`DOM-*`), capabilities (`CAP-*`), C4 architecture (`CNT-*`, `CMP-*`, `CTR-*`), and in-place design decisions (`DEC-*`) as AsciiDoc with YAML frontmatter, tracking architectural transitions via **SpecDeltas (`DLT-*`)** across a Kanban lifecycle.
* **Local SQLite + AST + Hybrid Semantic Knowledge Graph**: Indexes code symbols, spec hierarchies, and `x-eidos-ref` links locally (`eidos/.cache/index.db`)—combining SQLite FTS5 BM25 search, recursive graph traversal, and optional local ONNX semantic embeddings (Hybrid RRF) to serve token-budgeted context slices (`eidos context`), structural repo maps, and transitive blast-radius queries (`eidos index blast-radius`) offline with no API keys.
* **Git-Native Team Operational Memory (`MEM-*`)**: Captures shared repository gotchas, workflow conventions, and environment notes in Git (`eidos/memory/`, `type: agent/memory`) via `eidos memory`, automatically surfaces anchored memories in `eidos context` with Git-verified freshness (`fresh`/`stale`/`expired`), runs non-blocking duplicate and spec-overlap audits, and promotes durable rules into formal `DEC-*`/`INV-*`/`POL-*` specs.
* **Test-Bound Invariants (TDD + `eidos drift`)**: Binds capability and policy invariants (`INV-*`) directly to automated tests (`file::func`) across 17 languages (Python, TypeScript/TSX, JavaScript/JSX, Go, Rust, Java, Kotlin, C/C++, C#, Ruby, PHP, Swift, Vue, and Svelte), checking for spec-to-code drift locally and in CI.
* **Static C4 Architecture, Kanban & Team Memory Portal**: Generates a self-contained web viewer (`eidos portal serve`) to browse containers, components, contracts, blast radius, the SpecDelta Kanban board, and Team Memory freshness—[View Eidos's Portal](https://mchawa.github.io/eidos/portal/)

```text
                    ┌───────────────────────────────────┐
                    │   Living Specifications (eidos/)  │
                    │  CNT-* │ CMP-* │ CAP/INV │ MEM-*  │
                    └─────────────────┬─────────────────┘
                                      │
                      ┌───────────────┴───────────────┐
                      ▼ (SQLite + AST Graph)          ▼ (eidos portal)
            ┌───────────────────┐           ┌───────────────────┐
            │  AI Coding Agents │           │  Human Engineers  │
            │ (eidos context &  │           │   (C4 Explorer    │
            │   Agent Skills)   │           │  & Blast Radius)  │
            └─────────┬─────────┘           └─────────┬─────────┘
                      │                               │
                      └───────────────┬───────────────┘
                                      ▼
                    ┌───────────────────────────────────┐
                    │   Codebase & Polyglot Test Suite  │
                    │     Checked by: eidos drift       │
                    └───────────────────────────────────┘
```

---

## Quickstart

```bash
# Install globally as a standalone CLI tool with uv (recommended)
uv tool install eidos-ai

# Or install with optional local Harrier ONNX Hybrid RRF semantic search support (Python 3.11–3.14)
uv tool install --python 3.14 "eidos-ai[semantic]"

# Or install with pipx
pipx install eidos-ai

# Or run ephemerally without installing
uvx --from eidos-ai eidos --help

# Initialize Eidos in your repository
eidos init

# (Optional) Provision local Harrier-OSS-v1-0.6B ONNX model for Hybrid RRF semantic search
eidos index semantic setup

# Synchronize SQLite + FTS5 + AST knowledge graph (and semantic embeddings when provisioned)
eidos index sync

# Inspect structural repo map or find code symbols and their owning specs
eidos index repo-map --max-tokens 1500
eidos index find-symbol "ArchitecturalIndex" --json

# Extract a token-budgeted architectural context slice (with anchored team memories)
eidos context -t "authentication and drift detection"

# Record a shared team operational memory and audit freshness/overlaps
eidos memory add --title "Use isolated test database" --category feedback --summary "Point integration tests at the ephemeral test container, never shared staging." --file "tests/**"
eidos memory audit

# Inspect v1 YAML frontmatter schema constraints & templates for any spec type
eidos spec schema capability

# Validate living specifications
eidos validate eidos

# Verify zero drift between code, tests, and living specs
eidos drift

# Launch interactive C4 architecture & Team Memory portal
eidos portal serve --path eidos --port 8080

# Install the unified Eidos Agent Skill across supported coding harnesses (includes self-setup in references/setup.md)
npx skills add mchawa/eidos          # Node.js
uvx npx-skills add mchawa/eidos      # Python (no Node required)
```

### Dev Container Feature (VS Code Dev Containers & GitHub Codespaces)

Add the official Eidos Dev Container Feature (`ghcr.io/mchawa/eidos/eidos:1`) to `.devcontainer/devcontainer.json`:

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

### Optional Local Semantic Search (Hybrid RRF)

By default, Eidos runs with zero model weights using SQLite FTS5 BM25, architectural synonym expansion, and recursive CTE graph traversal (`< 4ms`). To enable **Hybrid Reciprocal Rank Fusion (RRF)** combining lexical BM25 with local dense embeddings (`microsoft/harrier-oss-v1-0.6b` ONNX, 100% offline):

> **Note (Python Version):** `onnxruntime` currently publishes prebuilt wheels only for **Python 3.11–3.14** (`python_version < '3.15'`). If your default interpreter is Python 3.15, pass `--python 3.14` when installing or syncing the `[semantic]` extra; on Python 3.15, Eidos automatically falls back to lexical FTS5 BM25 retrieval.

```bash
# 1. Install optional ONNX Runtime + Tokenizers + NumPy extra (Python 3.11–3.14)
uv tool install --python 3.14 "eidos-ai[semantic]"   # or: uv sync --python 3.14 --extra semantic

# 2. Download Harrier ONNX artifacts into eidos/.cache/models/harrier-oss-v1-0.6b/
eidos index semantic setup             # --model quantized (default INT8, 706 MB) | fp16 | fp32

# 3. Sync the index (automatically builds & refreshes spec_embeddings whenever Harrier is provisioned)
eidos index sync
eidos index semantic status
```

Once provisioned, `eidos context -t "<task>"`, `eidos index search "<query>"`, and `eidos drift` automatically fuse FTS5 BM25 and Harrier cosine similarity (or pass `--no-semantic` for pure lexical retrieval).

---

## Repository Architecture

```text
eidos/
├── pyproject.toml                 # Modern Python package definition (eidos-ai on PyPI)
├── zensical.toml                  # Zensical documentation site configuration
│
├── src/eidos/                     # [THE ENGINE / SOLUTION]
│   ├── cli/                       # CLI commands (`eidos validate`, `eidos drift`, `eidos context`, etc.)
│   ├── core/                      # Spec parser, validator, scaffolder, DeltaEngine & knowledge graph (`index/`)
│   ├── plugin/                    # Root `AGENTS.md` onboarding and bidirectional skill/CLI skew diagnostics
│   ├── portal/                    # Interactive Living Architecture server & static portal generator
│   └── vcs/                       # Git spec-to-code drift detection, AST symbol diffing & invariant verification
│
├── assets/                        # [BUNDLED SCHEMAS, TEMPLATES & PORTAL ASSETS]
│   ├── schemas/v1/                # 17 canonical JSON/YAML schemas + shared `common/defs.yaml`
│   ├── onboarding/                # Expected skill `VERSION` and canonical root `AGENTS.md` managed-block template
│   └── portal/                    # Pre-compiled air-gapped portal SPA (`bundle.html.gz`)
├── skills/eidos/                  # Canonical `agentskills.io` unified `eidos` skill (`npx skills` / `uvx npx-skills`)
│
├── eidos/                         # [THE LIVING SPECIFICATION / DOGFOODED CATALOG]
│   ├── system.adoc                # Root system descriptor (SYS-*)
│   ├── personas/                  # Human & AI actor roles (PER-*)
│   ├── policies/                  # Non-negotiable architectural policies (POL-*)
│   ├── domains/                   # Bounded contexts (DOM-*) & capabilities with test-bound invariants (CAP-*, INV-*)
│   ├── architecture/              # Arc42/C4 architecture (ARCH-*), containers (CNT-*), components (CMP-*), contracts (CTR-*)
│   ├── design/                    # Multi-Design Systems (DS-*), W3C tokens, UI components (UIC-*), clients (CLT-*), screens (SCR-*), flows (FLOW-*)
│   ├── memory/                    # Shared team operational memories (MEM-*) & archive/
│   ├── explorations/              # Hypothesis-driven technical spikes (EXP-*) & archive/
│   └── deltas/                    # Active and recent SpecDelta mutations (DLT-*) & archive/
│
├── docs/                          # User documentation site (Zensical)
└── tests/                         # Engine & invariant verification test suites
```

---

## Key Distinctions from Existing Tools

| Dimension | Traditional / Existing Tools | Eidos Approach |
| :--- | :--- | :--- |
| **Scope** | Coding loop only (Aider, Claude Code) or monolithic bot (Devin) | Full SDLC: Exploration → Product Baseline → SpecDelta → Code → CI |
| **Specifications** | Ephemeral Jira tickets, stale Confluence/Notion pages | Versioned YAML frontmatter + AsciiDoc living in Git |
| **Change Management** | Narrative RFC essays that rot in archive folders | Declarative `SpecDelta` mutations applied automatically upon merge |
| **Agent Memory** | Local per-developer notes that silently drift and stay siloed | Git-native team memories (`MEM-*`) with Git-verified freshness, surfaced in `eidos context` & promoted to specs |
| **Agent Support** | Vendor-locked to a single proprietary LLM | Agent-agnostic via `agentskills.io` CLI-first Agent Skills (`npx skills add mchawa/eidos` / `uvx npx-skills add mchawa/eidos`) + root `AGENTS.md` |
| **VCS Support** | Tied to a single SaaS platform or closed web UI | 100% Git-native local repository engine |

---

## Navigating the Specifications

* **Root System**: [`eidos/system.adoc`](eidos/system.adoc)
* **Product Domains**:
  * [`Spec Engine Domain`](eidos/domains/spec-engine/domain.adoc)
  * [`Agent Intelligence Domain`](eidos/domains/agent-intelligence/domain.adoc)
  * [`VCS Lifecycle Domain`](eidos/domains/vcs-lifecycle/domain.adoc)
  * [`Experience Portal Domain`](eidos/domains/experience-portal/domain.adoc)
* **Policies**:
  * [`POL-GIT-SOURCE-OF-TRUTH: Git Source of Truth`](eidos/policies/git-source-of-truth.adoc)
  * [`POL-INVARIANT-TEST-ENFORCEMENT: Invariant Test Enforcement`](eidos/policies/invariant-test-enforcement.adoc)
  * [`POL-CONTINUOUS-DOCUMENTATION-SYNC: Continuous Documentation Sync`](eidos/policies/continuous-documentation-sync.adoc)
  * [`POL-ZERO-AI-CALL-DEPENDENCY: Zero AI Call Dependency`](eidos/policies/zero-ai-call-dependency.adoc)
  * [`POL-STATEMENT-TEST-COVERAGE: Statement Test Coverage (>90%)`](eidos/policies/statement-test-coverage.adoc)
* **Technical Architecture**:
  * [`Global System Architecture`](eidos/architecture/system-architecture.adoc)
  * [`Containers Directory`](eidos/architecture/containers/)
  * [`Components Directory`](eidos/architecture/components/)
  * [`Contracts Directory`](eidos/architecture/contracts/)
* **SpecDeltas**:
  * [`SpecDeltas Directory`](eidos/deltas/)

---

## Documentation & Living Portal

* **User Documentation**: [https://mchawa.github.io/eidos/](https://mchawa.github.io/eidos/)
* **Interactive Living Architecture Portal**: [https://mchawa.github.io/eidos/portal/](https://mchawa.github.io/eidos/portal/)
* **PyPI Package**: [https://pypi.org/project/eidos-ai/](https://pypi.org/project/eidos-ai/)
* **AI Agent Plugin Guide**: [https://mchawa.github.io/eidos/guides/agent-plugin/](https://mchawa.github.io/eidos/guides/agent-plugin/)

---

## License

Licensed under the [MIT License](LICENSE).
