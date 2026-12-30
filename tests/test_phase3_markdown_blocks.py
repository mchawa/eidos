"""Tests and executable invariant INV-MARKDOWN-LINEAR-TIME-SCANNING for unified CommonMark scanner (Phase 3.1)."""

from __future__ import annotations

import ast
import os
import sys
import time
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from markdown_it.token import Token

from eidos.core.lifecycle.memory.format import (
    _escape_raw_html_outside_code,
    sanitize_memory_markdown_body,
)
from eidos.core.spec.contracts.schema import (
    _escape_pipes_outside_backticks,
    iter_markdown_section_rows,
    split_markdown_table_cells,
)
from eidos.core.spec.markdown_blocks import (
    MarkdownFenceBlock,
    escape_outside_inline_code,
    escape_pipes_outside_backticks,
    extract_code_block_line_ranges,
    find_code_block_line_ranges,
    is_fence_token_closed,
    is_matching_fence_close,
    iter_inline_code_spans,
    iter_markdown_fence_blocks,
    iter_tokens_with_blockquote_depth,
    iter_unmasked_lines,
    mask_commonmark_code_blocks,
    match_fence_open,
    neutralize_inline_tilde_spans,
    normalize_commonmark_newlines,
    parse_commonmark_tokens,
    split_commonmark_lines,
    strip_blockquote_prefix,
)
from eidos.core.spec.markdown_dialect import lint_markdown_dialect
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.plugin.managed_block import BlockStatus, find_managed_block, upsert_managed_block


