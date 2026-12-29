"""Regression tests for Wave A ReDoS and hard-crasher fixes (A4, A5, A6)."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from eidos.core.index.ast import lexers as lexers_mod
from eidos.core.index.ast import php as php_mod
from eidos.core.index.ast.indexer import get_ast_indexer
from eidos.core.index.ast.lexers import _collect_sg_comment_spans, blank_comments_outside_strings
from eidos.core.index.ast.php import _php_root, _php_tokens, extract_php_symbols
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.http import expr as expr_mod
from eidos.core.index.http.expr import _flatten_ast_plus_operands, _parse_sg_root
from eidos.core.index.sync import write_phases as write_phases_mod
from eidos.core.spec.markdown_dialect import (
    _FOOTNOTE_RE,
    _has_pandoc_attr_list,
    _is_pure_html_comment,
    lint_markdown_dialect,
)


def _create_minimal_eidos_repo(root: Path) -> tuple[Path, Path]:
    """Create a minimal Eidos repo with CNT-APP owning ``src``."""
    eidos_dir = root / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True)
    (eidos_dir / "system.md").write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-CRASH\n"
        "title: Crash Test\n"
        "status: active\n"
        "archetypes:\n"
        "  - cli_tool\n"
        "---\n"
        "# Crash Test\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-APP\n"
        "title: App\n"
        "status: active\n"
        "domain: DOM-CRASH\n"
        "container_type: library\n"
        "runtime: TypeScript\n"
        "source_path:\n"
        "  - src\n"
        "---\n"
        "# App\n",
        encoding="utf-8",
    )
    return root, eidos_dir


# ---------------------------------------------------------------------------
# A4: Quadratic O(N^2) ReDoS fixes in markdown_dialect.py
# ---------------------------------------------------------------------------


def test_a4_markdown_dialect_redos_inputs_execute_in_linear_time() -> None:
    """Adversarial 20,000+ char inputs for footnote, Pandoc attr list, HTML comment, and fence checks run in linear time."""
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    lint_budget_s = 2.5 if is_instrumented else 0.25

    # 1. _FOOTNOTE_RE: repeated unclosed `[^` (with and without trailing `]`)
    footnote_unclosed = "[^" * 10_000
    t0 = time.perf_counter()
    assert _FOOTNOTE_RE.search(footnote_unclosed) is None
    assert time.perf_counter() - t0 < lint_budget_s

    footnote_with_close = "[^a" * 7_000 + " ]"
    t0 = time.perf_counter()
    assert _FOOTNOTE_RE.search(footnote_with_close) is None
    assert time.perf_counter() - t0 < lint_budget_s

    # Still detects a real footnote appended after unclosed `[^` prefixes
    t0 = time.perf_counter()
    real_violations = lint_markdown_dialect("[^a" * 500 + "[^real]\n")
    assert time.perf_counter() - t0 < lint_budget_s
    assert any(v.rule == "footnote_syntax" for v in real_violations)

    # 2. _has_pandoc_attr_list & full heading lint: long spaces + unclosed `{#...` or invalid `{#...!}`
    pandoc_unclosed = "## a" + " " * 16_000 + "{#a" + " " * 4_000
    t0 = time.perf_counter()
    assert _has_pandoc_attr_list(pandoc_unclosed) is False
    assert lint_markdown_dialect(pandoc_unclosed + "\n") == []
    assert time.perf_counter() - t0 < lint_budget_s

    pandoc_invalid_close = "## a" + " " * 16_000 + "{#a" + " " * 4_000 + "!}"
    t0 = time.perf_counter()
    assert _has_pandoc_attr_list(pandoc_invalid_close) is False
    assert lint_markdown_dialect(pandoc_invalid_close + "\n") == []
    assert time.perf_counter() - t0 < lint_budget_s

    pandoc_valid_long = "## a" + " " * 16_000 + "{#a" + " " * 4_000 + "}"
    t0 = time.perf_counter()
    assert _has_pandoc_attr_list(pandoc_valid_long) is True
    assert any(v.rule == "pandoc_attr_list" for v in lint_markdown_dialect(pandoc_valid_long + "\n"))
    assert time.perf_counter() - t0 < lint_budget_s

    # 3. _is_pure_html_comment & full html_block lint: repeated `<!--` unclosed, closed, and interleaved
    html_unclosed = "<!--" * 5_000
    t0 = time.perf_counter()
    assert _is_pure_html_comment(html_unclosed) is False
    assert any(v.rule == "raw_html" for v in lint_markdown_dialect(html_unclosed + "\n"))
    assert time.perf_counter() - t0 < lint_budget_s

    html_closed = "<!--" * 5_000 + "-->"
    t0 = time.perf_counter()
    assert _is_pure_html_comment(html_closed) is True
    assert lint_markdown_dialect(html_closed + "\n") == []
    assert time.perf_counter() - t0 < lint_budget_s

    html_interleaved = "<!-- ok --> " * 2_000 + "<div>bad</div> <!-- ok -->"
    t0 = time.perf_counter()
    assert _is_pure_html_comment(html_interleaved) is False
    assert time.perf_counter() - t0 < lint_budget_s

    # 4. _find_footnote_def_lines two-pointer scan over thousands of fences stays O(N + M)
    many_fences = "[^1]: x\n\n" + "```\n```\n" * 4_000
    t0 = time.perf_counter()
    fn_viols = lint_markdown_dialect(many_fences)
    assert time.perf_counter() - t0 < (2.5 if is_instrumented else 0.50)
    assert any(v.rule == "footnote_syntax" and v.body_line == 1 for v in fn_viols)


def test_a4_markdown_dialect_linear_helpers_preserve_exact_semantics() -> None:
    """Verify exact edge-case behavior for _is_pure_html_comment, _has_pandoc_attr_list, and _FOOTNOTE_RE."""
    # HTML comment pointer scan edge cases (including degenerate overlapping `<!-->` / `<!--->`)
    assert _is_pure_html_comment("") is False
    assert _is_pure_html_comment("   \n\t ") is False
    assert _is_pure_html_comment("<!-- single -->") is True
    assert _is_pure_html_comment("<!---->") is True
    assert _is_pure_html_comment("<!-->") is False
    assert _is_pure_html_comment("<!--->") is False
    assert _is_pure_html_comment("<!-- a --> \n\t <!-- b -->") is True
    assert _is_pure_html_comment("<!-- a --><!-- b -->") is True
    assert _is_pure_html_comment("<!-- a --> stray <!-- b -->") is False
    assert _is_pure_html_comment("<!-- unclosed") is False

    # Pandoc attribute list O(N) edge cases
    assert _has_pandoc_attr_list("Heading {#custom-id .cls}") is True
    assert _has_pandoc_attr_list("Heading\t{.cls} \t ") is True
    assert _has_pandoc_attr_list("Heading {literal} {#id}") is True
    assert _has_pandoc_attr_list("Heading") is False
    assert _has_pandoc_attr_list("{#id}") is False
    assert _has_pandoc_attr_list("Heading{#id}") is False
    assert _has_pandoc_attr_list("Heading {#id} trailing") is False
    assert _has_pandoc_attr_list("Heading {#}") is False
    assert _has_pandoc_attr_list("Heading {plain}") is False
    assert _has_pandoc_attr_list("Heading {#a} {bad}") is False

    # Footnote syntax excludes `[` so regex negation syntax `[^[a-z]]` is not matched
    assert _FOOTNOTE_RE.search("Claim[^1].") is not None
    assert _FOOTNOTE_RE.search("Regex [^[a-z]] pattern") is None
    assert lint_markdown_dialect("Plain prose [^unclosed without bracket\n") == []


# ---------------------------------------------------------------------------
# A5: Iterative AST traversal fixes (expr.py, php.py, lexers.py)
# ---------------------------------------------------------------------------


def test_a5_flatten_ast_plus_operands_handles_1500_chain_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1,500 `+`-chained TS fetch(...) args flatten iteratively without RecursionError in exact left-to-right order."""
    ts_code = 'export function f() { return fetch("/api" ' + '+ "a" ' * 1500 + "); }\n"
    reqs = get_ast_indexer().extract_http_requests(Path("src/a.ts"), ts_code)
    assert len(reqs) == 1
    assert reqs[0].name == f"GET /api{'a' * 1500}"

    # Mixed left/right nesting + TS `as` casts preserve exact left-to-right operand order
    nested_root = _parse_sg_root("(('a' + ('b' + 'c')) + (('d' as string) + 'e'));", "typescript")
    assert nested_root is not None
    bin_node = nested_root.find(kind="binary_expression")
    assert bin_node is not None
    parts = _flatten_ast_plus_operands(bin_node)
    assert parts is not None
    assert [p.text().strip() for p in parts] == ["'a'", "'b'", "'c'", "('d' as string)", "'e'"]

    # Kotlin additive_expression exercises positional-children fallback when fields are absent
    kt_root = _parse_sg_root('val u = "/api" + "/v1" + "/items"\n', "kotlin")
    assert kt_root is not None
    kt_add = kt_root.find(kind="additive_expression")
    assert kt_add is not None
    kt_parts = _flatten_ast_plus_operands(kt_add)
    assert kt_parts is not None
    assert [p.text().strip() for p in kt_parts] == ['"/api"', '"/v1"', '"/items"']

    # Non-`+` binary expressions and literals return None
    sub_root = _parse_sg_root("(1 - 2);", "typescript")
    assert sub_root is not None
    assert _flatten_ast_plus_operands(sub_root.find(kind="binary_expression")) is None
    assert _flatten_ast_plus_operands(None) is None

    # Bounded node safety cap bails out cleanly with None
    monkeypatch.setattr(expr_mod, "_MAX_PLUS_OPERAND_NODES", 4)
    assert _flatten_ast_plus_operands(bin_node) is None


