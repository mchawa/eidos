---
type: tech/component
id: CMP-MEMORY-ENGINE
title: MemoryEngine
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/lifecycle/memory/__init__.py
  - src/eidos/core/lifecycle/memory/format.py
  - src/eidos/core/lifecycle/memory/overlaps.py
decisions:
  - id: DEC-MEMORY-CAPTURE-ERGONOMICS-AND-ADVISORY-SURFACING
    title: "Low-Friction Auto-Anchored Memory Capture, Presentation-Tier --from-diff Isolation, and Strictly Non-Blocking Drift/Doctor Memory Advisories"
    decision: "Make summary optional in add_memory (deterministically auto-derived from guidance or title within 220 chars), automatically infer owning CMP-*/CNT-* entities via infer_memory_entities_for_paths when auto_entities=True, provide update_memory for in-place active/draft editing with lossless raw section preservation and re-verification, keep --from-diff Git diff collection inside CMP-CLI-MEMORY-COMMANDS (presentation tier) rather than importing eidos.vcs inside CNT-EIDOS-CORE, surface clipped guidance in guardrails context slices behind Stage 0 memory-first pruning, and expose diff-scoped affected_memories in eidos drift and checks.team_memories in eidos doctor strictly outside blocking gates and --fail-on-warnings."
    rationale: "Reduces capture friction from five mandatory flags to --title + --guidance/--from-diff, delivers actionable guidance on default guardrails context slices with 0% architectural eviction, preserves acyclic CNT-EIDOS-CORE -> CNT-EIDOS-VCS boundaries (ARCH-EIDOS.import_boundaries), and keeps team memory staleness strictly advisory across every CI gate."
    rejected_alternatives:
      - option: "Import eidos.vcs.diff directly inside CMP-MEMORY-ENGINE for --from-diff"
        reason_rejected: "Couples CNT-EIDOS-CORE to CNT-EIDOS-VCS unnecessarily when CMP-CLI-MEMORY-COMMANDS already orchestrates presentation-tier CLI arguments."
      - option: "Escalate stale or expired affected_memories under eidos drift --fail-on-warnings or fail eidos doctor"
        reason_rejected: "Violates INV-AGENT-MEMORY-SCHEMA-ISOLATION and INV-DRIFT-MEMORY-FILE-ISOLATION; advisory operational notes must never block CI pipelines."
      - option: "Re-extract guidance/why via whitespace-collapsing extract_memory_sections during update_memory"
        reason_rejected: "Destroys multiline AsciiDoc code blocks and lists in untouched sections when updating only one field."
    graduated_from: DLT-2026-182-IMPROVE-TEAM-MEMORY-ACTIVATION-9398
---
# Component: MemoryEngine

## Responsibility
Manages the Git-native team operational memory lifecycle (`type: agent/memory`, `MEM-*`) under `eidos/memory/` and `eidos/memory/archive/` across three cohesive submodules (`memory/__init__.py` facade & CRUD/verify/archive/promote orchestration, `memory/format.py` Eidos Markdown sanitization, summary derivation & field validation, and `memory/overlaps.py` BM25/semantic overlap detection & auditing): collision-resistant ID generation, optional summary auto-derivation, deterministic path-to-entity auto-anchoring (`infer_memory_entities_for_paths`), in-place editing (`update_memory`), strict Eidos Markdown sanitization, calibrated duplicate and formal-spec overlap detection, freshness verification, non-blocking auditing, archiving, and graduation into formal `DEC-*`, `INV-*`, or `POL-*` specifications (`DEC-CORE-MEMORY-ENGINE-SANITIZER-AND-OVERLAP`, `DEC-MEMORY-CAPTURE-ERGONOMICS-AND-ADVISORY-SURFACING`).

