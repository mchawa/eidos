---
type: delta/mutation
id: DLT-2026-216-MIGRATE-TS-TEST-SPANS-TO-SGROOT-4C1A
title: Migrate TS/JS Test Call Scanner in ast/test_spans.py to Tree-Sitter SgRoot
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the last hand-rolled JS/TS char-by-char lexer in src/eidos/core/index/ast/test_spans.py (~450 LOC across _build_js_regex_end_map, _skip_js_template_literal, _skip_js_balanced_parens, _parse_js_str_lit, _parse_ts_test_call_head, _collect_ts_span_titles, and scan_and_strip_ts_calls) by replacing it with Tree-sitter SgRoot call_expression AST queries (selecting tsx vs. typescript with minimal parse errors), preserving exact disabled/suite stripping and active/all title extraction semantics while guarding with Hypothesis property tests."
vcs:
  branch: main
  base_commit: 03ee453bb55a0c5c4adf5ffddc70571d4127ac39
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-AST-TS-TEST-SPANS-SGROOT
---
# SpecDelta: Migrate TS/JS Test Call Scanner in ast/test_spans.py to Tree-Sitter SgRoot
