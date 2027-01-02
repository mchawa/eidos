---
type: tech/architecture
id: ARCH-EIDOS
title: "Eidos Global Technical Architecture"
status: active

c4_context:
  actors:
    - "eidos/personas/product-lead.md"
    - "eidos/personas/autonomous-agent.md"
  external_systems:
    - name: "Git Repository & CI/CD Pipeline"
      role: "Local and remote Git version control, branch diffs, and CI/CD verification gates"
      protocol: "Git CLI / Subprocess"
    - name: "AI Coding Environments"
      role: "Agent pair programming environments (Antigravity, Cursor, Claude Code) executing Eidos CLI tools"
      protocol: "CLI Subshell / JSON"

import_boundaries:
  tier_rules:
    core:
      deny: ["presentation"]
    persistence:
      deny: ["presentation", "extensibility"]
    extensibility:
      deny: ["presentation"]

decisions:
  - id: DEC-ARCH-CENTRALIZED-HYBRID-C4
    title: "Centralized C4 Component Specifications Outside Source Trees"
    decision: "Maintain C4 Level 3 components as standalone specifications under 'eidos/architecture/components/' linking bottom-up to their parent container via 'container: CNT-*', never inline in container manifests or co-located inside 'src/'."
    rationale: "Preserves 100% pure implementation source trees while achieving uniform 1-to-1 C4 Level 3 component governance."
    rejected_alternatives:
      - option: "Co-Located Component Specs Inside src/ Directories"
        reason_rejected: "Pollutes source code packages with documentation artifacts and complicates build packaging and ownership resolution."
      - option: "Standalone Chronological ADR Directory"
        reason_rejected: "Decouples architectural rationale from the living components it governs, decaying into a write-only graveyard (POL-GIT-SOURCE-OF-TRUTH)."
    graduated_from: EXP-2026-004
  - id: DEC-ARCH-DEVCONTAINER-FEATURE
    title: "Distribute Eidos as an OCI Dev Container Feature Backed by System-Wide uv Tool Installation"
    decision: "Package and publish an official Dev Container Feature under devcontainer-features/src/eidos/ to ghcr.io/mchawa/eidos/eidos via devcontainers/action@v1, installing eidos-ai (and optional [semantic] extras) into /usr/local/bin and /usr/local/share/uv using uv."
    rationale: "Installing into system-wide paths (/usr/local/bin and /usr/local/share/uv) during container image build ensures the eidos binary is immediately available on PATH for all container users (root, vscode, ubuntu, codespace) without per-user postCreateCommand delays or polluting the project's application Python environment."
    rejected_alternatives:
      - option: "Install eidos-ai into the system Python via pip install --break-system-packages"
        reason_rejected: "Conflicts with PEP 668 externally-managed base images (Ubuntu 24.04+/Debian 12+) and risks dependency collisions with the workspace's own Python packages."
      - option: "Rely solely on postCreateCommand shell scripts in consumer repositories"
        reason_rejected: "Requires manual script duplication across repositories and delays first container startup instead of caching the Eidos CLI layer in the prebuilt devcontainer image."
    graduated_from: DLT-2026-118-PUBLISH-OFFICIAL-B0B3
  - id: DEC-ARCH-MODULAR-COMPONENT-COHESION
    title: "Hybrid C4 Level 3 Decomposition: Disjoint Component Ownership for Distinct Subsystems and Acyclic Multi-File Submodules for Internal Stages"
    decision: "Promote genuinely distinct architectural responsibilities out of multi-concern modules into dedicated standalone CMP-* components with mutually disjoint source_path bindings (CMP-CONTRACT-PARITY-VALIDATOR, CMP-ARCHITECTURE-BOUNDARY-VALIDATOR, CMP-HTTP-TOPOLOGY-LINKER, CMP-AST-DIFF-CLASSIFIER, CMP-GIT-DIFF-INSPECTOR, CMP-INVARIANT-TRACEABILITY-VERIFIER, plus disjoint fts_query.py / traversal.py / hook_adapters.py bindings), keep tightly coupled internal pipeline stages as multi-file source_path arrays under their owning CMP-*, and use unidirectional facade imports (or lazy __getattr__ re-exports where needed) so legacy import paths remain intact without introducing circular C4 component edges."
    rationale: "Splitting arbitrarily by line count fragments single responsibilities across artificial C4 boxes, whereas keeping unrelated concerns in single God-modules obscures C4 Level 3 topology, causes CMP-* source_path collisions (query.py and plugin/validator.py), and hides mutual import cycles."
    rejected_alternatives:
      - option: "Enforce an arbitrary hard line-count ceiling per file and create 1:1 CMP-* specs for every helper module"
        reason_rejected: "Conflates physical file length with architectural responsibility and inflates C4 Level 3 diagrams with implementation-detail helper nodes."
      - option: "Split files internally without promoting distinct subsystems or resolving shared source_path collisions"
        reason_rejected: "Leaves C4 Level 3 component specs misrepresenting distinct subsystems and preserves overlapping CMP-* source_path bindings."
    graduated_from: DLT-2026-139-DECOMPOSE-MULTI-6350
  - id: DEC-ARCH-COMPONENT-SUBPACKAGES
    title: "Organize Multi-File Core Components (>= 3 Modules) into Component-Aligned Python Subpackages"
    decision: "Group multi-file core component clusters (>= 3 modules) into dedicated Python subpackages mapped onto their owning C4 Level 3 components (src/eidos/core/index/{ast,http,context,sync,semantic,graph}/, src/eidos/core/spec/contracts/, and src/eidos/core/lifecycle/memory/) with zero leftover flat shim files: use package-as-facade __init__.py modules for single-named facades (context/, sync/, semantic/, memory/) and container-owned docstring-only __init__.py markers for multi-module component or subsystem subpackages (ast/, http/, graph/, contracts/), keeping single- and two-file components flat at their parent container directory."
    rationale: "Eliminates flat filename-prefix sprawl across 35+ files in src/eidos/core/index/ and sibling core containers, mirrors C4 Level 3 component boundaries directly on disk without introducing redundant legacy shim files, and keeps intra-container imports acyclic and disjointly owned under INV-CORE-MODULAR-COMPONENT-COHESION."
    rejected_alternatives:
      - option: "Keep flat prefixed module names (ast_*, context_*, sync_*, semantic_*, *_contract_*, memory_*) at container root"
        reason_rejected: "Accumulates 35+ flat files in core/index/ and forces engineers and agents to mentally group prefixed filenames instead of navigating C4-aligned directories."
      - option: "Leave permanent flat backward-compatibility re-export shim modules behind after moving files"
        reason_rejected: "Doubles file count and maintenance surface when internal eidos.core.* imports are not a public external contract (CTR-EIDOS-CLI is the public boundary)."
    graduated_from: DLT-2026-215-REORGANIZE-CORE-COMPONENTS-INTO-7B2E
