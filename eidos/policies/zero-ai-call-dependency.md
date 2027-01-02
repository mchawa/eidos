---
type: product/policy
id: POL-ZERO-AI-CALL-DEPENDENCY
title: "Zero AI-Call Dependency (Deterministic Governance Substrate)"
status: active
category: architectural
severity: blocking
invariants:
  - id: INV-POL-ZERO-AI-CALL-DEPENDENCY
    rule: "Eidos MUST NEVER depend on generative LLM SDKs or initiate generative LLM inference API calls. Eidos is strictly an authoritative, deterministic specification compiler, validator, and drift verification substrate invoked by external agents and human engineers; optional self-hosted deterministic Harrier HTTP embedding (context.semantic.remote_embed_url / EIDOS_SEMANTIC_REMOTE_EMBED_URL) is strictly opt-in, fails open to 100% deterministic FTS5 BM25 on retrieval queries when absent or unreachable, and fails closed only on explicit opt-in remote_embed_docs=True document sync."
    test_binding: "tests/test_policy_zero_ai.py::test_pyproject_contains_zero_ai_dependencies"
---
# Policy: Zero AI-Call Dependency (Deterministic Governance Substrate)

## Rationale

Eidos operates on a fundamental inversion of control: **external AI coding agents and human engineers invoke Eidos; Eidos never invokes a generative LLM.**

Allowing the core specification and governance engine to call AI directly introduces fatal architectural liabilities:

1. **Non-Determinism**: Living specifications, architectural validation, and drift verification gates must produce 100% reproducible, mathematically deterministic results across runs.
2. **Environment Brittleness & Secrets**: Requiring LLM API keys (OpenAI, Anthropic, Google) or remote network access breaks air-gapped CI/CD environments, hermetic build systems, and local offline development.
3. **Unbounded Latency & Token Costs**: Incurring LLM token overhead inside core CLI commands (`validate`, `drift`, `context`, `delta`, `index`) degrades performance and imposes arbitrary financial cost.
4. **Separation of Concerns**: Autonomous coding agents (such as Google Antigravity `agy`, Claude Code, Cursor, GitHub Copilot, and Aider) are independent clients. Eidos provides the authoritative, structured, and token-budgeted substrate (schemas, SQLite knowledge graph, invariant tests) that grounds those agents.

## Enforcement Rules

1. **Zero LLM SDK Dependencies**: `pyproject.toml` and runtime package dependencies must never require LLM SDKs (e.g., `openai`, `anthropic`, `google-generativeai`, `langchain`, `litellm`).
2. **Zero Generative LLM Execution & Opt-In Deterministic Semantic Indexing Boundary**: Eidos CLI commands must never execute generative LLM inference loops or dispatch calls to generative LLM inference APIs. All core CLI commands (`validate`, `drift`, `spec`, `delta`, and default `index`/`context`) must execute deterministically using local CPU, standard library tools, and local SQLite caches with zero required model weights; optional deterministic Harrier embedding indexing (`eidos-ai[semantic]` local ONNX via `CMP-SEMANTIC-EMBEDDING-ENGINE`, or explicit user-configured self-hosted deterministic Harrier HTTP embedding via `context.semantic.remote_embed_url` / `EIDOS_SEMANTIC_REMOTE_EMBED_URL`) is strictly opt-in, fails open to 100% deterministic FTS5 BM25 on retrieval queries when absent or unreachable, and fails closed only on explicit opt-in `remote_embed_docs=True` document sync.
3. **Structured Substrate Output**: All inspection commands (`context`, `validate`, `drift`, `index`, `spec`, `delta`) must expose deterministic `--json` outputs with stable schemas so external agents can parse and act upon them reliably.
4. **Automated Verification**: Verified by automated test `tests/test_policy_zero_ai.py` enforcing that zero generative LLM SDK dependencies exist in package manifests, zero generative LLM SDK imports exist in `src/eidos/`, and no hardcoded generative LLM inference API endpoints exist in runtime source code.
