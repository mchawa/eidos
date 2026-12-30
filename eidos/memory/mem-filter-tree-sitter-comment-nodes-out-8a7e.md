---
type: agent/memory
id: MEM-FILTER-TREE-SITTER-COMMENT-NODES-OUT-8A7E
title: Filter Tree-sitter comment nodes out of is_named() children
category: feedback
status: active
summary: "Tree-sitter grammars mark comment, line_comment, and block_comment nodes as is_named() == True; always exclude comment kinds when indexing first named children or checking named-child arity."
targets:
  entities:
    - CMP-CONTRACT-PARITY-VALIDATOR
    - CMP-AST-SYMBOL-INDEXER
  paths:
    - src/eidos/core/spec/contracts/source_rpc.py
    - src/eidos/core/spec/contracts/source_parity.py
    - src/eidos/core/spec/contracts/source_cli.py
    - src/eidos/core/index/ast/visibility.py
    - src/eidos/core/index/ast/lexers.py
verified_at: "2026-12-30"
verified_commit: 9c8397a06a7d8363ad842436a11ec944eb5a8282
---
# Memory: Filter Tree-sitter comment nodes out of is_named() children

## Guidance

When inspecting ast-grep-py SgNode children in contract parity, HTTP, and AST extractors, never assume is_named() excludes comments. Prefer non_comment_named_children(node) from src/eidos/core/index/ast/lexers.py (or filter c.is_named() and c.kind() not in ('comment', 'line_comment', 'block_comment')) before indexing named[0] or checking len(named).

## Why

Across source_rpc.py, source_parity.py, and source_cli.py, inline comments before arguments or trailing decorators shifted named[0] and inflated len(named), silently dropping valid tRPC, MCP, WebSocket, and CLI symbols.