## Key Responsibilities & Collaborators
- **Collision-Resistant IDs, Auto-Anchoring, In-Place Updates & Strict Eidos Markdown Sanitization (`INV-MEMORY-LIFECYCLE-AND-SANITIZER`, `INV-MARKDOWN-DIALECT-ENFORCEMENT`, `DEC-MEMORY-CAPTURE-ERGONOMICS-AND-ADVISORY-SURFACING`)**: Generates word-boundary-trimmed `MEM-<SLUG>-<4HEX>` identifiers with on-disk re-roll across active and archived directories (`generate_memory_id`), auto-derives concise single-line summaries (`<= 220` chars) from `guidance` or `title` via shared `strip_markdown_fenced_blocks` / `strip_markdown_comments` when `summary` is omitted on `add_memory`, resolves active owning `CMP-*`/`CNT-*` entities deterministically from paths/globs via synced `index.db` (`infer_memory_entities_for_paths` using `expand_brace_globs`, `normalize_rel_path`, and `is_active_entity_status` to exclude deprecated/retired/archived specs, enabled by default via `auto_entities=True`), supports lossless in-place editing and re-verification of active/draft entries via `update_memory` (scanning raw H2 sections via `scan_markdown_h2_sections` and rejecting archived/promoted entries and personal `category: user` via `_validate_memory_fields`), normalizes Markdown headings, 1–2 char Setext underlines (`=`/`==`/`-`/`--`), 4-column visual-width tab-expanded indented code blocks, opening-fence-aware `is_matching_fence_close` closing fences, horizontal rules, list indents, nested generics, HTML titles, multiline HTML blocks, inline tilde spans, and raw HTML outside backticks into strict Eidos Markdown (`sanitize_memory_markdown_body`), and validates and persists every write against `agent/memory.schema.yaml` via `_persist_validated_memory_doc` before touching disk.
- **Calibrated Overlap Detection & Active-Target Promotion Resolution**: Detects potential duplicate memories and formal `POL-*`/`INV-*` spec overlaps (`detect_memory_overlaps`) using pre-computed `spec_embeddings` BLOBs (`_load_normalized_spec_embeddings` with lazy `numpy` and pure-Python `math.fsum` cosine fallback so zero-ML machines still score pulled snapshots semantically, falling back cleanly to BM25 whenever stored embeddings are stale or mismatched against active specs, `DUP_MEMORY_SEMANTIC_THRESHOLD = 0.56`, `SPEC_OVERLAP_SEMANTIC_THRESHOLD = 0.59`, encoding at most 1 candidate query via `encode_semantic_query`—supporting local ONNX or opt-in self-hosted remote Harrier `/v1/embed` fallback—and never re-embedding the corpus on the fly) with instant FTS5 BM25 plus corpus-size-independent lexical token Dice/query-coverage fallback (`DUP_MEMORY_BM25_THRESHOLD = 13.5`, `SPEC_OVERLAP_BM25_THRESHOLD = 26.0`, `DUP_MEMORY_LEXICAL_DICE_THRESHOLD = 0.55`, `SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD = 0.50`, `SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD = 0.70`, ensuring small repositories catch exact duplicates and formal spec overlaps reliably), and resolves active standalone (`POL-*`) and child (`INV-*` verifying active parent spec status, embedded `DEC-*` verifying active decision status via `is_active_entity_status`) graduation targets (`resolve_promotion_target`, `promote_memory`).
- **Freshness Verification, Archiving & Non-Blocking Audits (`INV-LIFECYCLE-AND-DELTA-HARDENING`)**: Delegates deterministic freshness computation to `CMP-TIERED-CONTEXT-COMPRESSOR` (`evaluate_memory_freshness`, `resolve_memory_freshness_batch`), stops ancestor symlink walks cleanly at `eidos/memory` via `check_not_symlink`, refreshes `verified_at` and `verified_commit` (`verify_memory` via `read_git_head_sha`), transitions retired notes to `eidos/memory/archive/` (`archive_memory` via `resolve_safe_archive_dest`, checking `is_symlink` before path resolution and enforcing archive-root containment across primary and fallback filenames), and compiles strictly non-blocking freshness, untargeted/global targeting, duplicate, and spec-overlap reports (`audit_memories`).

## Public Surface
- `VALID_MEMORY_CATEGORIES`, `VALID_MEMORY_STATUSES`, `VALID_MEMORY_PROMOTE_KINDS`, `is_active_entity_status`
- `DUP_MEMORY_BM25_THRESHOLD`, `SPEC_OVERLAP_BM25_THRESHOLD`, `DUP_MEMORY_SEMANTIC_THRESHOLD`, `SPEC_OVERLAP_SEMANTIC_THRESHOLD`
- `DUP_MEMORY_LEXICAL_DICE_THRESHOLD`, `SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD`, `SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD`
- `generate_memory_id(title: str, eidos_dir: Path | None = None, *, max_slug_len: int = 36) -> tuple[str, str]`
- `sanitize_memory_markdown_body(raw_text: str) -> str`
- `infer_memory_entities_for_paths(eidos_dir: Path, paths: Sequence[str]) -> list[str]`
- `find_memory_by_id_or_path(eidos_dir: Path, target: str, *, include_archived: bool = True) -> Path`
- `resolve_promotion_target(eidos_dir: Path, spec_id: str, *, kind: str | None = None) -> dict[str, Any]`
- `detect_memory_overlaps(eidos_dir: Path, title: str, summary: str, *, exclude_id: str | None = None, use_semantic: bool = True) -> dict[str, list[dict[str, Any]]]`
- `add_memory(...) -> dict[str, Any]`, `update_memory(...) -> dict[str, Any]`, `list_memories(...) -> list[dict[str, Any]]`, `search_memories(...) -> list[dict[str, Any]]`, `show_memory(...) -> dict[str, Any]`
- `verify_memory(...) -> dict[str, Any]`, `archive_memory(...) -> dict[str, Any]`, `promote_memory(...) -> dict[str, Any]`, `audit_memories(...) -> dict[str, Any]`

## Design Constraints & Operational Notes
- **Deterministic Offline Execution (`POL-ZERO-AI-CALL-DEPENDENCY`)**: Zero generative LLM API calls; never triggers full-corpus ONNX embedding during `add_memory` or `audit_memories`, and fails open cleanly to deterministic FTS5 BM25/lexical matching when local ONNX and opt-in self-hosted remote Harrier query embedding are absent or unreachable.
