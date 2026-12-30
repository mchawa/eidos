---
type: agent/memory
id: MEM-NEVER-LIST-PRIVATE-UNDERSCORE-2239
title: Never list private underscore symbols in Python facade __all__
category: feedback
status: active
summary: "When re-exporting symbols from decomposed internal submodules on a Python facade module, use PEP 484 redundant alias imports (from mod import _sym as _sym) instead of putting underscore-prefixed names in __all__."
targets:
  entities:
    - CMP-AST-SYMBOL-INDEXER
    - CMP-HTTP-TOPOLOGY-LINKER
    - CMP-INCREMENTAL-SYNC-ENGINE
    - CMP-MEMORY-ENGINE
    - CMP-SEMANTIC-EMBEDDING-ENGINE
    - CMP-CLI-INDEX-COMMANDS
    - CMP-GRAPH-STORAGE
  paths:
    - src/eidos/core/index/ast/preprocess.py
    - src/eidos/core/index/semantic/__init__.py
    - src/eidos/core/index/sync/__init__.py
    - src/eidos/core/index/http/ast_http.py
    - src/eidos/core/lifecycle/memory/__init__.py
    - src/eidos/core/index/graph/storage.py
    - src/eidos/cli/index_commands.py
verified_at: "2026-12-30"
verified_commit: 9c8397a06a7d8363ad842436a11ec944eb5a8282
---
# Memory: Never list private underscore symbols in Python facade __all__

## Guidance

When re-exporting symbols from decomposed internal submodules on a Python facade module, use PEP 484 redundant alias imports (from mod import _sym as _sym) instead of putting underscore-prefixed names in __all__. Never place private helpers or mutable globals inside __all__.

## Why

src/eidos/core/index/ast/visibility.py (_evaluate_symbol_visibility and _evaluate_boundary_export) treats every name listed in __all__ as is_public=True and is_boundary_export=True. Listing private underscore symbols in __all__ promotes internal helpers into public API/boundary exports, pollutes specs_fts.symbols and repo-map, and turns private edits into structural drift triggers.
