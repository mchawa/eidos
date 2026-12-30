"""Tests for strict portable Eidos Markdown dialect enforcement (INV-MARKDOWN-DIALECT-ENFORCEMENT)."""

from __future__ import annotations

from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

from eidos.core.spec.markdown_dialect import (
    CANONICAL_ALERT_TYPES,
    DialectViolation,
    lint_markdown_dialect,
)
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.parser import (
    extract_markdown_section_summary,
    parse_markdown_tokens,
    parse_spec_file,
    resolve_spec_line_offset,
    scan_markdown_h2_sections,
    strip_markdown_comments,
    strip_markdown_fenced_blocks,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import DriftChecksConfig, DriftConfig, EidosConfig


def _rules(body: str) -> list[str]:
    return [v.rule for v in lint_markdown_dialect(body)]


def test_inv_markdown_dialect_enforcement(tmp_path: Path) -> None:
    """Verify INV-MARKDOWN-DIALECT-ENFORCEMENT across all dialect rules, validator severity modes,
    all active repo specs under eidos/**/*.md, vite.config.ts ESM import.meta.dirname, and fast index CLI test."""
    # 1. Valid portable Eidos Markdown passes cleanly
    valid_body = (
        "# System: Demo Platform\n\n"
        "<!-- Single-line HTML comment is allowed -->\n\n"
        "<!--\nMulti-line HTML comment\nis also allowed\n-->\n\n"
        "## Overview\n\n"
        "Deprecated ~~legacy~~ API uses `<span>` inline code and [relative link](./other.md).\n\n"
        "| Column | Value |\n"
        "| :--- | :--- |\n"
        "| `foo` | `bar` |\n\n"
        "> [!NOTE]\n"
        "> Top-level canonical note.\n\n"
        "> [!TIP]\n"
        "> Top-level canonical tip.\n\n"
        "> [!IMPORTANT]\n"
        "> Top-level canonical important callout.\n\n"
        "> [!WARNING]\n"
        "> Top-level canonical warning.\n\n"
        "> [!CAUTION]\n"
        "> Top-level canonical caution.\n\n"
        "```python\n"
        "# Raw HTML and AsciiDoc inside fenced code blocks are ignored\n"
        "html = '<div>ok</div>'\n"
        "adoc = '= Heading'\n"
        "```\n\n"
        "```mermaid\n"
        "flowchart LR\n"
        "  A --> B\n"
        "```\n"
    )
    assert lint_markdown_dialect(valid_body) == []
    assert lint_markdown_dialect("") == []
    assert lint_markdown_dialect("   \n\t\n") == []
    assert frozenset({"NOTE", "TIP", "IMPORTANT", "WARNING", "CAUTION"}) == CANONICAL_ALERT_TYPES

    # 2. Every forbidden dialect construct is rejected with the expected rule name
    assert "setext_heading" in _rules("Heading\n=======\n")
    assert "setext_heading" in _rules("Subheading\n----------\n")
    assert "indented_code" in _rules("Paragraph.\n\n    x = 1\n")
    assert "raw_html" in _rules("<div>raw block</div>\n")
    assert "raw_html" in _rules("Inline <span class='x'>tag</span> here.\n")
    assert "raw_html" in _rules("Inline <very-long-custom-component-tag-name-exceeding-forty-chars> here.\n")
    assert "obsidian_wikilink" in _rules("See [[Other Note]] and ![[embed.png]].\n")
    assert "mkdocs_admonition" in _rules('!!! note "Custom"\n    Body.\n')
    assert "mkdocs_admonition" in _rules("???+ tip\n    Collapsible.\n")
    assert "pandoc_fenced_div" in _rules("::: warning\nBody\n:::\n")
    assert "pandoc_attr_list" in _rules("## Heading {#custom-id .cls}\n")
    assert "gitlab_multiline_quote" in _rules(">>>\nGitLab quote\n>>>\n")
    assert "footnote_syntax" in _rules("Claim[^1].\n\n[^1]: Footnote body.\n")

    # Non-canonical, folded, titled, and nested alerts
    assert "invalid_alert" in _rules("> [!INFO]\n> Non-canonical type.\n")
    assert "invalid_alert" in _rules("> [!note]\n> Lowercase alert.\n")
    assert "invalid_alert" in _rules("> [!NOTE]+\n> Obsidian foldable.\n")
    assert "invalid_alert" in _rules("> [!NOTE] Custom Title\n> Inline title.\n")
    assert "invalid_alert" in _rules("> Outer\n>\n> > [!NOTE]\n> > Nested alert.\n")
    assert "invalid_alert" in _rules("- List item\n\n  > [!NOTE]\n  > Nested in list.\n")

    # Unclosed fenced code blocks (including CommonMark tilde spans and blockquoted fences)
    assert "unclosed_fence" in _rules("```python\nx = 1\n")
    assert "unclosed_fence" in _rules("~~~strike~~~\n<div>hidden</div>\n")
    assert "unclosed_fence" in _rules("> ```python\n> x = 1\n")
    assert _rules("> ```python\n> x = 1\n> ```\n") == []

    # Inline HTML comments with newlines do not trigger raw_html and track line numbers accurately
    inline_comment_violations = lint_markdown_dialect("Line 1 <!-- ok\ncomment -->\n\nLine 4 <span>bad</span>\n")
    assert len(inline_comment_violations) == 2
    assert all(
        isinstance(v, DialectViolation) and v.rule == "raw_html" and v.body_line == 4 for v in inline_comment_violations
    )

    # 3. SpecValidator enforces drift.checks.markdown_dialect across error | warn | off
    eidos_dir = tmp_path / "eidos"
    eidos_dir.mkdir()
    spec_file = eidos_dir / "system.md"
    spec_file.write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-DIALECT-TEST\n"
        "title: Dialect Test System\n"
        "status: active\n"
        "archetypes:\n"
        "  - cli_tool\n"
        "---\n"
        "# Dialect Test\n\n"
        "See [[BrokenWikiLink]] here.\n",
        encoding="utf-8",
    )
    assert resolve_spec_line_offset(spec_file, 3) == 11

    validator = SpecValidator()
    # Default / error mode -> blocking schema_errors
    rep_err = validator.validate_directory(
        eidos_dir,
        check_import_boundaries=False,
        repo_config=EidosConfig(drift=DriftConfig(checks=DriftChecksConfig(markdown_dialect="error"))),
    )
    assert rep_err.is_clean is False
    assert any(
        "obsidian_wikilink" in msg and "line 11" in msg for errs in rep_err.schema_errors.values() for msg in errs
    )

    # Warn mode -> non-blocking advisory warnings
    rep_warn = validator.validate_directory(
        eidos_dir,
        check_import_boundaries=False,
        repo_config=EidosConfig(drift=DriftConfig(checks=DriftChecksConfig(markdown_dialect="warn"))),
    )
    assert rep_warn.is_clean is True
    assert rep_warn.schema_errors == {}
    assert any("obsidian_wikilink" in w for w in rep_warn.warnings)

    # Off mode -> skipped completely
    rep_off = validator.validate_directory(
        eidos_dir,
        check_import_boundaries=False,
        repo_config=EidosConfig(drift=DriftConfig(checks=DriftChecksConfig(markdown_dialect="off"))),
    )
    assert rep_off.is_clean is True
    assert rep_off.schema_errors == {}
    assert rep_off.warnings == []

    # Historical applied SpecDelta is skipped by dialect linting during validate_directory
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir()
    (deltas_dir / "dlt-2026-001.md").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Historical Applied Delta\n"
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Historical record\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-DIALECT-TEST\n"
        "---\n"
        "# Historical\n\n"
        "Legacy [[wikilink]] ignored when applied.\n",
        encoding="utf-8",
    )
    spec_file.write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-DIALECT-TEST\n"
        "title: Dialect Test System\n"
        "status: active\n"
        "archetypes:\n"
        "  - cli_tool\n"
        "---\n"
        "# Dialect Test\n\n"
        "Clean body.\n",
        encoding="utf-8",
    )
    rep_hist = validator.validate_directory(eidos_dir, check_import_boundaries=False)
    assert rep_hist.is_clean is True

    # 4. Every active living spec in this repository passes strict Eidos Markdown linting
    repo_root = Path(__file__).resolve().parent.parent
    repo_eidos = repo_root / "eidos"
    repo_violations: list[str] = []
    for md_path in sorted(repo_eidos.rglob("*.md")):
        if ".cache" in md_path.parts or "archive" in md_path.parts:
            continue
        doc = parse_spec_file(md_path)
        if doc.doc_type == "delta/mutation" and doc.frontmatter.get("status") in ("applied", "rejected"):
            continue
        for v in lint_markdown_dialect(doc.body):
            repo_violations.append(f"{md_path.relative_to(repo_root)}:{v.body_line} [{v.rule}] {v.message}")
    assert repo_violations == [], "Repository Eidos Markdown dialect violations:\n" + "\n".join(repo_violations)

    # 5. Portal Vite 8 config uses ESM import.meta.dirname (zero __dirname) and test_context uses --no-semantic
    vite_cfg = (repo_root / "src" / "eidos" / "portal" / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert "import.meta.dirname" in vite_cfg
    assert "__dirname" not in vite_cfg

    test_ctx = (repo_root / "tests" / "test_context.py").read_text(encoding="utf-8")
    assert "--no-semantic" in test_ctx


def test_markdown_parser_helpers_and_validate_document_flag(tmp_path: Path) -> None:
    """Verify Markdown parser helpers (tokens, comments, fences, H2 sections, summaries) and validate_document toggle."""
    tokens = parse_markdown_tokens("# Title\n\n| A | B |\n| --- | --- |\n| 1 | 2 |\n\n~~gone~~\n")
    token_types = [t.type for t in tokens]
    assert "heading_open" in token_types
    assert "table_open" in token_types

    text_with_comments = (
        "Visible\n"
        "<!-- hidden single -->\n"
        "Inline `<!-- kept -->` and <!-- stripped --> ok\n"
        "<!--\nmulti\nline\n-->\n"
        "```html\n<!-- fenced kept -->\n```\n"
    )
    stripped_comments = strip_markdown_comments(text_with_comments)
    assert "hidden single" not in stripped_comments
    assert "stripped" not in stripped_comments
    assert "multi" not in stripped_comments
    assert "`<!-- kept -->`" in stripped_comments
    assert "<!-- fenced kept -->" in stripped_comments

    fenced_sample = "Before\n```python\n## Fake Heading\n```\n~~~\nCode\n~~~\nAfter\n"
    stripped_fences = strip_markdown_fenced_blocks(fenced_sample)
    assert "## Fake Heading" not in stripped_fences
    assert "Before" in stripped_fences and "After" in stripped_fences

    body = (
        "# Component: Demo\n\n"
        "## Responsibility\n"
        "Handles **core** routing.\n\n"
        "Second paragraph.\n\n"
        "## Details\n"
        "- **Owner**: Platform\n"
        "- **Scope**: Global\n"
    )
    sections, has_h2 = scan_markdown_h2_sections(body)
    assert has_h2 is True
    assert [h for h, _ in sections] == ["Responsibility", "Details"]
    assert extract_markdown_section_summary(body, r"responsibility") == "Handles **core** routing."
    assert extract_markdown_section_summary(body, r"nonexistent", bullet_label_pattern=r"owner") == "Platform"

    doc = SpecDocument(
        file_path=tmp_path / "sys.md",
        doc_type="product/system",
        doc_id="SYS-ONE",
        frontmatter={
            "type": "product/system",
            "id": "SYS-ONE",
            "title": "One",
            "status": "active",
            "archetypes": ["cli_tool"],
        },
        body="# One\n\n<div>bad</div>\n",
    )
    validator = SpecValidator()
    errs_on = validator.validate_document(doc, check_markdown_dialect=True)
    assert any("raw_html" in e for e in errs_on)
    doc_off = SpecDocument(
        file_path=tmp_path / "sys.md",
        doc_type="product/system",
        doc_id="SYS-ONE",
        frontmatter={
            "type": "product/system",
            "id": "SYS-ONE",
            "title": "One",
            "status": "active",
            "archetypes": ["cli_tool"],
        },
        body="# One\n\n<div>bad</div>\n",
    )
    errs_off = validator.validate_document(doc_off, check_markdown_dialect=False)
    assert errs_off == []


def _min_safe_fence(text: str, fence_char: str) -> str:
    """Return a CommonMark fence run strictly longer than any contiguous fence_char run in text."""
    max_run = 0
    cur_run = 0
    for ch in text:
        if ch == fence_char:
            cur_run += 1
            if cur_run > max_run:
                max_run = cur_run
        else:
            cur_run = 0
    return fence_char * max(3, max_run + 1)


_DIALECT_WORD_ST = st.from_regex(r"[A-Za-z][A-Za-z0-9_-]{1,14}", fullmatch=True)


@st.composite
def _dialect_violating_markdown(draw: st.DrawFn) -> tuple[str, str]:
    """Generate real dialect-violating payloads across all lint_markdown_dialect rules."""
    word = draw(_DIALECT_WORD_ST)
    word2 = draw(_DIALECT_WORD_ST)
    kind = draw(
        st.sampled_from(
            (
                "setext_heading",
                "indented_code",
                "raw_html_block",
                "raw_html_inline",
                "obsidian_wikilink",
                "mkdocs_admonition",
                "pandoc_fenced_div",
                "pandoc_attr_list",
                "gitlab_multiline_quote",
                "footnote_syntax",
                "invalid_alert",
                "unclosed_fence",
            )
        )
    )
    if kind == "setext_heading":
        underline = draw(st.sampled_from(("=", "-"))) * draw(st.integers(min_value=3, max_value=10))
        return f"{word} {word2}\n{underline}\n", "setext_heading"
    if kind == "indented_code":
        return f"Intro {word}.\n\n    {word2} = 1\n", "indented_code"
    if kind == "raw_html_block":
        tag = draw(st.sampled_from(("div", "section", "details", "aside", "table")))
        return f"<{tag}>{word} {word2}</{tag}>\n", "raw_html"
    if kind == "raw_html_inline":
        tag = draw(st.sampled_from(("span", "kbd", "mark", "custom-tag")))
        return f"See <{tag}>{word}</{tag}> in {word2}.\n", "raw_html"
    if kind == "obsidian_wikilink":
        prefix = "!" if draw(st.booleans()) else ""
        return f"Link {prefix}[[{word}/{word2}]] here.\n", "obsidian_wikilink"
    if kind == "mkdocs_admonition":
        marker = draw(st.sampled_from(("!!!", "???", "???+")))
        admon_type = draw(st.sampled_from(("note", "warning", "tip", "danger")))
        return f'{marker} {admon_type} "{word}"\n    {word2}\n', "mkdocs_admonition"
    if kind == "pandoc_fenced_div":
        colons = ":" * draw(st.integers(min_value=3, max_value=5))
        return f"{colons} {word}\n{word2}\n{colons}\n", "pandoc_fenced_div"
    if kind == "pandoc_attr_list":
        hashes = "#" * draw(st.integers(min_value=1, max_value=3))
        return f"{hashes} {word} {{#{word2} .cls}}\n", "pandoc_attr_list"
    if kind == "gitlab_multiline_quote":
        return f">>>\n{word} {word2}\n>>>\n", "gitlab_multiline_quote"
    if kind == "footnote_syntax":
        return f"Claim {word}[^{word2}].\n\n[^{word2}]: Note {word}.\n", "footnote_syntax"
    if kind == "invalid_alert":
        variant = draw(st.sampled_from(("non_canonical", "foldable", "titled", "nested")))
        if variant == "non_canonical":
            bad = draw(st.sampled_from(("INFO", "BUG", "TODO", "note", "warning")))
            return f"> [!{bad}]\n> {word}\n", "invalid_alert"
        if variant == "foldable":
            flag = draw(st.sampled_from(("+", "-")))
            return f"> [!NOTE]{flag}\n> {word}\n", "invalid_alert"
        if variant == "titled":
            return f"> [!TIP] {word}\n> {word2}\n", "invalid_alert"
        return f"> Outer {word}\n>\n> > [!CAUTION]\n> > {word2}\n", "invalid_alert"
    # unclosed_fence: deliberately includes backticks or tildes so dynamic fence length > inner run is tested
    inner_char = draw(st.sampled_from(("`", "~")))
    inner_fence = inner_char * draw(st.integers(min_value=3, max_value=5))
    return f"{inner_fence}text\n{word} {word2}\n", "unclosed_fence"


@settings(max_examples=150, deadline=None, derandomize=True)
@given(sample=_dialect_violating_markdown())
def test_markdown_dialect_linter_exempts_fenced_code(sample: tuple[str, str]) -> None:
    """Property: genuine dialect violations fail unfenced and pass cleanly inside both backtick and tilde fences."""
    raw, expected_rule = sample
    raw_violations = lint_markdown_dialect(raw)
    assert raw_violations != [], f"Strategy generated non-violating payload: {raw!r}"
    assert expected_rule in {v.rule for v in raw_violations}, (
        f"Expected rule {expected_rule!r} for {raw!r}, got {[v.rule for v in raw_violations]}"
    )

    # Wrapping in a fence strictly longer than any inner run of that fence character exempts all violations
    for fence_char in ("`", "~"):
        fence = _min_safe_fence(raw, fence_char)
        body = raw.rstrip("\n")
        fenced = f"# Heading\n\n{fence}text\n{body}\n{fence}\n"
        assert lint_markdown_dialect(fenced) == [], (
            f"Fenced ({fence_char * len(fence)}) payload unexpectedly violated dialect: {fenced!r}"
        )


@settings(max_examples=120, deadline=None, derandomize=True)
@given(st.text(alphabet=st.characters(blacklist_categories=("Cs",)), max_size=200))
def test_markdown_dialect_linter_never_crashes_and_is_deterministic(payload: str) -> None:
    """Property: lint_markdown_dialect is total and deterministic on arbitrary Unicode."""
    violations = lint_markdown_dialect(payload)
    assert violations == lint_markdown_dialect(payload)
    for v in violations:
        assert v.body_line >= 1
        assert v.rule
        assert v.message


def test_migrated_applied_legacy_adoc_delta_drift_behavior(tmp_path: Path) -> None:
    """Migrating a base-ref applied .adoc delta to .md skips re-verification only when the .adoc file is deleted."""
    import subprocess

    from eidos.vcs.drift import detect_drift

    repo = tmp_path / "mig_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True, capture_output=True)

    eidos_dir = repo / "eidos"
    (eidos_dir / "deltas" / "archive").mkdir(parents=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-MIG\ntitle: Mig\nstatus: active\narchetypes: [cli_tool]\n---\n= Mig\n",
        encoding="utf-8",
    )
    old_delta_text = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Old Applied Delta\n"
        "status: applied\n"
        "intent:\n"
        "  kind: enabler\n"
        '  motivation: "Historical migration test."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-REMOVED-LONG-AGO\n"
        "    details: Historical mutation\n"
        "---\n"
        "= Old Applied Delta\n"
    )
    (eidos_dir / "deltas" / "archive" / "dlt-2026-001.adoc").write_text(old_delta_text, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "base adoc"], cwd=repo, check=True, capture_output=True)

    # Migrate system + archived applied delta to .md and delete the .adoc files
    (eidos_dir / "system.adoc").unlink()
    (eidos_dir / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-MIG\ntitle: Mig\nstatus: active\narchetypes: [cli_tool]\n---\n# Mig\n",
        encoding="utf-8",
    )
    (eidos_dir / "deltas" / "archive" / "dlt-2026-001.md").write_text(
        old_delta_text.replace("= Old Applied Delta", "# Old Applied Delta"),
        encoding="utf-8",
    )

    # Case 1: legacy .adoc delta NOT deleted -> still retained on disk -> NOT exempted from verification
    rep_retained = detect_drift(repo, eidos_dir=eidos_dir, uncommitted=True)
    assert any("DLT-2026-001" in err for err in rep_retained.validation_errors)

    # Case 2: legacy .adoc delta deleted -> recognized as preexisting applied delta -> clean drift
    (eidos_dir / "deltas" / "archive" / "dlt-2026-001.adoc").unlink()
    rep_migrated = detect_drift(repo, eidos_dir=eidos_dir, uncommitted=True)
    assert rep_migrated.is_clean, f"Expected clean migration drift, got: {rep_migrated.validation_errors}"


