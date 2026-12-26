---
type: product/policy
id: POL-ZERO-AI-CALL-DEPENDENCY
title: "Zero AI-Call Dependency (Deterministic Governance Substrate)"
status: active
category: architectural
severity: blocking
invariants:
  - id: INV-POL-ZERO-AI-CALL-DEPENDENCY
    rule: "Eidos MUST NEVER initiate calls to AI, LLM, or model APIs. Eidos is strictly an authoritative, deterministic specification compiler, validator, and drift verification substrate invoked by external agents and human engineers."
    test_binding: "tests/test_policy_zero_ai.py::test_pyproject_contains_zero_ai_dependencies"
---
# Policy: Zero AI-Call Dependency (Deterministic Governance Substrate)

## Rationale

Eidos operates on a fundamental inversion of control: **external AI coding agents and human engineers invoke Eidos; Eidos never invokes an AI model.**

Allowing the core specification and governance engine to call AI directly introduces fatal architectural liabilities:

1. **Non-Determinism**: Living specifications, architectural validation, and drift verification gates must produce 100% reproducible, mathematically deterministic results across runs.
2. **Environment Brittleness & Secrets**: Requiring LLM API keys (OpenAI, Anthropic, Google) or remote network access breaks air-gapped CI/CD environments, hermetic build systems, and local offline development.
3. **Unbounded Latency & Token Costs**: Incurring LLM token overhead inside core CLI commands (`validate`, `drift`, `context`, `delta`, `index`) degrades performance and imposes arbitrary financial cost.
4. **Separation of Concerns**: Autonomous coding agents (such as Google Antigravity `agy`, Claude Code, Cursor, GitHub Copilot, and Aider) are independent clients. Eidos provides the authoritative, structured, and token-budgeted substrate (schemas, SQLite knowledge graph, invariant tests) that grounds those agents.

## Enforcement Rules

1. **Zero LLM SDK Dependencies**: `pyproject.toml` and runtime package dependencies must never require LLM SDKs (e.g., `openai`, `anthropic`, `google-generativeai`, `langchain`, `litellm`).
2. **Zero Inbound AI Execution & Opt-In Deterministic Semantic/Snapshot Boundary**: Eidos CLI commands must never execute generative LLM inference loops or dispatch tasks to remote generative AI APIs. All core CLI commands (`validate`, `drift`, `spec`, `delta`, and default `index`/`context`) must execute deterministically using local CPU, standard library tools, and local SQLite caches with zero required model weights or network access; optional local deterministic ONNX embedding indexing (`eidos-ai[semantic]` via `CMP-SEMANTIC-EMBEDDING-ENGINE`) and optional, explicitly user-configured self-hosted deterministic Harrier ONNX embedding (`/v1/embed`) and read-only index snapshot servers (`CMP-REMOTE-INDEX-CLIENT`) are strictly opt-in, require zero generative LLM providers, and guarantee 100% deterministic fallback to local indexing and FTS5 BM25 when absent or unreachable.
3. **Structured Substrate Output**: All inspection commands (`context`, `validate`, `drift`, `index`, `spec`, `delta`) must expose deterministic `--json` outputs with stable schemas so external agents can parse and act upon them reliably.
4. **Automated Verification**: Verified by automated test `tests/test_policy_zero_ai.py` enforcing that no LLM dependencies exist in package manifests and no remote generative AI endpoints are configured.
