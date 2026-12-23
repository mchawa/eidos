---
type: delta/mutation
id: DLT-2026-219-DSL-TOKENIZING-PARSERS-A7F2
title: Replace Ad-Hoc Contract DSL Regex Scanners with Stdlib Tokenizing Recursive-Descent Parsers
status: applied
intent:
  kind: enabler
  motivation: "Replace the five remaining ad-hoc regex and character-index contract DSL scanners (.proto, .graphql, .sql, .prisma, .avdl) in contracts/schema.py and contracts/parity.py with a single zero-dependency stdlib tokenizing recursive-descent module (src/eidos/core/spec/contracts/dsl_parsers.py), eliminating SQL string/dollar-quote spoofing, GraphQL custom schema root-type misses, Protobuf service/rpc scope leakage, Prisma string-literal spoofing, and Avro IDL char-array blanking while bringing contracts/schema.py below 1,200 LOC."
vcs:
  branch: main
  base_commit: 69d499ff88354a462c7912fa10f071904b212004
mutations:
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-CONTRACT-DSL-TOKENIZING-PARSERS
---
# SpecDelta: Replace Ad-Hoc Contract DSL Regex Scanners with Stdlib Tokenizing Recursive-Descent Parsers