def test_inv_markdown_linear_time_scanning(tmp_path: Path) -> None:
    """Verify INV-MARKDOWN-LINEAR-TIME-SCANNING: strictly O(N) scanning (< 250ms on 20k+ char adversarial inputs)
    across markdown_dialect, mermaid_validator, managed_block, memory/format, contracts/schema, and markdown_blocks.
    """
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    budget_s = 2.5 if is_instrumented else 0.25

    adversarial_cases: dict[str, str] = {
        "unclosed_footnotes_20k": "[^" * 10_000,
        "unclosed_footnotes_40k": "[^" * 20_000,
        "unclosed_html_comments_8k": "<!--" * 8_000,
        "many_fences_8k_plus_footnote": "[^1]: x\n\n" + "```\n```\n" * 8_000,
        "backtick_run_20k_html": "`" * 20_000 + "<a!>",
        "inline_backtick_run_20k_html": "x " + "`" * 20_000 + "<a!>",
        "backslash_run_20k_html": "\\" * 20_000 + "<a!",
        "dotted_tag_5k": "<" + "a." * 5_000 + "!",
        "list_nested_fences_20k": ("- item\n\n    ```\n    <!-- eidos:begin agents-md -->\n    ```\n") * 400,
        "gfm_backtick_pipe_row_20k": "| Symbol | Notes |\n| --- | --- |\n| " + "`" * 20_000 + r" \| x | ok |" + "\n",
        "gfm_varied_backtick_runs_pipe": (
            "| Symbol | Notes |\n| --- | --- |\n| "
            + " ".join("`" * k for k in range(1, 200))
            + r" \| `tail` | ok |"
            + "\n"
        ),
    }

    # 1. lint_markdown_dialect stays linear across every adversarial payload
    for name, payload in adversarial_cases.items():
        t0 = time.perf_counter()
        violations = lint_markdown_dialect(payload)
        elapsed = time.perf_counter() - t0
        assert elapsed < budget_s, f"lint_markdown_dialect exceeded {budget_s}s on {name}: {elapsed:.3f}s"
        if name == "many_fences_8k_plus_footnote":
            assert any(v.rule == "footnote_syntax" and v.body_line == 1 for v in violations)
        elif name == "unclosed_html_comments_8k":
            assert any(v.rule == "raw_html" for v in violations)

    # 2. extract_mermaid_blocks stays linear even when "mermaid" bypasses the fast pre-check
    mermaid_head = "```mermaid\nflowchart TD\n  A --> B\n```\n\n"
    for name, payload in adversarial_cases.items():
        body = mermaid_head + payload
        t0 = time.perf_counter()
        blocks = extract_mermaid_blocks(body)
        elapsed = time.perf_counter() - t0
        assert elapsed < budget_s, f"extract_mermaid_blocks exceeded {budget_s}s on {name}: {elapsed:.3f}s"
        assert len(blocks) == 1 and not blocks[0].unclosed

    # Unclosed HTML comment still suppresses trailing mermaid blocks in O(N) time
    t0 = time.perf_counter()
    assert extract_mermaid_blocks(adversarial_cases["unclosed_html_comments_8k"] + "\n" + mermaid_head) == []
    assert time.perf_counter() - t0 < budget_s

    # 3. find_managed_block and upsert_managed_block stay linear and preserve all adversarial user text
    for name, payload in adversarial_cases.items():
        t0 = time.perf_counter()
        found = find_managed_block(payload, "agents-md")
        elapsed_find = time.perf_counter() - t0
        assert elapsed_find < budget_s, f"find_managed_block exceeded {budget_s}s on {name}: {elapsed_find:.3f}s"
        assert found is None

    for name in ("unclosed_footnotes_20k", "list_nested_fences_20k", "many_fences_8k_plus_footnote"):
        md_file = tmp_path / f"{name}_AGENTS.md"
        md_file.write_text(adversarial_cases[name], encoding="utf-8")
        t0 = time.perf_counter()
        res = upsert_managed_block(md_file, "agents-md", "managed rules\n", force=True)
        elapsed_upsert = time.perf_counter() - t0
        assert elapsed_upsert < budget_s, f"upsert_managed_block exceeded {budget_s}s on {name}: {elapsed_upsert:.3f}s"
        assert res.status is BlockStatus.APPENDED
        written = md_file.read_text(encoding="utf-8")
        assert written.startswith(adversarial_cases[name])

    # 4. sanitize_memory_markdown_body stays linear and escapes adversarial HTML correctly
    for name, payload in adversarial_cases.items():
        t0 = time.perf_counter()
        sanitized = sanitize_memory_markdown_body(payload)
        elapsed = time.perf_counter() - t0
        assert elapsed < budget_s, f"sanitize_memory_markdown_body exceeded {budget_s}s on {name}: {elapsed:.3f}s"
        if name == "backtick_run_20k_html":
            assert sanitized == "```text\n```"
        elif name == "inline_backtick_run_20k_html":
            assert sanitized == "x " + "`" * 20_000 + r"\<a!>"
        elif name in ("backslash_run_20k_html", "dotted_tag_5k"):
            assert sanitized == payload

    # 5. iter_markdown_section_rows & split_markdown_table_cells stay linear on backtick+pipe GFM rows
    for name, payload in adversarial_cases.items():
        t0 = time.perf_counter()
        rows = list(iter_markdown_section_rows(payload))
        elapsed = time.perf_counter() - t0
        assert elapsed < budget_s, f"iter_markdown_section_rows exceeded {budget_s}s on {name}: {elapsed:.3f}s"
        if name in ("gfm_backtick_pipe_row_20k", "gfm_varied_backtick_runs_pipe"):
            gfm_rows = [r for r in rows if r[2]]
            assert len(gfm_rows) == 2
            resplit = split_markdown_table_cells(gfm_rows[1][0])
            assert len(resplit) == 2
            assert resplit[1] == "ok"


def test_split_and_normalize_commonmark_lines_edge_cases() -> None:
    """split_commonmark_lines preserves CRLF/LF/CR boundaries exactly and ignores Unicode line separators."""
    assert split_commonmark_lines("") == []
    assert split_commonmark_lines("single") == [("single", "")]
    assert split_commonmark_lines("\n") == [("", "\n")]

    mixed = "a\r\nb\rc\nd\u2028same\x85line\r\n"
    pairs = split_commonmark_lines(mixed)
    assert pairs == [
        ("a", "\r\n"),
        ("b", "\r"),
        ("c", "\n"),
        ("d\u2028same\x85line", "\r\n"),
    ]
    assert "".join(body + ending for body, ending in pairs) == mixed
    assert normalize_commonmark_newlines(mixed) == "a\nb\nc\nd\u2028same\x85line\n"