---
# Eidos Global System Architecture (Arc42 & C4 Blueprint)

## 1. Introduction & Goals
Eidos is an open, Git-native development AI ecosystem and orchestration framework.
- **Target Personas**: Refer to [Product Lead Persona](../personas/product-lead.md) and [Autonomous Agent Persona](../personas/autonomous-agent.md).
- **System Goals**: Refer to [Root System Specification](../system.md).

## 2. Constraints & Quality Invariants
- [POL-GIT-SOURCE-OF-TRUTH: Git as Single Source of Truth](../policies/git-source-of-truth.md)
- [POL-INVARIANT-TEST-ENFORCEMENT: Mandatory Invariant Test Enforcement](../policies/invariant-test-enforcement.md)

## 3. Context & Scope (C4 Model Level 1: System Context)

The system boundaries, human/agent actors, and external system integrations:

```mermaid
C4Context
  title System Context for Eidos (C4 Level 1)
  Person(user, "Product Lead / Engineer", "Authors specifications, reviews PRs, triggers agent tasks")
  Person_Ext(agent, "AI Coding Agent", "Autonomous worker (agy, claude, codex) executing tasks via CLI")
  System(eidos, "Eidos Ecosystem", "Git-native SDLC orchestration and specification engine")
  System_Ext(vcs, "Git Repository & CI/CD", "Local/remote Git repository and CI verification pipelines")

  Rel(user, eidos, "Runs CLI commands, writes living specs")
  Rel(agent, eidos, "Invokes CLI commands, inspects task context, returns code diffs")
  Rel(eidos, vcs, "Inspects Git diffs, tracks living specs, enforces CI gates")
```

