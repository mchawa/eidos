---
type: agent/memory
id: MEM-GATE-RUST-LIFETIME-SINGLE-QUOTE-38E7
title: Gate Rust lifetime single-quote heuristics strictly to Rust
category: feedback
status: archived
summary: "Only invoke _looks_like_rust_lifetime_at in balanced paren/brace scanners (_find_body_brace_outside_parens, _extract_balanced_call_args) when the file language is explicitly Rust (lang == 'rust' / is_rust=True), and..."
targets:
  entities:
    - CMP-AST-SYMBOL-INDEXER
    - CMP-HTTP-TOPOLOGY-LINKER
  paths:
    - src/eidos/core/index/ast/preprocess.py
    - src/eidos/core/index/http/expr.py
verified_at: "2026-12-10"
verified_commit: befffc5a1903fdb83b90356624a542d19d34d407
---
# Memory: Gate Rust lifetime single-quote heuristics strictly to Rust

## Guidance

Only invoke _looks_like_rust_lifetime_at in balanced paren/brace scanners (_find_body_brace_outside_parens, _extract_balanced_call_args) when the file language is explicitly Rust (lang == 'rust' / is_rust=True), and require not _has_non_lifetime_single_quote(rest) so single-quoted strings after commas or plus signs are never treated as Rust lifetimes.

## Why

Running Rust lifetime heuristics on Python, TypeScript, Java, Kotlin, or C# misclassifies single-quoted strings like ['v1', 'admin ) x'] or 'Billing' + 'v2 ) API' as Rust lifetimes, prematurely closing balanced call/header scans and dropping FastAPI/Flask route metadata or leaking function bodies into signatures.

## Archive Note

Retired: hand-rolled balanced scanners (_looks_like_rust_lifetime_at, _has_non_lifetime_single_quote, _find_body_brace_outside_parens, _extract_balanced_call_args) were replaced by Tree-sitter SgRoot comment/AST scanning in src/eidos/core/index/ast/lexers.py and src/eidos/core/index/http/expr.py.