def test_a5_php_tokens_handles_1500_dot_chain_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1,500 `.`-chained PHP const operands extract iteratively without RecursionError in exact left-to-right order."""
    parts = [f'"p{i}"' for i in range(1501)]
    php_code = "<?php\nclass Big {\n    public const X = " + " . ".join(parts) + ";\n}\n"
    syms = extract_php_symbols("src/Big.php", php_code)
    by_name = {s.name: s for s in syms}
    assert "Big" in by_name
    assert "X" in by_name
    sig = by_name["X"].signature
    assert sig.startswith('public const X = "p0" . "p1" . "p2"')
    assert '"p1499" . "p1500"' in sig

    # Verify comments, string literals, method body stripping, and PHP 8.4 property hooks stay intact
    hook_php = (
        "<?php\n"
        "class Hooked {\n"
        "    public string $name {\n"
        "        /* c */ get { return 'secret'; }\n"
        "        set => $this->name = $value;\n"
        "    }\n"
        "    public function greet(string $who = ' a  b '): void { /* body */ echo $who; }\n"
        "}\n"
    )
    hook_syms = {s.name: s for s in extract_php_symbols("src/Hooked.php", hook_php)}
    assert "return 'secret'" not in hook_syms["$name"].signature
    assert "=>" not in hook_syms["$name"].signature
    assert "get" in hook_syms["$name"].signature and "set" in hook_syms["$name"].signature
    assert "' a  b '" in hook_syms["greet"].signature
    assert "echo" not in hook_syms["greet"].signature

    # Direct comment node yields empty string; bounded node safety cap stops cleanly
    root = _php_root("<?php /* only comment */ function f(int $a, int $b, int $c): void {}\n")
    cmt_node = root.find(kind="comment")
    assert cmt_node is not None
    assert _php_tokens(cmt_node) == ""

    fn_node = root.find(kind="function_definition")
    assert fn_node is not None
    monkeypatch.setattr(php_mod, "_MAX_PHP_TOKEN_NODES", 4)
    bounded_sig = _php_tokens(fn_node)
    assert isinstance(bounded_sig, str)
    assert "$c" not in bounded_sig


def test_a5_blank_comments_handles_1200_nested_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
    """1,200 nested blocks in blank_comments_outside_strings complete cleanly without RecursionError."""
    nested_ts = (
        "// outer_before\n" + "{ " * 1200 + "// inner_comment\nconst keep = 1;\n" + "} " * 1200 + "// outer_after\n"
    )
    blanked = blank_comments_outside_strings(nested_ts, ext=".ts")
    assert "// outer_before" not in blanked
    assert "// inner_comment" not in blanked
    assert "// outer_after" not in blanked
    assert "const keep = 1;" in blanked
    assert blanked.count("\n") == nested_ts.count("\n")
    assert blanked.count("{") == 1200 and blanked.count("}") == 1200

    # Bounded node safety cap terminates cleanly without raising
    monkeypatch.setattr(lexers_mod, "_MAX_SG_COMMENT_WALK_NODES", 3)
    bounded_spans = _collect_sg_comment_spans("const a = 1; // c1\nconst b = 2; // c2\n", "typescript")
    assert isinstance(bounded_spans, list)


def test_a5_index_sync_e2e_handles_deep_ts_php_and_nested_files(tmp_path: Path) -> None:
    """Full ArchitecturalIndex.sync() indexes 1,500-chain TS/PHP and 1,200-nested files without RecursionError."""
    root, eidos_dir = _create_minimal_eidos_repo(tmp_path)
    src = root / "src"
    src.mkdir()
    (src / "chain.ts").write_text(
        'export function f() { return fetch("/api" ' + '+ "a" ' * 1500 + "); }\n",
        encoding="utf-8",
    )
    (src / "Big.php").write_text(
        '<?php\nclass Big {\n    public const X = "a"' + ' . "b"' * 1500 + ";\n}\n",
        encoding="utf-8",
    )
    (src / "nested.ts").write_text(
        "{ " * 1200 + "// inner\nexport const deepOk = 1;\n" + "} " * 1200,
        encoding="utf-8",
    )

    (src / "DeepInclude.php").write_text(
        "<?php\nrequire " + " . ".join(['"a"'] * 1200) + ";\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(repo_root=root, eidos_dir=eidos_dir)
    try:
        stats = idx.sync()
        assert stats.indexed_new >= 4
        with contextlib.closing(sqlite3.connect(idx.db_path)) as conn:
            indexed = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert {"src/chain.ts", "src/Big.php", "src/nested.ts", "src/DeepInclude.php"}.issubset(indexed)
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# A6: Guarded stat/read_bytes in sync Phase 4 & Phase 6 (write_phases.py)
# ---------------------------------------------------------------------------


def test_a6_sync_phase4_and_phase6_skip_unreadable_and_toctou_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreadable (chmod 000) and TOCTOU-deleted files in sync Phase 4 & 6 are skipped cleanly without aborting sync."""
    root, eidos_dir = _create_minimal_eidos_repo(tmp_path)
    src = root / "src"
    tests_dir = root / "tests"
    src.mkdir()
    tests_dir.mkdir()

    good_src = src / "good.ts"
    good_src.write_text("export const goodVal = 1;\n", encoding="utf-8")
    good_test = tests_dir / "test_good.py"
    good_test.write_text("def test_good() -> None:\n    assert True\n", encoding="utf-8")

    # Baseline sync
    idx = ArchitecturalIndex(repo_root=root, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # 1. Real chmod 000 unreadable source (Phase 4) and test (Phase 6) files (when non-root enforces perms)
        bad_src = src / "unreadable.ts"
        bad_src.write_text("export const hidden = 1;\n", encoding="utf-8")
        bad_test = tests_dir / "test_unreadable.py"
        bad_test.write_text("def test_hidden() -> None:\n    pass\n", encoding="utf-8")

        os.chmod(bad_src, 0o000)
        os.chmod(bad_test, 0o000)
        try:
            enforces_perms = False
            try:
                bad_src.read_bytes()
            except PermissionError:
                enforces_perms = True

            if enforces_perms:
                idx.sync()
                # Follow-up sync also remains crash-free
                idx.sync()
                with contextlib.closing(sqlite3.connect(idx.db_path)) as conn:
                    rows = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
                assert "src/good.ts" in rows
                assert "tests/test_good.py" in rows
                assert "src/unreadable.ts" not in rows
                assert "tests/test_unreadable.py" not in rows
        finally:
            os.chmod(bad_src, 0o644)
            os.chmod(bad_test, 0o644)
            bad_src.unlink(missing_ok=True)
            bad_test.unlink(missing_ok=True)

        # 2. Deterministic TOCTOU simulation covering all three guarded sites:
        #    (a) Phase 4 _read_file_stat_bytes -> None (src/vanished_src.ts)
        #    (b) Phase 6 tp.stat() -> FileNotFoundError (tests/test_vanished_stat.py)
        #    (c) Phase 6 _read_file_stat_bytes -> None (tests/test_vanished_read.py)
        toctou_src = src / "vanished_src.ts"
        toctou_src.write_text("export const v = 1;\n", encoding="utf-8")
        sibling_src = src / "sibling.ts"
        sibling_src.write_text("export const ok = 2;\n", encoding="utf-8")
        toctou_test_stat = tests_dir / "test_vanished_stat.py"
        toctou_test_stat.write_text("def test_v1() -> None:\n    pass\n", encoding="utf-8")
        toctou_test_read = tests_dir / "test_vanished_read.py"
        toctou_test_read.write_text("def test_v2() -> None:\n    pass\n", encoding="utf-8")

        real_read_stat_bytes = write_phases_mod._read_file_stat_bytes
        real_sorted = sorted
        entered_phase6_loop = False
        phase4_read_skipped = False
        phase6_stat_unlinked = False
        phase6_read_skipped = False

        def _fake_read_stat_bytes(p_file: Path) -> Any:
            nonlocal phase4_read_skipped, phase6_read_skipped
            if not entered_phase6_loop and p_file.name == "vanished_src.ts":
                phase4_read_skipped = True
                p_file.unlink(missing_ok=True)
            elif entered_phase6_loop and p_file.name == "test_vanished_read.py":
                phase6_read_skipped = True
                p_file.unlink(missing_ok=True)
            return real_read_stat_bytes(p_file)

        def _toctou_sorted_hook(iterable: Any, *args: Any, **kwargs: Any) -> list[Any]:
            nonlocal entered_phase6_loop, phase6_stat_unlinked
            items = real_sorted(iterable, *args, **kwargs)
            if items and isinstance(items[0], tuple) and len(items[0]) == 2 and isinstance(items[0][1], Path):
                entered_phase6_loop = True
                for _rel, cand_path in items:
                    if cand_path.name == "test_vanished_stat.py" and cand_path.exists():
                        cand_path.unlink()
                        phase6_stat_unlinked = True
            return items

        monkeypatch.setattr(write_phases_mod, "_read_file_stat_bytes", _fake_read_stat_bytes)
        monkeypatch.setattr(write_phases_mod, "sorted", _toctou_sorted_hook, raising=False)

        idx.sync(force=True)
        assert phase4_read_skipped is True
        assert phase6_stat_unlinked is True
        assert phase6_read_skipped is True
        with contextlib.closing(sqlite3.connect(idx.db_path)) as conn:
            indexed_after = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert "src/sibling.ts" in indexed_after
        assert "src/vanished_src.ts" not in indexed_after
    finally:
        idx.close()