## 4. Solution Strategy
- **Git as the OS**: All states (PRDs, ADR-free architectures, task graphs, test bindings) reside in Git.
- **Zero-Config Onboarding (`eidos init`)**: Scaffolds the canonical 12-directory living specification skeleton (`eidos/`, including `memory/`), self-contained `eidos/.gitignore`, and root `eidos/system.md` descriptor.
- **SpecDelta Diff Engine**: Evolutionary changes are composable semantic mutations (`add`, `modify`, `remove`, `deprecate`) stored flat in `eidos/deltas/`.
- **Multi-Design Systems & W3C Tokens**: Product capabilities bridge business JTBD with technical code packages and W3C tokenized multi-brand design systems.
- **Interactive Hierarchical C4 Explorer**: Living Web Portal provides dynamic, clickable drill-down from C4 Level 1 System Context to Level 2 Container Topologies and Level 3 Component Whiteboxes with breadcrumbs and slide-over component inspection, packaged via deterministic gzipped assets (`assets/portal/bundle.html.gz`) and a Hatch custom build hook.
- **Embedded SQLite Knowledge Graph & FTS5 Retrieval**: High-speed, zero-dependency caching layer (`eidos/.cache/index.db`) decomposed across 11 disjoint C4 components (`CMP-GRAPH-STORAGE`, `CMP-INCREMENTAL-SYNC-ENGINE`, `CMP-FTS-QUERY-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-TIERED-CONTEXT-COMPRESSOR`, `CMP-SEMANTIC-EMBEDDING-ENGINE`, `CMP-AST-SYMBOL-INDEXER`, `CMP-HTTP-TOPOLOGY-LINKER`, `CMP-AST-DIFF-CLASSIFIER`, `CMP-RETRIEVAL-EVAL-HARNESS`, and `CMP-REMOTE-SNAPSHOT-PULL`) with sub-2ms dirty checking and opt-in verified remote snapshot pull / cold-start `auto_seed`.
- **Recursive CTE Blast-Radius & Impact Analysis**: Architectural blast radius and k-hop neighborhood traversal executed natively in SQLite via Common Table Expressions (CTEs).
- **Tiered Context Compression Model**: Three-tier context extraction (`anchor`, `guardrails`, `deep`) reducing prompt token payloads by 60-80% for AI coding agents.
- **Token-Budgeted Context Slicing**: Slices bounded C4 topologies, active invariants, and governing policies dynamically for AI agent contexts.
- **Polyglot Invariant Verification**: Continuous drift detection decomposed across `diff.py`, `invariants.py`, and `report.py` validating automated test bindings across Python, TypeScript, Go, Rust, Java, and Kotlin.

## 5. Building Block View (C4 Architecture Hierarchy)

### 5.1 C4 Level Mapping Guide
Eidos enforces a strict, first-principles mapping to the canonical C4 architecture model:

| C4 Level | C4 Term | Eidos Specification Entity | Architectural Boundary |
| --- | --- | --- | --- |
| **Level 1** | **System Context** | Root System Spec (`SYS-*`) & Architecture (`ARCH-*`) | System boundaries, users/personas, and external platforms |
| **Level 2** | **Container** | Container Manifests (`CNT-*`, `type: tech/container`) | **Process / Deployable / Package boundary** (CLI app, library, daemon, SPA, docs) |
| **Level 3** | **Component** | In-Process Modules (`CMP-*`, centralized in `eidos/architecture/components/<comp>.md` with `container: CNT-*`) | **In-Process / Memory boundary** (internal modules, services, parsers, engines) |
| **Level 4** | **Code** | Source Code & Schemas (`source_path`) | Exact classes, functions, and data structures (`src/eidos/**/*.py`) |