def test_fence_open_close_and_tilde_neutralization_edge_cases() -> None:
    """match_fence_open, is_matching_fence_close, and neutralize_inline_tilde_spans enforce CommonMark §4.5."""
    assert match_fence_open("plain text") is None
    assert match_fence_open("``not-a-fence") is None
    assert match_fence_open("```py`bad") is None
    assert match_fence_open("~~~inline~~~") is None
    assert match_fence_open("~~~~inline~~~~") is None
    assert match_fence_open("    ```py", max_indent=3) is None
    assert match_fence_open("\t```py", max_indent=3) is None
    assert match_fence_open("    ```py", max_indent=None) == ("`", 3, "py")
    assert match_fence_open("   ~~~yaml", max_indent=3) == ("~", 3, "yaml")
    assert match_fence_open("~~~~a~~~b", max_indent=3) == ("~", 4, "a~~~b")

    assert is_matching_fence_close("```", "`", 3) is True
    assert is_matching_fence_close("  ````  ", "`", 3) is True
    assert is_matching_fence_close("``", "`", 3) is False
    assert is_matching_fence_close("```py", "`", 3) is False
    assert is_matching_fence_close("~~~", "`", 3) is False

    assert neutralize_inline_tilde_spans("") == ""
    assert neutralize_inline_tilde_spans("plain text without tildes\n") == "plain text without tildes\n"

    tilde_doc = (
        "  ~~~strike~~~\r\n    ~~~indented~~~\r\n```text\r\n~~~inside-fence~~~\r\n```\r\n~~~after-fence~~~\r\nplain\r\n"
    )
    neutralized = neutralize_inline_tilde_spans(tilde_doc)
    assert neutralized == (
        "  \\~~~strike~~~\r\n"
        "    ~~~indented~~~\r\n"
        "```text\r\n"
        "~~~inside-fence~~~\r\n"
        "```\r\n"
        "\\~~~after-fence~~~\r\n"
        "plain\r\n"
    )


def test_blockquote_prefix_depth_and_fence_closure_edge_cases() -> None:
    """strip_blockquote_prefix, iter_tokens_with_blockquote_depth, is_fence_token_closed, and iter_markdown_fence_blocks."""
    assert strip_blockquote_prefix("  > ```  ", 0) == "> ```"
    assert strip_blockquote_prefix("  plain  ", 2) == "plain"
    assert strip_blockquote_prefix("> ```", 1) == "```"
    assert strip_blockquote_prefix("> > ```", 1) == "> ```"
    assert strip_blockquote_prefix("> > \t ```", 2) == "```"
    assert strip_blockquote_prefix("> ```", 2) == "```"
    assert strip_blockquote_prefix("> " * 4_000 + "```", 4_000) == "```"

    # Stray blockquote_close clamps at 0; fence token without map is not closed
    stray_close = Token("blockquote_close", "blockquote", -1)
    unmapped_fence = Token("fence", "code", 0)
    assert list(iter_tokens_with_blockquote_depth([stray_close])) == [(0, stray_close, 0)]
    assert is_fence_token_closed(unmapped_fence, ["```"]) is False

    assert list(iter_markdown_fence_blocks("")) == []

    doc = (
        "~~~strike~~~\n\n"
        "```python title='demo'\n"
        "x = 1\n"
        "```\n\n"
        "<!--\n"
        "```mermaid\n"
        "flowchart TD\n"
        "```\n"
        "-->\n\n"
        "> ```mermaid\n"
        "> flowchart TD\n"
        ">   A --> B\n"
        "> ```\n\n"
        "> > ~~~mermaid\n"
        "> > graph LR\n"
        "> > ~~~\n\n"
        "- Item\n\n"
        "  ```mermaid\n"
        "  flowchart TD\n"
        "  > ```\n"
    )
    fences = list(iter_markdown_fence_blocks(doc, neutralize_inline_tildes=True))
    assert len(fences) == 4
    assert fences[0] == MarkdownFenceBlock(
        fence_char="`",
        fence_len=3,
        info="python title='demo'",
        lang="python",
        content="x = 1\n",
        start_line=2,
        end_line=5,
        blockquote_depth=0,
        closed=True,
    )
    assert fences[1].lang == "mermaid" and fences[1].blockquote_depth == 1 and fences[1].closed is True
    assert fences[2].lang == "mermaid" and fences[2].blockquote_depth == 2 and fences[2].closed is True
    assert fences[3].lang == "mermaid" and fences[3].blockquote_depth == 0 and fences[3].closed is False

    # Without tilde neutralization, leading ~~~strike~~~ swallows the document as an unclosed tilde fence
    raw_fences = list(iter_markdown_fence_blocks("~~~strike~~~\n```mermaid\nflowchart TD\n```\n"))
    assert len(raw_fences) == 1 and raw_fences[0].fence_char == "~" and raw_fences[0].closed is False