def test_markdown_dialect_review_regressions_and_validator_parity(tmp_path: Path) -> None:
    """Verify review findings: link-ref-consumed footnotes, alert inline code/comments, non-first-block alerts,
    and validate_document skipping historical applied/rejected SpecDeltas in parity with validate_directory."""
    # CommonMark link-reference-consumed footnote definitions (single-word or URL targets)
    assert "footnote_syntax" in _rules("Claim[^1].\n\n[^1]: note\n")
    assert "footnote_syntax" in _rules("Claim[^1].\n\n[^1]: https://example.com\n")
    assert "footnote_syntax" in _rules("[^ref]: https://example.com\n")
    # Footnote syntax inside fenced code block must remain exempt even alongside a real ref
    assert _rules("```markdown\n[^1]: https://example.com\n```\n") == []

    # Alert headers with trailing inline code or inline HTML comment must be rejected
    assert "invalid_alert" in _rules("> [!NOTE] `custom title`\n> Body.\n")
    assert "invalid_alert" in _rules("> [!NOTE] <!-- trailing comment -->\n> Body.\n")
    # Alert marker appearing after another block inside a blockquote must be rejected
    assert "invalid_alert" in _rules("> ## Heading\n>\n> [!NOTE]\n> Body.\n")
    assert "invalid_alert" in _rules("> ---\n>\n> [!TIP]\n> Body.\n")
    assert "invalid_alert" in _rules("> ```text\n> code\n> ```\n>\n> [!WARNING]\n> Body.\n")

    # validate_document must match validate_directory by exempting applied/rejected SpecDeltas
    validator = SpecValidator()
    for status in ("applied", "rejected"):
        delta_doc = SpecDocument(
            file_path=tmp_path / f"dlt-{status}.md",
            doc_type="delta/mutation",
            doc_id=f"DLT-2026-{status.upper()}",
            frontmatter={
                "type": "delta/mutation",
                "id": f"DLT-2026-{status.upper()}",
                "title": f"Historical {status} delta",
                "status": status,
                "intent": {"kind": "enabler", "motivation": "Historical ledger entry"},
                "mutations": [{"operation": "modify", "target": "SYS-ONE"}],
            },
            body="# Historical\n\nLegacy [[wikilink]] and <div>html</div>.\n",
        )
        assert validator.validate_document(delta_doc, check_markdown_dialect=True) == []

    proposed_doc = SpecDocument(
        file_path=tmp_path / "dlt-proposed.md",
        doc_type="delta/mutation",
        doc_id="DLT-2026-PROPOSED",
        frontmatter={
            "type": "delta/mutation",
            "id": "DLT-2026-PROPOSED",
            "title": "Proposed delta",
            "status": "proposed",
            "intent": {"kind": "enabler", "motivation": "Active proposal"},
            "mutations": [{"operation": "modify", "target": "SYS-ONE"}],
        },
        body="# Proposed\n\nDisallowed [[wikilink]].\n",
    )
    errs_prop = validator.validate_document(proposed_doc, check_markdown_dialect=True)
    assert any("obsidian_wikilink" in e for e in errs_prop)


