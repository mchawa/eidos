---
type: tech/component
id: CMP-SPEC-PARSER
title: SpecParser
container: CNT-EIDOS-CORE
status: active
source_path: src/eidos/core/spec/parser.py
---
# Component: SpecParser

## Responsibility
Extracts and serializes YAML frontmatter and strict Eidos Markdown body prose from `.md` specification files using Rust-backed `fastyaml-rs` (`fast_yaml`), `markdown-it-py` (CommonMark 0.31.2 + GFM tables + strikethrough), and block-scalar-safe frontmatter splitting.

## Key Responsibilities & Collaborators
- **Fast YAML Deserialization, Inline Comment Splitting & Local `$defs` Resolution**: Wraps `fast_yaml` in safe loader/dumper helpers (`safe_load_yaml`, `safe_dump_yaml`) with consistent `YamlError` diagnostics, stripping trailing `None` documents emitted when single-document YAML streams end with a trailing `---` or `...` marker, splits single-line YAML values from trailing `#` comments with quote/apostrophe/flow-depth awareness (`split_yaml_inline_comment`), and resolves local `#/$defs/...` JSON Schema references via a cycle-safe loop merging sibling keys (`resolve_local_schema_ref`).
- **Frontmatter Separation & Fence-Aware Eidos Markdown Section/Comment/Block Scanning**: Splits leading `---` YAML frontmatter blocks from Markdown body content (`split_frontmatter_and_body`, `extract_frontmatter`, `resolve_spec_line_offset`) without misinterpreting `---` thematic breaks inside multiline YAML block scalars or Markdown prose, exposes the canonical `markdown-it-py` tokenizer (`parse_markdown_tokens`) matching the Portal's `markdown-it` configuration, provides the canonical CommonMark fenced-code opener `match_markdown_fence_open` (shared across `CMP-SPEC-PARSER`, `CMP-MEMORY-ENGINE`, and `CMP-AGENT-ONBOARDING`, rejecting both backtick info-string backticks and inline `~~~...~~~` spans), strips pure `<!-- ... -->` HTML comments outside fenced code blocks and inline code spans (`strip_markdown_comments`), strips matched `` ``` `` and `~~~` fenced code blocks with CommonMark `>=` closing fence lengths (`strip_markdown_fenced_blocks`), scans `## Heading` sections while ignoring fenced code and comment blocks (`scan_markdown_h2_sections`), and extracts first-paragraph or full-section summaries and `**Label**:` bullets (`extract_markdown_section_summary`).
- **Resilient `SpecDocument` Hydration & Root `system.md` Detection**: Produces normalized `SpecDocument` instances (`parse_spec_file`, `dump_spec_document`) backed by `CMP-DOMAIN-MODELS`, catching `UnicodeDecodeError` and `OSError` cleanly into structured `SpecDocument.parse_errors` instead of crashing catalog loads, and exposes the canonical root `system.md` predicate (`is_root_system_spec_file`, excluding `memory/` and nested `design/systems/*/system.md` paths).

## Public Surface
- `parse_spec_file(file_path: Path) -> SpecDocument`
- `split_frontmatter_and_body(content: str) -> tuple[str | None, str]`, `extract_frontmatter(content: str) -> tuple[dict | None, str, str | None]`, `resolve_spec_line_offset(file_path: Path | None, body_line: int) -> int`
- `is_root_system_spec_file(file_path: Path) -> bool`
- `parse_markdown_tokens(text: str) -> list[Token]`, `match_markdown_fence_open(line: str, *, max_indent: int | None = None) -> tuple[str, int, str] | None`
- `strip_markdown_comments(text: str) -> str`, `strip_markdown_fenced_blocks(text: str) -> str`, `scan_markdown_h2_sections(body: str) -> tuple[list[tuple[str, str]], bool]`, `extract_markdown_section_summary(body: str, heading_pattern: str, *, bullet_label_pattern: str | None = None, first_paragraph_only: bool = True) -> str`
- `split_yaml_inline_comment(val_part: str) -> tuple[str, str]`, `resolve_local_schema_ref(node: dict[str, Any], defs: dict[str, Any]) -> dict[str, Any]`
- `dump_spec_document(frontmatter: dict, body: str) -> str`
- `safe_load_yaml(stream_or_str) -> Any`, `safe_dump_yaml(data: Any) -> str`, `YamlError`

## Design Constraints & Operational Notes
- **Root `system.md` Placeholder Handling**: Scopes the 0-byte `SYS-UNINITIALIZED` placeholder exemption strictly to the root `eidos/system.md` file prior to initial authoring.