def test_parse_tokens_code_block_ranges_masking_and_unmasked_lines() -> None:
    """parse_commonmark_tokens, find_code_block_line_ranges, mask_commonmark_code_blocks, and iter_unmasked_lines."""
    assert parse_commonmark_tokens("") == []
    assert find_code_block_line_ranges("") == []
    assert mask_commonmark_code_blocks("") == ""

    # Pre-seeded env["references"] keeps link parsing active even without `](` or `]:` in text
    seeded_env: dict[str, object] = {"references": {"REF": {"href": "https://example.com", "title": ""}}}
    ref_tokens = parse_commonmark_tokens("See [ref]\n", env=seeded_env, parse_inline=True, disable_text_join=False)
    inline_children = [c.type for tok in ref_tokens if tok.type == "inline" for c in (tok.children or ())]
    assert "link_open" in inline_children

    # Plain prose without code blocks returns exact original string
    plain = "Hello\r\nWorld"
    assert mask_commonmark_code_blocks(plain) == plain

    # Mixed 0-3 space fence, 4+-space list-nested fence, and 4-space indented block with CRLF & CR endings
    doc = (
        "# Title\r\n"
        "\r\n"
        "```html\r\n"
        "<!-- eidos:begin agents-md -->\r\n"
        "```\r\n"
        "\r\n"
        "- List item:\r\n"
        "\r\n"
        "    ```html\r\n"
        "    <!-- eidos:agents-md off -->\r\n"
        "    ```\r\n"
        "\r\n"
        "Between blocks.\r\n"
        "\r\n"
        "    indented code line\r"
        "visible tail"
    )
    all_ranges = find_code_block_line_ranges(doc, include_indented=True)
    fence_only_ranges = find_code_block_line_ranges(doc, include_indented=False)
    assert len(all_ranges) == 3
    assert len(fence_only_ranges) == 2

    masked_all = mask_commonmark_code_blocks(doc, include_indented=True)
    assert len(masked_all) == len(doc)
    assert "eidos:begin" not in masked_all
    assert "eidos:agents-md off" not in masked_all
    assert "indented code line" not in masked_all
    assert masked_all.startswith("# Title\r\n\r\n")
    assert masked_all.endswith("\rvisible tail")

    masked_fences_only = mask_commonmark_code_blocks(doc, include_indented=False)
    assert len(masked_fences_only) == len(doc)
    assert "eidos:begin" not in masked_fences_only
    assert "indented code line" in masked_fences_only

    # extract_code_block_line_ranges clamps to max_lines and drops degenerate ranges
    tok_overflow = Token("fence", "code", 0)
    tok_overflow.map = [5, 8]
    assert extract_code_block_line_ranges([tok_overflow], max_lines=4) == []
    assert extract_code_block_line_ranges([tok_overflow], max_lines=6) == [(5, 6)]

    # iter_unmasked_lines handles unsorted ranges in O(L + M)
    lines = ["l0", "l1", "l2", "l3", "l4", "l5"]
    assert list(iter_unmasked_lines(lines, [(3, 5), (1, 2)])) == [(0, "l0"), (2, "l2"), (5, "l5")]


