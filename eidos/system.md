---
type: product/system
id: SYS-EIDOS
title: "Eidos: Agent-Agnostic Git-Native Development Ecosystem"
status: active
archetypes:
  - framework
  - cli_tool
  - library

decisions:
  - id: DEC-SYS-ZERO-AI-SUBSTRATE
    title: "Deterministic CLI & Skill Substrate Without Runtime LLM Calls"
    decision: "Eidos operates strictly as a deterministic specification, validation, and context-slicing engine invoked by external AI coding agents via CLI and Agent Skills, never calling LLM APIs itself."
    rationale: "Eliminates API key management, vendor lock-in, non-deterministic CI failures, and token cost overhead while remaining universally compatible with Antigravity, Claude Code, Cursor, and Codex (POL-ZERO-AI-CALL-DEPENDENCY)."
    rejected_alternatives:
      - option: "Embedded LLM Orchestrator / Agent Daemon"
        reason_rejected: "Couples the specification engine to proprietary model providers, introduces non-deterministic runtime failures, and violates POL-ZERO-AI-CALL-DEPENDENCY."
---
# Eidos System Definition

## Business Identity & Vision

- **Vision**: Provide an open, GitOps-driven AI development ecosystem where product definition, architectural invariants, and autonomous coding agents operate as a unified, living state machine.
- **Value Proposition**: Eliminates context drift, stale documentation, and hallucinated code by anchoring product deltas, invariants, and multi-agent execution directly in Git.
- **Target Users**: Product Managers & Technical Founders, Software Engineers & Architects, and Autonomous AI Coding Agents.

## Technical Profile

- **Primary Languages**: YAML / Strict Eidos Markdown (Spec Layer), Python 3.11+ (CLI & Governance Engine), TypeScript / React 19 (Portal SPA)
- **Runtimes & Frameworks**: Python 3.11+ (Typer, Rich, jsonschema, markdown-it-py, ast-grep-py, SQLite FTS5), Vite / React 19 / markdown-it (Living Web Portal)
- **Deployment Targets**: Local Workstation (Developer CLI), Dev Containers & GitHub Codespaces (`ghcr.io/mchawa/eidos/eidos` OCI Dev Container Feature), CI/CD Pipeline Runners
- **VCS Platforms**: Git (Local & Remote Repositories)
- **Agent Support**: Antigravity (`agy`), Claude Code, Cursor / Cline / OpenCode / Aider, OpenAI Codex, GitHub Copilot

## Operating Envelope & Non-Goals

- **Deployment & Trust Boundary**: Local single-developer workstations, Dev Containers, and CI runners operating on developer-controlled Git repositories (not a multi-tenant network service; the Living Web Portal serves local/static read-only bundles).
- **Scale & Runtime Bounds**: Offline CPU-only execution (`POL-ZERO-AI-CALL-DEPENDENCY`), Python 3.11+ across Linux/macOS/Windows, and local SQLite FTS5 indexing scaled for repository-local corpora (tens to low thousands of specs and source files).
- **Explicit Non-Goals**: Inbound/runtime LLM API calls or autonomous agent daemons (`DEC-SYS-ZERO-AI-SUBSTRATE`), standalone ADRs, backward-compatibility shims for retired specs/CLIs, and distributed remote multi-writer database state.
- **Security Scope & Proportional Threat Model (`SEC-EIDOS`)**: The canonical operating envelope, explicit trust assumptions (`TRUST-*`), in-scope trust boundaries (`TB-*`), out-of-scope threat classes (`OOS-*`), proportional security decision (`DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE`), and adversarial review calibration protocol live in [security.md](./security.md) (`SEC-EIDOS`) and are queried directly by auditors via `eidos context --envelope`.

## Executive Summary

Eidos is an open, Git-native development AI ecosystem and orchestration framework. Unlike fragmented tools that only assist in terminal coding (e.g. Aider, Claude Code) or monolithic cloud black-boxes (e.g. Devin), Eidos manages the **full lifecycle of software creation**:

1. **Product Exploration & Discovery**: Rapid spikes, feasibility research, and hypothesis validation.
2. **Product Baseline (Living Spec)**: Domain-driven definitions of business value, actors, entities, and non-negotiable invariants.
3. **Product Deltas (SpecDelta)**: Declarative, machine-verifiable diffs for features, bugs, modifications, and deprecations.
4. **Architectural Guardrails**: Test-bound system invariants and contract-first API definitions.
5. **Agent Governance Substrate**: Deterministic CLI context slicing and progressive Agent Skills that ground external coding agents (Google Antigravity `agy`, Claude Code, Cursor, Copilot) without Eidos ever calling AI itself.
6. **Git-Native Drift Governance**: Continuous structural spec-to-code drift detection, static invariant test verification, and spec reconciliation directly in Git.

## Architectural Philosophy

> Git is the single source of truth. Every business requirement must have a technical invariant; every invariant must have a test binding; every product evolution must be an auditable mutation.
>
> — *Eidos Manifesto*

## Core Facets Matrix

| Dimension | Business Perspective | Technical Reality |
| --- | --- | --- |
| **System State** | Living Product Catalog & Domain Maps | Git repository `eidos/` tree + Schemas |
| **Evolution** | User Needs & Business RFCs | `SpecDelta` semantic mutations |
| **Quality** | Business Policies & SLAs | Invariant test bindings & CI pipelines |
| **Execution** | Developer & Agent collaboration | Deterministic CLI (`--json`) & Progressive Agent Skills (`SKILL.md`) |