def test_http_linker_ignores_fenced_routes_and_resolves_eidos_relative_paths(tmp_path: Path) -> None:
    """Verify http/linker.py strips fenced code blocks from rest_http contracts and resolves eidos/-relative paths."""
    import sqlite3

    from eidos.core.index.http.linker import _extract_contract_http_routes

    repo = tmp_path / "http_repo"
    ctr_dir = repo / "eidos" / "architecture" / "contracts"
    ctr_dir.mkdir(parents=True)
    ctr_file = ctr_dir / "orders.md"
    ctr_file.write_text(
        "---\n"
        "type: tech/contract\n"
        "id: CTR-ORDERS-HTTP\n"
        "title: Orders HTTP\n"
        "owning_container: CNT-ORDERS\n"
        "protocol: rest_http\n"
        "status: active\n"
        "---\n"
        "# Orders HTTP\n\n"
        "| Method | Path |\n"
        "| --- | --- |\n"
        "| `POST` | `/v1/orders` |\n\n"
        "```markdown\n"
        "| Method | Path |\n"
        "| --- | --- |\n"
        "| `DELETE` | `/v1/fenced-example` |\n\n"
        "`GET /v1/fenced-backtick`\n"
        "```\n",
        encoding="utf-8",
    )

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO metadata VALUES ('repo_root', ?)", (str(repo),))
    conn.execute("CREATE TABLE entities (id TEXT, type TEXT, status TEXT, file_path TEXT, data_json TEXT)")
    # Store spec-root-relative path without 'eidos/' prefix to exercise the eidos/ fallback path as well
    conn.execute(
        "INSERT INTO entities VALUES (?, 'tech/contract', 'active', ?, ?)",
        (
            "CTR-ORDERS-HTTP",
            "architecture/contracts/orders.md",
            '{"protocol":"rest_http","owning_container":"CNT-ORDERS"}',
        ),
    )
    routes = _extract_contract_http_routes(conn, repo)
    assert ("POST", "/v1/orders") in routes
    assert ("DELETE", "/v1/fenced-example") not in routes
    assert ("GET", "/v1/fenced-backtick") not in routes