def test_inline_code_spans_and_escaping_helpers() -> None:
    """iter_inline_code_spans, escape_outside_inline_code, and escape_pipes_outside_backticks follow CommonMark §6.1."""
    assert iter_inline_code_spans("plain text") == []
    assert iter_inline_code_spans("`one` and ``two ` inner`` and `a `` b`") == [(0, 5), (10, 25), (30, 38)]
    assert iter_inline_code_spans("unclosed ` and `` and ```") == []

    assert escape_outside_inline_code("", str.upper) == ""
    assert escape_outside_inline_code("abc", str.upper) == "ABC"
    assert escape_outside_inline_code("abc`def", str.upper) == "ABC`DEF"
    assert escape_outside_inline_code("`keep` tail", str.upper) == "`keep` TAIL"
    assert escape_outside_inline_code("head `keep`", str.upper) == "HEAD `keep`"
    assert escape_outside_inline_code("a `b` c ``d ` e`` f", str.upper) == "A `b` C ``d ` e`` F"

    assert escape_pipes_outside_backticks("no pipes here") == "no pipes here"
    assert escape_pipes_outside_backticks("a | b") == r"a \| b"
    assert escape_pipes_outside_backticks("`a `` b | c` | d") == r"`a `` b | c` \| d"
    assert _escape_pipes_outside_backticks is escape_pipes_outside_backticks
    assert _escape_raw_html_outside_code("`` `<div>` `` and <span>") == r"`` `<div>` `` and \<span>"

    # split_markdown_table_cells honors exact-length CommonMark backtick spans
    assert split_markdown_table_cells("| `a `` b | c` | d |") == ["`a `` b | c`", "d"]

    # neutralize_inline_tilde_spans escapes blockquote-prefixed tilde spans without altering blockquoted code fences
    assert neutralize_inline_tilde_spans("> ~~~strike~~~\n> > ~~~nested~~~\n") == (
        "> \\~~~strike~~~\n> > \\~~~nested~~~\n"
    )
    bq_fence = "> ```\n> ~~~inside_fence~~~\n> ```\n> ~~~after_fence~~~\n"
    assert neutralize_inline_tilde_spans(bq_fence) == ("> ```\n> ~~~inside_fence~~~\n> ```\n> \\~~~after_fence~~~\n")


_MD_WORD_ST = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{1,10}", fullmatch=True)


@st.composite
def _commonmark_document(draw: st.DrawFn) -> tuple[str, list[str], list[str], bool]:
    """Generate realistic CommonMark documents mixing fenced blocks (```/~~~~), inline backticks, tables, and prose."""
    eol = draw(st.sampled_from(("\n", "\r\n")))
    # Guarantee fenced code blocks in ~90% of runs so masking is heavily exercised.
    include_fence = draw(st.sampled_from((True, True, True, True, True, True, True, True, True, False)))
    blocks: list[str] = []
    prose_sentinels: list[str] = []
    code_sentinels: list[str] = []

    n_prose = draw(st.integers(min_value=1, max_value=3))
    for i in range(n_prose):
        tok = f"PROSE_{i}_{draw(_MD_WORD_ST)}"
        prose_sentinels.append(tok)
        kind = draw(st.sampled_from(("paragraph", "inline_code", "table")))
        if kind == "paragraph":
            blocks.append(f"Paragraph {tok} text.")
        elif kind == "inline_code":
            blocks.append(f"Use `{tok}` and ``inner ` {tok}`` in prose.")
        else:
            blocks.append(f"| ColA | ColB |{eol}| --- | --- |{eol}| `{tok}` | val |")

    if include_fence:
        n_fences = draw(st.integers(min_value=1, max_value=2))
        for j in range(n_fences):
            ctok = f"CODE_{j}_{draw(_MD_WORD_ST)}"
            code_sentinels.append(ctok)
            fchar = draw(st.sampled_from(("`", "~")))
            flen = draw(st.integers(min_value=3, max_value=4))
            fence = fchar * flen
            lang = draw(st.sampled_from(("python", "text", "mermaid", "")))
            blocks.append(f"{fence}{lang}{eol}x = '{ctok}'{eol}{fence}")

    doc = (eol + eol).join(blocks) + eol
    return doc, prose_sentinels, code_sentinels, include_fence


