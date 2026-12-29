---
type: tech/component
id: CMP-MERMAID-VALIDATOR
title: MermaidValidator
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/spec/mermaid_validator.py
  - src/eidos/core/spec/mermaid_syntax.py
invariants:
  - id: INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY
    rule: "CMP-LIFECYCLE-SCAFFOLDER must prioritize exact doc_id matches over filename stems in find_spec_by_id_or_path, guard find_references_to_spec against UnicodeDecodeError, ancestor 'deltas' paths, and archive/ explorations, enforce single-token quoting and round-trip value fidelity in _set_frontmatter_scalar, prune nested monorepo eidos/ subprojects in discover_repository_blueprint, and enforce ambient-stop git_stop and cmp- numeric slugs in create_spec; CMP-SPEC-VALIDATOR must unify SpecDelta .md exemption and deduplication across check_eidos_ref and check_dict_references, enforce strict spec-root placement invariants without prefix-slicing bypasses or 'src'-subdir false positives, and scope Mermaid bytecode caches to spec_root; and CMP-MERMAID-VALIDATOR must share pure-stdlib Mermaid syntax primitives (src/eidos/core/spec/mermaid_syntax.py) with CMP-PORTAL-GENERATOR, align extract_mermaid_blocks with spec/parser.py, align _validate_mermaid_structural with Mermaid 12.1.0, write bytecode via safe_fs, and keep duplicate uncached batch blocks from_cache=False."
    test_binding: "tests/test_catalog_scaffolder_validator_hardening.py::test_inv_catalog_scaffolder_and_mermaid_validator_parity"
---
# Component: MermaidValidator

## Responsibility
Extracts fenced `` ```mermaid `` and `~~~mermaid` blocks from Markdown specification bodies, provides canonical pure-stdlib Mermaid syntax primitives (`mermaid_syntax.py`) shared downward with `CMP-PORTAL-GENERATOR`, and validates Mermaid diagram syntax via in-process `quickjs-ng` `mermaid.parse()` execution against the standalone pinned `assets/mermaid/mermaid.min.js.gz` asset, backed by stateless SHA-256 SQLite caching (`mermaid_validation_cache`) and a conservative pure-Python structural fallback (`structural-v1`).

## Key Responsibilities & Collaborators
- **Markdown Mermaid Block Extraction & Lazy Line Offsets (`INV-SPEC-VALIDATION-AND-PARITY-HARDENING`, `INV-CATALOG-SCAFFOLDER-AND-MERMAID-VALIDATOR-PARITY`)**: Extracts fenced `` ```mermaid `` and `~~~mermaid` blocks (including case-insensitive language tags and optional preceding caption lines via `extract_mermaid_blocks`), delegating Markdown fence detection to `CMP-SPEC-PARSER` (`match_markdown_fence_open`), ignoring `<!-- ... -->` HTML comments and non-mermaid fenced code blocks, rejecting empty or unclosed blocks explicitly, and resolving exact 1-based `.md` file line offsets lazily only on validation failure (`resolve_markdown_line_offset`, aligned with `split_frontmatter_and_body` across UTF-8 BOMs, indented block-scalar rules, and post-frontmatter blank lines).
- **Shared Pure-Stdlib Mermaid Syntax Primitives (`mermaid_syntax.py`)**: Centralizes UTF-8 BOM/frontmatter stripping (`strip_mermaid_leading_bom_and_frontmatter`), quote-aware inline `%%` comment stripping (`strip_mermaid_inline_comment`), and delimiter-aware `;` statement splitting (`split_mermaid_statements`, ignoring single quotes and falling back when a double quote has no matching closer on the line so unmatched or apostrophe quotes cannot mask subsequent directives) as a core-tier leaf imported by both `mermaid_validator.py` and `portal/mermaid_sanitize.py`.
- **Thread-Safe Bounded QuickJS Execution & Safe Bytecode Caching**: Executes `mermaid.parse()` (`securityLevel: "strict"`) via a dedicated lock-serialized single worker thread in `quickjs-ng` with bounded memory/stack/time limits (`set_memory_limit`, `set_max_stack_size`, `set_time_limit`) against `get_mermaid_bundle_path()` (`CMP-ASSET-LOCATOR`), accelerating subsequent VM boots with symlink-safe atomic QuickJS bytecode caching (`safe_mkdir` / `safe_write_bytes` into `eidos/.cache/mermaid_parser.<digest12>.qjsbc`).
- **Stateless SHA-256 Caching & Structural Fallback (`INV-MERMAID-SPEC-VALIDATION`)**: Batch-validates unique diagram SHA-256 hashes (`validate_mermaid_blocks`, preserving `from_cache=False` across duplicate uncached blocks in the same batch) hydrated from `CMP-GRAPH-STORAGE` (`mermaid_validation_cache`, keyed by `engine_version` from `get_mermaid_engine_version()`) so unchanged diagrams incur 0 ms warm overhead and never import `quickjs`; degrades cleanly to a pure-Python structural validator (`structural-v1`) aligned with Mermaid 12.1.0 (handling UTF-8 BOM, multiline quoted labels, trailing `\"` labels, `;`-separated `subgraph`/`end` blocks, unclosed `%%{` directive rejection, and `zenuml` rejection).

## Public Surface
- `MERMAID_BUNDLE_VERSION`, `MERMAID_BUNDLE_SHA256`, `STRUCTURAL_FALLBACK_ENGINE_VERSION`
- `MermaidBlock`, `MermaidValidationResult`
- `extract_mermaid_blocks(body: str) -> list[MermaidBlock]`
- `resolve_markdown_line_offset(file_path: Path | None, body_line: int) -> int`
- `get_mermaid_engine_version() -> str`
- `validate_mermaid_diagram(code: str, *, cache_dir: Path | None = None) -> tuple[bool, str]`
- `validate_mermaid_blocks(blocks: Sequence[MermaidBlock], *, db_path: Path | None = None, cache_dir: Path | None = None, preloaded_cache: dict[str, tuple[bool, str]] | None = None) -> tuple[list[MermaidValidationResult], list[tuple[str, str, int, str]]]`
- `strip_mermaid_leading_bom_and_frontmatter(raw_code: str) -> str`, `strip_mermaid_inline_comment(line: str) -> str`, `split_mermaid_statements(line: str) -> list[str]`

## Design Constraints & Operational Notes
- **Core-Tier Isolation (`ARCH-EIDOS`, `INV-CORE-MODULAR-COMPONENT-COHESION`)**: Depends solely on `CMP-SPEC-PARSER`, `CMP-ASSET-LOCATOR`, `CMP-PROJECT-RESOLVER`, and `CMP-GRAPH-STORAGE` with zero imports from `src/eidos/portal/`, zero Node.js, and zero headless browser dependencies (`POL-ZERO-AI-CALL-DEPENDENCY`).