### 5.2 Monorepo Container Topology (C4 Level 2)
Eidos is distributed as a monorepo consisting of the following primary Level 2 containers, structured into four canonical architectural tiers:

| Container ID | Name | Architectural Tier | Type | Source Path |
| --- | --- | --- | --- | --- |
| `CNT-EIDOS-CLI` | Eidos Command-Line Interface | Tier 1: Presentation & Interface | CLI Application | `src/eidos/cli` |
| `CNT-EIDOS-PORTAL` | Eidos Living Web Portal & Static Generator | Tier 1: Presentation & Interface | Web Application | `src/eidos/portal`, `assets/portal` |
| `CNT-EIDOS-DOCS` | Eidos User Documentation System | Tier 1: Presentation & Interface | Web Application | `docs` |
| `CNT-EIDOS-PLUGIN` | Eidos Agent Plugin & Extension Manager | Tier 2: Extensibility & Agent Integration | Library | `src/eidos/plugin`, `assets/onboarding` |
| `CNT-EIDOS-CORE` | Eidos Living Spec & Design Core Engine | Tier 3: Core Domain & Spec Engine | Library | `src/eidos/core`, `assets/schemas`, `assets/mermaid` |
| `CNT-EIDOS-VCS` | Eidos Git Drift & Lifecycle Engine | Tier 3: Core Domain & Spec Engine | Library | `src/eidos/vcs` |
| `CNT-EIDOS-INDEX` | Eidos Architectural Knowledge Graph & Retrieval Index | Tier 4: Knowledge Graph & Persistence | Library | `src/eidos/core/index` |

The C4 Level 2 Container Diagram explicitly renders the inter-container dependency connections:
- `CNT-EIDOS-CLI` invokes Core Engine commands (`CNT-EIDOS-CORE`), runs drift detection (`CNT-EIDOS-VCS`), queries the knowledge index (`CNT-EIDOS-INDEX`), runs root `AGENTS.md` onboarding and skill skew diagnostics (`CNT-EIDOS-PLUGIN`), and hosts/builds the Living Portal (`CNT-EIDOS-PORTAL`).
- `CNT-EIDOS-VCS` inspects Git diffs, AST symbols, and 1-hop graph neighborhoods via `CNT-EIDOS-CORE` and `CNT-EIDOS-INDEX`.
- `CNT-EIDOS-PORTAL` validates and synthesizes living specifications (`CNT-EIDOS-CORE`) and retrieves graph metrics (`CNT-EIDOS-INDEX`).
- `CNT-EIDOS-DOCS` embeds and links the Living Portal (`CTR-EIDOS-PORTAL`).
- `CNT-EIDOS-PLUGIN` resolves schemas and plugin reference assets (`CNT-EIDOS-CORE`).
- `CNT-EIDOS-INDEX` consumes AST models and frontmatter definitions (`CNT-EIDOS-CORE`).

### 5.3 Level 3 Component Whitebox View & Interface Governance
Internal component building blocks reside centrally in `eidos/architecture/components/<component>.md` (see [EXP-2026-004](../explorations/EXP-2026-004.md)), linked bottom-up via `container: CNT-*` in the standalone component manifest, and point to code via `source_path`. Eidos specifications **never touch or reside within source code directories** (`src/`, `packages/`).

Furthermore, interface ownership strictly distinguishes between deployment boundaries and in-memory linkage:
- **Containers (`CNT-*`)** define **Boundary Protocol Contracts (`CTR-*`)**: Cross-process, network, or CLI protocols (CLI args, REST OpenAPI, gRPC).
- **Components (`CMP-*`)** resolve **In-Process & Static HTTP Dependencies via AST**: Cross-component (`consumes_api`) and cross-container (`depends_on`) edges are automatically derived from source file imports and polyglot client-to-endpoint HTTP bindings (`ast_import` and `ast_http` with explicit epistemic `provenance`) during index synchronization.
- **Executable Import Boundary Governance (`import_boundaries` / `tier_rules`)**: `ARCH-EIDOS` enforces static `import_boundaries.tier_rules` across `eidos validate` and `eidos drift` (`core` and `extensibility` forbid `presentation` couplings; `persistence` forbids both `presentation` and `extensibility` couplings) with zero `ratchet_baseline` debt across all 7 Eidos containers.