@settings(max_examples=150, deadline=None, derandomize=True)
@given(sample=_commonmark_document())
def test_markdown_blocks_properties_commonmark_masking_and_idempotence(
    sample: tuple[str, list[str], list[str], bool],
) -> None:
    """Property: mask_commonmark_code_blocks blanks fenced blocks, preserves non-code bytes & EOLs, and is idempotent."""
    doc, prose_sentinels, code_sentinels, has_fence = sample
    orig_pairs = split_commonmark_lines(doc)
    assert "".join(body + ending for body, ending in orig_pairs) == doc

    masked = mask_commonmark_code_blocks(doc)
    masked_pairs = split_commonmark_lines(masked)
    assert len(masked) == len(doc)
    assert [ending for _b, ending in masked_pairs] == [ending for _b, ending in orig_pairs]
    assert [i for i, ch in enumerate(masked) if ch in "\r\n"] == [i for i, ch in enumerate(doc) if ch in "\r\n"]

    # Idempotence
    assert mask_commonmark_code_blocks(masked) == masked

    # Non-code byte identity on every unmasked line
    masked_ranges = find_code_block_line_ranges(doc)
    masked_line_idxs = {ln for start, end in masked_ranges for ln in range(start, end)}
    for idx, (orig_pair, masked_pair) in enumerate(zip(orig_pairs, masked_pairs, strict=True)):
        if idx not in masked_line_idxs:
            assert masked_pair == orig_pair

    for ptok in prose_sentinels:
        assert ptok in masked

    if has_fence:
        assert masked != doc
        assert masked_ranges != []
        for ctok in code_sentinels:
            assert ctok not in masked
    else:
        assert masked == doc


@settings(max_examples=120, deadline=None, derandomize=True)
@given(st.text(alphabet="a`~>\r\n -#|*<[]!()\t", max_size=160))
def test_markdown_blocks_properties_length_and_roundtrip(text: str) -> None:
    """Property: split_commonmark_lines round-trips byte-for-byte and mask_commonmark_code_blocks is length/EOL-preserving & idempotent."""
    orig_pairs = split_commonmark_lines(text)
    assert "".join(body + ending for body, ending in orig_pairs) == text

    masked = mask_commonmark_code_blocks(text)
    assert len(masked) == len(text)
    assert [i for i, ch in enumerate(masked) if ch in "\r\n"] == [i for i, ch in enumerate(text) if ch in "\r\n"]
    assert mask_commonmark_code_blocks(masked) == masked

    spans = iter_inline_code_spans(text)
    prev_end = 0
    for start, end in spans:
        assert prev_end <= start < end <= len(text)
        # Span opens and closes with matching backtick run lengths
        open_len = 0
        while start + open_len < end and text[start + open_len] == "`":
            open_len += 1
        assert open_len >= 1
        assert text[end - open_len : end] == "`" * open_len
        prev_end = end


@st.composite
def _cell_with_pipes_and_backticks(draw: st.DrawFn) -> tuple[str, list[str], list[str]]:
    """Build a table cell from plain segments (some containing '|') and inline backtick code spans."""
    n_parts = draw(st.integers(min_value=1, max_value=4))
    parts: list[str] = []
    code_spans: list[str] = []
    expected_escaped_parts: list[str] = []
    for _ in range(n_parts):
        if draw(st.booleans()):
            word_a = draw(_MD_WORD_ST)
            word_b = draw(_MD_WORD_ST)
            seg = f"{word_a} | {word_b}" if draw(st.booleans()) else word_a
            parts.append(seg)
            expected_escaped_parts.append(seg.replace("|", r"\|"))
        else:
            inner = f"{draw(_MD_WORD_ST)} | {draw(_MD_WORD_ST)}"
            span = f"``{inner}``" if draw(st.booleans()) else f"`{inner}`"
            parts.append(span)
            code_spans.append(span)
            expected_escaped_parts.append(span)
    return " ".join(parts), code_spans, expected_escaped_parts


@settings(max_examples=150, deadline=None, derandomize=True)
@given(cells=st.lists(_cell_with_pipes_and_backticks(), min_size=1, max_size=5))
def test_markdown_blocks_properties_pipe_escaping_and_table_split_roundtrip(
    cells: list[tuple[str, list[str], list[str]]],
) -> None:
    """Property: escape_pipes_outside_backticks protects code spans and round-trips through split_markdown_table_cells."""
    escaped_cells: list[str] = []
    raw_cells: list[str] = []
    for raw_cell, code_spans, expected_parts in cells:
        raw_cells.append(raw_cell)
        escaped = escape_pipes_outside_backticks(raw_cell)
        assert escaped == " ".join(expected_parts)
        for span in code_spans:
            assert span in escaped
        escaped_cells.append(escaped)

    row = "| " + " | ".join(escaped_cells) + " |"
    assert split_markdown_table_cells(row) == raw_cells


