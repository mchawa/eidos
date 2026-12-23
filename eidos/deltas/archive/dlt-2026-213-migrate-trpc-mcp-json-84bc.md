---
type: delta/mutation
id: DLT-2026-213-MIGRATE-TRPC-MCP-JSON-84BC
title: "Migrate tRPC, MCP, JSON-RPC, and Polyglot CLI Parity to Tree-Sitter and Decompose source_contract_parity"
status: applied
intent:
  kind: enabler
  motivation: "Complete the Tree-sitter AST migration and modular decomposition of CMP-CONTRACT-PARITY-VALIDATOR deferred by DLT-2026-212-HARDEN-ARCHITECTURE-WITH-WORKSPACECONTEXT-346E: replace the remaining regex and manual character-scanning extractors in source_contract_parity.py (tRPC routers, MCP tools/resources/prompts, JSON-RPC dispatch, and Go/Rust/Node/C# polyglot CLI contracts) with ast-grep-py SgRoot / Python AST queries, and split the 2,067-LOC module into three acyclic <1,200-LOC modules with 100% facade re-export parity."
vcs:
  branch: main
  base_commit: 2979ac4b4a4240ae1576a6957cd391a4c7455a92
mutations:
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-CONTRACT-PARITY-RPC-CLI-AST-DECOMPOSITION
---
# SpecDelta: Migrate tRPC, MCP, JSON-RPC, and Polyglot CLI Parity to Tree-Sitter and Decompose source_contract_parity
