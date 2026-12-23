---
type: agent/memory
id: MEM-GUARD-AST-GREP-PY-SGROOT-AGAINST-8DAC
title: "Guard ast-grep-py SgRoot against PanicException, Invalid Kind, and C# 6-quote raw strings"
category: feedback
status: active
summary: "Allowlist SgRoot langs before parsing (avoids pyo3 PanicException), scope find_all(kind=...) to active grammar, normalize empty C# 6-quote raw strings to equal-length spaces, and check closing delimiters/case_pattern."
targets:
  entities:
    - CMP-AST-SYMBOL-INDEXER
    - CMP-CONTRACT-PARITY-VALIDATOR
    - CMP-HTTP-TOPOLOGY-LINKER
  paths:
    - src/eidos/core/index/ast/lexers.py
    - src/eidos/core/index/http/expr.py
    - src/eidos/core/spec/contracts/source_rpc.py
    - src/eidos/core/spec/contracts/source_cli.py
verified_at: "2026-12-10"
verified_commit: 3368dbe76c60415059d4206a29f31ca3d5648f7c
---
# Memory: Guard ast-grep-py SgRoot against PanicException, Invalid Kind, and C# 6-quote raw strings

## Guidance

When writing Tree-sitter AST extractors with ast-grep-py SgRoot: (1) Always validate the language string against an explicit allowlist before calling SgRoot(text, lang), because an unknown language triggers a Rust pyo3_runtime.PanicException (BaseException, not RuntimeError). (2) Scope node.find_all(kind=...) strictly to node kinds valid in the active grammar (for example, JavaScript lacks abstract_class_declaration and uses field_definition rather than public_field_definition); use recursive node.children() walks when querying across multiple grammars (such as '"comment" in node.kind()'). (3) Before calling SgRoot(..., 'csharp'), normalize unpaired empty 3-quote C# raw strings ('""""""') to same-length '""    ' (preserving real 6-quote raw strings even when both appear on the same line) to prevent tree-sitter-c-sharp from swallowing the rest of the file. (4) Verify closing delimiters like args.text().rstrip().endswith(')') alongside find(kind='ERROR') is None because Tree-sitter error recovery inserts MISSING tokens silently, and restrict Python case_clause string searches to case_pattern children so body strings are never extracted as match patterns.
