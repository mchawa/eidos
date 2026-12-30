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
  - id: DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE
    title: "Enforce Proportional Git-Repo Security Boundaries Without Kernel-Grade TOCTOU or Custom Parser WAFs"
    decision: "Bound Eidos's security engineering to its real trust boundaries—untrusted fork-PR read-only CI execution (Git ref argument safety, safe YAML parsing via fastyaml-rs safe_load_yaml, simple repo-root path containment, crash/ReDoS resilience), browser-to-localhost portal isolation (Host/Origin/Sec-Fetch-Site and CORP/framing headers), standard static-portal XSS hygiene (markdown-it html: false, DOMPurify, and Mermaid securityLevel 'strict' + native secure keys/dompurifyConfig), and Eidos's own CI/release/DevContainer supply chain—while explicitly excluding local concurrent same-user TOCTOU attackers, adversarial $PWD shell-state smuggling, custom dual-language Mermaid/CSS parser WAFs, and multi-tenant host isolation from Eidos's threat model (pre-existing legacy hardening invariants remain in force until explicitly simplified or retired via dedicated follow-up SpecDeltas)."
    rationale: "Eidos lives inside developer-controlled Git repositories where code execution already exists at the repo boundary during local development, builds, and tests. Defending against concurrent same-user OS attackers or re-implementing upstream Mermaid/CSS parsers in custom WAFs adds thousands of lines of brittle code and platform-specific edge cases without meaningfully reducing real-world risk, whereas container/orchestrator isolation (e.g. eidos-factory sandboxes) belongs in the host runner."
    rejected_alternatives:
      - option: "Treat Eidos as a multi-tenant network service / setuid binary requiring local TOCTOU elimination and custom Mermaid/CSS tokenizers"
        reason_rejected: "Inflates workspace and portal modules by thousands of lines, breaks legitimate OS mount/symlink and Mermaid workflows, and generates recurring audit churn outside Eidos's deployment envelope."
      - option: "Drop all security boundaries on the assumption that every repository input is always fully trusted"
        reason_rejected: "Leaves real, low-cost boundaries exposed—specifically unreviewed fork PRs in lint-only CI workflows (Git argument injection and symlink host-file exfiltration), browser-to-localhost DNS rebinding on eidos portal serve, and shared-origin XSS on published static portals."
    graduated_from: DLT-2026-248-CODIFY-PROPORTIONAL-FF31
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

### In-Scope Security Trust Boundaries (`DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE`)

Security controls in Eidos MUST stay proportional to the following concrete, reachable boundaries:

- **Untrusted Fork PRs in Read-Only / Lint CI**: Prevent Git argument injection (`--end-of-options`, reject leading `-` refs), use safe YAML loading (`safe_load_yaml` via `fastyaml-rs` / `fast_yaml.safe_load`), avoid catastrophic regex backtracking (ReDoS), and enforce simple repository-root containment (`resolved.is_relative_to(repo_root.resolve())`) so a PR-committed symlink cannot exfiltrate host files into CI logs/portal bundles or write outside the repository.
- **Browser-to-Localhost Isolation (`eidos portal serve`)**: Enforce `Host`, `Origin`, and `Sec-Fetch-Site` validation alongside `Cross-Origin-Resource-Policy: same-origin`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and zero wildcard CORS so untrusted browser tabs cannot scrape proprietary architecture specs via DNS rebinding or cross-origin fetches.
- **Published Static Portal XSS Hygiene (`eidos portal build`)**: Rely on standard upstream defenses—`markdown-it` with `html: false`, `DOMPurify` (`SANITIZE_DOM: true`), and Mermaid `securityLevel: "strict"` with native `secure` keys and `dompurifyConfig`—plus safe JSON script-delimiter escaping (`\u003c!--`, `<\/`) for portals hosted on shared origins (e.g., GitHub Pages or internal corporate docs hosts).
- **Eidos Distribution Supply Chain**: Keep Eidos's own GitHub Actions release/Dependabot workflows and OCI Dev Container Feature (`devcontainer-features/src/eidos/install.sh`) pinned and free of unverified remote script execution.

### Explicit Security Non-Goals

Adversarial reviews, bug hunts, and SpecDeltas MUST treat the following threat classes as **out of scope** for Eidos (do not add complexity or file blockers for them):

- **Local Concurrent Same-User TOCTOU Attackers**: Defending against a malicious local process running as the same OS user racing `safe_rmtree` (`dir_fd`/`O_NOFOLLOW`/`samestat`/`st_dev` choreography) or swapping `eidos/.cache/index.db` / `-wal` / `-shm` / `.lock` inodes mid-process. Once an attacker has same-user local code execution, racing a developer CLI yields no new privilege.
- **Adversarial Shell-State / `$PWD` Smuggling**: Detecting `cd -L` into symlinked subdirectories via `$PWD` environment heuristics or policing host symlinks outside the repository root (simple repo-root containment automatically tolerates OS mount symlinks like `/var -> /private/var` and Dev Container mounts without ambient-stop tables).
- **Custom Dual-Language Parser/Tokenizer WAFs**: Re-implementing Mermaid diagram grammars, Mermaid `@{...}` YAML shape scanners, entity-sentinel decoders, or CSS tokenizers/selector validators on top of Mermaid `securityLevel: "strict"` and `DOMPurify`. If stronger untrusted-diagram isolation is ever required on a shared web origin, prefer browser-native CSP or iframe sandboxing over custom parser WAFs.
- **Multi-Tenant Host or Autonomous Agent Sandboxing**: Isolating untrusted AI coding agents, multi-tenant API callers, or cross-repository host environments belongs to the outer orchestrator/container runtime (such as container sandboxes, read-only mounts, and environment stripping in `eidos-factory`), not inside the local Eidos CLI.

> [!NOTE]
> **Transition Rule for Legacy Hardening**: Pre-existing hardening controls and active test-bound invariants (`INV-WORKSPACE-OUTERMOST-GIT-CONTAINMENT`, `INV-LEXICAL-FIRST-SYMLINK-CONTAINMENT`, `INV-PORTAL-LIVE-SELECTION-AND-MERMAID-CLICK-PARITY`, `INV-PORTAL-SYNC-ISOLATION-AND-MERMAID-HARDENING`, and `CTR-EIDOS-PORTAL`/`CMP-PORTAL-ASSETS` Option A Mermaid/CSS sanitization) remain in force until explicitly simplified or retired via dedicated follow-up SpecDeltas. Do not silently break active component invariants during unrelated Direct Mode edits; apply `DEC-SYS-PROPORTIONAL-SECURITY-ENVELOPE` to bound all new work, adversarial reviews, and planned simplification deltas.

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
