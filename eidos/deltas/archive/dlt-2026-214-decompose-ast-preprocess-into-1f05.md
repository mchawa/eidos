---
type: delta/mutation
id: DLT-2026-214-DECOMPOSE-AST-PREPROCESS-INTO-1F05
title: Migrate ast_preprocess Scanners to Tree-Sitter and Decompose into Acyclic Submodules
status: applied
intent:
  kind: enabler
  motivation: "Eliminate the remaining fragile text/regex scanners inside src/eidos/core/index/ast_preprocess.py (2,759 LOC, 85 re.* calls) and complete its <1,200-LOC decomposition deferred by DLT-2026-212-HARDEN-ARCHITECTURE-WITH-WORKSPACECONTEXT-346E: delete the 211 LOC of dead TS HTTP text scanners, replace char-by-char header scanning, 17-language comment blanking, and regex-based visibility re-parsing with ast-grep-py SgRoot AST node queries, restrict regexes strictly to pre-parse fixups and single-token/formatting patterns, and split ast_preprocess.py into acyclic <1,200-LOC modules (ast_lexers.py, ast_signatures.py, ast_visibility.py, and thin ast_preprocess.py facade) with 100% re-export parity."
vcs:
  branch: main
  base_commit: aa5c30ba747c8e4bb818730abd2f393e581b0daa
mutations:
  - operation: modify
    target: CMP-AST-SYMBOL-INDEXER
  - operation: modify
    target: CAP-AST-CODE-GRAPH
  - operation: add
    target: INV-AST-PREPROCESS-DECOMPOSED-FACADE
---
# SpecDelta: Migrate ast_preprocess Scanners to Tree-Sitter and Decompose into Acyclic Submodules