def test_surface_extract_project_paths_memory_and_affected_tests_edge_cases(tmp_path: Path) -> None:
    """Cover spec-root-relative .md filtering, frontmatter probing, memory Markdown sanitizer/summary, and external eidos_dir."""
    from eidos.core.index.graph.graph_index import ArchitecturalIndex
    from eidos.core.lifecycle.memory.format import _derive_memory_summary, sanitize_memory_markdown_body
    from eidos.core.spec.surface_extract import _is_spec_md_path, resolve_all_source_paths
    from eidos.core.workspace.project_paths import _has_eidos_spec_frontmatter

    repo = tmp_path / "repo"
    spec_root = repo / "custom_specs"
    (spec_root / "architecture" / "components").mkdir(parents=True)
    comp_spec = spec_root / "architecture" / "components" / "foo.md"
    comp_spec.write_text("# Foo\n", encoding="utf-8")
    readme_src = repo / "README.md"
    readme_src.write_text("# Repo Readme\n", encoding="utf-8")

    # _is_spec_md_path and resolve_all_source_paths filter ./eidos/*.md, custom_specs/*.md, and spec-root-relative .md
    assert _is_spec_md_path("./eidos/system.md", repo.resolve(), spec_root.resolve()) is True
    assert _is_spec_md_path("custom_specs/architecture/components/foo.md", repo.resolve(), spec_root.resolve()) is True
    assert _is_spec_md_path("architecture/components/foo.md", repo.resolve(), spec_root.resolve()) is True
    assert _is_spec_md_path("README.md", repo.resolve(), spec_root.resolve()) is False
    assert resolve_all_source_paths(repo, spec_root, "architecture/components/foo.md") == []
    assert resolve_all_source_paths(repo, spec_root, "./eidos/system.md") == []

    # _has_eidos_spec_frontmatter edge cases: missing file (OSError), empty YAML closing delimiter, valid frontmatter
    assert _has_eidos_spec_frontmatter(tmp_path / "does-not-exist.md") is False
    plain_fm = tmp_path / "plain.md"
    plain_fm.write_text("---\ntitle: Just Docs\n---\n# Docs\n", encoding="utf-8")
    assert _has_eidos_spec_frontmatter(plain_fm) is False
    eidos_fm = tmp_path / "spec.md"
    eidos_fm.write_text("---\ntype: product/system\n---\n# Sys\n", encoding="utf-8")
    assert _has_eidos_spec_frontmatter(eidos_fm) is True

    # memory/format.py sanitizer & summary edge cases
    sanitized = sanitize_memory_markdown_body(
        "Preserve `<span>` inline code while escaping <div>raw</div>.\n\n"
        "----\n"
        "Prose between two horizontal rules stays prose.\n"
        "----\n\n"
        "~~~~python\n"
        "x = '```nested```'\n"
        "~~~~\n"
    )
    assert "`<span>`" in sanitized
    assert r"\<div>" in sanitized
    assert "Prose between two horizontal rules stays prose." in sanitized
    assert sanitized.count("\n---\n") == 2
    assert "````python\nx = '```nested```'\n````" in sanitized
    assert lint_markdown_dialect(sanitized) == []

    summary = _derive_memory_summary(
        "Fallback Title",
        "<!--\nmulti-line comment\nstill inside\n-->\n<!-- inline --> First real guidance sentence. Second sentence.\n",
    )
    assert summary == "First real guidance sentence."
    assert _derive_memory_summary("Fallback Title", "```python\nconn.execute('PRAGMA journal_mode=WAL')") == (
        "Fallback Title"
    )

    # affected_tests with external eidos_dir outside repo_root
    ext_repo = tmp_path / "ext_repo"
    ext_eidos = tmp_path / "ext_eidos"
    ext_repo.mkdir()
    ext_eidos.mkdir()
    (ext_eidos / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-EXT\ntitle: Ext\nstatus: active\narchetypes: [cli_tool]\n---\n# Ext\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(repo_root=ext_repo, eidos_dir=ext_eidos)
    idx.sync(force=True)
    res = idx.get_affected_tests(["README.md"])
    assert isinstance(res, list)


def test_dialect_leading_inline_code_not_false_positive_and_memory_paren_lists() -> None:
    """Verify inline code/image/HTML spans use a non-whitespace sentinel in dialect linting and 1) ordered lists normalize cleanly."""
    from eidos.core.lifecycle.memory.format import _derive_memory_summary, sanitize_memory_markdown_body

    # 1. Valid Markdown starting with inline code or image followed by `=`, `!!!`, or `:::` must pass
    valid_md = (
        "# Mapping Rules\n\n"
        "- `metadata.name` = squad `slug`\n"
        "- `foo` !!! bar\n"
        "- `foo` ::: bar\n"
        "- ![badge](./badge.svg) ::: active\n"
        "- ![badge](./badge.svg) !!! note\n"
        "## Heading `{#id}`\n"
    )
    assert lint_markdown_dialect(valid_md) == []

    # Real violations must still be caught (including Pandoc heading attr list after inline code)
    assert any(v.rule == "pandoc_attr_list" for v in lint_markdown_dialect("## `code` {#id}\n"))
    # Raw inline HTML followed by `:::` or `!!!` reports only raw_html, not a bogus secondary dialect error
    assert {v.rule for v in lint_markdown_dialect("<span>x</span> ::: y\n")} == {"raw_html"}
    assert {v.rule for v in lint_markdown_dialect("<span>x</span> !!! note\n")} == {"raw_html"}

    # 2. CommonMark `1)` ordered list markers strip cleanly in _derive_memory_summary and normalize in sanitize_memory_markdown_body
    assert _derive_memory_summary("T", "1) First rule; 2) Second rule.") == "First rule; 2) Second rule."
    assert _derive_memory_summary("T", "1) First step. 2) Second step.") == "First step."
    assert sanitize_memory_markdown_body("1) First\n2) Second\n") == "1. First\n1. Second"
    assert lint_markdown_dialect(sanitize_memory_markdown_body("1) First\n2) Second\n")) == []
