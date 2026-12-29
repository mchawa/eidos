---
type: tech/component
id: CMP-SPEC-PARSER
title: SpecParser
container: CNT-EIDOS-CORE
status: active
source_path:
  - src/eidos/core/spec/parser.py
  - src/eidos/core/spec/markdown_blocks.py
invariants:
  - id: INV-MARKDOWN-LINEAR-TIME-SCANNING
    rule: "Unified CommonMark fenced/indented block and inline code-span scanning in src/eidos/core/spec/markdown_blocks.py (shared across markdown_dialect.py, mermaid_validator.py, memory/format.py, and managed_block.py) MUST execute in strictly linear O(N) time (< 250ms on 20k+ char adversarial inputs) without catastrophic regex backtracking."
    test_binding: "tests/test_phase3_markdown_blocks.py::test_inv_markdown_linear_time_scanning"
---
# Component: SpecParser

## Responsibility
Extracts and serializes YAML frontmatter and strict Eidos Markdown body prose from `.md` specification files using Rust-backed `fastyaml-rs` (`fast_yaml`), `markdown-it-py` (CommonMark 0.31.2 + GFM tables + strikethrough), linear-time CommonMark block/code-span scanning (`markdown_blocks.py`), and block-scalar-safe frontmatter splitting.

## Key Responsibilities & Collaborators
- **Fast YAML Deserialization, Inline Comment Splitting & Local `$defs` Resolution**: Wraps `fast_yaml` in safe loader/dumper helpers (`safe_load_yaml`, `safe_dump_yaml`) with consistent `YamlError` diagnostics, stripping trailing `None` documents emitted when single-document YAML streams end with a trailing `---` or `...` marker, splits single-line YAML values from trailing `#` comments with quote/apostrophe/flow-depth awareness (`split_yaml_inline_comment`), and resolves local `#/$defs/...` JSON Schema references via a cycle-safe loop merging sibling keys (`resolve_local_schema_ref`).
- **Unified Linear-Time CommonMark Block & Inline Code-Span Scanner (`markdown_blocks.py`, `INV-MARKDOWN-LINEAR-TIME-SCANNING`)**: Provides the single canonical `O(N)` CommonMark line-splitting, fence-matching (`is_matching_fence_close(..., max_indent: int | None = 3)` enforcing CommonMark §4.5 `<= 3` visual-column closing-fence indentation so 4+ spaces, tabs, and space+tab lines remain code content), container-stack inline tilde neutralization (`neutralize_inline_tilde_spans` tracking `>` blockquotes, bullet/ordered list content-column offsets, 4-column tab stops, and thematic-break guards so nested Mermaid `~~~...~~~` blocks are never mangled), blockquote-prefix stripping, `markdown-it-py` token walking, code-block range extraction/masking, and backtick inline code-span escaping engine (`MarkdownFenceBlock`, `split_commonmark_lines`, `normalize_commonmark_newlines`, `match_fence_open`, `is_matching_fence_close`, `neutralize_inline_tilde_spans`, `strip_blockquote_prefix`, `parse_commonmark_tokens`, `iter_tokens_with_blockquote_depth`, `is_fence_token_closed`, `iter_markdown_fence_blocks`, `extract_code_block_line_ranges`, `find_code_block_line_ranges`, `mask_commonmark_code_blocks`, `iter_unmasked_lines`, `iter_inline_code_spans`, `escape_outside_inline_code`, `escape_pipes_outside_backticks`) shared across `parser.py`, `CMP-SPEC-VALIDATOR` (`markdown_dialect.py`), `CMP-MERMAID-VALIDATOR` (`mermaid_validator.py`), `CMP-MEMORY-ENGINE` (`memory/format.py`), and `CMP-AGENT-ONBOARDING` (`managed_block.py`), eliminating duplicated ad-hoc regex code-span/fence scanners and $O(N^2)$/$O(N^3)$ ReDoS vectors.
- **Frontmatter Separation & Fence-Aware Eidos Markdown Section/Comment/Block Scanning (`parser.py`)**: Splits leading `---` YAML frontmatter blocks from Markdown body content (`split_frontmatter_and_body`, `extract_frontmatter`, `resolve_spec_line_offset`) without misinterpreting `---` thematic breaks inside multiline YAML block scalars or Markdown prose, delegates `parse_markdown_tokens`, `match_markdown_fence_open`, `strip_markdown_comments`, `strip_markdown_fenced_blocks`, `scan_markdown_h2_sections`, and `_first_prose_paragraph` directly onto `markdown_blocks.py` (removing duplicated `_MD_PARSER` and regex fence scanners so bullet-nested, blockquote-nested, and 4-space-inner fences work uniformly in `O(N)` time without swallowing document tails after `<!--`), and extracts first-paragraph or full-section summaries and `**Label**:` bullets (`extract_markdown_section_summary`).
- **Resilient `SpecDocument` Hydration & Root `system.md` Detection**: Produces normalized `SpecDocument` instances (`parse_spec_file`, `dump_spec_document`) backed by `CMP-DOMAIN-MODELS`, catching `UnicodeDecodeError` and `OSError` cleanly into structured `SpecDocument.parse_errors` instead of crashing catalog loads, and exposes the canonical root `system.md` predicate (`is_root_system_spec_file`, excluding `memory/` and nested `design/systems/*/system.md` paths).

## Public Surface
- `parse_spec_file(file_path: Path) -> SpecDocument`
- `split_frontmatter_and_body(content: str) -> tuple[str | None, str]`, `extract_frontmatter(content: str) -> tuple[dict | None, str, str | None]`, `resolve_spec_line_offset(file_path: Path | None, body_line: int) -> int`
- `is_root_system_spec_file(file_path: Path) -> bool`
- `parse_markdown_tokens(text: str) -> list[Token]`, `match_markdown_fence_open(line: str, *, max_indent: int | None = None) -> tuple[str, int, str] | None`
- `strip_markdown_comments(text: str) -> str`, `strip_markdown_fenced_blocks(text: str) -> str`, `scan_markdown_h2_sections(body: str) -> tuple[list[tuple[str, str]], bool]`, `extract_markdown_section_summary(body: str, heading_pattern: str, *, bullet_label_pattern: str | None = None, first_paragraph_only: bool = True) -> str`
- `MarkdownFenceBlock`, `split_commonmark_lines`, `normalize_commonmark_newlines`, `match_fence_open`, `is_matching_fence_close(line: str, fence_char: str, min_len: int, *, max_indent: int | None = 3) -> bool`, `neutralize_inline_tilde_spans`, `strip_blockquote_prefix`, `parse_commonmark_tokens`, `iter_tokens_with_blockquote_depth`, `is_fence_token_closed`, `iter_markdown_fence_blocks`, `extract_code_block_line_ranges`, `find_code_block_line_ranges`, `mask_commonmark_code_blocks`, `iter_unmasked_lines`, `iter_inline_code_spans`, `escape_outside_inline_code`, `escape_pipes_outside_backticks`
- `split_yaml_inline_comment(val_part: str) -> tuple[str, str]`, `resolve_local_schema_ref(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]`
- `dump_spec_document(frontmatter: dict, body: str) -> str`
- `safe_load_yaml(stream_or_str) -> Any`, `safe_dump_yaml(data: Any) -> str`, `YamlError`

## Design Constraints & Operational Notes
- **Root `system.md` Placeholder Handling**: Scopes the 0-byte `SYS-UNINITIALIZED` placeholder exemption strictly to the root `eidos/system.md` file prior to initial authoring.