Container manifests interactively explorable in the Living Web Portal's Hierarchical C4 Explorer:
- [`CNT-EIDOS-CORE` Container Specification (`CMP-SPEC-PARSER`, `CMP-SPEC-VALIDATOR`, `CMP-CONTRACT-PARITY-VALIDATOR`, `CMP-ARCHITECTURE-BOUNDARY-VALIDATOR`, ...)](./containers/core.md)
- [`CNT-EIDOS-VCS` Container Specification (`CMP-DRIFT-DETECTOR`, `CMP-GIT-DIFF-INSPECTOR`, `CMP-INVARIANT-TRACEABILITY-VERIFIER`)](./containers/vcs.md)
- [`CNT-EIDOS-CLI` Container Specification (`CMP-CLI-APP`, `CMP-CLI-SPEC-COMMANDS`, ...)](./containers/cli.md)
- [`CNT-EIDOS-PLUGIN` Container Specification (`CMP-AGENT-ONBOARDING`)](./containers/plugin.md)
- [`CNT-EIDOS-PORTAL` Container Specification (`CMP-PORTAL-SERVER`, `CMP-PORTAL-GENERATOR`, ...)](./containers/portal.md)
- [`CNT-EIDOS-INDEX` Container Specification (`CMP-GRAPH-STORAGE`, `CMP-FTS-QUERY-ENGINE`, `CMP-GRAPH-TRAVERSAL-ENGINE`, `CMP-HTTP-TOPOLOGY-LINKER`, `CMP-AST-DIFF-CLASSIFIER`, ...)](./containers/index.md)
- [`CNT-EIDOS-DOCS` Container Specification (`CMP-DOCS-GETTING-STARTED`, `CMP-DOCS-USER-GUIDES`, ...)](./containers/docs.md)

## 6. Runtime View
Runtime execution choreographies are defined in:
- [SpecDelta Mutation Flow](../domains/spec-engine/capabilities/spec-delta-mutations.md)
- [Exploration & Spike Flow](../domains/spec-engine/capabilities/exploration-discovery.md)

## 7. Deployment View (Infrastructure & Delivery)
- **Local Workstation**: Developers and AI agents install the standalone CLI tool (`uv tool install eidos-ai` / `pipx install eidos-ai` / `uvx --from eidos-ai eidos`).
- **Dev Containers & Cloud IDEs**: Containerized development environments (VS Code Dev Containers, GitHub Codespaces, DevPod) provision Eidos declaratively via the published OCI Dev Container Feature (`ghcr.io/mchawa/eidos/eidos:1`) backed by system-wide `uv tool install` (`DEC-ARCH-DEVCONTAINER-FEATURE`).
- **CI/CD Automation**: CI runners execute `eidos validate` and `eidos drift` gates on every PR, and release pipelines publish both the PyPI distributions (`eidos-ai`) and the OCI Dev Container Feature (`ghcr.io/mchawa/eidos/eidos`).

## 8. Cross-Cutting Concepts
- **Interface Contracts**:
  - [`CTR-EIDOS-CLI` (Command-Line Interface Contract)](./contracts/cli.md)
- **Design System Standard**: W3C Design Tokens Community Group (`tokens.json`) with multi-brand inheritance.
- **Lifecycle Isolation**: Self-contained `eidos/.gitignore` isolating local cache (`eidos/.cache/`) and OS artifacts.
- **Error Diagnostics**: Standardized exit codes and formatted terminal tables using Rich.
- **Data Storage**: Entirely Git filesystem backed with YAML frontmatter + strict Eidos Markdown living specifications, accelerated by an ephemeral, zero-dependency SQLite knowledge graph cache (`eidos/.cache/index.db`).
