---
type: delta/mutation
id: DLT-2026-220-DECOMPOSE-SPEC-VALIDATOR-C3E9
title: Decompose SpecValidator into Acyclic Reference and Test-Binding Modules and Slim High-LOC Core Functions
status: applied
intent:
  kind: enabler
  motivation: "Decompose the 2,012-line src/eidos/core/spec/validator.py monolith (the highest-churn backend module) into three strictly acyclic < 1,200 LOC modules (validator.py, references.py, test_bindings.py) while keeping 100% backwards-compatible SpecValidator facade parity, and extract focused in-file helpers from the three largest Python functions (> 500 LOC) across ast/indexer.py, portal/generator.py, and http/ast_http.py."
vcs:
  branch: main
  base_commit: 08ba1a0598fef6cfebe2e47e7838660fd58c4a76
mutations:
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-SPEC-VALIDATOR-MODULAR-DECOMPOSITION
---
# SpecDelta: Decompose SpecValidator into Acyclic Reference and Test-Binding Modules and Slim High-LOC Core Functions
