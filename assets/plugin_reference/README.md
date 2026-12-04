# Eidos Agent Skills Bundle (`agentskills.io`)

This directory contains the official **Eidos Agent Skills** reference bundle, structured in compliance with the [agentskills.io](https://agentskills.io) open specification (3-stage progressive disclosure).

## Contents

- `hooks.json` — Reference session-baseline (`SessionStart`) and turn-scoped `Stop` lifecycle hook (`eidos-drift-gate` invoking `eidos hook`) verifying specification validity, invariant test bindings, and spec-to-code synchronization.
- `skills/eidos/` — Unified Discovery-First Agent Skill conforming to [agentskills.io](https://agentskills.io):
  - `SKILL.md` — **Master Orchestrator, Context & Drift**: Workflow routing (Direct vs. Planned Mode), tiered context slicing (`eidos context`), continuous drift detection (`eidos drift`), and progressive-disclosure pointers to `references/`.
  - `references/setup.md` — **Self-Setup & Workspace Configuration**: Installing/upgrading `eidos-ai` (`uv`/`pipx`/`uvx`/Dev Container), initializing repos & CI (`eidos init --ci`), configuring `eidos/eidos.yaml` (`eidos config`), installing agent plugins/hooks (`eidos plugin`), and verifying workspace health (`eidos doctor`).
  - `references/spec.md` — **Living Specification & Invariant Authoring**: Product domains (`DOM-*`), capabilities (`CAP-*`), personas (`PER-*`), Arc42/C4 architecture (`CNT-*`, standalone `CMP-*`, `CTR-*`, embedded `decisions:`), Multi-Design Systems (`DS-*`, W3C tokens, `UIC-*`, `CLT-*`, `SCR-*`, `FLOW-*`), and policies/invariants (`POL-*`, `INV-*` with polyglot `file::func` test bindings).
  - `references/plan.md` — **Explorations, SpecDeltas & Staff Architectural Review**: Technical discovery spikes (`EXP-*`), SpecDelta mutation lifecycle (`DLT-*`, `create`, `verify`, `audit`, `apply`, `changelog`), and 5-dimension Staff Systems Architect reviews.
  - `references/ops.md` — **Bootstrap, Brownfield Extraction & Web Portal**: Greenfield initialization (`eidos init`), systematic brownfield codebase extraction, and Living Web Portal operations (`eidos portal serve`, `eidos portal build`).
  - `references/memory.md` — **Shared Team Operational Memory**: Git-native team memory (`eidos/memory/mem-*.adoc`), automatic capture with disclosure, freshness verification, non-blocking auditing, and promotion into `DEC-*`/`INV-*`/`POL-*` (`eidos memory`).

## CLI-First Architecture

Eidos operates via **direct CLI execution** (`eidos validate --json`, `eidos drift --uncommitted --json`, `eidos context --json`). This eliminates background daemon flakiness in cloud, container, and remote sandbox environments.

## Usage with Eidos CLI

```bash
# Validate Agent Skills bundle conformance
eidos plugin validate

# View Agent Skills metadata
eidos plugin info

# Install Agent Skills into project workspace (.agents/skills, .claude/skills, .aider/skills) and IDE configs
eidos plugin install all

# Upgrade installed skills to the latest bundled version
eidos plugin update all
```
