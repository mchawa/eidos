---
type: delta/mutation
id: DLT-2026-212-HARDEN-ARCHITECTURE-WITH-WORKSPACECONTEXT-346E
title: "Harden Architecture with WorkspaceContext, Tree-Sitter Extractors, Canonical Primitives, and Property Tests"
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the four recurring sources of architectural fragility surfaced across v40-v44 bug hunts: (1) symlink containment, monorepo nested_prefixes isolation, and explicit Git ref scoping enforced by convention at 15+ call sites instead of by construction via a single validated WorkspaceContext; (2) brittle regex and character-scanning heuristics over Turing-complete languages in HTTP endpoint/auth and contract-parity extractors despite ast-grep-py (Tree-sitter) already being bundled; (3) duplicated cross-cutting primitives for symlink checks, path/glob/literal-route matching, Rust/TS visibility, and portal relative spec resolution across backend and frontend; and (4) point-in-time regression tests without property-based fuzzing over the containment, glob, visibility, and spec-resolution invariants."
vcs:
  branch: main
  base_commit: 1d70bff375be8c47a431e0b2f5c3d730d707c81c
mutations:
  - operation: modify
    target: CMP-PROJECT-RESOLVER
  - operation: modify
    target: CMP-SPEC-VALIDATOR
  - operation: modify
    target: CMP-DRIFT-DETECTOR
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CMP-HTTP-TOPOLOGY-LINKER
  - operation: modify
    target: CMP-CONTRACT-PARITY-VALIDATOR
  - operation: modify
    target: CMP-TIERED-CONTEXT-COMPRESSOR
  - operation: modify
    target: CMP-PORTAL-ASSETS
  - operation: modify
    target: CAP-LIVING-SPEC-ENGINE
  - operation: add
    target: INV-WORKSPACE-CONTEXT-BOUNDARY
  - operation: add
    target: INV-CANONICAL-CROSS-CUTTING-PRIMITIVES
  - operation: modify
    target: CAP-LIVING-WEB-PORTAL
  - operation: add
    target: INV-PORTAL-CANONICAL-SPEC-PATH-RESOLUTION
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-TREESITTER-HTTP-AND-CONTRACT-EXTRACTORS
---
# SpecDelta: Harden Architecture with WorkspaceContext, Tree-Sitter Extractors, Canonical Primitives, and Property Tests
