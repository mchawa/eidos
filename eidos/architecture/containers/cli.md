---
type: tech/container
id: CNT-EIDOS-CLI
title: "Eidos Command-Line Interface"
status: active
container_type: "cli_app"
runtime: "Python 3.12 / Typer / Rich / orjson"
source_path: "src/eidos/cli"

domain: DOM-SPEC-ENGINE
tier: presentation

contracts:
  provides:
    - "CTR-EIDOS-CLI"
  consumes: []

decisions:
  - id: DEC-CLI-DOCTOR-UPDATE-CHECK
    title: "Non-Blocking Stdlib PyPI Release Check in eidos doctor"
    decision: "Query https://pypi.org/pypi/eidos-ai/json in 'eidos doctor' via Python stdlib urllib.request with a bounded 2-second timeout and SemVer 2.0.0 comparison, surfacing available updates as an advisory WARN row and checks.cli_update JSON entry without failing overall_ok or exit code 0."
    rationale: "Checking PyPI during 'eidos doctor' proactively notifies developers when a newer eidos-ai release is available (along with 'uv tool upgrade eidos-ai' / 'pip install -U eidos-ai' instructions) while stdlib urllib.request avoids adding third-party HTTP client dependencies (such as httpx or requests) and non-blocking status semantics prevent CI or air-gapped workspaces from failing health checks."
    rejected_alternatives:
      - option: "Add httpx or requests as a core runtime dependency in pyproject.toml"
        reason_rejected: "Pulls in 5-6 additional transitive runtime packages for a single JSON GET endpoint that stdlib urllib.request and orjson handle natively."
      - option: "Fail eidos doctor (exit code 1, healthy=False) when a newer PyPI release exists"
        reason_rejected: "Causes previously healthy repositories and CI pipelines to fail unpredictably the moment a new eidos-ai release is published to PyPI."
    graduated_from: DLT-2026-122-ADD-PYPI-5A2A
---
# Container: Eidos Command-Line Interface (C4 Level 2 Container)

## Architectural Boundary
This container represents the developer and AI-agent CLI entrypoint under `src/eidos/cli/`. It exposes the `CTR-EIDOS-CLI` command-line contract via Typer across five functional help panels, providing a single canonical command path per operation for bootstrapping repositories and root `AGENTS.md` onboarding (`eidos init`), scaffolding and inspecting optional repository configuration (`eidos config`: `init`, `show`, `schema` via `CMP-CLI-CONFIG-COMMANDS` under Setup & Workspace), authoring and validating living specifications (`eidos validate`, `eidos spec`), slicing context and querying the knowledge graph (`eidos context`, `eidos index`), managing shared team operational memories (`eidos memory`), executing drift detection (`eidos drift`), managing and inspecting SpecDelta lifecycles (`eidos delta`, including `eidos delta show`), serving or building the web portal (`eidos portal`), and diagnosing workspace health, root `AGENTS.md` integrity, and bidirectional CLI/skill version skew (`eidos doctor`). It contains zero domain validation, graph persistence, or Git diff logic of its own, acting strictly as a thin presentation adapter over `CNT-EIDOS-CORE`, `CNT-EIDOS-INDEX`, `CNT-EIDOS-VCS`, `CNT-EIDOS-PORTAL`, and `CNT-EIDOS-PLUGIN`.

## Internal Structure & Key Mechanisms
- **Thin Presentation Adapters**: Modular Typer command groups parse CLI options, resolve the target `eidos/` workspace via shared `resolve_cli_eidos_dir`, merge optional `eidos/eidos.yaml` and `EIDOS_*` environment defaults under explicit `CLI > EIDOS_* env > eidos/eidos.yaml > defaults` precedence (`resolve_param_from_config`), and invoke underlying container services.
- **Dual Human / Machine Output Envelope**: Every inspection, validation, verification, audit, configuration, and indexing command supports `--json` backed by `orjson` for deterministic machine consumption alongside Rich terminal tables, trees, and panels for interactive developer sessions.
- **Disjoint Catalog vs. SpecDelta Boundaries**: Enforces strict separation between living catalog management (`eidos spec`), repository engine configuration (`eidos config`), and architectural mutation workflows (`eidos delta`, including `eidos delta show`).

## Quality Attributes & Operational Policies
- **Deterministic Exit Codes**: Returns `0` on clean execution/validation, `1` on specification validation failures, unverified SpecDelta mutations, strict audit leaks, or detected architectural drift, and `2` on invalid CLI arguments or usage errors.
- **Zero-Config Workspace Discovery**: Automatically locates the governing `eidos/` directory from any nested working directory or explicit `--path` argument.
- **Bidirectional Contract Parity (`CTR-EIDOS-CLI`)**: All top-level commands, subcommands, and CLI flags are statically verified against `eidos/architecture/contracts/cli.md` by `SpecValidator`.
