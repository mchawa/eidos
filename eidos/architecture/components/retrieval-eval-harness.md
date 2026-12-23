---
type: tech/component
id: CMP-RETRIEVAL-EVAL-HARNESS
title: RetrievalEvalHarness
container: CNT-EIDOS-INDEX
status: active
source_path: src/eidos/core/index/eval_harness.py
---
# Component: RetrievalEvalHarness

## Responsibility
Executes deterministic, zero-AI-call Git-history commit replay evaluation (`evaluate_retrieval_from_git_history`) over a strictly read-only SQLite connection (`PRAGMA query_only = ON`) to quantify spec-to-code vocabulary alignment (`Recall@K`, `MRR`, `Hit@Budget`, `context_component_recall`, `context_file_recall`), rank `blind_spot_components`, and optionally compare lexical FTS5 BM25 against Harrier ONNX Hybrid RRF (`--compare-semantic`) without mutating `index.db` or the working tree.

## Key Responsibilities & Collaborators
- **Monorepo-Safe Git History Mining & Commit Filtering (`DEC-INDEX-GIT-REPLAY-RETRIEVAL-EVAL`, `INV-INDEX-GIT-REPLAY-EVAL`)**: Mines bounded non-merge history via `git -c core.quotepath=false -c diff.relative=false log --no-merges --name-only HEAD -- .` (`cwd=resolved_root`), strips `subproject_prefix` in nested monorepo sub-projects while excluding nested child sub-project prefixes (`discover_nested_subproject_prefixes` with `repo_config`), resolves ground-truth active file ownership (`is_active_entity_status`, `resolve_unindexed_file_owners` prioritizing `CMP-*` ahead of `CNT-*`), filters out bulk commits (`> max_files_per_commit`), trivial/release subjects, deleted files, and commits touching zero currently-owned non-test source files, and normalizes conventional-commit subjects (`normalize_eval_query`) preserving scope tokens.
- **Strictly Read-Only Replay & Single-Pass Semantic Comparison**: Opens a dedicated `PRAGMA query_only = ON` SQLite connection for the replay loop, scopes `execute_fts_query` via `exclude_types=("delta/mutation", "agent/memory", "product/exploration")` with `eidos_dir=None` so SpecDelta titles never contaminate `search` metrics and inline semantic refreshes never run, calls `build_tiered_context_slice(..., persist_memory_freshness=False, query_embedding=..., conn=ro_conn)` so `memory_freshness_cache` is never mutated during replay, and precomputes each unique commit query embedding once when `--compare-semantic` is active (degrading gracefully with `semantic_unavailable` when embeddings or runtime are absent).
- **Blind-Spot Component Diagnostics**: Aggregates per-component hit/miss rates across ground-truth commits (`>= 2` commits) and ranks `blind_spot_components` by lowest context recall and highest miss count alongside sample missed commit subjects.

## Public Surface
- `RetrievalEvalReport`
- `DEFAULT_EVAL_WINDOW_COMMITS`, `DEFAULT_EVAL_MAX_FILES`, `DEFAULT_EVAL_TOP_K`, `DEFAULT_EVAL_MIN_HISTORY`, `EVAL_SEARCH_EXCLUDE_TYPES`
- `normalize_eval_query(subject: str) -> str`
- `evaluate_retrieval_from_git_history(index: Any, *, window_commits: int = 100, max_files_per_commit: int = 15, top_k: int = 5, tier: str = "guardrails", use_semantic: bool | None = None, compare_semantic: bool = False, encode_fn: Callable[[str], Any] | None = None) -> RetrievalEvalReport`

## Design Constraints & Operational Notes
- **Upper-Bound Vocabulary-Alignment Framing**: Replaying commit subjects against the current synced index measures vocabulary alignment and upper-bound localization (subject to hindsight vocabulary from post-commit prose and symbols), with zero external LLM calls (`POL-ZERO-AI-CALL-DEPENDENCY`).