@settings(max_examples=150, deadline=None, derandomize=True)
@given(
    words=st.lists(_MD_WORD_ST, min_size=2, max_size=4),
    bq_depth=st.integers(min_value=0, max_value=2),
    fence_char=st.sampled_from(("`", "~")),
    eol=st.sampled_from(("\n", "\r\n")),
)
def test_markdown_blocks_properties_neutralize_inline_tilde_spans(
    words: list[str],
    bq_depth: int,
    fence_char: str,
    eol: str,
) -> None:
    """Property: neutralize_inline_tilde_spans is idempotent, escapes outside fences, preserves fenced content, and prevents phantom fences."""
    bq_prefix = "> " * bq_depth
    open_fence = fence_char * 4
    doc = (
        f"{bq_prefix}~~~{words[0]}~~~{eol}"
        f"{bq_prefix}{open_fence}text{eol}"
        f"{bq_prefix}~~~inside_{words[1]}~~~{eol}"
        f"{bq_prefix}{open_fence}{eol}"
        f"{bq_prefix}~~~{words[-1]}~~~{eol}"
    )
    neutralized = neutralize_inline_tilde_spans(doc)
    # Idempotence
    assert neutralize_inline_tilde_spans(neutralized) == neutralized
    # Exact EOL preservation
    assert [e for _b, e in split_commonmark_lines(neutralized)] == [e for _b, e in split_commonmark_lines(doc)]
    # Leading inline tilde spans outside fences are escaped; inner fenced tilde lines remain untouched
    assert f"{bq_prefix}\\~~~{words[0]}~~~" in neutralized
    assert f"{bq_prefix}\\~~~{words[-1]}~~~" in neutralized
    assert f"{bq_prefix}~~~inside_{words[1]}~~~" in neutralized
    # Parsing neutralized text yields ONLY the 1 real fenced block (zero phantom unclosed tilde fences)
    fences = list(iter_markdown_fence_blocks(neutralized, neutralize_inline_tildes=False))
    assert len(fences) == 1
    assert fences[0].closed is True
    assert f"~~~inside_{words[1]}~~~" in fences[0].content


def test_markdown_blocks_leaf_boundary_and_consumer_delegation() -> None:
    """Verify markdown_blocks.py is an acyclic leaf module and all 5 consumers delegate instead of duplicating parsers."""
    repo_root = Path(__file__).resolve().parent.parent
    blocks_path = repo_root / "src" / "eidos" / "core" / "spec" / "markdown_blocks.py"
    tree = ast.parse(blocks_path.read_text(encoding="utf-8"))

    # 1. markdown_blocks.py must not import any internal eidos.* modules (zero cycle / boundary risk)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eidos"), f"markdown_blocks.py must stay a leaf module: {node.module}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("eidos"), f"markdown_blocks.py must stay a leaf module: {alias.name}"

    # 2. All 5 refactored consumers must import from eidos.core.spec.markdown_blocks and never construct MarkdownIt directly
    consumers = (
        repo_root / "src" / "eidos" / "core" / "spec" / "markdown_dialect.py",
        repo_root / "src" / "eidos" / "core" / "spec" / "mermaid_validator.py",
        repo_root / "src" / "eidos" / "plugin" / "managed_block.py",
        repo_root / "src" / "eidos" / "core" / "lifecycle" / "memory" / "format.py",
        repo_root / "src" / "eidos" / "core" / "spec" / "contracts" / "schema.py",
    )
    for consumer in consumers:
        c_tree = ast.parse(consumer.read_text(encoding="utf-8"))
        imports_markdown_blocks = False
        for node in ast.walk(c_tree):
            if isinstance(node, ast.ImportFrom) and node.module == "eidos.core.spec.markdown_blocks":
                imports_markdown_blocks = True
            if isinstance(node, ast.ImportFrom) and node.module == "markdown_it":
                imported_names = {alias.name for alias in node.names}
                assert "MarkdownIt" not in imported_names, (
                    f"{consumer.name} must delegate MarkdownIt to markdown_blocks"
                )
        assert imports_markdown_blocks, f"{consumer.name} must import from eidos.core.spec.markdown_blocks"
