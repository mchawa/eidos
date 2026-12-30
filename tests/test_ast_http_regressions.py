"""Regression tests for polyglot AST extraction, visibility, signatures, references, HTTP topology, and crasher guardrails."""

from __future__ import annotations

import contextlib
import os
import sqlite3
import sys
import time
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from eidos.core.index.ast import lexers as lexers_mod
from eidos.core.index.ast import php as php_mod
from eidos.core.index.ast.iac import _compact_hcl_expr
from eidos.core.index.ast.indexer import AstGrepIndexer, extract_test_file_cache_payload, get_ast_indexer
from eidos.core.index.ast.lexers import (
    _collect_sg_comment_spans,
    _extract_sfc_script_blocks,
    blank_comments_outside_strings,
)
from eidos.core.index.ast.php import _php_root, _php_tokens, extract_php_imports, extract_php_symbols
from eidos.core.index.ast.preprocess import (
    _blank_cpp_export_macros,
    _extract_header_signature,
    _extract_ts_exported_names,
    _strip_commented_out_code_blocks,
    _strip_leading_decorators_from_signature,
    matches_bound_test_symbol,
)
from eidos.core.index.ast.references import extract_callee_leaf, extract_polyglot_references
from eidos.core.index.ast.test_spans import iter_test_function_spans, scan_and_strip_ts_calls
from eidos.core.index.ast.visibility import _ts_exported_class_expr_name
from eidos.core.index.ast_diff import (
    PublicSymbolDiff,
    _extract_overload_param_suffix,
    boundary_symbol_map,
    classify_design_changes,
    diff_public_symbols,
    diff_symbol_maps,
    has_structural_changes,
    public_symbol_map,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.http import expr as expr_mod
from eidos.core.index.http.ast_http import (
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.expr import (
    _collect_ts_declared_routers,
    _eval_url_expr,
    _extract_ts_http_method,
    _flatten_ast_plus_operands,
    _is_ts_router_receiver_name,
    _normalize_cs_empty_raw_strings,
    _parse_sg_root,
    _scan_quoted_token_end,
    _scan_triple_token_end,
    _skip_cs_verbatim_string,
    _unquote_str_token,
    normalize_http_route_path,
)
from eidos.core.index.http.frameworks import _extract_cs_base_names
from eidos.core.index.sync import write_phases as write_phases_mod
from eidos.core.spec.markdown_dialect import (
    _FOOTNOTE_RE,
    _has_pandoc_attr_list,
    _is_pure_html_comment,
    lint_markdown_dialect,
)
from tests._helpers import inv_id, write_minimal_eidos, write_text


def _ast_indexer() -> AstGrepIndexer:
    """Return the cached singleton indexer narrowed to ``AstGrepIndexer``."""
    idx = get_ast_indexer()
    assert isinstance(idx, AstGrepIndexer)
    return idx


def _create_minimal_eidos_repo(root: Path) -> tuple[Path, Path]:
    """Create a minimal Eidos repo with CNT-APP owning ``src``."""
    eidos_dir = write_minimal_eidos(root, system_id="SYS-CRASH", title="Crash Test", include_arch=False)
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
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
    )
    return root, eidos_dir


# =============================================================================
# 1. Test Spans, Skip Filtering & Binding Cache
# =============================================================================


def test_ts_playwright_skip_each_regex_and_variable_titles() -> None:
    """Filter Playwright test.describe.skip, nested .each(), regex /`/, and keep variable-titled tests."""
    inv_skip = inv_id("SKIPPED-001")
    inv_suite = inv_id("SUITE-ONLY-001")
    inv_pw_skip = inv_id("PW-SKIP-001")
    inv_pw_fixme = inv_id("PW-FIXME-002")
    inv_pw_todo = inv_id("PW-TODO-003")
    inv_pw_suite = inv_id("PW-SUITE-004")
    inv_pw_real = inv_id("PW-REAL-005")
    inv_each_skip = inv_id("EACH-SKIP-006")
    inv_md_skip = inv_id("MD-SKIP-007")
    inv_var = inv_id("VAR-ACTIVE-008")
    inv_seq = inv_id("SEQ-ACTIVE-009")
    inv_fails = inv_id("FAILS-ACTIVE-010")

    idx = AstGrepIndexer()

    # test.skip and bare describe(...) tokens MUST NOT leak into file_tokens_list
    skipped_only = (
        f'describe("{inv_suite} suite", () => {{\n'
        f'  test.skip("{inv_skip} skipped test", () => {{\n'
        f"    // {inv_skip}\n"
        "  });\n"
        f'  it.todo("{inv_suite} todo item");\n'
        f'  xit("{inv_skip} xit item", () => {{}});\n'
        "});\n"
    )
    funcs, file_toks, _, _ = extract_test_file_cache_payload("tests/auth.test.ts", skipped_only, idx)
    assert funcs == {}
    assert file_toks == []

    # Playwright test.describe.(skip|fixme|todo) suppressed in both AST spans and file_tokens_list
    pw_src = (
        'test.describe.skip("skipped pw suite", () => {\n'
        f'  test("{inv_pw_skip} hidden", async () => {{ /* {inv_pw_skip} */ }});\n'
        "});\n"
        'test.describe.fixme("fixme pw suite", () => {\n'
        f'  test("{inv_pw_fixme} hidden", async () => {{ /* {inv_pw_fixme} */ }});\n'
        "});\n"
        'test.describe.todo("todo pw suite", () => {\n'
        f'  test("{inv_pw_todo} hidden", async () => {{ /* {inv_pw_todo} */ }});\n'
        "});\n"
        f'test.describe("{inv_pw_suite} wrapper", () => {{\n'
        f'  test("active pw check", async () => {{ /* {inv_pw_real} */ }});\n'
        "});\n"
    )
    pw_bindings = idx.extract_test_bindings("tests/pw.spec.ts", pw_src)
    pw_invs = {inv for b in pw_bindings for inv in b.invariants}
    assert pw_invs == {inv_pw_real}

    pw_funcs, pw_file_toks, _, _ = extract_test_file_cache_payload("tests/pw.spec.ts", pw_src, idx)
    assert pw_file_toks == [inv_pw_real]
    assert list(pw_funcs.keys()) == ["active pw check"]
    assert all(bad not in pw_file_toks for bad in (inv_pw_skip, inv_pw_fixme, inv_pw_todo, inv_pw_suite))

    # Balanced-paren .each([fn(1), fn(2)]) in skipped suite and backtick regex literal /`/g
    regex_and_each = (
        "const tickRe = /`/g;\n"
        f'test.skip.each([makeCase(1), makeCase(2)])("{inv_each_skip} skipped %s", () => {{ /* {inv_each_skip} */ }});\n'
        f'test.skip("{inv_md_skip} after regex", () => {{ /* {inv_md_skip} */ }});\n'
        f'test.sequential("sequential active", () => {{ /* {inv_seq} */ }});\n'
        f'test.fails("fails active", () => {{ /* {inv_fails} */ }});\n'
    )
    stripped, active_titles, all_titles = scan_and_strip_ts_calls(regex_and_each)
    assert inv_each_skip not in stripped
    assert inv_md_skip not in stripped
    assert inv_seq in stripped
    assert inv_fails in stripped
    assert "sequential active" in active_titles
    assert "fails active" in active_titles
    assert f"{inv_md_skip} after regex" in (all_titles - active_titles)

    _, re_file_toks, _, _ = extract_test_file_cache_payload("tests/regex.test.mts", regex_and_each, idx)
    assert set(re_file_toks) == {inv_seq, inv_fails}

    # Variable-titled active test inside describe(...) MUST NOT wipe file_tokens
    var_titled = (
        'const NAME = "dynamic title";\n'
        f'describe("{inv_suite} outer", () => {{\n'
        "  test(NAME, () => {\n"
        f"    // {inv_var}\n"
        "  });\n"
        "});\n"
    )
    var_stripped, _, _ = scan_and_strip_ts_calls(var_titled)
    assert inv_var in var_stripped
    assert inv_suite not in var_stripped
    _, var_file_toks, _, _ = extract_test_file_cache_payload("tests/var.test.ts", var_titled, idx)
    assert var_file_toks == [inv_var]


def test_ts_generic_each_comment_rewind_and_csharp_method_skip() -> None:
    """TS `it.each<T>(...)`, trailing `// ... */` comment rewind guard, C# `[method: Ignore/Fact(Skip=...)]`."""
    idx = _ast_indexer()
    inv_each_ok = inv_id("EACH-GEN-001")
    inv_each_skip = inv_id("EACH-GEN-002")
    inv_active_prev = inv_id("PREV-ACTIVE-003")
    inv_skip_next = inv_id("NEXT-SKIP-004")
    inv_cs_active = inv_id("CS-ACTIVE-005")
    inv_cs_ign = inv_id("CS-IGN-006")
    inv_cs_fact_skip = inv_id("CS-FSKIP-007")
    inv_cs_theory_skip = inv_id("CS-TSKIP-008")

    # Generic type parameter on `.each<CaseRow>([...])(...)` for both active & skipped tests
    ts_generic_each = (
        "type CaseRow = { name: string };\n"
        f'it.each<CaseRow>([{{ name: "a" }}])("handles %s {inv_each_ok}", (row) => {{\n'
        f"  // {inv_each_ok}\n"
        "});\n"
        f'it.skip.each<CaseRow>([{{ name: "b" }}])("skipped %s {inv_each_skip}", (row) => {{\n'
        f"  // {inv_each_skip}\n"
        "});\n"
    )
    spans = iter_test_function_spans(Path("generic.test.ts"), ts_generic_each)
    assert any(f"handles %s {inv_each_ok}" in name for name, _, _, _ in spans)
    assert not any(inv_each_skip in name for name, _, _, _ in spans)
    bindings = idx.extract_test_bindings("generic.test.ts", ts_generic_each)
    bound_invs = {inv for b in bindings for inv in b.invariants}
    assert bound_invs == {inv_each_ok}

    # Active code line with trailing `// ... */` must NOT be rewound/erased when following `it.skip(...)` is stripped
    ts_rewind = (
        f"/* block header */\n"
        f'it("active test {inv_active_prev}", () => {{ expect(1).toBe(1); }}); // close */\n'
        f'it.skip("skipped {inv_skip_next}", () => {{ /* {inv_skip_next} */ }});\n'
    )
    stripped, _, _ = scan_and_strip_ts_calls(ts_rewind)
    assert inv_active_prev in stripped
    assert inv_skip_next not in stripped
    rewind_invs = {inv for b in idx.extract_test_bindings("rewind.test.ts", ts_rewind) for inv in b.invariants}
    assert rewind_invs == {inv_active_prev}

    # C# `[method: Ignore("...")]` and `[method: Fact(Skip = "...")]` / `[method: Theory(Skip = "...")]`
    cs_code = (
        "public class AttrSkipTests {\n"
        "    [method: Test]\n"
        '    [method: Ignore("disabled")]\n'
        f"    public void IgnoredMethod() {{ /* {inv_cs_ign} */ }}\n"
        '    [method: Fact(Skip = "pending")]\n'
        f"    public void SkippedFact() {{ /* {inv_cs_fact_skip} */ }}\n"
        '    [method: Theory(Skip = "flaky")]\n'
        f"    public void SkippedTheory() {{ /* {inv_cs_theory_skip} */ }}\n"
        "    [method: Fact]\n"
        f"    public void ActiveFact() {{ /* {inv_cs_active} */ }}\n"
        "}\n"
    )
    cs_invs = {inv for b in idx.extract_test_bindings("AttrSkipTests.cs", cs_code) for inv in b.invariants}
    assert cs_invs == {inv_cs_active}


def test_deno_test_and_ts_test_spans() -> None:
    """Deno.test checks only options objects for `ignore`/`name`, and TS spans support whitespace, fit/ftest, and shuffle."""
    inv1 = inv_id("DENO-ACTIVE-1")
    inv2 = inv_id("DENO-ACTIVE-2")
    src = (
        f'Deno.test("body has ignore", () => {{ const cfg = {{ ignore: true }}; /* {inv1} */ }});\n'
        f'Deno.test({{ name: "obj fn has ignore", fn() {{ const cfg = {{ ignore: true }}; /* {inv2} */ }} }});\n'
        'Deno.test("skipped via opts", { ignore: true }, () => {});\n'
        'Deno.test({ name: "skipped obj", ignore: true, fn() {} });\n'
        'Deno.test(function namedDenoFn() { const o = { name: "wrongInnerName" }; });\n'
        'fit("focused it", () => {});\n'
        'ftest("focused test", () => {});\n'
        'test . only("spaced dot test", () => {});\n'
        'Deno . test("spaced deno test", () => {});\n'
        'describe.shuffle.skip("shuffled skipped", () => { it("hidden shuffled", () => {}); });\n'
        'describe.skip.shuffle("skip then shuffle", () => { it("hidden skip shuffle", () => {}); });\n'
        'describe.shuffle("active shuffle", () => { it("visible shuffled", () => {}); });\n'
    )
    spans = iter_test_function_spans(Path("deno_and_ts.test.ts"), src)
    titles = {name for name, _, _, _ in spans}

    assert "body has ignore" in titles
    assert "obj fn has ignore" in titles
    assert "namedDenoFn" in titles
    assert "wrongInnerName" not in titles
    assert "skipped via opts" not in titles
    assert "skipped obj" not in titles
    assert "focused it" in titles
    assert "focused test" in titles
    assert "spaced dot test" in titles
    assert "spaced deno test" in titles
    assert "visible shuffled" in titles
    assert "hidden shuffled" not in titles
    assert "hidden skip shuffle" not in titles


def test_rust_intervening_comments_and_csharp_comma_test_attrs() -> None:
    """Rust comments between `#[test]` and `fn`, and C# `[Trait(...), Fact]` must be captured."""
    idx = _ast_indexer()
    inv_rs1 = inv_id("RUST-CMT-001")
    inv_rs2 = inv_id("RUST-DOC-002")
    inv_cs = inv_id("CS-COMMA-003")

    rust_code = (
        "#[test]\n"
        f"// Verifies {inv_rs1}\n"
        f"/// Doc note for {inv_rs2}\n"
        "fn handles_overflow() {\n"
        "    assert!(true);\n"
        "}\n"
    )
    rs_bindings = idx.extract_test_bindings("tests/overflow.rs", rust_code)
    assert len(rs_bindings) == 1
    assert rs_bindings[0].test_name == "handles_overflow"
    assert rs_bindings[0].invariants == sorted([inv_rs1, inv_rs2])

    cs_code = (
        "public class BillingTests {\n"
        '    [Trait("Category", "Unit"), Fact]\n'
        "    public void RejectsNegativeTotal() {\n"
        f"        // {inv_cs}\n"
        "    }\n"
        "}\n"
    )
    cs_spans = iter_test_function_spans(Path("BillingTests.cs"), cs_code)
    assert any("RejectsNegativeTotal" in name for name, _, _, _ in cs_spans)
    cs_bindings = idx.extract_test_bindings("BillingTests.cs", cs_code)
    assert any("RejectsNegativeTotal" in b.test_name and inv_cs in b.invariants for b in cs_bindings)


def test_php_phpdoc_preserved_with_intervening_line_comment() -> None:
    """`/** @test */` followed by `//` or `#` comment must still detect PHPUnit test and docstring."""
    idx = _ast_indexer()
    inv_auth = inv_id("AUTH-PHP-001")
    php_test = (
        "<?php\n"
        "namespace Tests\\Auth;\n"
        "class TokenTest {\n"
        "    /** @test */\n"
        f"    // checks {inv_auth}\n"
        "    public function rejectsExpiredToken(): void {}\n"
        "}\n"
    )
    bindings = idx.extract_test_bindings("tests/TokenTest.php", php_test)
    assert any("rejectsExpiredToken" in b.test_name and inv_auth in b.invariants for b in bindings)

    php_doc_src = (
        "<?php\n"
        "namespace App;\n"
        "class Service {\n"
        "    /** Primary entry docstring. */\n"
        "    # note: do not use /** inside hash comment\n"
        "    public function run(): void {}\n"
        "}\n"
    )
    syms = {s.name: s for s in idx.extract_symbols("src/Service.php", php_doc_src)}
    assert syms["run"].docstring == "Primary entry docstring."


def test_python_unittest_camelcase_test_methods() -> None:
    """Python unittest camelCase test methods (def testLogin(self):) are discovered by test_spans."""
    idx = _ast_indexer()
    py_test = (
        "import unittest\n"
        "def testdata():\n"
        "    return 1\n"
        "class Helper:\n"
        "    def testdata(self):\n"
        "        return 2\n"
        "class TestAuth(unittest.TestCase):\n"
        "    def testLogin(self):\n"
        "        # INV-AUTH-001  # eidos:fixture\n"
        "        self.assertTrue(True)\n"
        "    def testlogin(self):\n"
        "        # INV-AUTH-002  # eidos:fixture\n"
        "        self.assertTrue(True)\n"
        "class AuthSpec(unittest.TestCase):\n"
        "    def testLogout(self):\n"
        "        # INV-AUTH-003  # eidos:fixture\n"
        "        self.assertTrue(True)\n"
    )
    span_names = {name for name, _, _, _ in iter_test_function_spans("tests/test_auth.py", py_test)}
    assert {"TestAuth::testLogin", "testLogin", "TestAuth::testlogin", "AuthSpec::testLogout"} <= span_names
    assert "testdata" not in span_names
    assert "Helper::testdata" not in span_names

    bindings = {b.test_name: b.invariants for b in idx.extract_test_bindings("tests/test_auth.py", py_test)}
    assert bindings["TestAuth::testLogin"] == ["INV-AUTH-001"]  # eidos:fixture
    assert bindings["TestAuth::testlogin"] == ["INV-AUTH-002"]  # eidos:fixture
    assert bindings["AuthSpec::testLogout"] == ["INV-AUTH-003"]  # eidos:fixture


def test_matches_bound_test_symbol_prose_spaces() -> None:
    """Vitest/Jest prose titles containing spaces and dots must never false-match broken `::` or `.` bindings."""
    assert matches_bound_test_symbol("reads a.b.c", "b::c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("Suite::reads a.b.c", "b::c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("reads a.b.c", "b.c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("reads a.b.c", "c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("Suite::reads a.b.c", "reads a.b.c", "web/app.test.ts") is True
    assert matches_bound_test_symbol("Outer::Suite::reads a.b.c", "Suite::reads a.b.c", "web/app.test.ts") is True
    assert matches_bound_test_symbol("OrdersTest::testCreate", "OrdersTest.testCreate", "OrdersTest.java") is True


# =============================================================================
# 2. Lexers, Comments, SFC Scanning & C/C++ Export Macro Blanking
# =============================================================================


def test_jsx_closing_tag_and_postfix_inc_dec_do_not_trigger_regex_mode() -> None:
    """`</div>` and `x++ / 2` must not match as regex literals and leak trailing comments."""
    idx = _ast_indexer()

    # Behavioral checks via SgRoot-backed blank_comments_outside_strings
    assert "comment" not in blank_comments_outside_strings("const el = <div>hello</div>; // comment\n", ".tsx")
    assert "comment" not in blank_comments_outside_strings("const el = <>hi</>; // comment\n", ".tsx")
    assert "comment" not in blank_comments_outside_strings("const r = x++ / 2; // comment\n", ".ts")
    assert "comment" not in blank_comments_outside_strings("const r = x-- / 2; // comment\n", ".ts")
    # Valid regexes containing comment-like sequences must be preserved
    assert "/foo\\/\\/bar/gi" in blank_comments_outside_strings("const r = /foo\\/\\/bar/gi; // drop\n", ".ts")
    assert "drop" not in blank_comments_outside_strings("const r = /foo\\/\\/bar/gi; // drop\n", ".ts")

    tsx_code = (
        "export function View() {\n"
        '  const x = <div>hello</div>; // don\'t call fetch("/fake")\n'
        '  // fetch("/also-fake")\n'
        '  return fetch("/real");\n'
        "}\n"
    )
    reqs = [s.name for s in idx.extract_http_requests(Path("View.tsx"), tsx_code)]
    assert reqs == ["GET /real"]

    inc_code = (
        "export function calc(n: number) {\n"
        '  const ratio = n++ / 2; // don\'t fetch("/fake-inc")\n'
        '  const dec = n-- / 3; // don\'t fetch("/fake-dec")\n'
        '  return fetch("/actual");\n'
        "}\n"
    )
    inc_reqs = [s.name for s in idx.extract_http_requests(Path("calc.ts"), inc_code)]
    assert inc_reqs == ["GET /actual"]


def test_nested_js_ts_template_literals_preserve_urls_and_blank_comments() -> None:
    """Nested template literals with `//` or `/*` must not corrupt string state or drop fetch requests."""
    idx = _ast_indexer()
    src = (
        "export function load(isProd: boolean) {\n"
        "  // real comment fetch('/commented-out')\n"
        "  return fetch(`${isProd ? `https://api.example.com` : `http://localhost:3000`}/v1/users`);\n"
        "}\n"
    )
    blanked = blank_comments_outside_strings(src, ".ts")
    assert "https://api.example.com" in blanked
    assert "http://localhost:3000" in blanked
    assert "/v1/users" in blanked
    assert "/commented-out" not in blanked

    reqs = [s.name for s in idx.extract_http_requests(Path("client.ts"), src)]
    assert reqs == ["GET /v1/users"]

    # Deeply nested template literal with object braces and /* inside inner backtick
    deep = "const x = `${fn({ a: 1 }) ? `a /* keep */ ${`b://c`}` : `d`}/tail`;\n/* const dead = fetch('/fake'); */\n"
    deep_blanked = blank_comments_outside_strings(deep, ".ts")
    assert "a /* keep */" in deep_blanked
    assert "b://c" in deep_blanked
    assert "/fake" not in deep_blanked

    # _strip_commented_out_code_blocks must also preserve nested template literals
    stripped_code = _strip_commented_out_code_blocks(deep, "tests/deep.test.ts")
    assert "a /* keep */" in stripped_code
    assert "/fake" not in stripped_code


def test_nested_block_comments_kotlin_raw_strings_and_cpp_digit_separators() -> None:
    """Nested block comments in Rust/Kotlin/Swift, Kotlin raw `\"\"\"...\\\"\"\"`, and C++14 `1'000`."""
    idx = _ast_indexer()

    # Nested block comments in Rust, Kotlin, Swift
    rs_src = '/* outer /* inner */ #[get("/commented-out")] fn dead() {} */\n#[get("/live")] fn live() {}\n'
    assert {s.name for s in idx.extract_http_endpoints(Path("routes.rs"), rs_src)} == {"GET /live"}

    kt_nested = '/* outer /* inner */ @GetMapping("/dead") */\n@GetMapping("/alive")\nfun alive() {}\n'
    assert {s.name for s in idx.extract_http_endpoints(Path("Ctrl.kt"), kt_nested)} == {"GET /alive"}

    sw_nested = "/* outer /* inner */ let dead = 1; */\nlet live = 2;\n"
    sw_blanked = blank_comments_outside_strings(sw_nested, ".swift")
    assert "dead" not in sw_blanked and "let live = 2;" in sw_blanked

    # Kotlin raw string ending in backslash
    kt_raw = (
        "class PathCtrl {\n"
        '    val dir = """C:\\dir\\"""\n'
        '    // @GetMapping("/fake")\n'
        '    @GetMapping("/real")\n'
        "    fun real() {}\n"
        "}\n"
    )
    assert {s.name for s in idx.extract_http_endpoints(Path("PathCtrl.kt"), kt_raw)} == {"GET /real"}

    # C++14 digit separators (1'000, 0xFF'FF) while preserving C++17 u8'a' char literals
    cpp_src = (
        "const int limit = 1'000'000;\n"
        "const int mask = 0xFF'FF;\n"
        "const char c = u8'a';\n"
        "// secret_comment_line\n"
        "/* secret_block_comment */\n"
        "int live = 42;\n"
    )
    cpp_blanked = blank_comments_outside_strings(cpp_src, ".cpp")
    assert "secret_comment_line" not in cpp_blanked
    assert "secret_block_comment" not in cpp_blanked
    assert "int live = 42;" in cpp_blanked

    # _strip_commented_out_code_blocks also handles C++ digit separators & Rust nested block comments
    cpp_test = "int n = 1'000;\n// int fake = 2;\nint real = 3;\n"
    cpp_stripped = _strip_commented_out_code_blocks(cpp_test, "tests/num.cpp")
    assert "fake" not in cpp_stripped and "int real = 3;" in cpp_stripped


def test_strip_commented_out_code_cpp11_raw_strings_and_java_text_blocks() -> None:
    """Preserve C++11 raw strings and Java JEP 378 escaped triple-quote text blocks while blanking real comments."""
    cpp_src = (
        'const char* a = R"(/* int fake1 = 1; */ // return 0;)";\n'
        'const char* b = R"delim(// int fake2 = 2; /* still raw */)delim";\n'
        'const char* c = u8R"RAW(foo "bar" // int fake3 = 3;)RAW";\n'
        'const wchar_t* d = LR"(/* int fake4 = 4; */)";\n'
        "// int deadCode = 99;\n"
        "/* int deadBlock = 100; */\n"
    )
    stripped_cpp = _strip_commented_out_code_blocks(cpp_src, Path("raw_test.cpp"))
    assert "fake1 = 1" in stripped_cpp
    assert "fake2 = 2" in stripped_cpp
    assert "fake3 = 3" in stripped_cpp
    assert "fake4 = 4" in stripped_cpp
    assert "deadCode" not in stripped_cpp
    assert "deadBlock" not in stripped_cpp

    blanked_cpp = blank_comments_outside_strings(cpp_src, ".cpp")
    assert "fake1 = 1" in blanked_cpp
    assert "fake2 = 2" in blanked_cpp
    assert "fake3 = 3" in blanked_cpp
    assert "fake4 = 4" in blanked_cpp
    assert "deadCode" not in blanked_cpp
    assert "deadBlock" not in blanked_cpp

    java_src = (
        "class TextBlockTest {\n"
        '    String doc = """\n'
        '        prefix \\"""\n'
        "        // int insideBlock = 1;\n"
        "        /* int alsoInside = 2; */\n"
        '        """;\n'
        "    // int outsideDead = 3;\n"
        "}\n"
    )
    stripped_java = _strip_commented_out_code_blocks(java_src, Path("TextBlockTest.java"))
    assert "insideBlock = 1" in stripped_java
    assert "alsoInside = 2" in stripped_java
    assert "outsideDead" not in stripped_java


def test_kotlin_raw_strings_and_ts_function_return_object_type_signature() -> None:
    """Kotlin sibling raw strings ending in `\\` and TS `(): () => { ... } {` signature headers."""
    kt_semi = 'val a = """C:\\dir\\"""; val b = """\n// inside b\n"""\n// outside comment\n'
    kt_semi_out = blank_comments_outside_strings(kt_semi, ".kt")
    assert "// inside b" in kt_semi_out
    assert "outside comment" not in kt_semi_out

    kt_pair = 'val p = Pair("""C:\\dir\\""", """\n// inside pair\n""")\n// outside pair\n'
    kt_pair_out = blank_comments_outside_strings(kt_pair, ".kt")
    assert "// inside pair" in kt_pair_out
    assert "outside pair" not in kt_pair_out

    ts_fn_ret = "export function make(): () => { ok: boolean } {\n  return () => ({ ok: true });\n}\n"
    sig_ret = _extract_header_signature(ts_fn_ret, lang="typescript")
    assert "{ ok: boolean }" in sig_ret
    assert "return () =>" not in sig_ret

    ts_gen_ret = "export function makeGen(): <T>(x: T) => { val: T } {\n  return (x) => ({ val: x });\n}\n"
    sig_gen = _extract_header_signature(ts_gen_ret, lang="typescript")
    assert "{ val: T }" in sig_gen
    assert "return (x)" not in sig_gen

    ts_arrow = "export const handler = (x: number) => {\n  return x + 1;\n};\n"
    sig_arrow = _extract_header_signature(ts_arrow, lang="typescript")
    assert "return x + 1" not in sig_arrow

    ts_curried = "export const curried = (x: number) => (y: number) => {\n  return x + y;\n};\n"
    sig_curried = _extract_header_signature(ts_curried, lang="typescript")
    assert "return x + y" not in sig_curried


def test_rust_lifetime_heuristic_scoped_and_safe_for_non_rust_strings() -> None:
    """Non-Rust single-quoted strings after '+' or ',' are never misclassified as Rust lifetimes."""
    assert "drop_py" not in blank_comments_outside_strings("title = 'Billing' + 'v2 ) API' # drop_py\n", ".py")
    assert "'v2 ) API'" in blank_comments_outside_strings("title = 'Billing' + 'v2 ) API' # drop_py\n", ".py")

    hdr = _extract_header_signature(
        "export function format(tags = ['a', 'hello { world']): void {\n  const secret = 1;\n}",
        lang="typescript",
    )
    assert hdr == "export function format(tags = ['a', 'hello { world']): void"
    assert "secret" not in hdr

    idx = _ast_indexer()
    fastapi_src = (
        "from fastapi import Depends, FastAPI\n"
        "app = FastAPI(title='Billing' + 'v2 ) API', dependencies=[Depends(verify_api_key)])\n"
        "@app.route('/orders', tags=['v1', 'admin ) x'], methods=['POST'])\n"
        "def create_order():\n"
        "    return {}\n"
    )
    eps = {(ep.method, ep.path): ep for ep in extract_http_endpoints_with_metadata(idx, Path("app.py"), fastapi_src)}
    assert ("POST", "/orders") in eps
    assert eps[("POST", "/orders")].auth_mode == "authorize"
    assert eps[("POST", "/orders")].auth_policies == ("verify_api_key",)


def test_vue3_generic_script_setup_opening_tag() -> None:
    """Vue 3.3+ `<script setup generic=\"T extends Record<string, unknown>\">` must not truncate at `>`."""
    vue_src = (
        "<template><div>{{ value }}</div></template>\n"
        '<script setup lang="ts" generic="T extends Record<string, unknown>">\n'
        "export function normalizeItem(item: T): T {\n"
        '  fetch("/api/items");\n'
        "  return item;\n"
        "}\n"
        "</script>\n"
    )
    blocks = _extract_sfc_script_blocks(vue_src)
    assert len(blocks) == 1
    body, offset = blocks[0]
    assert not body.startswith('">')
    assert "export function normalizeItem" in body
    assert offset == 1

    idx = _ast_indexer()
    syms = idx.extract_symbols(Path("List.vue"), vue_src)
    fn = next((s for s in syms if s.name == "normalizeItem"), None)
    assert fn is not None
    assert fn.line_start == 3

    reqs = _extract_polyglot_http_requests(idx, Path("List.vue"), vue_src)
    assert {r.name for r in reqs} == {"GET /api/items"}

    # Single-quoted generic attribute with nested `>`
    vue_single = (
        "<script setup lang='ts' generic='T extends Map<string, Array<number>>'>\n"
        "export function runSingle(v: T) { return v; }\n"
        "</script>\n"
    )
    assert any(s.name == "runSingle" for s in idx.extract_symbols(Path("Single.vue"), vue_single))


def test_sfc_script_scanner_strings_templates_regexes_and_comments() -> None:
    """Vue/Svelte <script> scanner ignores </script> inside strings, template literals, regexes, and comments."""
    idx = _ast_indexer()
    vue_sfc = (
        "<!-- <script>export function commentedOut() {}</script> -->\n"
        '<script src="./external.js" />\n'
        '<script setup lang="ts">\n'
        'const tag1 = "</script>";\n'
        "const tag2 = '</script>';\n"
        'const esc = "a\\"</script>\\"b";\n'
        'const tmpl = `lead ${fmt("</script>")} </script> ${`nested </script>`}`;\n'
        "const re1 = /<\\/script>/gi;\n"
        "const re2 = /[</script>]/;\n"
        "const ratio = a / b;\n"
        "const n = 42;\n"
        "let c = 0; c++;\n"
        "// </script> in line comment\n"
        "/* </script> in block comment */\n"
        'import { realDep } from "./realDep";\n'
        "export function realFn(x: number): number { return x; }\n"
        "</script>\n"
        "<template><div /></template>\n"
    )
    assert idx.extract_imports("src/Comp.vue", vue_sfc) == ["./realDep"]
    syms = {s.name: s for s in idx.extract_symbols("src/Comp.vue", vue_sfc)}
    assert "realFn" in syms and syms["realFn"].is_public is True
    assert "commentedOut" not in syms

    # Unclosed script tag fails gracefully without crashing
    unclosed = '<script lang="ts">\nconst x = 1;\n'
    assert _extract_sfc_script_blocks(unclosed) == [(unclosed, 0)]


def test_cpp_export_macro_preserves_final_classes_and_opaque_typedefs() -> None:
    """`_blank_cpp_export_macros` must not blank uppercase `final` class names or opaque C/C++ typedef tags."""
    src = (
        "class HTTP final {\n"
        "public:\n"
        "    void serve();\n"
        "};\n"
        "\n"
        "class API final : public BaseService {\n"
        "public:\n"
        "    void call();\n"
        "};\n"
        "\n"
        "class API_CLIENT final {\n"
        "public:\n"
        "    void send();\n"
        "};\n"
        "\n"
        "typedef struct HTTP_CTX http_ctx_t;\n"
        "typedef struct API_CTX api_ctx_t;\n"
        "typedef enum ERR_CODE err_code_t;\n"
        "struct HTTP_CTX global_ctx;\n"
        "\n"
        "class MY_API Foo final {\n"
        "public:\n"
        "    void bar();\n"
        "};\n"
        "\n"
        "class __declspec(dllexport) HTTP2 final {\n"
        "public:\n"
        "    void baz();\n"
        "};\n"
        "\n"
        "class CUSTOM_VIS Widget final {\n"
        "public:\n"
        "    void draw();\n"
        "};\n"
    )

    blanked = _blank_cpp_export_macros(src)
    assert "typedef struct HTTP_CTX http_ctx_t;" in blanked
    assert "typedef struct API_CTX api_ctx_t;" in blanked
    assert "typedef enum ERR_CODE err_code_t;" in blanked
    assert "struct HTTP_CTX global_ctx;" in blanked
    assert "class HTTP final" in blanked
    assert "class API final : public BaseService" in blanked
    assert "class API_CLIENT final" in blanked
    assert "class __declspec(dllexport) HTTP2 final" in blanked
    assert "MY_API" not in blanked
    assert "CUSTOM_VIS" not in blanked

    idx = _ast_indexer()
    syms = idx.extract_symbols(Path("service.hpp"), src)
    classes = {s.name for s in syms if s.kind == "class"}
    methods = {(s.parent_symbol, s.name) for s in syms if s.kind == "method"}

    assert {"HTTP", "API", "API_CLIENT", "Foo", "HTTP2", "Widget"} <= classes
    assert ("HTTP", "serve") in methods
    assert ("API", "call") in methods
    assert ("API_CLIENT", "send") in methods
    assert ("Foo", "bar") in methods
    assert ("HTTP2", "baz") in methods
    assert ("Widget", "draw") in methods


def test_cpp_export_macro_preserves_names_before_single_colon() -> None:
    """C++ class/enum/constructor names before single `:` must not be blanked, while `::` return types still blank."""
    src = (
        "class API_FOO : public Base {\n"
        "public:\n"
        "    void run();\n"
        "};\n"
        "\n"
        "enum class API_LEVEL : uint8_t {\n"
        "    Low = 0,\n"
        "    High = 1\n"
        "};\n"
        "\n"
        "class API_CTX {\n"
        "    int x;\n"
        "public:\n"
        "    API_CTX() : x(0) {}\n"
        "    API_CTX(int v) : x(v) {}\n"
        "    void reset();\n"
        "};\n"
        "\n"
        "API_EXPORT ::std::string format_name();\n"
        "class MY_API Concrete : public Base {\n"
        "public:\n"
        "    void work();\n"
        "};\n"
        "MY_API [[nodiscard]] int compute_val();\n"
        "int buf[API_MAX ];\n"
    )
    blanked = _blank_cpp_export_macros(src)
    assert "class API_FOO : public Base" in blanked
    assert "enum class API_LEVEL : uint8_t" in blanked
    assert "API_CTX() : x(0)" in blanked
    assert "API_CTX(int v) : x(v)" in blanked
    assert "API_MAX" in blanked
    assert "API_EXPORT" not in blanked
    assert "::std::string format_name();" in blanked
    assert "MY_API" not in blanked
    assert "Concrete : public Base" in blanked

    idx = _ast_indexer()
    syms = idx.extract_symbols(Path("api.hpp"), src)
    classes = {s.name for s in syms if s.kind == "class"}
    enums = {s.name for s in syms if s.kind == "enum"}
    funcs = {s.name for s in syms if s.kind == "function"}
    methods = {(s.parent_symbol, s.name) for s in syms if s.kind == "method"}

    assert {"API_FOO", "API_CTX", "Concrete"} <= classes
    assert "API_LEVEL" in enums
    assert {"format_name", "compute_val"} <= funcs
    assert ("API_FOO", "run") in methods
    assert ("API_CTX", "reset") in methods
    assert ("Concrete", "work") in methods


def test_cpp_opaque_pointer_const_ref_and_multi_alias_typedefs() -> None:
    """Preserve opaque C/C++ typedef tags with cv-qualifiers, pointers, references, and comma-separated alias declarators."""
    src = (
        "typedef struct API_CTX *api_ctx_t;\n"
        "typedef struct API_CTX **api_ctx_pp_t;\n"
        "typedef struct API_CTX const *api_ctx_const_t;\n"
        "typedef struct API_CTX &api_ctx_ref_t;\n"
        "typedef struct API_CTX api_ctx_multi_t, *api_ctx_ptr_t;\n"
        "typedef const struct API_CTX *api_ctx_const_ptr_t;\n"
        "typedef volatile struct API_CTX *api_ctx_volatile_t, **api_ctx_volatile_pp_t;\n"
        "typedef const volatile struct API_CTX api_ctx_cv_t, * const api_ctx_cv_ptr_t;\n"
        "typedef enum API_STATUS api_status_t, *api_status_ptr_t;\n"
        "typedef const union API_VAL *api_val_t;\n"
        "typedef struct MY_API RealBody {\n"
        "    int id;\n"
        "} real_body_t;\n"
    )
    blanked = _blank_cpp_export_macros(src)
    assert "typedef struct API_CTX *api_ctx_t;" in blanked
    assert "typedef struct API_CTX **api_ctx_pp_t;" in blanked
    assert "typedef struct API_CTX const *api_ctx_const_t;" in blanked
    assert "typedef struct API_CTX &api_ctx_ref_t;" in blanked
    assert "typedef struct API_CTX api_ctx_multi_t, *api_ctx_ptr_t;" in blanked
    assert "typedef const struct API_CTX *api_ctx_const_ptr_t;" in blanked
    assert "typedef volatile struct API_CTX *api_ctx_volatile_t, **api_ctx_volatile_pp_t;" in blanked
    assert "typedef const volatile struct API_CTX api_ctx_cv_t, * const api_ctx_cv_ptr_t;" in blanked
    assert "typedef enum API_STATUS api_status_t, *api_status_ptr_t;" in blanked
    assert "typedef const union API_VAL *api_val_t;" in blanked
    # Negative: real export macro before struct body is still blanked
    assert "MY_API" not in blanked
    assert "RealBody" in blanked

    idx = _ast_indexer()
    syms = idx.extract_symbols(Path("opaque.h"), src)
    type_names = {s.name for s in syms if s.kind == "type"}
    assert {
        "api_ctx_t",
        "api_ctx_multi_t",
        "api_ctx_ptr_t",
        "api_ctx_const_ptr_t",
        "api_ctx_volatile_t",
        "api_ctx_volatile_pp_t",
        "api_ctx_cv_t",
        "api_ctx_cv_ptr_t",
        "api_status_t",
        "api_status_ptr_t",
        "api_val_t",
        "real_body_t",
    } <= type_names


def test_cpp_export_macro_blanking_preserves_api_export_typedef_types() -> None:
    """Real C/C++ typedef types matching API_*/EXPORT_*/DLL_* are preserved while true export macros are blanked."""
    c_src = (
        "typedef int API_VERSION;\n"
        "typedef int API_STATUS;\n"
        "typedef struct API_CONFIG API_CONFIG;\n"
        "typedef int EXPORT_FORMAT;\n"
        "typedef void *DLL_HANDLE;\n"
        "typedef struct MY_EXPORT MY_EXPORT;\n"
        "typedef MY_EXPORT my_export_alias_t;\n"
        "\n"
        "API_VERSION get_version(void);\n"
        "API_STATUS init_server(const API_CONFIG *cfg) { return 0; }\n"
        "EXPORT_FORMAT get_fmt(void);\n"
        "DLL_HANDLE open_lib(const API_CONFIG *cfg);\n"
        "void inspect_export(const MY_EXPORT *cfg, const MY_EXPORT val);\n"
        "MYLIB_API int foo(void);\n"
        "API_EXPORT void bar(void);\n"
        "int CALLBACK cb(int x) { return x; }\n"
        "void WINAPI win_fn(int x) {}\n"
        "typedef int (CALLBACK *MyCallback)(int x);\n"
    )
    blanked = _blank_cpp_export_macros(c_src)
    assert "API_VERSION get_version(void);" in blanked
    assert "API_STATUS init_server(const API_CONFIG *cfg)" in blanked
    assert "EXPORT_FORMAT get_fmt(void);" in blanked
    assert "DLL_HANDLE open_lib(const API_CONFIG *cfg);" in blanked
    assert "typedef MY_EXPORT my_export_alias_t;" in blanked
    assert "void inspect_export(const MY_EXPORT *cfg, const MY_EXPORT val);" in blanked
    assert "MYLIB_API" not in blanked
    assert "API_EXPORT" not in blanked
    assert "CALLBACK" not in blanked
    assert "WINAPI" not in blanked

    idx = _ast_indexer()
    c_syms = {s.name: s for s in idx.extract_symbols(Path("api.h"), c_src)}
    for fn_name in (
        "get_version",
        "init_server",
        "get_fmt",
        "open_lib",
        "inspect_export",
        "foo",
        "bar",
        "cb",
        "win_fn",
    ):
        assert fn_name in c_syms, f"Missing C function {fn_name}: {list(c_syms)}"
        assert c_syms[fn_name].kind == "function"
    assert "API_VERSION" in (c_syms["get_version"].signature or "")
    assert "API_STATUS" in (c_syms["init_server"].signature or "")

    cpp_src = (
        "class CORE_EXPORT Widget {\n"
        "public:\n"
        "    CORE_EXPORT Widget(int x);\n"
        "    MYLIB_API API_STATUS render(const API_CONFIG *cfg);\n"
        "};\n"
    )
    cpp_syms = {(s.kind, s.name): s for s in idx.extract_symbols(Path("widget.hpp"), cpp_src)}
    assert ("class", "Widget") in cpp_syms
    assert ("method", "Widget") in cpp_syms
    assert cpp_syms[("method", "render")].parent_symbol == "Widget"


# =============================================================================
# 3. Polyglot Symbols, Visibility, Signatures & Structural Diff
# =============================================================================


def test_unexported_js_ts_object_literal_shorthand_methods_visibility() -> None:
    """Local object-literal shorthand methods must not be public/boundary exports; exported ones remain public."""
    idx = _ast_indexer()
    ts_code = (
        "const _internalCache = {\n"
        "  compute(x: number) { return x + 1; },\n"
        "};\n"
        "export const publicApi = {\n"
        "  run(x: number) { return x * 2; },\n"
        "  _privateHelper() { return 0; },\n"
        "};\n"
        "const lateApi = {\n"
        "  execute() { return true; },\n"
        "};\n"
        "export { lateApi };\n"
        "export default {\n"
        "  boot() { return 'ok'; },\n"
        "};\n"
    )
    by_name = {s.name: s for s in idx.extract_symbols(Path("cache.ts"), ts_code)}
    assert by_name["compute"].is_public is False
    assert by_name["compute"].is_boundary_export is False
    assert by_name["run"].is_public is True
    assert by_name["run"].is_boundary_export is True
    assert by_name["_privateHelper"].is_public is False
    assert by_name["execute"].is_public is True
    assert by_name["boot"].is_public is True

    cjs_code = (
        "const localObj = { hidden() { return 1; } };\n"
        "module.exports = { exposed() { return 2; } };\n"
        "exports.svc = { handle() { return 3; } };\n"
    )
    cjs_by_name = {s.name: s for s in idx.extract_symbols(Path("mod.cjs"), cjs_code)}
    assert cjs_by_name["hidden"].is_public is False
    assert cjs_by_name["hidden"].is_boundary_export is False
    assert cjs_by_name["exposed"].is_public is True
    assert cjs_by_name["handle"].is_public is True


def test_ts_js_aliased_exports_local_visibility_barrel_diff_and_es2022_strings() -> None:
    """Local aliased TS/JS exports keep local declarations public/boundary without polluting barrel re-exports, including ES2022 string aliases."""
    idx = _ast_indexer()

    # 1. Local aliased function, class, type, and const export
    local_src = (
        "function helperPrivate(x: number): number { return x; }\n"
        "function computeTax(amount: number): number { return amount * 0.1; }\n"
        "class TaxEngineImpl {\n"
        "  calculate(v: number): number { return v; }\n"
        "}\n"
        "type TaxConfig = { rate: number };\n"
        "const TAX_CAP = 100;\n"
        "export { computeTax as calculateTax, TaxEngineImpl as TaxEngine, TaxConfig as PublicTaxConfig, TAX_CAP as MAX_TAX };\n"
    )
    assert _extract_ts_exported_names(local_src, lang="typescript") == {
        "computeTax",
        "calculateTax",
        "TaxEngineImpl",
        "TaxEngine",
        "TaxConfig",
        "PublicTaxConfig",
        "TAX_CAP",
        "MAX_TAX",
    }
    assert _extract_ts_exported_names(local_src, lang="typescript", include_local_names=False) == {
        "calculateTax",
        "TaxEngine",
        "PublicTaxConfig",
        "MAX_TAX",
    }

    syms = {s.name: s for s in idx.extract_symbols(Path("tax.ts"), local_src)}
    assert syms["helperPrivate"].is_public is False
    for pub_name in ("computeTax", "TaxEngineImpl", "calculate", "TaxConfig", "TAX_CAP"):
        assert syms[pub_name].is_public is True
        assert syms[pub_name].is_boundary_export is True

    pmap = public_symbol_map(local_src, Path("tax.ts"))
    assert ("function", "", "computeTax") in pmap
    assert ("class", "", "TaxEngineImpl") in pmap
    assert ("method", "TaxEngineImpl", "calculate") in pmap
    assert ("interface", "", "TaxConfig") in pmap
    assert ("function", "", "helperPrivate") not in pmap

    # 2. Local `export { computeTax as default }` in both TS and JS
    for fname, lang in (("tax_default.ts", "typescript"), ("tax_default.js", "javascript")):
        default_src = "function computeTax(amount) { return amount * 0.1; }\nexport { computeTax as default };\n"
        assert _extract_ts_exported_names(default_src, lang=lang) == {"computeTax"}
        assert _extract_ts_exported_names(default_src, lang=lang, include_local_names=False) == {"default"}
        tax_sym = next(s for s in idx.extract_symbols(Path(fname), default_src) if s.name == "computeTax")
        assert tax_sym.is_public is True
        assert tax_sym.is_boundary_export is True

    # 3. Barrel `index.ts`: no spurious `reexport computeTax` entry while keeping local declaration public/boundary
    barrel_local_src = (
        "function computeTax(amount: number): number { return amount * 0.1; }\nexport { computeTax as calculateTax };\n"
    )
    bmap_local = boundary_symbol_map(barrel_local_src, Path("index.ts"))
    assert ("function", "", "computeTax") in bmap_local
    assert ("export", "", "calculateTax") in bmap_local
    assert ("export", "", "computeTax") not in bmap_local

    # 4. Re-export statement WITH `from` clause emits ONLY public alias, never internal source name
    reexp_src = 'export { Internal as Public } from "./internal";\nexport { default as DefaultAlias } from "./other";\n'
    assert _extract_ts_exported_names(reexp_src, lang="typescript") == {"Public", "DefaultAlias"}
    assert _extract_ts_exported_names(reexp_src, lang="typescript", include_local_names=False) == {
        "Public",
        "DefaultAlias",
    }
    bmap_reexp = boundary_symbol_map(reexp_src, Path("index.ts"))
    assert ("export", "", "Public") in bmap_reexp
    assert ("export", "", "DefaultAlias") in bmap_reexp
    assert all(k[2] != "Internal" for k in bmap_reexp)

    # 5. ES2022 string aliases preserve local visibility and expose unquoted alias when include_local_names=False
    str_local_src = 'function foo() { return 1; }\nexport { foo as "bar-baz" };\n'
    assert _extract_ts_exported_names(str_local_src, lang="typescript") == {"foo"}
    assert _extract_ts_exported_names(str_local_src, lang="typescript", include_local_names=False) == {"bar-baz"}
    foo_sym = next(s for s in idx.extract_symbols(Path("es2022.ts"), str_local_src) if s.name == "foo")
    assert foo_sym.is_public is True

    str_reexp_src = 'export { orig as "pub-str" } from "./other";\n'
    assert _extract_ts_exported_names(str_reexp_src, lang="typescript") == set()
    assert _extract_ts_exported_names(str_reexp_src, lang="typescript", include_local_names=False) == {"pub-str"}


def test_ts_js_exported_destructuring_with_defaults_nested_and_rest() -> None:
    """Exported JS/TS destructuring bindings with defaults, nesting, and rest patterns are extracted."""
    idx = _ast_indexer()
    src = (
        "export const { HOST = fallbackHost, PORT: SERVER_PORT = 8080, nested: { A = 1, b: B = 2 } = {}, ...REST } = cfg;\n"
        'export const [FIRST = "a", SECOND = "b", , [INNER = 3] = [], ...TAIL] = arr;\n'
    )
    expected = {"HOST", "SERVER_PORT", "A", "B", "REST", "FIRST", "SECOND", "INNER", "TAIL"}
    forbidden = {"PORT", "nested", "b", "fallbackHost", "cfg", "arr"}

    for fname, lang in (("config.ts", "typescript"), ("config.js", "javascript")):
        assert expected <= _extract_ts_exported_names(src, lang=lang)
        syms = {s.name: s for s in idx.extract_symbols(Path(fname), src)}
        for name in expected:
            assert name in syms, f"Missing {name} in {fname}"
            assert (syms[name].kind, syms[name].is_public, syms[name].is_boundary_export) == ("variable", True, True)
        assert not (forbidden & syms.keys())
        pmap = public_symbol_map(src, Path(fname))
        for name in expected:
            assert ("variable", "", name) in pmap

    src_v2 = src.replace("HOST = fallbackHost", 'HOST = "127.0.0.1", REGION = "us"')
    diff = diff_public_symbols(src, src_v2, Path("config.ts"))
    assert ("variable", "", "REGION") in diff.added


def test_typescript_namespace_scope_and_visibility() -> None:
    """TS namespaces extract parent scopes, hide private namespace exports, and expose export declare namespaces."""
    idx = _ast_indexer()

    priv_ns = (
        "namespace InternalHelper {\n"
        "  export function secretFn(x: number): number { return x; }\n"
        "  export class SecretClass { run(): void {} }\n"
        "  export const SECRET_VAL = 1;\n"
        "  export const secretArrow = (x: number) => x;\n"
        "}\n"
    )
    assert _extract_ts_exported_names(priv_ns, lang="typescript") == set()
    priv_syms = idx.extract_symbols("src/internal.ts", priv_ns)
    assert priv_syms
    assert all(not s.is_public and not s.is_boundary_export for s in priv_syms)
    assert public_symbol_map(priv_ns, "src/internal.ts") == {}
    assert boundary_symbol_map(priv_ns, "src/internal.ts") == {}

    pub_ns = (
        "export namespace AuthKit {\n"
        "  export function verifyToken(t: string): boolean { return Boolean(t); }\n"
        "  function privateHelper(): void {}\n"
        "  export class TokenBox { parse(raw: string): string { return raw; } }\n"
        "  export const VERSION = 1;\n"
        "  const LOCAL_ONLY = 2;\n"
        "  function viaClause(n: number): number { return n; }\n"
        "  export { viaClause };\n"
        "}\n"
    )
    syms = idx.extract_symbols("src/auth.ts", pub_ns)
    by_key = {(s.parent_symbol or "", s.name): s for s in syms}
    assert by_key[("", "AuthKit")].kind == "namespace"
    assert by_key[("", "AuthKit")].is_public is True
    assert by_key[("AuthKit", "verifyToken")].is_public is True
    assert by_key[("AuthKit", "verifyToken")].is_boundary_export is True
    assert by_key[("AuthKit", "privateHelper")].is_public is False
    assert by_key[("AuthKit", "TokenBox")].is_public is True
    assert by_key[("TokenBox", "parse")].is_public is True
    assert by_key[("AuthKit", "VERSION")].is_public is True
    assert by_key[("AuthKit", "LOCAL_ONLY")].is_public is False
    assert by_key[("AuthKit", "viaClause")].is_public is True

    # Renaming namespace or removing exported member triggers structural drift
    renamed = pub_ns.replace("export namespace AuthKit", "export namespace AuthV2")
    assert has_structural_changes(pub_ns, renamed, "src/auth.ts")[0] is True
    removed_member = pub_ns.replace("  export function verifyToken(t: string): boolean { return Boolean(t); }\n", "")
    assert has_structural_changes(pub_ns, removed_member, "src/auth.ts")[0] is True

    # Ambient `export declare namespace` exposes namespace and its ambient members
    amb_ns = (
        "export declare namespace LegacyNs {\n"
        "  function oldApi(x: number): void;\n"
        "  class OldCls { run(): void; }\n"
        "  const VAL: number;\n"
        "  namespace SubNs {\n"
        "    function subApi(): void;\n"
        "  }\n"
        "}\n"
    )
    amb_syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols("src/legacy.d.ts", amb_ns)}
    assert amb_syms[("", "LegacyNs")].is_public is True
    assert amb_syms[("LegacyNs", "oldApi")].is_public is True
    assert amb_syms[("LegacyNs", "OldCls")].is_public is True
    assert amb_syms[("OldCls", "run")].is_public is True
    assert amb_syms[("LegacyNs", "VAL")].is_public is True
    assert amb_syms[("LegacyNs", "SubNs")].is_public is True
    assert amb_syms[("LegacyNs.SubNs", "subApi")].is_public is True

    # Nested namespaces: exported child visible, private child hidden, dotted & re-exported visible
    nested_ns = (
        "export namespace Outer {\n"
        "  export namespace Inner { export function deep(): void {} }\n"
        "  namespace PrivateInner { export function hidden(): void {} }\n"
        "}\n"
        "export namespace Dotted.Sub { export function dottedFn(): void {} }\n"
        "namespace ReexpNs { export function reexpFn(): void {} }\n"
        "export { ReexpNs };\n"
    )
    n_syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols("src/nested.ts", nested_ns)}
    assert n_syms[("Outer.Inner", "deep")].is_public is True
    assert n_syms[("Outer", "PrivateInner")].is_public is False
    assert n_syms[("Outer.PrivateInner", "hidden")].is_public is False
    assert n_syms[("", "Dotted.Sub")].is_public is True
    assert n_syms[("Dotted.Sub", "dottedFn")].is_public is True
    assert n_syms[("", "ReexpNs")].is_public is True
    assert n_syms[("ReexpNs", "reexpFn")].is_public is True


def test_typescript_abstract_method_signatures_extracted_and_diffed() -> None:
    """TypeScript abstract methods inside abstract classes are extracted and tracked by diff_public_symbols."""
    idx = _ast_indexer()
    v1 = (
        "export abstract class Repository<T> {\n"
        "  abstract findById(id: string): Promise<T | null>;\n"
        "  public abstract save(item: T): Promise<void>;\n"
        "  protected abstract validate(item: T): boolean;\n"
        "  private helper(): void {}\n"
        "}\n"
        "abstract class InternalRepo {\n"
        "  abstract run(): void;\n"
        "}\n"
    )
    for ext in ("ts", "tsx"):
        syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols(Path(f"repo.{ext}"), v1)}
        find_sym = syms[("Repository", "findById")]
        save_sym = syms[("Repository", "save")]
        val_sym = syms[("Repository", "validate")]
        helper_sym = syms[("Repository", "helper")]
        int_sym = syms[("InternalRepo", "run")]

        assert (find_sym.kind, find_sym.is_public, find_sym.is_boundary_export) == ("method", True, True)
        assert find_sym.signature == "abstract findById(id: string): Promise<T | null>"
        assert (save_sym.kind, save_sym.is_public, save_sym.is_boundary_export) == ("method", True, True)
        assert save_sym.signature == "public abstract save(item: T): Promise<void>"
        assert (val_sym.kind, val_sym.is_public, val_sym.is_boundary_export) == ("method", False, False)
        assert (helper_sym.kind, helper_sym.is_public) == ("method", False)
        assert (int_sym.kind, int_sym.is_public, int_sym.is_boundary_export) == ("method", False, False)

    # Signature change, addition, removal, and protected-only edits in diff_public_symbols
    v2_changed = v1.replace(
        "abstract findById(id: string): Promise<T | null>;",
        "abstract findById(id: string, tenantId: string): Promise<T | null>;",
    )
    diff_chg = diff_public_symbols(v1, v2_changed, Path("repo.ts"))
    assert ("method", "Repository", "findById") in diff_chg.changed

    v2_added = v1.replace(
        "  public abstract save(item: T): Promise<void>;\n",
        "  public abstract save(item: T): Promise<void>;\n  abstract remove(id: string): Promise<boolean>;\n",
    )
    diff_add = diff_public_symbols(v1, v2_added, Path("repo.ts"))
    assert ("method", "Repository", "remove") in diff_add.added

    v2_removed = v1.replace("  public abstract save(item: T): Promise<void>;\n", "")
    diff_rem = diff_public_symbols(v1, v2_removed, Path("repo.ts"))
    assert ("method", "Repository", "save") in diff_rem.removed

    v2_prot = v1.replace(
        "protected abstract validate(item: T): boolean;", "protected abstract validate(item: T): void;"
    )
    assert not diff_public_symbols(v1, v2_prot, Path("repo.ts"))


def test_commonjs_aliased_direct_and_anonymous_default_exports() -> None:
    """CommonJS aliased/direct exports and anonymous export default callables detect breaking signature changes."""
    idx = _ast_indexer()

    # 1. CJS object pair alias: `module.exports = { publicApi: localHelper }`
    cjs_v1 = "function localHelper(a) { return a; }\nmodule.exports = { publicApi: localHelper };\n"
    cjs_body = "function localHelper(a) { return a + 1; }\nmodule.exports = { publicApi: localHelper };\n"
    cjs_v2 = "function localHelper(a, b) { return a + b; }\nmodule.exports = { publicApi: localHelper };\n"
    assert has_structural_changes(cjs_v1, cjs_body, "src/mod.js") == (False, [])
    d_cjs = diff_public_symbols(cjs_v1, cjs_v2, "src/mod.js")
    assert ("function", "", "publicApi") in d_cjs.changed

    # 2. CJS property alias: `exports.foo = localFn`
    exp_v1 = "function localFn(a) { return a; }\nexports.foo = localFn;\n"
    exp_v2 = "function localFn(a, b) { return a + b; }\nexports.foo = localFn;\n"
    assert ("function", "", "foo") in diff_public_symbols(exp_v1, exp_v2, "src/exp.js").changed

    # 3. CJS aliased class: `module.exports = { PublicSvc: LocalSvc }` & `exports.PublicSvc = LocalSvc`
    cls_alias_v1 = "class LocalSvc { run(x) { return x; } _priv() {} }\nmodule.exports = { PublicSvc: LocalSvc };\n"
    cls_alias_v2 = (
        "class LocalSvc { run(x, y) { return x + y; } _priv() {} }\nmodule.exports = { PublicSvc: LocalSvc };\n"
    )
    assert ("method", "PublicSvc", "run") in diff_public_symbols(cls_alias_v1, cls_alias_v2, "src/svc.js").changed
    cls_prop_v1 = "class LocalSvc { run(x) { return x; } }\nexports.PublicSvc = LocalSvc;\n"
    cls_prop_v2 = "class LocalSvc { run(x, y) { return x + y; } }\nexports.PublicSvc = LocalSvc;\n"
    assert ("method", "PublicSvc", "run") in diff_public_symbols(cls_prop_v1, cls_prop_v2, "src/svc2.js").changed

    # 4. CJS direct class and function expressions
    direct_cls_v1 = "module.exports = class DirectClass { execute(x) { return x; } };\n"
    direct_cls_v2 = "module.exports = class DirectClass { execute(x, y) { return x + y; } };\n"
    dc_syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols("src/direct.js", direct_cls_v1)}
    assert dc_syms[("", "DirectClass")].is_public is True
    assert dc_syms[("DirectClass", "execute")].is_public is True
    assert ("method", "DirectClass", "execute") in diff_public_symbols(
        direct_cls_v1, direct_cls_v2, "src/direct.js"
    ).changed

    # Anonymous CJS class, property class, pair class, and direct function_expression
    anon_cjs_cls = "module.exports = class { execute(x) { return x; } };\n"
    assert ("class", "", "default") in public_symbol_map(anon_cjs_cls, "src/a.js")
    assert ("method", "default", "execute") in public_symbol_map(anon_cjs_cls, "src/a.js")
    prop_cjs_cls = "exports.PropSvc = class { run(x) {} };\n"
    assert ("class", "", "PropSvc") in public_symbol_map(prop_cjs_cls, "src/b.js")
    pair_cjs_cls = "module.exports = { PairSvc: class { run(x) {} } };\n"
    assert ("class", "", "PairSvc") in public_symbol_map(pair_cjs_cls, "src/c.js")

    direct_fn_v1 = "module.exports = function(a, b) { return a + b; };\n"
    direct_fn_body = "module.exports = function(a, b) { return a * b; };\n"
    direct_fn_v2 = "module.exports = function(a, b, c) { return a + b + c; };\n"
    assert has_structural_changes(direct_fn_v1, direct_fn_body, "src/fn.js") == (False, [])
    assert ("function", "", "default") in diff_public_symbols(direct_fn_v1, direct_fn_v2, "src/fn.js").changed

    # 5. Anonymous ESM `export default function(...)` / `export default (...) => ...` / `export default class`
    def_fn_v1 = "export default function(x: number): number { return x; }\n"
    def_fn_body = "export default function(x: number): number { return x * 2; }\n"
    def_fn_v2 = "export default function(x: number, y: string): string { return y; }\n"
    assert has_structural_changes(def_fn_v1, def_fn_body, "src/mod.ts") == (False, [])
    d_def = diff_public_symbols(def_fn_v1, def_fn_v2, "src/mod.ts")
    assert ("function", "", "default") in d_def.changed
    d_rem = diff_public_symbols(def_fn_v1, "export const OTHER = 1;\n", "src/mod.ts")
    assert ("function", "", "default") in d_rem.removed
    assert ("function", "", "default") in d_rem.boundary_removed

    def_arr_v1 = "export default (x: number): number => x;\n"
    def_arr_body = "export default (x: number): number => x + 1;\n"
    def_arr_v2 = "export default (x: number, y: number): number => x + y;\n"
    assert has_structural_changes(def_arr_v1, def_arr_body, "src/arr.ts") == (False, [])
    assert ("function", "", "default") in diff_public_symbols(def_arr_v1, def_arr_v2, "src/arr.ts").changed
    assert has_structural_changes(def_arr_v1, "const k = 1;\n", "src/arr.ts")[0] is True

    def_curried = "export default (x: number) => (y: string) => x;\n"
    assert ("function", "", "default") in public_symbol_map(def_curried, "src/curried.ts")

    def_cls_v1 = "export default class { run(x: number): void {} }\n"
    def_cls_v2 = "export default class { run(x: number, y: string): void {} }\n"
    assert ("method", "default", "run") in diff_public_symbols(def_cls_v1, def_cls_v2, "src/dcls.ts").changed


def test_commonjs_module_exports_object_callable_strips_body() -> None:
    """Callables inside CommonJS `module.exports = { ... }` strip bodies to avoid false structural drift."""
    cjs_v1 = (
        "module.exports = {\n"
        "  compute: (x) => {\n"
        "    const step = x + 1;\n"
        "    return step * 2;\n"
        "  },\n"
        "  quick: (x) => x + 1,\n"
        "  calc: function (a, b) {\n"
        "    return a + b;\n"
        "  },\n"
        "  gen: function* (n) {\n"
        "    yield n;\n"
        "  },\n"
        '  VERSION: "1.0",\n'
        "};\n"
    )
    cjs_v2_body = (
        "module.exports = {\n"
        "  compute: (x) => {\n"
        "    const step = x + 100;\n"
        "    return step * 3;\n"
        "  },\n"
        "  quick: (x) => x + 99,\n"
        "  calc: function (a, b) {\n"
        "    return a * b;\n"
        "  },\n"
        "  gen: function* (n) {\n"
        "    yield n + 1;\n"
        "  },\n"
        '  VERSION: "1.0",\n'
        "};\n"
    )
    idx = _ast_indexer()
    syms = {s.name: s for s in idx.extract_symbols(Path("math.cjs"), cjs_v1)}
    assert "step" not in (syms["compute"].signature or "")
    assert "x + 1" not in (syms["quick"].signature or "")
    assert "a + b" not in (syms["calc"].signature or "")
    assert "yield" not in (syms["gen"].signature or "")

    assert not diff_public_symbols(cjs_v1, cjs_v2_body, Path("math.cjs"))

    cjs_v2_sig = cjs_v1.replace("compute: (x) =>", "compute: (x, scale) =>")
    diff_sig = diff_public_symbols(cjs_v1, cjs_v2_sig, Path("math.cjs"))
    assert ("function", "", "compute") in diff_sig.changed


def test_multiline_ts_return_object_and_polyglot_class_inheritance_headers() -> None:
    """Multiline TS object return types and C++/C#/Kotlin/Swift inheritance lists must appear in signatures."""
    ts_v1 = (
        "export function getStatus(): {\n  ok: boolean;\n  code: number;\n} {\n  return { ok: true, code: 200 };\n}\n"
    )
    ts_v2_type_change = ts_v1.replace("code: number;", "code: string;")
    ts_v2_body_only = ts_v1.replace("code: 200", "code: 201")

    diff_type = diff_public_symbols(ts_v1, ts_v2_type_change, "src/status.ts")
    assert diff_type.changed == [("function", "", "getStatus")]
    assert not diff_public_symbols(ts_v1, ts_v2_body_only, "src/status.ts")

    # Direct _extract_header_signature check with full multiline function
    hdr = _extract_header_signature(ts_v1)
    assert "ok: boolean" in hdr and "code: number" in hdr and "return" not in hdr

    # Multiline C++, C#, Kotlin, Swift class/struct inheritance headers
    cpp_v1 = "class Derived :\n    public BaseA,\n    public BaseB {\npublic:\n    void run();\n};\n"
    cpp_v2 = cpp_v1.replace("public BaseB", "public BaseC")
    assert diff_public_symbols(cpp_v1, cpp_v2, "include/derived.hpp").changed == [("class", "", "Derived")]

    cs_v1 = "public class Service :\n    BaseService,\n    IService {\n    public void Run() {}\n}\n"
    cs_v2 = cs_v1.replace("IService", "IExtendedService")
    assert diff_public_symbols(cs_v1, cs_v2, "src/Service.cs").changed == [("class", "", "Service")]

    kt_v1 = "class Derived :\n    BaseA(),\n    IBaseB {\n    fun run() {}\n}\n"
    kt_v2 = kt_v1.replace("IBaseB", "IBaseC")
    assert diff_public_symbols(kt_v1, kt_v2, "src/Derived.kt").changed == [("class", "", "Derived")]

    sw_v1 = "public struct Order:\n    Codable,\n    Equatable {\n    public func id() -> Int { return 1 }\n}\n"
    sw_v2 = sw_v1.replace("Equatable", "Hashable")
    assert diff_public_symbols(sw_v1, sw_v2, "Sources/Order.swift").changed == [("struct", "", "Order")]


def test_expression_bodied_ts_arrow_and_kotlin_single_expr_ignore_body_edits() -> None:
    """Body-only edits in TS/JS arrow functions and Kotlin single-expression functions are non-structural."""
    ts_v1 = "export const add = (a: number, b: number): number => a + b;\n"
    ts_v2_body = "export const add = (a: number, b: number): number => (a + b) * 1;\n"
    ts_v2_sig = "export const add = (a: number, b: number): bigint => a + b;\n"

    assert not diff_public_symbols(ts_v1, ts_v2_body, "src/math.ts")
    assert has_structural_changes(ts_v1, ts_v2_body, "src/math.ts") == (False, [])
    assert diff_public_symbols(ts_v1, ts_v2_sig, "src/math.ts").changed == [("function", "", "add")]

    # CommonJS arrow function export
    cjs_v1 = "exports.add = (a, b) => a + b;\n"
    cjs_v2_body = "exports.add = (a, b) => (a + b) * 1;\n"
    cjs_v2_sig = "exports.add = (a, b, c) => a + b + c;\n"
    assert not diff_public_symbols(cjs_v1, cjs_v2_body, "src/math.cjs")
    assert diff_public_symbols(cjs_v1, cjs_v2_sig, "src/math.cjs").changed == [("function", "", "add")]

    # Kotlin single-expression function
    kt_v1 = "fun add(a: Int, b: Int): Int = a + b\n"
    kt_v2_body = "fun add(a: Int, b: Int): Int = (a + b) * 1\n"
    kt_v2_sig = "fun add(a: Int, b: Long): Long = a + b\n"

    assert not diff_public_symbols(kt_v1, kt_v2_body, "src/Math.kt")
    assert has_structural_changes(kt_v1, kt_v2_body, "src/Math.kt") == (False, [])
    assert diff_public_symbols(kt_v1, kt_v2_sig, "src/Math.kt").changed == [("function", "", "add")]


def test_ts_typed_arrow_functions_inline_object_return_type_signature() -> None:
    """Typed TS arrow functions returning inline object types keep full signature and diff return-type edits."""
    idx = _ast_indexer()

    old_src = (
        "export const fn: (x: number) => { id: number } = (x) => {\n"
        "  return { id: x };\n"
        "};\n"
        "export const wrap: <T>(x: T) => { item: T } = (x) => {\n"
        "  return { item: x };\n"
        "};\n"
        "export const curried: (a: number) => (b: number) => { sum: number } = (a) => (b) => {\n"
        "  return { sum: a + b };\n"
        "};\n"
        "export const multi: (x: number) => {\n"
        "  id: number;\n"
        "  name: string;\n"
        "} = (x) => {\n"
        '  return { id: x, name: "a" };\n'
        "};\n"
        "export const plain = (x: number) => {\n"
        "  return { id: x };\n"
        "};\n"
    )
    syms = {s.name: s for s in idx.extract_symbols(Path("arrows.ts"), old_src)}
    assert syms["fn"].signature == "export const fn: (x: number) => { id: number } = (x) =>"
    assert syms["wrap"].signature == "export const wrap: <T>(x: T) => { item: T } = (x) =>"
    assert syms["curried"].signature == "export const curried: (a: number) => (b: number) => { sum: number } = (a) =>"
    assert syms["multi"].signature == "export const multi: (x: number) => { id: number; name: string; } = (x) =>"
    assert syms["plain"].signature == "export const plain = (x: number) =>"

    # Direct `_extract_header_signature` check on full declaration text (including curried)
    hdr = _extract_header_signature(
        "export const fn: (x: number) => { id: number } = (x) => { return { id: x }; }",
        lang="typescript",
    )
    assert hdr == "export const fn: (x: number) => { id: number } = (x) =>"
    hdr_curried = _extract_header_signature(
        "export const curried: (a: number) => (b: number) => { sum: number } = (a) => (b) => { return { sum: a + b }; }",
        lang="typescript",
    )
    assert hdr_curried == "export const curried: (a: number) => (b: number) => { sum: number } = (a) => (b) =>"

    # Body-only edit must NOT trigger structural diff
    body_edit = old_src.replace("return { id: x };", "return { id: x + 1 };", 1)
    assert not diff_public_symbols(old_src, body_edit, Path("arrows.ts"))

    # Return-type object edit MUST trigger structural signature change
    type_edit = old_src.replace("{ id: number }", "{ id: string }", 1)
    d = diff_public_symbols(old_src, type_edit, Path("arrows.ts"))
    assert ("function", "", "fn") in d.changed


def test_ts_curried_arrow_inline_object_return_type_on_generic_functions() -> None:
    """Curried arrow types on generic TS functions preserve inline object return types while stripping bodies."""
    assert (
        _extract_header_signature(
            "export const fn = <T>(a: T) => (b: number) => { return a; };",
            lang="typescript",
        )
        == "export const fn = <T>(a: T) => (b: number) =>"
    )
    assert (
        _extract_header_signature(
            "export const fn = <T>(a: T) => { return a; };",
            lang="typescript",
        )
        == "export const fn = <T>(a: T) =>"
    )

    idx = _ast_indexer()
    old_src = (
        "export function make<T>(seed: T): (a: T) => (b: number) => { value: T; step: number } {\n"
        "  return (a) => (b) => ({ value: a, step: b });\n"
        "}\n"
        "export const curriedGen: <T>(a: T) => (b: number) => { item: T } = (a) => (b) => {\n"
        "  return { item: a };\n"
        "};\n"
    )
    syms = {s.name: s for s in idx.extract_symbols(Path("curried.ts"), old_src)}
    assert (
        syms["make"].signature
        == "export function make<T>(seed: T): (a: T) => (b: number) => { value: T; step: number }"
    )
    assert syms["curriedGen"].signature == "export const curriedGen: <T>(a: T) => (b: number) => { item: T } = (a) =>"

    # Full declaration header extraction for multi-level curried generic arrows
    multi_decl = (
        "export const multi: <T>(a: T) => <U>(b: U) => (c: boolean) => { a: T; b: U } = "
        "(a) => (b) => (c) => { return { a, b }; }"
    )
    hdr = _extract_header_signature(multi_decl, lang="typescript")
    assert hdr == "export const multi: <T>(a: T) => <U>(b: U) => (c: boolean) => { a: T; b: U } = (a) => (b) => (c) =>"

    # Body-only edit must NOT trigger structural diff
    body_edit = old_src.replace("step: b", "step: b + 1", 1)
    assert not diff_public_symbols(old_src, body_edit, Path("curried.ts"))

    # Inline object return type edit MUST trigger structural diff
    type_edit = old_src.replace("step: number", "step: string", 1)
    diff = diff_public_symbols(old_src, type_edit, Path("curried.ts"))
    assert ("function", "", "make") in diff.changed


def test_overload_diff_stability_and_generic_arrow_constraint() -> None:
    """Adding/removing first-sorting overload causes no false changes; `=>` inside `<...>` does not truncate."""
    assert (
        _extract_overload_param_suffix("export function apply<F extends (x: string) => void>(fn: F): void;", "apply")
        == "<F extends (x: string) => void>(fn: F)"
    )

    # Adding an overload that sorts lexicographically before existing overloads (2 -> 3)
    ts_old = (
        "export function parse(input: number): number;\n"
        "export function parse(input: string): string;\n"
        "export function parse(input: number | string): number | string { return input; }\n"
    )
    ts_new = (
        "export function parse(input: boolean): boolean;\n"
        "export function parse(input: number): number;\n"
        "export function parse(input: string): string;\n"
        "export function parse(input: boolean | number | string): boolean | number | string { return input; }\n"
    )
    diff_add = diff_public_symbols(ts_old, ts_new, "src/parse.ts")
    assert diff_add.added == [("function", "", "parse(input: boolean)")]
    assert diff_add.removed == []
    assert diff_add.changed == []

    # Removing the first-sorting overload (3 -> 2)
    diff_rem = diff_public_symbols(ts_new, ts_old, "src/parse.ts")
    assert diff_rem.added == []
    assert diff_rem.removed == [("function", "", "parse(input: boolean)")]
    assert diff_rem.changed == []

    # Transitioning from 1 -> 2 overloads must not falsely report removal of the original overload
    ts_single = "export function parse(input: number): number { return input; }\n"
    ts_double = (
        "export function parse(input: boolean): boolean;\n"
        "export function parse(input: number): number;\n"
        "export function parse(input: boolean | number): boolean | number { return input; }\n"
    )
    diff_1_to_2 = diff_public_symbols(ts_single, ts_double, "src/parse.ts")
    assert diff_1_to_2.added == [("function", "", "parse(input: boolean)")]
    assert diff_1_to_2.removed == []
    assert diff_1_to_2.changed == []


def test_java_and_csharp_constructor_extraction_and_diff() -> None:
    """Java and C# constructor_declaration signature changes are extracted and flagged by ast_diff."""
    idx = _ast_indexer()

    java_v1 = (
        "public class OrderService {\n"
        "    public OrderService(String repo) { int x = 1; }\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    java_body = (
        "public class OrderService {\n"
        "    public OrderService(String repo) { int x = 2; }\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    java_v2 = (
        "public class OrderService {\n"
        "    public OrderService(String repo, int timeout) { int x = 1; }\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    j_syms = idx.extract_symbols("src/OrderService.java", java_v1)
    j_ctors = [s for s in j_syms if s.kind == "method" and s.name == "OrderService"]
    assert len(j_ctors) == 2
    assert any(s.is_public and s.parent_symbol == "OrderService" for s in j_ctors)
    assert any(not s.is_public for s in j_ctors)
    assert has_structural_changes(java_v1, java_body, "src/OrderService.java") == (False, [])
    j_diff = diff_public_symbols(java_v1, java_v2, "src/OrderService.java")
    assert ("method", "OrderService", "OrderService") in j_diff.changed

    cs_v1 = (
        "public class OrderService {\n"
        "    public OrderService(string repo) { var a = 1; }\n"
        "    public OrderService(int id) => _id = id;\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    cs_body = (
        "public class OrderService {\n"
        "    public OrderService(string repo) { var a = 99; }\n"
        "    public OrderService(int id) => _id = id + 1;\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    cs_v2 = (
        "public class OrderService {\n"
        "    public OrderService(string repo, int timeout) { var a = 1; }\n"
        "    public OrderService(int id) => _id = id;\n"
        "    private OrderService() {}\n"
        "}\n"
    )
    assert has_structural_changes(cs_v1, cs_body, "src/OrderService.cs") == (False, [])
    cs_changed, cs_reasons = has_structural_changes(cs_v1, cs_v2, "src/OrderService.cs")
    assert cs_changed is True and cs_reasons


def test_swift_protocol_methods_extracted_with_inherited_visibility_and_diffed() -> None:
    """Swift protocol methods are extracted, inherit protocol visibility, and diff structurally."""
    idx = _ast_indexer()
    v1 = (
        "public protocol UserStore {\n"
        "    func fetchUser(id: String) async throws -> User\n"
        "    static func makeDefault() -> Self\n"
        "}\n"
        "private protocol InternalHelper {\n"
        "    func secret() -> Int\n"
        "}\n"
        "fileprivate protocol FileHelper {\n"
        "    func localOp()\n"
        "}\n"
        "internal protocol ModuleHelper {\n"
        "    func moduleOp()\n"
        "}\n"
    )
    syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols(Path("UserStore.swift"), v1)}
    fetch_sym = syms[("UserStore", "fetchUser")]
    make_sym = syms[("UserStore", "makeDefault")]
    secret_sym = syms[("InternalHelper", "secret")]
    local_sym = syms[("FileHelper", "localOp")]
    mod_sym = syms[("ModuleHelper", "moduleOp")]

    assert (fetch_sym.kind, fetch_sym.is_public, fetch_sym.is_boundary_export) == ("method", True, True)
    assert (make_sym.kind, make_sym.is_public, make_sym.is_boundary_export) == ("method", True, True)
    assert (secret_sym.kind, secret_sym.is_public, secret_sym.is_boundary_export) == ("method", False, False)
    assert (local_sym.kind, local_sym.is_public, local_sym.is_boundary_export) == ("method", False, False)
    assert (mod_sym.kind, mod_sym.is_public, mod_sym.is_boundary_export) == ("method", False, False)

    v2 = v1.replace(
        "func fetchUser(id: String) async throws -> User",
        "func fetchUser(id: String, includeDeleted: Bool) async throws -> User",
    )
    diff_chg = diff_public_symbols(v1, v2, Path("UserStore.swift"))
    assert ("method", "UserStore", "fetchUser") in diff_chg.changed

    v2_priv = v1.replace("func secret() -> Int", "func secret(flag: Bool) -> Int")
    assert not diff_public_symbols(v1, v2_priv, Path("UserStore.swift"))


def test_rust_raw_string_attrs_and_kotlin_use_site_annotations() -> None:
    """Rust `#[doc = r\"C:\\\"] pub fn` is public; Kotlin `@get:JvmName(\"secret\") private fun` is private."""
    idx = _ast_indexer()

    rs_code = '#[doc = r"C:\\"]\npub fn exported_api() -> i32 { 1 }\n#[doc = r#"a]b\\"#]\npub fn also_exported() {}\n'
    rs_syms = {s.name: s for s in idx.extract_symbols(Path("lib.rs"), rs_code)}
    assert rs_syms["exported_api"].is_public is True
    assert rs_syms["also_exported"].is_public is True

    kt_code = (
        "class SecretBox {\n"
        '    @get:JvmName("secret")\n'
        '    private fun secretHelper(): String = "x"\n'
        '    @field:Deprecated("old")\n'
        '    fun publicHelper(): String = "y"\n'
        "}\n"
    )
    kt_syms = {s.name: s for s in idx.extract_symbols(Path("SecretBox.kt"), kt_code)}
    assert kt_syms["secretHelper"].is_public is False
    assert kt_syms["publicHelper"].is_public is True
    assert (
        _strip_leading_decorators_from_signature('@get:[JvmName("a") Deprecated("b")] private fun f()')
        == "private fun f()"
    )


def test_rust_cfg_test_and_private_mod_items_not_public_or_boundary() -> None:
    """Rust items inside #[cfg(test)] or private mod blocks must not leak as public/boundary symbols."""
    idx = _ast_indexer()
    rust_v1 = (
        "pub struct RealPublic;\n"
        "pub enum RealEnum { A }\n"
        "pub trait RealTrait { fn run(&self); }\n"
        "pub fn real_fn() {}\n"
        "#[cfg(not(test))]\n"
        "pub fn prod_only_fn() {}\n"
        "pub mod public_mod {\n"
        "    pub struct SubPublic;\n"
        "    pub fn sub_fn() {}\n"
        "}\n"
        "mod private_mod {\n"
        "    pub struct HiddenStruct;\n"
        "    pub enum HiddenEnum { X }\n"
        "    pub trait HiddenTrait { fn f(&self); }\n"
        "    pub fn hidden_fn() {}\n"
        "    pub mod nested_pub {\n"
        "        pub fn hidden_via_private_parent() {}\n"
        "    }\n"
        "}\n"
        "pub use private_mod::HiddenStruct;\n"
        "#[cfg(test)]\n"
        "impl RealPublic {\n"
        "    pub fn test_ctor() -> Self { Self }\n"
        "}\n"
        "#[cfg(test)]\n"
        "pub mod pub_test_mod {\n"
        "    pub fn pub_test_helper() {}\n"
        "}\n"
        '#[cfg(all(test, feature = "mock"))]\n'
        "pub fn gated_test_fn() {}\n"
        "#[cfg(test)]\n"
        "mod tests {\n"
        "    pub struct MockClient;\n"
        "    pub fn build_mock() {}\n"
        "    mod helpers {\n"
        "        pub fn nested_mock() {}\n"
        "    }\n"
        "}\n"
    )
    syms = {s.name: s for s in idx.extract_symbols(Path("src/lib.rs"), rust_v1)}
    for pub_name in ("RealPublic", "RealEnum", "RealTrait", "real_fn", "prod_only_fn", "SubPublic", "sub_fn"):
        assert syms[pub_name].is_public is True, pub_name
        assert syms[pub_name].is_boundary_export is True, pub_name

    for hidden_name in (
        "HiddenStruct",
        "HiddenEnum",
        "HiddenTrait",
        "hidden_fn",
        "hidden_via_private_parent",
        "test_ctor",
        "pub_test_helper",
        "gated_test_fn",
        "MockClient",
        "build_mock",
        "nested_mock",
    ):
        assert hidden_name in syms, f"Expected symbol {hidden_name} to remain indexed as non-public"
        assert syms[hidden_name].is_public is False, hidden_name
        assert syms[hidden_name].is_boundary_export is False, hidden_name

    # Re-exported HiddenStruct still appears via explicit `pub use` on lib.rs boundary surface.
    bmap = boundary_symbol_map(rust_v1, Path("src/lib.rs"))
    assert ("export", "", "HiddenStruct") in bmap
    assert ("function", "", "build_mock") not in bmap
    assert ("function", "", "hidden_fn") not in bmap

    # Edits inside #[cfg(test)] or private mod produce zero public diff.
    rust_v2 = rust_v1.replace("pub fn build_mock() {}", "pub fn build_mock(seed: u64) {}")
    rust_v2 = rust_v2.replace("pub fn hidden_fn() {}", "pub fn hidden_fn(x: i32) {}")
    assert not diff_public_symbols(rust_v1, rust_v2, Path("src/lib.rs"))


def test_rust_pub_self_cfg_test_constants_and_boundary_use_exports() -> None:
    """Rust pub(self) mods/items, cfg(all(test,...))/#![cfg(test)] consts/types, and non-pub use never leak."""
    idx = _ast_indexer()
    rust_src = (
        "pub const REAL_CONST: usize = 1;\n"
        "pub type RealAlias = u64;\n"
        "#[cfg(not(test))]\n"
        "pub const PROD_ONLY_CONST: usize = 2;\n"
        "pub(crate) const CRATE_CONST: usize = 3;\n"
        "pub(self) fn direct_self_fn() {}\n"
        "pub(in self) const DIRECT_SELF_CONST: usize = 4;\n"
        "pub(in self) type DirectSelfType = u32;\n"
        "pub(self) mod secret {\n"
        "    pub struct SecretStruct;\n"
        "    pub fn secret_fn() {}\n"
        "    pub const SECRET_CONST: usize = 5;\n"
        "    pub type SecretType = u8;\n"
        "    pub mod nested_pub {\n"
        "        pub fn nested_secret_fn() {}\n"
        "    }\n"
        "}\n"
        "pub(in self) mod secret_in_self {\n"
        "    pub fn secret_in_self_fn() {}\n"
        "    pub const SECRET_IN_SELF_CONST: usize = 6;\n"
        "}\n"
        '#[cfg(all(test, feature = "mock"))]\n'
        "pub const MOCK_GATED_CONST: usize = 7;\n"
        '#[cfg(all(test, feature = "mock"))]\n'
        "pub type MockGatedType = u16;\n"
        "pub mod inner_cfg_test {\n"
        "    #![cfg(test)]\n"
        "    pub const INNER_TEST_CONST: usize = 8;\n"
        "    pub type InnerTestType = i32;\n"
        "    pub fn inner_test_fn() {}\n"
        "    pub use crate::x::InnerTestReexport;\n"
        "}\n"
        "pub use crate::inner::PublicExport;\n"
        "pub(crate) use crate::inner::CrateExport;\n"
        "pub(super) use crate::inner::SuperExport;\n"
        "pub(in crate::core) use crate::inner::InPathExport;\n"
        "pub(self) use crate::inner::SelfExport;\n"
        "pub(in self) use crate::inner::InSelfExport;\n"
        "#[cfg(test)]\n"
        "pub use crate::inner::CfgTestExport;\n"
        '#[cfg(all(test, feature = "mock"))]\n'
        "pub use crate::inner::CfgAllTestExport;\n"
        "mod priv_mod {\n"
        "    pub use crate::inner::PrivModExport;\n"
        "}\n"
        "pub(self) mod self_mod {\n"
        "    pub use crate::inner::SelfModExport;\n"
        "}\n"
        "pub(crate) mod crate_mod {\n"
        "    pub use crate::inner::CrateModExport;\n"
        "}\n"
        "pub use crate::traits::MyTrait as _;\n"
    )
    syms = {s.name: s for s in idx.extract_symbols(Path("src/lib.rs"), rust_src)}

    for pub_name in ("REAL_CONST", "RealAlias", "PROD_ONLY_CONST", "CRATE_CONST"):
        assert pub_name in syms and syms[pub_name].is_public is True, pub_name

    for hidden_item in (
        "direct_self_fn",
        "SecretStruct",
        "secret_fn",
        "nested_secret_fn",
        "secret_in_self_fn",
        "inner_test_fn",
    ):
        assert hidden_item in syms, hidden_item
        assert syms[hidden_item].is_public is False, hidden_item
        assert syms[hidden_item].is_boundary_export is False, hidden_item

    for excluded_const_or_type in (
        "DIRECT_SELF_CONST",
        "DirectSelfType",
        "SECRET_CONST",
        "SecretType",
        "SECRET_IN_SELF_CONST",
        "MOCK_GATED_CONST",
        "MockGatedType",
        "INNER_TEST_CONST",
        "InnerTestType",
    ):
        assert excluded_const_or_type not in syms, f"Leaked private/test const or type: {excluded_const_or_type}"

    bmap = boundary_symbol_map(rust_src, Path("src/lib.rs"))
    assert ("export", "", "PublicExport") in bmap
    for leaked_export in (
        "CrateExport",
        "SuperExport",
        "InPathExport",
        "SelfExport",
        "InSelfExport",
        "CfgTestExport",
        "CfgAllTestExport",
        "PrivModExport",
        "SelfModExport",
        "CrateModExport",
        "InnerTestReexport",
        "_",
    ):
        assert ("export", "", leaked_export) not in bmap, f"Leaked non-boundary pub use: {leaked_export}"

    # File-level #![cfg(test)] suppresses constants, types, functions, and pub use exports.
    file_test_rs = (
        "#![cfg(test)]\n"
        "pub const FILE_TEST_CONST: usize = 9;\n"
        "pub type FileTestType = usize;\n"
        "pub fn file_test_fn() {}\n"
        "pub use crate::inner::FileTestExport;\n"
    )
    ft_syms = {s.name: s for s in idx.extract_symbols(Path("src/mod.rs"), file_test_rs)}
    assert "FILE_TEST_CONST" not in ft_syms
    assert "FileTestType" not in ft_syms
    assert ft_syms["file_test_fn"].is_public is False
    assert boundary_symbol_map(file_test_rs, Path("src/mod.rs")) == {}


def test_rust_trait_default_method_with_lifetime_bounds_strips_body() -> None:
    """Rust trait default methods with lifetime bounds must not leak method bodies into trait signatures."""
    assert "drop_c" not in blank_comments_outside_strings(
        "fn decode<'a, T: 'a>(&'a self, x: &'a str) {} // drop_c\n", ".rs"
    )
    assert "'hello // keep'" in blank_comments_outside_strings("const o = { msg: 'hello // keep' }; // drop\n", ".ts")

    hdr = _extract_header_signature(
        "fn decode<'a, T: 'a>(&'a self, input: &'a str) -> &'a str {\n    let s = input.trim();\n    s\n}",
        lang="rust",
    )
    assert hdr == "fn decode<'a, T: 'a>(&'a self, input: &'a str) -> &'a str"

    rust_v1 = (
        "pub trait Decoder {\n"
        "    fn decode<'a, T: 'a>(&'a self, input: &'a str) -> &'a str {\n"
        "        let trimmed = input.trim();\n"
        "        trimmed\n"
        "    }\n"
        "    fn parse<'a, U>(&'a self, raw: &'a str) -> &'a str\n"
        "    where\n"
        "        U: 'a + Send,\n"
        "    {\n"
        "        raw\n"
        "    }\n"
        "}\n"
    )
    rust_v2_body = rust_v1.replace("let trimmed = input.trim();", "let trimmed = input.trim_start();")
    rust_v2_sig = rust_v1.replace("input: &'a str", "input: &'a str, strict: bool")

    idx = _ast_indexer()
    trait_sym = next(s for s in idx.extract_symbols(Path("src/codec.rs"), rust_v1) if s.name == "Decoder")
    assert "trimmed" not in (trait_sym.signature or "")
    assert "fn decode<'a, T: 'a>(&'a self, input: &'a str) -> &'a str" in (trait_sym.signature or "")

    assert not diff_public_symbols(rust_v1, rust_v2_body, Path("src/codec.rs"))
    sig_diff = diff_public_symbols(rust_v1, rust_v2_sig, Path("src/codec.rs"))
    assert ("interface", "", "Decoder") in sig_diff.changed


def test_private_constant_or_type_does_not_shadow_later_public_symbol() -> None:
    """`_append_sym` must only record `seen_top` after confirming `sym.is_public`."""
    idx = _ast_indexer()

    # 1. Rust: private const/type before public const/type + deduplication of repeated public const
    rust_src = (
        "const MAX_RETRIES: usize = 3;\n"
        "pub const MAX_RETRIES: usize = 5;\n"
        "type AliasId = u32;\n"
        "pub type AliasId = u64;\n"
        "const PRIVATE_ONLY: usize = 1;\n"
        "pub const DUP_PUBLIC: usize = 10;\n"
        "pub const DUP_PUBLIC: usize = 20;\n"
    )
    rs_syms = idx.extract_symbols(Path("limits.rs"), rust_src)
    rs_by_name = {s.name: s for s in rs_syms if s.kind in ("constant", "type")}
    assert "MAX_RETRIES" in rs_by_name
    assert rs_by_name["MAX_RETRIES"].is_public is True
    assert "5" in (rs_by_name["MAX_RETRIES"].signature or "")
    assert "AliasId" in rs_by_name
    assert rs_by_name["AliasId"].kind == "type"
    assert "u64" in (rs_by_name["AliasId"].signature or "")
    assert "PRIVATE_ONLY" not in rs_by_name
    dup_syms = [s for s in rs_syms if s.name == "DUP_PUBLIC"]
    assert len(dup_syms) == 1
    assert "10" in (dup_syms[0].signature or "")

    # 2. C: static const before extern const
    c_src = "static const int MAX_CONN = 4;\nextern const int MAX_CONN;\nstatic const int INTERNAL_ONLY = 9;\n"
    c_syms = {s.name: s for s in idx.extract_symbols(Path("conn.c"), c_src) if s.kind == "constant"}
    assert "MAX_CONN" in c_syms
    assert c_syms["MAX_CONN"].is_public is True
    assert "extern" in (c_syms["MAX_CONN"].signature or "")
    assert "INTERNAL_ONLY" not in c_syms

    # 3. Kotlin: private val / typealias before public val / typealias
    kt_src = (
        "private val API_LIMIT = 10\n"
        "val API_LIMIT = 20\n"
        "private typealias Token = String\n"
        "typealias Token = Int\n"
        "private val SECRET_ONLY = 99\n"
    )
    kt_syms = {s.name: s for s in idx.extract_symbols(Path("Config.kt"), kt_src) if s.kind in ("constant", "type")}
    assert "API_LIMIT" in kt_syms
    assert "20" in (kt_syms["API_LIMIT"].signature or "")
    assert "Token" in kt_syms
    assert "Int" in (kt_syms["Token"].signature or "")
    assert "SECRET_ONLY" not in kt_syms

    # 4. Swift: private let before public let
    swift_src = "private let APP_VER = 1\npublic let APP_VER = 2\nprivate let HIDDEN_VER = 3\n"
    sw_syms = {s.name: s for s in idx.extract_symbols(Path("Version.swift"), swift_src) if s.kind == "constant"}
    assert "APP_VER" in sw_syms
    assert sw_syms["APP_VER"].is_public is True
    assert "public" in (sw_syms["APP_VER"].signature or "")
    assert "HIDDEN_VER" not in sw_syms


def test_cpp_nested_templates_anon_field_methods_rust_pub_use_and_boundary_removed() -> None:
    """Nested C++ templates, anon/field methods, Rust bare pub use, and PublicSymbolDiff.boundary_removed contract."""
    idx = _ast_indexer()

    # 1. C++ nested template out-of-line method
    cpp_src = "template<typename K, typename V>\nvoid Cache<K, std::vector<V>>::put(K k, V v) {}\n"
    cpp_syms = idx.extract_symbols(Path("cache.cpp"), cpp_src)
    put_sym = next((s for s in cpp_syms if s.name == "put"), None)
    assert put_sym is not None
    assert put_sym.kind == "method"
    assert put_sym.parent_symbol == "Cache"

    # 2. Methods inside TS field object literal, Java anonymous class, Kotlin object literal must not attach to class
    ts_cls_src = (
        "export class Service {\n"
        "  private cfg = {\n"
        "    helper() { return 1; },\n"
        "  };\n"
        "  public run() { return 2; }\n"
        "}\n"
        "export const topApi = {\n"
        "  topMethod() { return 3; },\n"
        "};\n"
    )
    ts_syms = idx.extract_symbols(Path("svc.ts"), ts_cls_src)
    assert any(s.parent_symbol == "Service" and s.name == "run" for s in ts_syms)
    assert all(s.name != "helper" for s in ts_syms)
    assert any(s.parent_symbol is None and s.name == "topMethod" and s.is_public for s in ts_syms)

    java_cls_src = (
        "public class Service {\n"
        "    private final Runnable r = new Runnable() {\n"
        "        @Override public void run() {}\n"
        "    };\n"
        "    public void work() {}\n"
        "}\n"
    )
    java_syms = idx.extract_symbols(Path("Service.java"), java_cls_src)
    assert any(s.parent_symbol == "Service" and s.name == "work" for s in java_syms)
    assert all(s.name != "run" for s in java_syms)

    kt_cls_src = (
        "class Service {\n"
        "    private val listener = object : Runnable {\n"
        "        override fun run() {}\n"
        "    }\n"
        "    fun work() {}\n"
        "}\n"
    )
    kt_syms = idx.extract_symbols(Path("Service.kt"), kt_cls_src)
    assert any(s.parent_symbol == "Service" and s.name == "work" for s in kt_syms)
    assert all(s.name != "run" for s in kt_syms)

    # 3. Rust bare `pub use MyType;` + PublicSymbolDiff.boundary_removed contract
    rs_old = "pub use MyType;\npub use sub::Other;\n"
    rs_new = "pub use sub::Other;\n"
    rs_old_bmap = boundary_symbol_map(rs_old, Path("lib.rs"))
    assert ("export", "", "MyType") in rs_old_bmap
    assert ("export", "", "Other") in rs_old_bmap

    rs_diff_remove = diff_public_symbols(rs_old, rs_new, Path("lib.rs"))
    assert rs_diff_remove.boundary_removed == [("export", "", "MyType")]
    assert bool(rs_diff_remove) is True
    assert rs_diff_remove.reasons() == ["removed export 'MyType'"]
    is_struct, reasons = has_structural_changes(rs_old, rs_new, Path("lib.rs"))
    assert is_struct is True
    assert reasons == ["removed export 'MyType'"]

    rs_diff_add = diff_public_symbols(rs_new, rs_old, Path("lib.rs"))
    assert rs_diff_add.boundary_added == [("export", "", "MyType")]
    assert rs_diff_add.boundary_removed == []
    assert bool(rs_diff_add) is True
    assert rs_diff_add.reasons() == ["added export 'MyType'"]

    # Direct contract check for diff_symbol_maps & PublicSymbolDiff deduplication
    d_fallback = diff_symbol_maps(
        {("function", "", "old_fn"): "def old_fn()"},
        {("function", "", "new_fn"): "def new_fn()"},
    )
    assert d_fallback.boundary_added == [("function", "", "new_fn")]
    assert d_fallback.boundary_removed == [("function", "", "old_fn")]
    assert d_fallback.reasons() == ["added function 'new_fn'", "removed function 'old_fn'"]

    d_boundary_only = PublicSymbolDiff(
        boundary_added=[("export", "", "A")],
        boundary_removed=[("export", "", "B")],
    )
    assert bool(d_boundary_only) is True
    assert d_boundary_only.reasons() == ["added export 'A'", "removed export 'B'"]


def test_enum_members_and_public_struct_dataclass_class_fields_diff() -> None:
    """Removing or altering public enum members or struct/dataclass/TypedDict/TS class fields is structural."""
    # 1. TS enum + TS class fields
    ts_enum_v1 = 'export enum Role {\n  // admin\n  Admin = "admin",\n  User = "user",\n}\n'
    ts_enum_cmt = 'export enum Role {\n  // updated comment\n  Admin = "admin",\n  User = "user",\n}\n'
    ts_enum_v2 = 'export enum Role {\n  Admin = "admin",\n}\n'
    assert has_structural_changes(ts_enum_v1, ts_enum_cmt, "src/role.ts") == (False, [])
    assert has_structural_changes(ts_enum_v1, ts_enum_v2, "src/role.ts")[0] is True

    ts_cls_v1 = (
        "export class User {\n"
        "  public id: string;\n"
        '  readonly name: string = "a";\n'
        "  private secret: number = 1;\n"
        "  #hidden = 2;\n"
        "}\n"
    )
    ts_cls_body = (
        "export class User {\n"
        "  public id: string;\n"
        '  readonly name: string = "b";\n'
        "  private secret: number = 99;\n"
        "  #hidden = 100;\n"
        "}\n"
    )
    ts_cls_v2 = "export class User {\n  public id: string;\n  private secret: number = 1;\n  #hidden = 2;\n}\n"
    assert has_structural_changes(ts_cls_v1, ts_cls_body, "src/user.ts") == (False, [])
    assert has_structural_changes(ts_cls_v1, ts_cls_v2, "src/user.ts")[0] is True

    # 2. Python Enum, @dataclass, TypedDict
    py_enum_v1 = (
        "from enum import Enum\n"
        "class Role(Enum):\n"
        '    ADMIN = "admin"\n'
        '    USER = "user"\n'
        '    _INTERNAL = "x"\n'
        "    def label(self) -> str:\n"
        "        return self.value\n"
    )
    py_enum_body = py_enum_v1.replace('_INTERNAL = "x"', '_INTERNAL = "y"').replace(
        "return self.value", "return self.value.upper()"
    )
    py_enum_v2 = py_enum_v1.replace('    USER = "user"\n', "")
    assert has_structural_changes(py_enum_v1, py_enum_body, "src/role.py") == (False, [])
    assert has_structural_changes(py_enum_v1, py_enum_v2, "src/role.py")[0] is True

    py_dc_v1 = (
        "from dataclasses import dataclass\n"
        "@dataclass\n"
        "class User:\n"
        "    id: str\n"
        '    name: str = "anon"\n'
        "    _secret: int = 0\n"
    )
    py_dc_priv = py_dc_v1.replace("_secret: int = 0", "_secret: int = 1")
    py_dc_v2 = py_dc_v1.replace('    name: str = "anon"\n', "")
    assert has_structural_changes(py_dc_v1, py_dc_priv, "src/user.py") == (False, [])
    assert has_structural_changes(py_dc_v1, py_dc_v2, "src/user.py")[0] is True

    py_td_v1 = "from typing import TypedDict\nclass Config(TypedDict):\n    host: str\n    port: int\n"
    py_td_v2 = "from typing import TypedDict\nclass Config(TypedDict):\n    host: str\n"
    assert has_structural_changes(py_td_v1, py_td_v2, "src/cfg.py")[0] is True

    # 3. Rust pub enum + pub struct (braced & tuple)
    rs_v1 = (
        "pub enum Role { Admin, User(u32), Guest { name: String } }\n"
        "pub struct User { pub id: u64, pub name: String, secret: i32 }\n"
        "pub struct Pair(pub u32, String);\n"
    )
    rs_priv = rs_v1.replace("secret: i32", "secret: i64")
    rs_rem_var = rs_v1.replace(", Guest { name: String }", "")
    rs_rem_fld = rs_v1.replace("pub name: String, ", "")
    rs_tup_chg = rs_v1.replace("pub u32", "pub u64")
    assert has_structural_changes(rs_v1, rs_priv, "src/models.rs") == (False, [])
    assert has_structural_changes(rs_v1, rs_rem_var, "src/models.rs")[0] is True
    assert has_structural_changes(rs_v1, rs_rem_fld, "src/models.rs")[0] is True
    assert has_structural_changes(rs_v1, rs_tup_chg, "src/models.rs")[0] is True

    # 4. Go struct exported vs unexported fields (including embedded)
    go_v1 = (
        "package models\n"
        "type User struct {\n"
        '    ID string `json:"id"`\n'
        "    Name, Email string\n"
        "    secret int\n"
        "    *BaseMeta\n"
        "}\n"
    )
    go_priv = go_v1.replace("secret int", "secret int64")
    go_rem_pub = go_v1.replace("    Name, Email string\n", "    Name string\n")
    go_rem_emb = go_v1.replace("    *BaseMeta\n", "")
    assert has_structural_changes(go_v1, go_priv, "src/user.go") == (False, [])
    assert has_structural_changes(go_v1, go_rem_pub, "src/user.go")[0] is True
    assert has_structural_changes(go_v1, go_rem_emb, "src/user.go")[0] is True

    # 5. Java public enum + C# public enum
    java_e1 = 'public enum Role {\n    ADMIN("a") { public int level() { return 1; } },\n    USER("u");\n}\n'
    java_e_body = java_e1.replace("return 1;", "return 9;")
    java_e2 = 'public enum Role {\n    ADMIN("a") { public int level() { return 1; } };\n}\n'
    assert has_structural_changes(java_e1, java_e_body, "src/Role.java") == (False, [])
    assert has_structural_changes(java_e1, java_e2, "src/Role.java")[0] is True

    cs_e1 = "public enum Role { Admin = 1, User = 2 }\n"
    cs_e2 = "public enum Role { Admin = 1 }\n"
    assert has_structural_changes(cs_e1, cs_e2, "src/Role.cs")[0] is True


def test_classify_design_changes_plain_js_does_not_crash() -> None:
    """`_extract_ui_contract` / `classify_design_changes` on `.js` must skip TS-only AST kinds (`interface_declaration`)."""
    old_js = "export function renderButton() { return '<button>Old</button>'; }\n"
    body_js = "export function renderButton() { return '<button>New</button>'; }\n"
    added_js = old_js + "export function renderBadge() { return '<span>ok</span>'; }\n"

    cat_body, reasons_body = classify_design_changes(old_js, body_js, Path("src/ui/button.js"))
    assert cat_body == "body_only"
    assert reasons_body == []

    cat_exp, reasons_exp = classify_design_changes(old_js, added_js, Path("src/ui/button.js"))
    assert cat_exp == "ui_contract"
    assert any("renderBadge" in r for r in reasons_exp)


def test_ts_js_and_ruby_import_extraction_edge_cases() -> None:
    """TS dynamic import with comment, `import x = require(...)`, and Ruby `params.require` rejection."""
    idx = _ast_indexer()

    ts_code = (
        'import legacy = require("./legacy");\n'
        'const chart = import(/* webpackChunkName: "chart" */ "./chart");\n'
        'const cfg = require(/* inline */ "./config");\n'
    )
    ts_imps = idx.extract_imports(Path("app.ts"), ts_code)
    assert "./legacy" in ts_imps
    assert "./chart" in ts_imps
    assert "./config" in ts_imps

    rb_code = (
        'require "json"\n'
        'require_relative "auth_helper"\n'
        'Kernel.require "yaml"\n'
        '::Kernel.require "csv"\n'
        'def create\n  params.require("user").permit(:name)\nend\n'
    )
    rb_imps = idx.extract_imports(Path("users_controller.rb"), rb_code)
    assert rb_imps == ["json", "./auth_helper", "yaml", "csv"]
    assert "user" not in rb_imps


def test_polyglot_ast_targeted_edge_cases() -> None:
    """Go HEAD/OPTIONS fast-path, Python docstrings, C# xUnit Skip, Rust #[test], Svelte export let, TS require, PHP 8 define."""
    idx = _ast_indexer()

    # 1. Go HTTP fast-path for HEAD / OPTIONS / Head / Options
    go_head = 'package main\nfunc routes(r *gin.Engine) { r.HEAD("/ping", h) }\n'
    go_opts = 'package main\nfunc routes(r *gin.Engine) { r.OPTIONS("/cors", h) }\n'
    go_chi = 'package main\nfunc routes(r chi.Router) { r.Head("/h", h); r.Options("/o", h) }\n'
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("a.go"), go_head)} == {"HEAD /ping"}
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("b.go"), go_opts)} == {"OPTIONS /cors"}
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("c.go"), go_chi)} == {"HEAD /h", "OPTIONS /o"}

    # 2. Python docstrings must not emit false endpoints or client requests
    py_doc_src = (
        '"""Module example:\n'
        '@app.get("/doc-module-fake")\n'
        'requests.get("/doc-module-req")\n'
        '"""\n'
        "import requests\n"
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        "\n"
        '@app.get("/real")\n'
        "def handler():\n"
        '    """Handler docs:\n'
        '    @app.post("/doc-fn-fake")\n'
        '    requests.post("/doc-fn-req")\n'
        '    """\n'
        '    requests.get("""/real-req""")\n'
        "    return {}\n"
    )
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("app.py"), py_doc_src)} == {"GET /real"}
    assert {r.name for r in _extract_polyglot_http_requests(idx, Path("app.py"), py_doc_src)} == {"GET /real-req"}

    # 3. C# xUnit Skip with parentheses inside DisplayName string & Skip= inside DisplayName string
    cs_test_src = (
        "public class OrderTests {\n"
        '    [Fact(DisplayName = "handles (edge) case", Skip = "broken")]\n'
        "    public void SkippedWithParens() {}\n"
        '    [Fact(DisplayName = "Skip = not skipped")]\n'
        "    public void ActiveMentioningSkip() {}\n"
        "}\n"
    )
    cs_spans = {name for name, _, _, _ in iter_test_function_spans(Path("OrderTests.cs"), cs_test_src)}
    assert "SkippedWithParens" not in cs_spans
    assert "ActiveMentioningSkip" in cs_spans

    # 4. Rust #[test] checked on attributes ONLY, not function body
    rs_test_src = (
        "fn helper_with_fixture() {\n"
        '    let sample = "#[test]\\nfn fake() {}";\n'
        "    assert!(!sample.is_empty());\n"
        "}\n"
        "#[test]\n"
        "fn real_unit_test() {}\n"
        "#[tokio::test]\n"
        "async fn real_async_test() {}\n"
    )
    rs_spans = {name for name, _, _, _ in iter_test_function_spans(Path("lib_test.rs"), rs_test_src)}
    assert "helper_with_fixture" not in rs_spans
    assert {"real_unit_test", "real_async_test"} <= rs_spans

    # 5. Svelte `export let` inspects direct variable_declarator only (not inner arrow body vars)
    svelte_src = (
        '<script lang="ts">\n'
        "export let onClick = () => {\n"
        "  const innerLocal = 1;\n"
        "  return innerLocal;\n"
        "};\n"
        "export let alpha = 1, beta = 2;\n"
        "</script>\n"
    )
    svelte_props = {s.name for s in idx.extract_symbols(Path("Btn.svelte"), svelte_src) if s.kind == "interface"}
    assert svelte_props == {"onClick", "alpha", "beta"}

    # 6. TS require(...) / import(...) requires string/non-interpolated template literal
    ts_imp_src = (
        'const a = require("foo" + bar);\n'
        "const b = require(`./plugins/${name}`);\n"
        'const c = require("real-pkg");\n'
        "const d = require(`./static-mod`);\n"
        'const e = import("./lazy" + ext);\n'
        'const f = import("./real-lazy");\n'
    )
    ts_imps = idx.extract_imports(Path("loader.ts"), ts_imp_src)
    assert set(ts_imps) == {"real-pkg", "./static-mod", "./real-lazy"}

    # 7. PHP 8 mixed positional + named define("APP_MODE", value: "prod")
    php_src = (
        "<?php\n"
        'define("APP_MODE", value: "prod");\n'
        'define(value: "dev", constant_name: "APP_ENV");\n'
        'define(value: "ignored", case_insensitive: false);\n'
    )
    php_consts = {s.name for s in idx.extract_symbols(Path("config.php"), php_src) if s.kind == "constant"}
    assert php_consts == {"APP_MODE", "APP_ENV"}


def test_ruby_visibility_hcl_comments_php_dir_ts_require_node_test_and_theme() -> None:
    """Ruby private/protected :sym, HCL // & /* */ comments, PHP __DIR__, TS export import require, node:test skip, theme.ts comments."""
    idx = _ast_indexer()

    # 1. Ruby `private :sym` / `protected :sym` / `private_class_method :sym`
    rb_src = (
        "class Svc\n"
        "  def public_api; 1; end\n"
        "  def secret_helper; 2; end\n"
        "  def str_secret; 3; end\n"
        "  def arr_secret; 4; end\n"
        "  def prot_fn; 5; end\n"
        "  def self.cls_secret; 6; end\n"
        '  private def inline_priv; "public_api"; end\n'
        '  private :secret_helper, "str_secret", [:arr_secret]\n'
        "  protected :prot_fn\n"
        "  private_class_method :cls_secret\n"
        "end\n"
        "class Other\n"
        "  def secret_helper; 9; end\n"
        "end\n"
    )
    rb_syms = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols("src/svc.rb", rb_src)}
    assert rb_syms[("Svc", "public_api")].is_public is True
    assert rb_syms[("Svc", "secret_helper")].is_public is False
    assert rb_syms[("Svc", "str_secret")].is_public is False
    assert rb_syms[("Svc", "arr_secret")].is_public is False
    assert rb_syms[("Svc", "prot_fn")].is_public is False
    assert rb_syms[("Svc", "cls_secret")].is_public is False
    assert rb_syms[("Svc", "inline_priv")].is_public is False
    assert rb_syms[("Other", "secret_helper")].is_public is True

    # 2. HCL `//` and `/* */` comments inside multiline variable type do not trigger false drift
    hcl_v1 = (
        'variable "cfg" {\n'
        "  type = object({\n"
        "    // line comment v1\n"
        "    host = string /* block comment v1 */\n"
        "    # hash comment v1\n"
        '    endpoint = optional(string, "http://example.com/#frag")\n'
        "  })\n"
        "}\n"
    )
    hcl_cmt = (
        'variable "cfg" {\n'
        "  type = object({\n"
        "    // line comment v2\n"
        "    host = string /* block comment v2 */\n"
        "    # hash comment v2\n"
        '    endpoint = optional(string, "http://example.com/#frag")\n'
        "  })\n"
        "}\n"
    )
    hcl_v2 = hcl_v1.replace("host = string", "host = number")
    assert diff_public_symbols(hcl_v1, hcl_cmt, "infra/vars.tf") == diff_public_symbols(hcl_v1, hcl_v1, "infra/vars.tf")
    assert has_structural_changes(hcl_v1, hcl_cmt, "infra/vars.tf") == (False, [])
    assert has_structural_changes(hcl_v1, hcl_v2, "infra/vars.tf")[0] is True
    assert "http://example.com/#frag" in blank_comments_outside_strings(hcl_v1, ext=".hcl")

    # 3. PHP `__DIR__` and `__FILE__` emit clean relative POSIX specifiers without leaking host paths
    php_src = (
        "<?php\nrequire_once __DIR__ . '/helper.php';\nrequire_once __DIR__ . '/../util.php';\ninclude __FILE__;\n"
    )
    imps_rel = extract_php_imports(Path("src/a.php"), php_src)
    assert "./helper.php" in imps_rel
    assert "../util.php" in imps_rel
    assert "./a.php" in imps_rel
    assert "src/helper.php" not in imps_rel
    imps_abs = extract_php_imports(Path("/Users/alice/secret/repo/src/a.php"), php_src)
    assert "./helper.php" in imps_abs
    assert "../util.php" in imps_abs
    assert all("/Users/alice" not in i for i in imps_abs)
    win_path: Any = PureWindowsPath("C:\\repo\\src\\a.php")
    imps_win = extract_php_imports(win_path, php_src)
    assert "./helper.php" in imps_win
    assert all("C:" not in i for i in imps_win)

    # 4. TS `export import x = require('./x')` extracted by extract_imports
    ts_imp = "export import x = require(\"./x\");\nexport import y = require('./y');\nexport import ns = Foo.Bar;\n"
    assert idx.extract_imports("src/reexp.ts", ts_imp) == ["./x", "./y"]

    # 5. `node:test` `{ skip: true }` / `{ skip: "reason" }` / `{ todo: true }` filtered out
    inv_skip1 = inv_id("NODE-SKIP-1")
    inv_skip2 = inv_id("NODE-SKIP-2")
    inv_todo1 = inv_id("NODE-TODO-1")
    inv_nest1 = inv_id("NODE-NEST-1")
    inv_act1 = inv_id("NODE-ACT-1")
    node_test_src = (
        'import test, { describe, it } from "node:test";\n'
        'test("skipped bool", { skip: true }, () => {\n'
        f"  // {inv_skip1}\n"
        "});\n"
        'test("skipped msg", { skip: "not ready" }, () => {\n'
        f"  // {inv_skip2}\n"
        "});\n"
        'test("todo test", { todo: true }, () => {\n'
        f"  // {inv_todo1}\n"
        "});\n"
        'describe("skipped suite", { skip: true }, () => {\n'
        '  it("nested in skipped", () => {\n'
        f"    // {inv_nest1}\n"
        "  });\n"
        "});\n"
        'test("active false", { skip: false }, () => {\n'
        f"  // {inv_act1}\n"
        "});\n"
    )
    node_titles = {name for name, _, _, _ in iter_test_function_spans("tests/node.test.ts", node_test_src)}
    assert node_titles == {"active false"}
    stripped, active_titles, _ = scan_and_strip_ts_calls(node_test_src)
    assert active_titles == {"active false"}
    assert inv_skip1 not in stripped
    assert inv_skip2 not in stripped
    assert inv_todo1 not in stripped
    assert inv_nest1 not in stripped
    assert inv_act1 in stripped
    fn_map, file_toks, _, _ = extract_test_file_cache_payload("tests/node.test.ts", node_test_src, idx)
    assert fn_map == {"active false": [inv_act1]}
    assert file_toks == [inv_act1]

    # 6. Comment-only edits in `theme.ts` / `tokens.js` classify as `body_only`, not `token`
    theme_v1 = '// v1 comment\nexport const PRIMARY = "#112233";\n/* block v1 */\n'
    theme_cmt = '// v2 comment\nexport const PRIMARY = "#112233";\n/* block v2 */\n'
    theme_v2 = '// v1 comment\nexport const PRIMARY = "#445566";\n/* block v1 */\n'
    assert classify_design_changes(theme_v1, theme_cmt, "src/theme.ts") == ("body_only", [])
    assert classify_design_changes(theme_v1, theme_cmt, "src/tokens.js") == ("body_only", [])
    assert classify_design_changes(theme_v1, theme_v2, "src/theme.ts")[0] == "token"


def test_additional_lexer_signature_and_nestjs_go_edge_cases() -> None:
    """Cover nested JS templates/generics in TS test spans, overload type-param strings, TS inline object strings, and Go/NestJS/Express edges."""
    idx = _ast_indexer()
    inv_deno = inv_id("DENO-ACTIVE-001")
    inv_fdesc = inv_id("FDESC-SKIP-002")
    inv_ctx = inv_id("CTX-SKIP-003")
    inv_each_tpl = inv_id("EACH-TPL-004")

    # 1. TS test span scanner: Deno.test, fdescribe, fdescribe.skip, context.skip, suite.skip,
    #    tagged-template .each`...`, generic .each<... with strings/templates>, nested template in skip body
    ts_complex = (
        f'Deno.test("deno active {inv_deno}", () => {{ /* {inv_deno} */ }});\n'
        f'fdescribe("focused suite", () => {{\n'
        f'  it.each<Record<"a>b", `k${{1}}`>>([{{}}])("gen ok", () => {{}});\n'
        f'  it.each`\n    a | b\n    ${{1}} | ${{2}}\n  `("tagged {inv_each_tpl}", () => {{ /* {inv_each_tpl} */ }});\n'
        "});\n"
        'fdescribe.skip("skipped fdesc", () => {\n'
        '  const tpl = `outer ${ /* blk */ // ln\n    /rx/.test("a\\"b") ? `inner ${ ({ a: 1 }).a }` : "z"\n  }`;\n'
        f"  it(dynTitle, () => {{ /* {inv_fdesc} */ }});\n"
        "});\n"
        f'context.skip("skipped ctx", () => {{ it("inner", () => {{ /* {inv_ctx} */ }}); }});\n'
        f'suite.skip("skipped suite", () => {{ it("inner2", () => {{}}); }});\n'
    )
    stripped, active_titles, _ = scan_and_strip_ts_calls(ts_complex)
    assert inv_deno in stripped
    assert inv_each_tpl in stripped
    assert inv_fdesc not in stripped
    assert inv_ctx not in stripped
    assert f"deno active {inv_deno}" in active_titles

    # 2. _extract_overload_param_suffix with generic string/escape & Rust lifetime
    assert _extract_overload_param_suffix('function bar<T extends "a\\"b">(x: T)', "bar") == '<T extends "a\\"b">(x: T)'
    assert _extract_overload_param_suffix("fn foo<'a>(x: &'a str)", "foo") == "<'a>(x: &'a str)"

    # 3. _extract_header_signature without lang: Python def/class vs C++ inheritance, plus TS inline object type with escaped string
    assert _extract_header_signature("def calc(x: int) -> int:\n    return x\n") == "def calc(x: int) -> int"
    assert _extract_header_signature('class PyBox:\n    """doc"""\n    x = 1\n') == "class PyBox"
    assert _extract_header_signature("class PyVal:\n    # comment\n    v = 1\n") == "class PyVal"
    assert _extract_header_signature("class PyPass:\n    pass\n") == "class PyPass"
    assert _extract_header_signature("class PyEmpty:\n") == "class PyEmpty"
    cpp_hdr = _extract_header_signature("class Derived :\n    public Base {\n    int x;\n};\n")
    assert "public Base" in cpp_hdr
    ts_str_ret = 'export function tagged(): { tag: "a\\"}" } {\n  return { tag: "" };\n}\n'
    assert '{ tag: "a\\"}" }' in _extract_header_signature(ts_str_ret, lang="typescript")

    # 4. _unquote_str_token / _eval_url_expr with nested quotes/braces/escapes & unclosed template
    assert _unquote_str_token('`/api/${obj ? "a\\"b" : ({ k: 1 }).k}/x\\n`')[1] is True
    assert _unquote_str_token("`/api/${unclosed")[0] is None

    # 5. NestJS array path & const path, Express chain with escaped string, and Go non-router filters
    nest_arr = (
        'const ROOT = "/v3";\n'
        "@Controller({ path: [ROOT, '/alt'] })\n"
        "export class ArrCtrl {\n"
        '  @Get("ping")\n'
        "  ping() {}\n"
        "}\n"
        "@Controller(ROOT)\n"
        "export class ConstCtrl {\n"
        '  @Get("health")\n'
        "  health() {}\n"
        "}\n"
    )
    assert {s.name for s in idx.extract_http_endpoints(Path("arr.controller.ts"), nest_arr)} == {
        "GET /v3/ping",
        "GET /v3/health",
    }

    ex_esc = 'app.use("/p\\"q").get("/live", handleLive);\n'
    assert {s.name for s in idx.extract_http_endpoints(Path("esc.ts"), ex_esc)} == {"GET /live"}

    go_filters = (
        "package main\n"
        "func run(cli Client, r *gin.Engine) {\n"
        '    cli.Post("https://ext.example.com/a", handle)\n'
        '    cli.Post("relative/path", handle)\n'
        '    cli.Post("/content-type-arg", "application/json")\n'
        "    cli.Get(dynamicVar, handle)\n"
        '    cli.Get("/only-one-arg")\n'
        '    r.GET("/ok", handle)\n'
        "}\n"
    )
    assert {s.name for s in idx.extract_http_endpoints(Path("go_filters.go"), go_filters)} == {"GET /ok"}


def test_additional_sfc_visibility_spans_diff_and_http_expr_edge_cases() -> None:
    """Cover edge branches across SFC lexing, CJS/namespace visibility, test spans, ast_diff, HCL, PHP, and HTTP expr helpers."""
    idx = _ast_indexer()

    # 1. SFC scanner: escaped template literal, nested braces inside ${...}, unterminated string line, regex prefix keywords
    sfc_edges = (
        '<script lang="ts">\n'
        'const t = `esc \\` ${(() => { const o = { a: "</script>" }; return o.a; })()}`;\n'
        "const r = returnRegex();\n"
        "function returnRegex() { return /<\\/script>/; }\n"
        'const bad = "unterminated\n'
        "const div = a / b\n"
        "const arr = [1, 2];\n"
        "export const OK = 1;\n"
        "</script>\n"
    )
    blks = _extract_sfc_script_blocks(sfc_edges)
    assert len(blks) == 1 and "export const OK = 1;" in blks[0][0]

    # 2. Visibility edge cases: parenthesized CJS/default class expressions, non-exported class expr, Ruby delimited/bare symbols
    assert _ts_exported_class_expr_name(None) is None
    ts_cls_edges = (
        "const LocalCls = class { m() {} };\n"
        "export default (class ParenDef { run() {} });\n"
        "module.exports = ({ ParenPair: (class { go() {} }) });\n"
        "exports.ParenProp = (class { go() {} });\n"
        "module.exports.SubProp = (class { go() {} });\n"
        "const obj = { k: class { nope() {} } };\n"
    )
    cls_syms = {s.name: s for s in idx.extract_symbols("src/cls_edges.js", ts_cls_edges)}
    assert "ParenDef" in cls_syms and cls_syms["ParenDef"].is_public is True
    assert "ParenPair" in cls_syms and cls_syms["ParenPair"].is_public is True
    assert "ParenProp" in cls_syms and cls_syms["ParenProp"].is_public is True
    assert "SubProp" in cls_syms and cls_syms["SubProp"].is_public is True
    assert "LocalCls" in cls_syms and cls_syms["LocalCls"].is_public is False

    rb_edges = (
        "class EdgeRb\n"
        "  def dsym_m; end\n"
        "  def self.pub_cls; end\n"
        "  private_class_method :pub_cls\n"
        "  public_class_method :pub_cls\n"
        '  private :"dsym_m"\n'
        "end\n"
    )
    rb_map = {(s.parent_symbol or "", s.name): s for s in idx.extract_symbols("src/edge.rb", rb_edges)}
    assert rb_map[("EdgeRb", "dsym_m")].is_public is False
    assert rb_map[("EdgeRb", "pub_cls")].is_public is True

    # 3. CJS named default function, parenthesized arrow default, variable alias
    cjs_more = (
        "const LOCAL_NUM = 42;\n"
        "module.exports = { exportedNum: LOCAL_NUM };\n"
        "exports.exportedNum2 = LOCAL_NUM;\n"
        "module.exports = (x) => x + 1;\n"
    )
    cm_syms = {s.name: s for s in idx.extract_symbols("src/cjs_more.js", cjs_more)}
    assert cm_syms["exportedNum"].kind == "variable" and cm_syms["exportedNum"].is_public is True
    assert cm_syms["exportedNum2"].kind == "variable" and cm_syms["exportedNum2"].is_public is True
    assert cm_syms["default"].kind == "function" and cm_syms["default"].is_public is True

    # 4. test_spans: include_ts_suite_prefix, Deno options-object & named function forms, node:test { skip: "" }
    ts_suite_src = (
        'describe("AuthSuite", () => {\n'
        '  it("logs in", () => {});\n'
        "});\n"
        'Deno.test({ name: "deno named opt" }, () => {});\n'
        "Deno.test({}, function denoFnOpt() {});\n"
        "Deno.test({}, () => {});\n"
        "Deno.test(function denoDirectFn() {});\n"
        "Deno.test(function () {});\n"
        "Deno.test(someRef);\n"
        "Deno.test({ ignore: true }, function denoIgnoredFn() {});\n"
        'test("empty skip active", { skip: "" }, () => {});\n'
    )
    prefixed = {
        name
        for name, _, _, _ in iter_test_function_spans("tests/suite.test.ts", ts_suite_src, include_ts_suite_prefix=True)
    }
    assert {"AuthSuite::logs in", "deno named opt", "denoFnOpt", "denoDirectFn", "empty skip active"} <= prefixed
    assert "denoIgnoredFn" not in prefixed
    _, active_t, _ = scan_and_strip_ts_calls(ts_suite_src)
    assert {"logs in", "deno named opt", "denoFnOpt", "denoDirectFn", "empty skip active"} <= active_t
    assert "denoIgnoredFn" not in active_t

    # 5. ast_diff member summaries: SFC TS class/enum, Python nested class & NamedTuple & non-field stmt, Java bare enum, Go unexported-only field
    vue_v1 = (
        '<script lang="ts">\n'
        "export enum Mode { Fast = 1 /* f */, Slow = 2 }\n"
        "export class Box { public size: number /* sz */; }\n"
        "</script>\n"
    )
    vue_v2 = '<script lang="ts">\nexport enum Mode { Fast = 1 }\nexport class Box { public size: string; }\n</script>\n'
    assert has_structural_changes(vue_v1, vue_v2, "src/Box.vue")[0] is True

    py_nt_v1 = (
        "from typing import NamedTuple\n"
        "class Point(NamedTuple):\n"
        "    x: int  # coord x\n"
        "    y: int\n"
        "    class NestedIgnored:\n"
        "        z: int = 1\n"
        "    def dist(self) -> int:\n"
        "        return self.x + self.y\n"
    )
    py_nt_v2 = py_nt_v1.replace("    y: int\n", "")
    assert has_structural_changes(py_nt_v1, py_nt_v2, "src/pt.py")[0] is True

    java_bare_v1 = "public enum Level { LOW, HIGH }\n"
    java_bare_v2 = "public enum Level { LOW }\n"
    assert has_structural_changes(java_bare_v1, java_bare_v2, "src/Level.java")[0] is True

    go_unexp_v1 = "package p\ntype Box struct {\n    a, b int\n    Title string\n}\n"
    go_unexp_v2 = "package p\ntype Box struct {\n    a int\n    Title string\n}\n"
    assert has_structural_changes(go_unexp_v1, go_unexp_v2, "src/box.go") == (False, [])

    # 6. HCL empty expr + PHP parenthesized __DIR__ + TS export import with comment between require and ("./m")
    assert _compact_hcl_expr("") == ""
    assert "./sub.php" in extract_php_imports(Path("src/a.php"), "<?php require_once (__DIR__ . '/sub.php');\n")
    ts_imp_cmt = 'export import x = require /* cmt */ ("./x");\n'
    assert idx.extract_imports("src/cmt_req.ts", ts_imp_cmt) == ["./x"]

    # 7. HTTP router factory chains, non-object/missing-url request edge cases, and expr helpers
    assert _is_ts_router_receiver_name("") is False
    assert _is_ts_router_receiver_name("ordersRouter") is True
    ts_factories = (
        'const a = express();\nconst b = new Koa();\nconst c = app.use(mw).basePath("/v1");\nconst d = notARouter();\n'
    )
    sg = _parse_sg_root(ts_factories, ".ts")
    assert sg is not None and {"a", "b", "c"} <= _collect_ts_declared_routers(sg)
    ts_bad_req = 'const api = axios.create({ baseURL: "/v1" });\napi.request({ method: "POST" });\napi.request(123);\n'
    assert idx.extract_http_requests("src/bad_req.ts", ts_bad_req) == []
    assert _eval_url_expr('BASE + "/items"', {"BASE": "/api"}, {}, "") == "/api/items"
    assert _eval_url_expr("`${BASE}/items/${id}`", {"BASE": "/api"}, {}, "") == "/api/items/{*}"
    assert _normalize_cs_empty_raw_strings('var s = """""";') == 'var s = ""    ;'
    assert _skip_cs_verbatim_string('@"a""b"', 0) == 7
    assert _skip_cs_verbatim_string('"""raw"""', 0) == 9
    assert _skip_cs_verbatim_string('""""""', 0) == 6
    assert _skip_cs_verbatim_string("plain", 0) == -1
    assert _scan_quoted_token_end("`a ${`b`} c`", 0, "`") == 12
    assert _scan_quoted_token_end("`unterminated", 0, "`") == -1
    assert _scan_triple_token_end('"""hi\\"""end"""', 0, '"""') == 15
    assert _scan_triple_token_end('"""unterminated', 0, '"""') == -1


# =============================================================================
# 4. Polyglot References & Caller Attribution
# =============================================================================


def test_ts_js_qualified_extends_emits_base_class_reference() -> None:
    """`extends ns.BaseClass` and `extends a.b.BaseClass` must emit inheritance ref to `BaseClass`."""
    ts_code = "export class Child extends ns.BaseClass implements pkg.IService {}\n"
    ts_refs = extract_polyglot_references(Path("child.ts"), ts_code)
    inherits = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in ts_refs if r.ref_kind == "inheritance"}
    assert inherits == {("Child", "BaseClass", "inheritance"), ("Child", "IService", "inheritance")}

    js_code = "class Sub extends a.b.BaseWidget {}\n"
    js_refs = extract_polyglot_references(Path("sub.js"), js_code)
    js_inherits = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in js_refs if r.ref_kind == "inheritance"}
    assert js_inherits == {("Sub", "BaseWidget", "inheritance")}


def test_caller_attribution_and_ruby_qualified_superclass() -> None:
    """TS arrow callers, C++ `Child::run()` callers, and Ruby `Users::BaseUser` inheritance."""
    ts_code = (
        "export const handleRequest = () => {\n"
        "  validateOrder();\n"
        "};\n"
        "export class Worker {\n"
        "  execute = () => {\n"
        "    dispatchJob();\n"
        "  };\n"
        "}\n"
    )
    ts_refs = extract_polyglot_references(Path("handler.ts"), ts_code)
    ts_by_target = {r.referenced_symbol: r.caller_symbol for r in ts_refs}
    assert ts_by_target["validateOrder"] == "handleRequest"
    assert ts_by_target["dispatchJob"] == "Worker.execute"

    cpp_code = "void Child::run() {\n    executeStep();\n}\nvoid ns::Child::finish() {\n    finalizeStep();\n}\n"
    cpp_refs = extract_polyglot_references(Path("child.cpp"), cpp_code)
    cpp_by_target = {r.referenced_symbol: r.caller_symbol for r in cpp_refs}
    assert cpp_by_target["executeStep"] == "Child.run"
    assert cpp_by_target["finalizeStep"] == "Child.finish"

    rb_code = "class Admin < A::Users::BaseUser\nend\n"
    rb_refs = extract_polyglot_references(Path("admin.rb"), rb_code)
    rb_inherits = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in rb_refs if r.ref_kind == "inheritance"}
    assert rb_inherits == {("Admin", "BaseUser", "inheritance")}


def test_extract_callee_leaf_nested_turbofish_generics() -> None:
    """`extract_callee_leaf` must strip nested turbofish/generic arguments cleanly."""
    assert extract_callee_leaf("Wrapper::<Vec<u8>>") == "Wrapper"
    assert extract_callee_leaf("iter.collect::<Result<Vec<u8>, Error>>") == "collect"
    assert extract_callee_leaf("crate::models::Wrapper::<Vec<Option<u8>>>") == "Wrapper"
    assert extract_callee_leaf("foo::<Vec<u8>>().bar::<Result<Vec<u8>, MyErr>>") == "bar"
    assert extract_callee_leaf("iter.collect::<fn(i32) -> Result<Vec<u8>, Error>>") == "collect"
    assert extract_callee_leaf("Box::<dyn Fn(i32) -> Vec<u8>>::build") == "build"
    assert extract_callee_leaf("obj->dispatch<std::vector<std::string>>") == "dispatch"
    assert extract_callee_leaf("foo(a < b).process") == "process"
    assert extract_callee_leaf("") == ""
    assert extract_callee_leaf("::<Vec<u8>>") == ""

    rust_src = (
        "pub fn build_payload(items: Vec<u8>) {\n"
        "    let wrapped = Wrapper::<Vec<u8>> { data: items };\n"
        "    let parsed = items.into_iter().collect::<Result<Vec<u8>, ParseErr>>();\n"
        "    let _ = transform_buf::<Option<Vec<u8>>>(wrapped, parsed);\n"
        "}\n"
    )
    refs = extract_polyglot_references(Path("payload.rs"), rust_src)
    triples = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in refs}
    assert ("build_payload", "Wrapper", "instantiation") in triples
    assert ("build_payload", "collect", "call") in triples
    assert ("build_payload", "transform_buf", "call") in triples


def test_qualified_generic_base_preserves_type_ref_and_skips_prefixes() -> None:
    """`skip_prefix` walk must stop at generic type-argument boundaries so type args emit `type_ref`."""
    cs_src = (
        "namespace Shop {\n"
        "    public class OrderRepo : Acme.Core.BaseRepo<Order>, Acme.Core.IStore<Acme.Domain.Invoice> {\n"
        "    }\n"
        "}\n"
    )
    cs_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("OrderRepo.cs"), cs_src)
    }
    assert ("OrderRepo", "BaseRepo", "inheritance") in cs_refs
    assert ("OrderRepo", "IStore", "inheritance") in cs_refs
    assert ("OrderRepo", "Order", "type_ref") in cs_refs
    assert ("OrderRepo", "Invoice", "type_ref") in cs_refs
    assert all(sym not in ("Acme", "Core", "Domain") for _, sym, _ in cs_refs)

    cpp_src = "class OrderRepo : public acme::core::BaseRepo<Order> {};\n"
    cpp_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("order_repo.hpp"), cpp_src)
    }
    assert ("OrderRepo", "BaseRepo", "inheritance") in cpp_refs
    assert ("OrderRepo", "Order", "type_ref") in cpp_refs
    assert all(sym not in ("acme", "core") for _, sym, _ in cpp_refs)

    java_src = (
        "public class OrderRepo extends com.acme.BaseRepo<Order> implements com.acme.Outer<Payload>.Inner<Receipt> {}\n"
    )
    java_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("OrderRepo.java"), java_src)
    }
    assert ("OrderRepo", "BaseRepo", "inheritance") in java_refs
    assert ("OrderRepo", "Order", "type_ref") in java_refs
    assert ("OrderRepo", "Inner", "inheritance") in java_refs
    assert ("OrderRepo", "Payload", "type_ref") in java_refs
    assert ("OrderRepo", "Receipt", "type_ref") in java_refs
    assert all(sym not in ("com", "acme", "Outer") for _, sym, _ in java_refs)

    ts_src = (
        "export class OrderRepo extends Acme.Core.BaseRepo<Order> implements Acme.Core.IStore<Acme.Domain.Invoice> {}\n"
    )
    ts_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("order_repo.ts"), ts_src)
    }
    assert ("OrderRepo", "BaseRepo", "inheritance") in ts_refs
    assert ("OrderRepo", "IStore", "inheritance") in ts_refs
    assert ("OrderRepo", "Order", "type_ref") in ts_refs
    assert ("OrderRepo", "Invoice", "type_ref") in ts_refs
    assert all(sym not in ("Acme", "Core", "Domain") for _, sym, _ in ts_refs)


def test_enclosing_caller_symbol_ts_abstract_swift_protocol_rust_trait() -> None:
    """Resolve enclosing caller symbols inside TS abstract classes, Swift protocols, and Rust traits."""
    ts_src = (
        "export abstract class BaseHandler extends RootHandler {\n  execute(): void {\n    validateRequest();\n  }\n}\n"
    )
    ts_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("base_handler.ts"), ts_src)
    }
    assert ("BaseHandler", "RootHandler", "inheritance") in ts_refs
    assert ("BaseHandler.execute", "validateRequest", "call") in ts_refs

    swift_src = "protocol OrderRepository: BaseRepository, Auditable {\n    func fetchAll()\n}\n"
    swift_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("OrderRepository.swift"), swift_src)
    }
    assert ("OrderRepository", "BaseRepository", "inheritance") in swift_refs
    assert ("OrderRepository", "Auditable", "inheritance") in swift_refs

    rust_src = "pub trait PaymentGateway {\n    fn settle(&self) {\n        record_ledger();\n    }\n}\n"
    rust_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("gateway.rs"), rust_src)
    }
    assert ("PaymentGateway.settle", "record_ledger", "call") in rust_refs


def test_kotlin_swift_qualified_inheritance_and_ts_generator_caller() -> None:
    """Skip Kotlin/Swift package/module prefixes in user_type inheritance and resolve TS/JS generator callers."""
    kt_src = (
        "class OrderService(cfg: Config) : com.acme.BaseService<com.acme.User>(cfg), com.acme.Runner, Runnable {}\n"
        "class NestedService : com.acme.Outer<com.acme.Foo>.Inner<com.acme.Bar>() {}\n"
    )
    kt_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("OrderService.kt"), kt_src)
    }
    assert ("OrderService", "BaseService", "inheritance") in kt_refs
    assert ("OrderService", "Runner", "inheritance") in kt_refs
    assert ("OrderService", "Runnable", "inheritance") in kt_refs
    assert ("OrderService", "User", "type_ref") in kt_refs
    assert ("NestedService", "Inner", "inheritance") in kt_refs
    assert ("NestedService", "Foo", "type_ref") in kt_refs
    assert ("NestedService", "Bar", "type_ref") in kt_refs
    assert all(sym not in ("com", "acme", "Outer", "cfg") for _, sym, _ in kt_refs), kt_refs

    sw_src = (
        "class OrderService : MyModule.BaseService<MyModule.User>, MyModule.Runner, Runnable {}\n"
        "class NestedService : MyMod.Outer<MyMod.Foo>.Inner<MyMod.Bar> {}\n"
    )
    sw_refs = {
        (r.caller_symbol, r.referenced_symbol, r.ref_kind)
        for r in extract_polyglot_references(Path("OrderService.swift"), sw_src)
    }
    assert ("OrderService", "BaseService", "inheritance") in sw_refs
    assert ("OrderService", "Runner", "inheritance") in sw_refs
    assert ("OrderService", "Runnable", "inheritance") in sw_refs
    assert ("OrderService", "User", "type_ref") in sw_refs
    assert ("NestedService", "Inner", "inheritance") in sw_refs
    assert ("NestedService", "Foo", "type_ref") in sw_refs
    assert ("NestedService", "Bar", "type_ref") in sw_refs
    assert all(sym not in ("MyModule", "MyMod", "Outer") for _, sym, _ in sw_refs), sw_refs

    for fname in ("stream.ts", "stream.js"):
        gen_src = "export function* streamItems() {\n  yield fetchChunk();\n}\n"
        gen_refs = {
            (r.caller_symbol, r.referenced_symbol, r.ref_kind)
            for r in extract_polyglot_references(Path(fname), gen_src)
        }
        assert ("streamItems", "fetchChunk", "call") in gen_refs


# =============================================================================
# 5. HTTP Topology: Endpoints, Requests, Auth & Frameworks
# =============================================================================


def test_http_route_normalization_url_expr_and_helpers() -> None:
    """Optional `{id?}`/`:id?` params, concat templates/f-strings, `||`/ternary, and URL helpers."""
    # Optional route parameters vs real query strings
    assert normalize_http_route_path("/users/{id?}") == "/users/{*}"
    assert normalize_http_route_path("/users/{id?}/orders") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/{id:int?}/orders?page=2") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/:id?/orders") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/:id?/orders?page=2") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/123?page=2#top") == "/users/123"
    assert normalize_http_route_path("/users/:id?expand=items") == "/users/{*}"

    # _unquote_str_token rejects compound expressions; _eval_url_expr splits template/f-string `+`
    assert _unquote_str_token('"/api/a" || "/api/b"') == (None, False)
    assert _unquote_str_token('"/api/a" if flag else "/api/b"') == (None, False)
    assert _unquote_str_token("`${API_BASE}` + `/users/${id}`") == (None, False)

    assert _eval_url_expr("`${API_BASE}` + `/users/${id}`", {"API_BASE": "/api/v1"}, {}) == "/api/v1/users/{*}"
    assert _eval_url_expr('f"{API_BASE}" + f"/users/{uid}"', {"API_BASE": "/api/v1"}, {}) == "/api/v1/users/{*}"
    assert _eval_url_expr('"/api/a" || "/api/b"', {}, {}) == ""
    assert _eval_url_expr('"/api/a" if flag else "/api/b"', {}, {}) == ""

    # URL helpers with relative string literal args or runtime variables
    idx = _ast_indexer()
    ts_helpers = (
        "const apiUrl = (path: string) => `/api/v1/${path}`;\n"
        "const userUrl = (id: string) => `/api/v1/users/${id}`;\n"
        "export async function run(uid: string) {\n"
        '  await fetch(apiUrl("orders"));\n'
        "  await fetch(userUrl(uid));\n"
        '  await fetch("/api/a" || "/api/b");\n'
        "  await fetch(`${API_BASE}` + `/items/${uid}`);\n"
        "}\n"
        'const API_BASE = "/api/v1";\n'
    )
    reqs = {s.name for s in idx.extract_http_requests(Path("helpers.ts"), ts_helpers)}
    assert reqs == {"GET /api/v1/orders", "GET /api/v1/users/{*}", "GET /api/v1/items/{*}"}


def test_http_template_query_nestjs_templates_and_cpp_nested_template_caller() -> None:
    """`{*}/` query guard, NestJS template-literal routes, C++ nested template out-of-line callers."""
    idx = _ast_indexer()

    # Dynamic prefix `{*}/` with only query string after dynamic tail must return "" (not "/{*}")
    assert _eval_url_expr("`${base}/${id}?page=1`", {}, {}) == ""
    assert _eval_url_expr("`${base}/?page=1#top`", {}, {}) == ""
    assert _eval_url_expr("`${base}/users?page=1`", {}, {}) == "/users"

    # NestJS `@Controller(\`${API}/orders\`)` and `@Get(\`${SUB}/:id\`)` expand template strings
    nest_tpl = (
        'const API = "/api/v2";\n'
        'const SUB = "/items";\n'
        "@Controller(`${API}/orders`)\n"
        "export class OrdersController {\n"
        "  @Get(`${SUB}/:id`)\n"
        "  findOne() {}\n"
        "  @Post(`${resource}/cancel`)\n"
        "  cancel() {}\n"
        "}\n"
    )
    nest_eps = {s.name for s in idx.extract_http_endpoints(Path("orders.controller.ts"), nest_tpl)}
    assert nest_eps == {"GET /api/v2/orders/items/{*}", "POST /api/v2/orders/{*}/cancel"}

    # C++ nested template out-of-line caller `Container<std::vector<T>>::run()` -> `Container.run`
    cpp_tpl = "template <typename T>\nvoid Container<std::vector<T>>::run() {\n    processItem();\n}\n"
    cpp_refs = extract_polyglot_references(Path("container.cpp"), cpp_tpl)
    assert any(r.referenced_symbol == "processItem" and r.caller_symbol == "Container.run" for r in cpp_refs)


def test_go_http_endpoints_reject_non_router_calls_and_keep_valid_routes() -> None:
    """Reject `r.Header.Get`, `cache.Get`, `http.Get`/`http.Post` while preserving Gin/Echo/Chi/Fiber routes."""
    idx = _ast_indexer()
    go_code = (
        "package main\n"
        "func handler(w http.ResponseWriter, r *http.Request) {\n"
        '    auth := r.Header.Get("Authorization")\n'
        '    val := cache.Get("session_key")\n'
        '    resp, _ := http.Get("https://external.example.com/status")\n'
        '    _, _ = http.Post("https://external.example.com/hook", "application/json", nil)\n'
        "    _, _, _ = auth, val, resp\n"
        "}\n"
        "func register(r *gin.Engine, chiRouter chi.Router) {\n"
        '    v1 := r.Group("/api/v1")\n'
        '    v1.GET("/orders/:id", getOrder)\n'
        '    chiRouter.Post("/webhooks", handleWebhook)\n'
        "}\n"
    )
    eps = {s.name for s in idx.extract_http_endpoints(Path("server.go"), go_code)}
    assert eps == {"GET /api/v1/orders/{*}", "POST /webhooks"}


def test_csharp_preprocessor_and_equals_in_positional_route_templates() -> None:
    """C# `#nullable`/`#region` before attributes and `=` in ASP.NET & Spring positional templates."""
    idx = _ast_indexer()
    cs_code = (
        "#nullable enable\n"
        "[ApiController]\n"
        '[Route("api/[controller]")]\n'
        "public class CatalogController : ControllerBase {\n"
        "    #region Queries\n"
        '    [Authorize("tier=gold")]\n'
        '    [HttpGet("items/{page=1}")]\n'
        "    public IActionResult List(int page) => Ok();\n"
        "    #endregion\n"
        "}\n"
    )
    cs_eps = extract_http_endpoints_with_metadata(idx, Path("CatalogController.cs"), cs_code)
    assert len(cs_eps) == 1
    assert cs_eps[0].method == "GET"
    assert cs_eps[0].path == "/api/catalog/items/{*}"
    assert cs_eps[0].auth_mode == "authorize"
    assert cs_eps[0].auth_policies == ("tier=gold",)

    java_code = (
        "@RestController\n"
        "public class ItemsController {\n"
        '    @GetMapping("/items/{id=1}")\n'
        '    public String getItem() { return "ok"; }\n'
        "}\n"
    )
    sp_eps = {s.name for s in idx.extract_http_endpoints(Path("ItemsController.java"), java_code)}
    assert sp_eps == {"GET /items/{*}"}


def test_pest_conditional_skip_nestjs_object_express_chains_and_spring_multi_method() -> None:
    """Pest positional+named skip, NestJS `{ path }`, multiline/chained Express/`this.router`, Spring multi-method."""
    idx = _ast_indexer()
    inv_keep = inv_id("PEST-KEEP-001")
    inv_cond = inv_id("PEST-COND-002")
    inv_drop1 = inv_id("PEST-DROP-003")
    inv_drop2 = inv_id("PEST-DROP-004")

    php_pest = (
        "<?php\n"
        f'test("runs when false with named message", function () {{ /* {inv_keep} */ }})->skip(false, message: "only on win");\n'
        f'test("runs when var cond with named message", function () {{ /* {inv_cond} */ }})->skip($isWin, message: "win");\n'
        f'test("skipped true with named message", function () {{ /* {inv_drop1} */ }})->skip(true, message: "always");\n'
        f'test("skipped named message only", function () {{ /* {inv_drop2} */ }})->skip(message: "always");\n'
    )
    pest_invs = {inv for b in idx.extract_test_bindings("tests/Feature/SkipTest.php", php_pest) for inv in b.invariants}
    assert pest_invs == {inv_keep, inv_cond}

    # NestJS @Controller({ path: "users", version: "1" })
    nest_code = (
        '@Controller({ path: "users", version: "1" })\n'
        "export class UsersController {\n"
        '  @Get(":id")\n'
        "  findOne() {}\n"
        "}\n"
    )
    nest_eps = {s.name for s in idx.extract_http_endpoints(Path("users.controller.ts"), nest_code)}
    assert nest_eps == {"GET /users/{*}"}

    # Express multiline chaining, `).post(...)`, and `this.router.get(...)`
    express_code = (
        "app\n"
        '  .get("/users", listUsers)\n'
        '  .post("/users", createUser);\n'
        "class OrdersRouter {\n"
        "  mount() {\n"
        '    this.router.get("/orders/:id", this.getOrder);\n'
        '    this.http.post("/outbound", payload);\n'
        "  }\n"
        "}\n"
    )
    ex_eps = {s.name for s in idx.extract_http_endpoints(Path("routes.ts"), express_code)}
    assert ex_eps == {"GET /users", "POST /users", "GET /orders/{*}"}

    # Spring @RequestMapping with multiple methods
    spring_code = (
        "@RestController\n"
        '@RequestMapping("/api")\n'
        "public class ItemController {\n"
        '    @RequestMapping(value = "/items", method = {RequestMethod.GET, RequestMethod.POST})\n'
        '    public String handleItems() { return "ok"; }\n'
        "}\n"
    )
    sp_eps = {s.name for s in idx.extract_http_endpoints(Path("ItemController.java"), spring_code)}
    assert sp_eps == {"GET /api/items", "POST /api/items"}


def test_nestjs_and_spring_multi_controller_no_bleed_and_long_preambles() -> None:
    """Class decorator/annotation preamble must not bleed across controllers or truncate >220 chars / >8 lines."""
    idx = _ast_indexer()

    nest_src = (
        '@ApiTags("very-long-tag-name-that-pushes-controller-past-220-characters")\n'
        '@ApiBearerAuth("enterprise-jwt-bearer-authentication-scheme-identifier")\n'
        "@ApiExtraModels(OrderDto, OrderItemDto, ShipmentDto, CustomerDto, InvoiceDto)\n"
        "@UseInterceptors(LoggingInterceptor, TransformInterceptor, TimeoutInterceptor)\n"
        '@Controller("v1/orders")\n'
        "@UseGuards(JwtGuard)\n"
        "export class OrdersController {\n"
        '  @Get(":id")\n'
        "  getOne() {}\n"
        "}\n"
        "export class PlainHelper {\n"
        '  @Get("should-not-emit")\n'
        "  helper() {}\n"
        "}\n"
        '@Controller("v1/public")\n'
        "export class PublicController {\n"
        '  @Get("health")\n'
        "  health() {}\n"
        "}\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), nest_src)
    by_route = {(ep.method, ep.path): ep for ep in nest_eps}
    assert ("GET", "/v1/orders/{*}") in by_route
    assert by_route[("GET", "/v1/orders/{*}")].auth_mode == "authorize"
    assert by_route[("GET", "/v1/orders/{*}")].auth_policies == ("JwtGuard",)
    assert ("GET", "/v1/public/health") in by_route
    assert by_route[("GET", "/v1/public/health")].auth_mode == "unannotated"
    assert all("should-not-emit" not in ep.path for ep in nest_eps)

    # Short protected controller right before unannotated controller must not bleed auth
    nest_short_src = (
        '@Controller("v1/admin")\n'
        "@UseGuards(AdminGuard)\n"
        "export class AdminController {\n"
        '  @Get("stats")\n'
        "  stats() {}\n"
        "}\n"
        '@Controller("v1/open")\n'
        "export class OpenController {\n"
        '  @Get("ping")\n'
        "  ping() {}\n"
        "}\n"
    )
    nest_short_eps = extract_http_endpoints_with_metadata(idx, Path("multi.controller.ts"), nest_short_src)
    short_map = {(ep.method, ep.path): ep for ep in nest_short_eps}
    assert short_map[("GET", "/v1/admin/stats")].auth_mode == "authorize"
    assert short_map[("GET", "/v1/open/ping")].auth_mode == "unannotated"

    # Spring Java: >10 annotation lines + immediate second unannotated controller
    spring_src = (
        "@RestController\n"
        '@RequestMapping("/api/v1/billing")\n'
        "@PreAuthorize(\"hasRole('BILLING')\")\n"
        "@Validated\n"
        '@Tag(name = "Billing")\n'
        '@CrossOrigin(origins = "*")\n'
        "@Slf4j\n"
        "@RequiredArgsConstructor\n"
        '@SuppressWarnings("unused")\n'
        '@Profile("prod")\n'
        "public class BillingController {\n"
        '    @GetMapping("/invoices")\n'
        "    public void list() {}\n"
        "}\n"
        "@RestController\n"
        "public class HealthController {\n"
        '    @GetMapping("/health")\n'
        "    public void health() {}\n"
        "}\n"
    )
    spring_eps = extract_http_endpoints_with_metadata(idx, Path("BillingController.java"), spring_src)
    sp_map = {(ep.method, ep.path): ep for ep in spring_eps}
    assert ("GET", "/api/v1/billing/invoices") in sp_map
    assert sp_map[("GET", "/api/v1/billing/invoices")].auth_mode == "authorize"
    assert sp_map[("GET", "/api/v1/billing/invoices")].auth_roles == ("BILLING",)
    assert ("GET", "/health") in sp_map
    assert ("GET", "/api/v1/billing/health") not in sp_map
    assert sp_map[("GET", "/health")].auth_mode == "unannotated"


def test_nestjs_preamble_with_generic_inline_object_decorators() -> None:
    """TS generic decorators with inline object types (`@ApiSchema<{ id: string }>()`) must not truncate preambles."""
    idx = _ast_indexer()
    src = (
        '@Controller("v1/orders")\n'
        "@UseGuards(JwtGuard)\n"
        '@ApiSchema<{ id: string; status: "open" | "closed"; cb: (x: number) => void }>()\n'
        "export class OrdersController {\n"
        '  @Get(":id")\n'
        "  getOne() {}\n"
        "}\n"
        "\n"
        "@ApiSchema<{\n"
        '  items: Array<{ id: string; tag: ">" }>;\n'
        "  handler: (a: number) => { ok: boolean };\n"
        "}>()\n"
        '@Controller("v1/billing")\n'
        "@UseGuards(BillingGuard)\n"
        "export class BillingController {\n"
        '  @Post("charge")\n'
        "  charge() {}\n"
        "}\n"
        "\n"
        "const isSmall = count < 10;\n"
        '@Controller("v1/public")\n'
        "export class PublicController {\n"
        '  @Get("health")\n'
        "  health() {}\n"
        "}\n"
    )
    eps = extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), src)
    by_route = {(ep.method, ep.path): ep for ep in eps}

    assert ("GET", "/v1/orders/{*}") in by_route
    assert by_route[("GET", "/v1/orders/{*}")].auth_mode == "authorize"
    assert by_route[("GET", "/v1/orders/{*}")].auth_policies == ("JwtGuard",)

    assert ("POST", "/v1/billing/charge") in by_route
    assert by_route[("POST", "/v1/billing/charge")].auth_mode == "authorize"
    assert by_route[("POST", "/v1/billing/charge")].auth_policies == ("BillingGuard",)

    assert ("GET", "/v1/public/health") in by_route
    assert by_route[("GET", "/v1/public/health")].auth_mode == "unannotated"
    assert by_route[("GET", "/v1/public/health")].auth_policies == ()


def test_nestjs_and_spring_multiline_decorator_auth_enrichment() -> None:
    """Multi-line decorators/annotations above and below route handlers preserve auth without cross-method bleed."""
    idx = _ast_indexer()

    nest_src = (
        '@Controller("orders")\n'
        "export class OrdersController {\n"
        "  @UseGuards(\n"
        "    JwtAuthGuard,\n"
        "    RolesGuard,\n"
        "  )\n"
        "  @ApiOperation({\n"
        '    summary: "List admin orders",\n'
        '    description: "Contains {braces} and ; semicolons",\n'
        "  })\n"
        "  @Get(\n"
        '    "admin"\n'
        "  )\n"
        "  @Roles(\n"
        '    "admin",\n'
        '    "auditor",\n'
        "  )\n"
        "  async listAdmin() {\n"
        "    return [];\n"
        "  }\n"
        "\n"
        '  @Get("open")\n'
        "  listOpen() {\n"
        "    return [];\n"
        "  }\n"
        "}\n"
        "\n"
        '@Controller("billing")\n'
        "@UseGuards(GlobalAuthGuard)\n"
        "export class BillingController {\n"
        "  @ApiOperation({\n"
        '    summary: "Health probe",\n'
        "  })\n"
        '  @Get("health")\n'
        "  @Public()\n"
        "  health() {\n"
        '    return "ok";\n'
        "  }\n"
        "}\n"
    )
    nest_eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), nest_src)
    }
    admin_ep = nest_eps[("GET", "/orders/admin")]
    assert admin_ep.auth_mode == "authorize"
    assert admin_ep.auth_policies == ("JwtAuthGuard", "RolesGuard")
    assert admin_ep.auth_roles == ("admin", "auditor")

    open_ep = nest_eps[("GET", "/orders/open")]
    assert open_ep.auth_mode == "unannotated"
    assert open_ep.auth_policies == ()
    assert open_ep.auth_roles == ()

    health_ep = nest_eps[("GET", "/billing/health")]
    assert health_ep.auth_mode == "allow_anonymous"

    spring_java_src = (
        "@RestController\n"
        '@RequestMapping("/api/orders")\n'
        "public class OrderController {\n"
        "    @PreAuthorize(\n"
        "        \"hasRole('ADMIN') \" +\n"
        "        \"or hasAuthority('orders:write')\"\n"
        "    )\n"
        "    @Operation(\n"
        '        summary = "List admin orders",\n'
        "        responses = {\n"
        '            @ApiResponse(responseCode = "200")\n'
        "        }\n"
        "    )\n"
        "    @GetMapping(\n"
        '        value = "/admin",\n'
        '        produces = "application/json"\n'
        "    )\n"
        "    @Secured({\n"
        '        "ROLE_ADMIN",\n'
        '        "ROLE_OPS"\n'
        "    })\n"
        "    public String listAdmin() {\n"
        '        return "ok";\n'
        "    }\n"
        "\n"
        '    @GetMapping("/public")\n'
        "    public String listPublic() {\n"
        '        return "open";\n'
        "    }\n"
        "}\n"
    )
    java_eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(idx, Path("OrderController.java"), spring_java_src)
    }
    j_admin = java_eps[("GET", "/api/orders/admin")]
    assert j_admin.auth_mode == "authorize"
    assert "orders:write" in j_admin.auth_policies
    assert {"ADMIN", "ROLE_ADMIN", "ROLE_OPS", "OPS"} <= set(j_admin.auth_roles)

    j_pub = java_eps[("GET", "/api/orders/public")]
    assert j_pub.auth_mode == "unannotated"
    assert j_pub.auth_policies == ()
    assert j_pub.auth_roles == ()

    # Kotlin expression-body methods (no braces/semicolons between handlers) must not bleed auth.
    spring_kt_src = (
        "@RestController\n"
        '@RequestMapping("/api/kt")\n'
        "class KtOrderController {\n"
        '    @GetMapping("/health")\n'
        '    fun health() = "ok"\n'
        "\n"
        "    @PreAuthorize(\n"
        "        \"hasRole('AUDITOR')\"\n"
        "    )\n"
        "    @GetMapping(\n"
        '        "/audit"\n'
        "    )\n"
        "    fun audit() = emptyList<String>()\n"
        "}\n"
    )
    kt_eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(idx, Path("KtOrderController.kt"), spring_kt_src)
    }
    assert kt_eps[("GET", "/api/kt/health")].auth_mode == "unannotated"
    assert kt_eps[("GET", "/api/kt/audit")].auth_mode == "authorize"
    assert "AUDITOR" in kt_eps[("GET", "/api/kt/audit")].auth_roles


def test_kotlin_generic_annotations_and_string_masked_auth_decorators() -> None:
    """Kotlin generic annotations keep decorator groups intact; string literals never spoof @Public/@PermitAll."""
    idx = _ast_indexer()

    kt_src = (
        "@RestController\n"
        '@RequestMapping("/api/kt")\n'
        "class KtGenericController {\n"
        "    @PreAuthorize(\"hasRole('ADMIN')\")\n"
        '    @CustomTag<String>("x")\n'
        '    @GetMapping("/secure")\n'
        '    fun secure() = "ok"\n'
        "\n"
        "    @PreAuthorize(\"hasRole('OPS')\")\n"
        '    @CustomTag<Map<String, List<Int>>>("y")\n'
        '    @CustomAnno(desc = "contains @PermitAll in docs")\n'
        '    @GetMapping("/ops")\n'
        '    fun ops() = "ok"\n'
        "\n"
        "    @PreAuthorize(\"hasRole('AUDITOR')\")\n"
        '    @CustomAnno("""Unlike @PermitAll routes""")\n'
        '    @GetMapping("/audit")\n'
        '    fun audit() = "ok"\n'
        "\n"
        '    @CustomAnno(desc = "Unlike @PreAuthorize(\\"hasRole(\'ADMIN\')\\")")\n'
        '    @GetMapping("/open")\n'
        '    fun open() = "open"\n'
        "}\n"
    )
    kt_eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(idx, Path("KtGenericController.kt"), kt_src)
    }
    assert kt_eps[("GET", "/api/kt/secure")].auth_mode == "authorize"
    assert "ADMIN" in kt_eps[("GET", "/api/kt/secure")].auth_roles

    assert kt_eps[("GET", "/api/kt/ops")].auth_mode == "authorize"
    assert "OPS" in kt_eps[("GET", "/api/kt/ops")].auth_roles

    assert kt_eps[("GET", "/api/kt/audit")].auth_mode == "authorize"
    assert "AUDITOR" in kt_eps[("GET", "/api/kt/audit")].auth_roles

    assert kt_eps[("GET", "/api/kt/open")].auth_mode == "unannotated"

    nest_src = (
        '@Controller("orders")\n'
        "export class OrdersController {\n"
        "  @UseGuards(JwtAuthGuard)\n"
        '  @ApiOperation({ description: "Unlike @Public() routes, requires JWT" })\n'
        '  @Get("protected")\n'
        "  getProtected() { return []; }\n"
        "\n"
        "  @UseGuards(JwtAuthGuard)\n"
        "  @ApiOperation({ description: `Unlike @Public() routes in template` })\n"
        '  @Get("protected-tmpl")\n'
        "  getProtectedTmpl() { return []; }\n"
        "\n"
        "  @ApiOperation({ description: \"Unlike @UseGuards(FakeGuard) or @Roles('fake')\" })\n"
        '  @Get("plain")\n'
        "  getPlain() { return []; }\n"
        "}\n"
    )
    nest_eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), nest_src)
    }
    assert nest_eps[("GET", "/orders/protected")].auth_mode == "authorize"
    assert nest_eps[("GET", "/orders/protected")].auth_policies == ("JwtAuthGuard",)
    assert nest_eps[("GET", "/orders/protected-tmpl")].auth_mode == "authorize"
    assert nest_eps[("GET", "/orders/protected-tmpl")].auth_policies == ("JwtAuthGuard",)
    assert nest_eps[("GET", "/orders/plain")].auth_mode == "unannotated"
    assert nest_eps[("GET", "/orders/plain")].auth_policies == ()


def test_ts_js_fetch_and_axios_top_level_props_ignore_nested_and_strings() -> None:
    """`fetch()`, `axios({})`, and `axios.create({})` must only read depth-0 keys, ignoring nested props/strings."""
    idx = _ast_indexer()
    src = (
        "const api = axios.create({\n"
        '  headers: { "X-Note": "baseURL: /wrong-str" },\n'
        '  defaults: { baseURL: "/wrong-nested" },\n'
        '  baseURL: "https://svc.example.com/api/v1",\n'
        "});\n"
        "\n"
        "export async function run() {\n"
        '  await api.get("/items");\n'
        '  await fetch("/api/orders", {\n'
        '    headers: { "X-Info": "method: DELETE" },\n'
        '    body: JSON.stringify({ method: "DELETE" }),\n'
        '    method: "POST",\n'
        "  });\n"
        "  await axios({\n"
        '    params: { url: "/nested-url", method: "DELETE", baseURL: "/nested-base" },\n'
        '    headers: { "X-Ref": "url: /str-url" },\n'
        '    matcher: /method: "DELETE"/,\n'
        '    baseURL: "/api/v2",\n'
        '    url: "/invoices",\n'
        '    "method": "PUT",\n'
        "  });\n"
        "}\n"
    )
    reqs = _extract_polyglot_http_requests(idx, Path("client.ts"), src)
    names = {r.name for r in reqs}
    assert names == {
        "GET /api/v1/items",
        "POST /api/orders",
        "PUT /api/v2/invoices",
    }


def test_ts_fetch_and_axios_method_type_assertions() -> None:
    """TS `as const` / `as Method` / `satisfies` on fetch/axios `method` options must not regress to GET."""
    # Direct helper checks (positive + negative)
    assert _extract_ts_http_method('"POST" as const') == "POST"
    assert _extract_ts_http_method("'DELETE' as Method") == "DELETE"
    assert _extract_ts_http_method('"PATCH" satisfies HttpMethod') == "PATCH"
    assert _extract_ts_http_method('("PUT" as const)') == "PUT"
    assert _extract_ts_http_method('("POST") as RequestInit["method"]') == "POST"
    assert _extract_ts_http_method('"DELETE" as unknown as Method') == "DELETE"
    assert _extract_ts_http_method("`PATCH` as const") == "PATCH"
    assert _extract_ts_http_method('"put" satisfies "put" | "post"') == "PUT"
    # Negative non-literal / dynamic expressions
    assert _extract_ts_http_method('"POST" + suffix') == ""
    assert _extract_ts_http_method('isUpdate ? "PUT" : "POST"') == ""
    assert _extract_ts_http_method('("POST" as const) || fallback') == ""
    assert _extract_ts_http_method("methodVar as const") == ""
    assert _extract_ts_http_method("`${verb}` as const") == ""
    assert _extract_ts_http_method('"BOGUS" as const') == ""

    idx = _ast_indexer()
    src = (
        "export async function run(suffix: string, isUpdate: boolean, fallback: string, methodVar: string, verb: string) {\n"
        '  await fetch("/api/f1", { method: "POST" as const });\n'
        "  await fetch('/api/f2', { method: 'DELETE' as Method });\n"
        '  await fetch("/api/f3", { method: "PATCH" satisfies HttpMethod });\n'
        '  await fetch("/api/f4", { method: ("PUT" as const) });\n'
        '  await fetch("/api/f5", { method: ("POST") as RequestInit["method"] });\n'
        '  await fetch("/api/f6", { method: `PATCH` as const });\n'
        '  await axios({ url: "/api/a1", method: "POST" as const });\n'
        "  await axios({ url: '/api/a2', method: 'PUT' as Method });\n"
        '  await axios({ url: "/api/a3", method: "DELETE" satisfies AxiosMethod });\n'
        '  await axios({ baseURL: "/v2", url: "/a4", method: ("PATCH" as const) });\n'
        '  await fetch("/api/dyn1", { method: "POST" + suffix });\n'
        '  await fetch("/api/dyn2", { method: isUpdate ? "PUT" : "POST" });\n'
        '  await fetch("/api/dyn3", { method: ("POST" as const) || fallback });\n'
        '  await axios({ url: "/api/dyn4", method: methodVar as const });\n'
        '  await axios({ url: "/api/dyn5", method: `${verb}` as const });\n'
        '  await fetch("/api/dyn6", { method: "BOGUS" as const });\n'
        "}\n"
    )
    reqs = _extract_polyglot_http_requests(idx, Path("client.ts"), src)
    assert {r.name for r in reqs} == {
        "POST /api/f1",
        "DELETE /api/f2",
        "PATCH /api/f3",
        "PUT /api/f4",
        "POST /api/f5",
        "PATCH /api/f6",
        "POST /api/a1",
        "PUT /api/a2",
        "DELETE /api/a3",
        "PATCH /v2/a4",
        "GET /api/dyn1",
        "GET /api/dyn2",
        "GET /api/dyn3",
        "GET /api/dyn4",
        "GET /api/dyn5",
        "GET /api/dyn6",
    }


def test_ts_typed_axios_create_and_ky_extend_requests_and_no_false_endpoints() -> None:
    """Typed axios.create, ky.extend, and no-arg/var-arg clients emit http_request and never false server endpoints."""
    idx = _ast_indexer()
    src = (
        'import axios, { AxiosInstance } from "axios";\n'
        'import ky, { KyInstance } from "ky";\n'
        'const billingApi: AxiosInstance = axios.create({ baseURL: "/api/billing" });\n'
        "export const rawApi: AxiosInstance = axios.create();\n"
        "const cfgApi: AxiosInstance = axios.create(defaultConfig);\n"
        'const kyApi: KyInstance = ky.extend({ prefixUrl: "/api/v2" });\n'
        'const adminKy = kyApi.extend({ headers: { "X-Role": "admin" } });\n'
        "const bareKy: KyInstance = ky.create();\n"
        "class BillingClient {\n"
        '  private readonly svcApi: AxiosInstance = axios.create({ baseURL: "/api/svc" });\n'
        "  async submit(payload: unknown) {\n"
        '    await billingApi.get("/orders");\n'
        '    await billingApi.post("/orders", payload);\n'
        '    await rawApi.get("/api/health");\n'
        '    await cfgApi.post("/api/items", payload);\n'
        '    await kyApi.get("users");\n'
        '    await adminKy.post("audit", { json: payload });\n'
        '    await bareKy.post("/api/ping", payload);\n'
        '    await this.svcApi.post("/jobs", payload);\n'
        "  }\n"
        "}\n"
    )
    reqs = {s.name for s in _extract_polyglot_http_requests(idx, Path("billingClient.ts"), src)}
    eps = _extract_polyglot_http_endpoints(idx, Path("billingClient.ts"), src)

    assert eps == [], f"HTTP client calls must not be misclassified as server endpoints: {eps}"
    assert {
        "GET /api/billing/orders",
        "POST /api/billing/orders",
        "GET /api/health",
        "POST /api/items",
        "GET /api/v2/users",
        "POST /api/v2/audit",
        "POST /api/ping",
        "POST /api/svc/jobs",
    } <= reqs

    # Genuine Express router in another file still extracts server routes cleanly.
    srv_src = 'import express from "express";\nconst router = express.Router();\nrouter.post("/orders", createOrder);\n'
    srv_eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("routes.ts"), srv_src)}
    assert srv_eps == {"POST /orders"}


def test_ts_complex_typed_clients_chained_extend_and_modifierless_fields() -> None:
    """TS axios/ky clients handle =>/multiline types, chained .extend(), and modifier-less class fields."""
    idx = _ast_indexer()
    src = (
        'import axios, { AxiosInstance } from "axios";\n'
        'import ky, { KyInstance } from "ky";\n'
        'const fnTypedApi: ((cfg: RequestConfig) => Promise<void>) & AxiosInstance = axios.create({ baseURL: "/api/fn" });\n'
        "export const multiTypedApi:\n"
        "  AxiosInstance & {\n"
        "    retry?: (err: Error) => boolean;\n"
        "    timeout: number;\n"
        '  } = axios.create({ baseURL: "/api/multi" });\n'
        "const nextLineTypedApi:\n"
        '  AxiosInstance = axios.create({ baseURL: "/api/nextline" });\n'
        "const unionTrailingPipeApi: AxiosInstance |\n"
        '  CustomClient = axios.create({ baseURL: "/api/union" });\n'
        "const arrowReturnApi: (\n"
        "  url: string,\n"
        ") =>\n"
        '  AxiosInstance = axios.create({ baseURL: "/api/arrow" });\n'
        'const chainedKy = ky.extend({ headers: { "X-App": "web" } }).extend({ prefixUrl: "/api/chained" });\n'
        "const multilineKy = ky\n"
        '  .extend({ prefixUrl: "/api/multi-ky" })\n'
        '  .extend({ headers: { "X-Role": "admin" } });\n'
        'const overrideKy = ky.extend({ prefixUrl: "/api/old" }).extend({ prefixUrl: "/api/override" });\n'
        "class BillingClient {\n"
        "  label: string\n"
        '  svcApi = axios.create({ baseURL: "/api/svc" });\n'
        "  typedSvcApi:\n"
        "    AxiosInstance & {\n"
        "      onErr: (e: Error) => void;\n"
        '    } = axios.create({ baseURL: "/api/typed-svc" });\n'
        "  async run(payload: unknown) {\n"
        '    await fnTypedApi.get("/items");\n'
        '    await multiTypedApi.post("/orders", payload);\n'
        '    await nextLineTypedApi.get("/next");\n'
        '    await unionTrailingPipeApi.get("/union");\n'
        '    await arrowReturnApi.post("/arrow", payload);\n'
        '    await chainedKy.get("users");\n'
        '    await multilineKy.post("events", { json: payload });\n'
        '    await overrideKy.delete("sessions");\n'
        '    await this.svcApi.post("/jobs", payload);\n'
        '    await this.typedSvcApi.get("/status");\n'
        "  }\n"
        "}\n"
    )
    reqs = {s.name for s in _extract_polyglot_http_requests(idx, Path("client.ts"), src)}
    eps = _extract_polyglot_http_endpoints(idx, Path("client.ts"), src)

    assert eps == [], f"Client calls must not leak as server endpoints: {eps}"
    assert {
        "GET /api/fn/items",
        "POST /api/multi/orders",
        "GET /api/nextline/next",
        "GET /api/union/union",
        "POST /api/arrow/arrow",
        "GET /api/chained/users",
        "POST /api/multi-ky/events",
        "DELETE /api/override/sessions",
        "POST /api/svc/jobs",
        "GET /api/typed-svc/status",
    } <= reqs


def test_aspnet_minimal_api_fluent_auth_chain_with_generic_methods() -> None:
    """Minimal API fluent chains walk past generic calls like `.Produces<List<T>>()` / `.AddEndpointFilter<T>()`."""
    idx = _ast_indexer()
    cs_src = (
        "public static class Endpoints {\n"
        "    public static void Map(WebApplication app) {\n"
        '        app.MapGet("/orders", () => Results.Ok())\n'
        "            .Produces<List<OrderDto>>(200)\n"
        '            .Accepts<CreateOrderRequest>("application/json")\n'
        "            .AddEndpointFilter<AuditFilter>()\n"
        '            .RequireAuthorization("OrdersPolicy");\n'
        '        app.MapPost("/public", () => Results.Ok())\n'
        "            .Produces<Dictionary<string, List<ResultDto>>>(201)\n"
        "            .AllowAnonymous();\n"
        "    }\n"
        "}\n"
    )
    eps = extract_http_endpoints_with_metadata(idx, Path("Endpoints.cs"), cs_src)
    by_route = {(ep.method, ep.path): ep for ep in eps}
    assert by_route[("GET", "/orders")].auth_mode == "authorize"
    assert by_route[("GET", "/orders")].auth_policies == ("OrdersPolicy",)
    assert by_route[("POST", "/public")].auth_mode == "allow_anonymous"


def test_csharp_primary_constructor_controllers_inherit_route_and_authorize() -> None:
    """C# 12 primary-constructor controllers inherit base [Route] and [Authorize] metadata."""
    assert _extract_cs_base_names("AdminControllerBase(orders, logger), IMarker<string>, IComparable") == (
        "AdminControllerBase",
        "IMarker",
        "IComparable",
    )
    assert _extract_cs_base_names(
        'global::Acme.Api.AdminControllerBase<Order>(orders, Format("a,b")), IMarker<int> where T : class'
    ) == ("AdminControllerBase", "IMarker")
    assert _extract_cs_base_names("AnywhereControllerBase(svc)") == ("AnywhereControllerBase",)

    idx = _ast_indexer()
    base_src = (
        "[ApiController]\n"
        '[Route("api/admin/[controller]")]\n'
        '[Authorize(Policy = "AdminOnly", Roles = "SuperAdmin")]\n'
        "public abstract class AdminControllerBase(IOrderService orders, ILogger logger) : ControllerBase\n"
        "{\n"
        "}\n"
    )
    # Include a long primary constructor (> 320 chars) with attributes, generics, and default values.
    derived_src = (
        "public class OrdersController(\n"
        "    [FromServices] IOrderService orders,\n"
        "    [FromServices] ILogger<OrdersController> logger,\n"
        '    [FromKeyedServices("primary")] IAuditWriter auditWriter,\n'
        "    ITenantContextAccessor tenantContextAccessor,\n"
        "    IFeatureFlagProvider featureFlagProvider,\n"
        '    string regionPrefix = "us(east)"\n'
        ") : AdminControllerBase(orders, logger), IMarker<string>, IComparable\n"
        "{\n"
        '    [HttpGet("{id}")]\n'
        "    public IActionResult Get(int id) => Ok(id);\n"
        "}\n"
        "public class GenericBox<T>(T value) where T : class\n"
        "    where T : new()\n"
        "{\n"
        "}\n"
    )

    # Cross-file base resolution via collect_aspnet_core_controller_bases
    bases_table = collect_aspnet_core_controller_bases(
        [(Path("AdminControllerBase.cs"), base_src), (Path("OrdersController.cs"), derived_src)]
    )
    assert "where" not in bases_table
    assert bases_table["OrdersController"]["bases"] == ("AdminControllerBase", "IMarker", "IComparable")

    eps = extract_http_endpoints_with_metadata(
        idx,
        Path("OrdersController.cs"),
        derived_src,
        base_controllers=bases_table,
    )
    assert len(eps) == 1
    ep = eps[0]
    assert ep.method == "GET"
    assert ep.path == "/api/admin/orders/{*}"
    assert ep.parent_symbol == "OrdersController"
    assert ep.auth_mode == "authorize"
    assert ep.auth_policies == ("AdminOnly",)
    assert ep.auth_roles == ("SuperAdmin",)

    # Same-file primary constructor inheritance also works without external base_controllers
    same_file_eps = extract_http_endpoints_with_metadata(idx, Path("Combined.cs"), base_src + "\n" + derived_src)
    assert len(same_file_eps) == 1
    assert same_file_eps[0].path == "/api/admin/orders/{*}"
    assert same_file_eps[0].auth_mode == "authorize"
    assert same_file_eps[0].auth_policies == ("AdminOnly",)


def test_csharp_where_constraints_and_record_class_controllers() -> None:
    """C# where constraints never pollute bases, and record/record class controllers inherit route & auth."""
    assert _extract_cs_base_names("BaseBox<T>(svc) where T : class, AdminControllerBase") == ("BaseBox",)
    assert _extract_cs_base_names("where T : class, AdminControllerBase, IMarker") == ()

    idx = _ast_indexer()
    base_src = (
        "[ApiController]\n"
        '[Route("api/rec/[controller]")]\n'
        '[Authorize(Policy = "RecAdmin", Roles = "Ops")]\n'
        "public abstract record class RecBase(ISvc svc) : ControllerBase\n"
        "{\n"
        "}\n"
        "[ApiController]\n"
        '[Route("api/admin/[controller]")]\n'
        '[Authorize(Policy = "AdminOnly")]\n'
        "public abstract class AdminControllerBase : ControllerBase\n"
        "{\n"
        "}\n"
    )
    derived_src = (
        "public record class OrdersController(ISvc svc) : RecBase(svc)\n"
        "{\n"
        '    [HttpGet("{id}")]\n'
        "    public IActionResult Get(int id) => Ok(id);\n"
        "}\n"
        "public record InvoicesController(ISvc svc) : RecBase(svc)\n"
        "{\n"
        "    [HttpPost]\n"
        "    public IActionResult Create() => Ok();\n"
        "}\n"
        "public class OpenGenericController<T> : ControllerBase where T : class, AdminControllerBase\n"
        "{\n"
        '    [HttpGet("open")]\n'
        "    public IActionResult Open() => Ok();\n"
        "}\n"
        "public record struct IgnoredStruct : RecBase;\n"
    )

    bases_table = collect_aspnet_core_controller_bases(
        [(Path("Bases.cs"), base_src), (Path("Controllers.cs"), derived_src)]
    )
    assert bases_table["OrdersController"]["bases"] == ("RecBase",)
    assert bases_table["InvoicesController"]["bases"] == ("RecBase",)
    assert bases_table["OpenGenericController"]["bases"] == ("ControllerBase",)
    assert "IgnoredStruct" not in bases_table

    eps = {
        (ep.method, ep.path): ep
        for ep in extract_http_endpoints_with_metadata(
            idx, Path("Controllers.cs"), derived_src, base_controllers=bases_table
        )
    }
    orders_ep = eps[("GET", "/api/rec/orders/{*}")]
    assert orders_ep.auth_mode == "authorize"
    assert orders_ep.auth_policies == ("RecAdmin",)
    assert orders_ep.auth_roles == ("Ops",)

    inv_ep = eps[("POST", "/api/rec/invoices")]
    assert inv_ep.auth_mode == "authorize"
    assert inv_ep.auth_policies == ("RecAdmin",)

    open_ep = eps[("GET", "/open")]
    assert open_ep.auth_mode == "unannotated"
    assert open_ep.auth_policies == ()


def test_express_fastify_hono_generics_regex_handlers_and_long_chains() -> None:
    """Support TS generic route calls, JS regex literals with quotes/parens in handlers, and >12 fluent hops."""
    idx = _ast_indexer()

    # File with ONLY generic routes (exercises hint regex too)
    gen_src = (
        "fastify\n"
        '  .get<{ Params: { id: string } }>("/users/:id", async (req) => req.params.id)\n'
        '  .post<{ Body: { name: string } }, { ok: boolean }>("/users", async () => ({ ok: true }));\n'
    )
    gen_eps = _extract_polyglot_http_endpoints(idx, Path("routes.ts"), gen_src)
    assert {e.name for e in gen_eps} == {"GET /users/{*}", "POST /users"}

    # Regex literals containing quotes and parens inside route handler must not break forward or backward scanning
    regex_src = (
        "app\n"
        '  .get("/clean", (req, res) => {\n'
        '    const cleaned = req.body.replace(/"/g, "").replace(/\\(/g, "").replace(/)/g, "");\n'
        "    res.send(cleaned);\n"
        "  })\n"
        '  .post("/after-regex", (req, res) => res.json({ ok: true }));\n'
    )
    regex_eps = _extract_polyglot_http_endpoints(idx, Path("regex_routes.ts"), regex_src)
    assert {e.name for e in regex_eps} == {"GET /clean", "POST /after-regex"}

    # >12 fluent chained routes (18 routes)
    chain_lines = ["router"] + [f'  .get("/r{i}", handler)' for i in range(18)]
    chain_src = "\n".join(chain_lines) + ";\n"
    chain_eps = _extract_polyglot_http_endpoints(idx, Path("long_chain.ts"), chain_src)
    assert {e.name for e in chain_eps} == {f"GET /r{i}" for i in range(18)}


def test_nestjs_useguards_get_and_python_httpx_fastapi_auth() -> None:
    """Balanced parens for NestJS @UseGuards/@Get & Python httpx clients; kwargs & qualified/long FastAPI auth."""
    idx = _ast_indexer()

    nest_src = (
        'const DETAIL_ROUTE = "/detail/:id";\n'
        '@Controller("orders")\n'
        '@UseGuards(AuthGuard("jwt"), RolesGuard)\n'
        "export class OrderController {\n"
        '  @Get(":id(\\\\d+)")\n'
        "  byNumericId() {}\n"
        "  @Get(DETAIL_ROUTE)\n"
        "  detail() {}\n"
        "}\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(idx, Path("order.controller.ts"), nest_src)
    by_route = {(ep.method, ep.path): ep for ep in nest_eps}
    assert ("GET", "/orders/{*}") in by_route
    assert by_route[("GET", "/orders/{*}")].auth_mode == "authorize"
    assert by_route[("GET", "/orders/{*}")].auth_policies == ("AuthGuard", "RolesGuard")
    assert ("GET", "/orders/detail/{*}") in by_route
    assert by_route[("GET", "/orders/detail/{*}")].auth_policies == ("AuthGuard", "RolesGuard")

    py_client_src = (
        "import httpx\n"
        "import requests\n"
        "async def sync_orders(headers):\n"
        '    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0), base_url="https://api.example.com/v1") as client:\n'
        '        await client.get(url="/orders")\n'
        '        await client.request(url="/orders/42", method="DELETE")\n'
        '        await client.request("PATCH", url="/orders/42")\n'
        '    requests.post(headers=headers, url="/api/items")\n'
    )
    py_reqs = _extract_polyglot_http_requests(idx, Path("sync.py"), py_client_src)
    assert {r.name for r in py_reqs} == {
        "GET /v1/orders",
        "DELETE /v1/orders/42",
        "PATCH /v1/orders/42",
        "POST /api/items",
    }

    fastapi_src = (
        "import fastapi\n"
        "from fastapi import Depends\n"
        'router: fastapi.APIRouter = fastapi.APIRouter(prefix="/v1", dependencies=[Depends(verify_token)])\n'
        '@router.get("/items")\n'
        "async def list_items():\n"
        "    return []\n"
        "\n"
        "app = fastapi.FastAPI()\n"
        '@app.post("/reports")\n'
        "async def create_report(\n"
        "    p1: str,\n"
        "    p2: str,\n"
        "    p3: str,\n"
        "    p4: str,\n"
        "    p5: str,\n"
        "    p6: str,\n"
        "    p7: str,\n"
        "    p8: str,\n"
        "    p9: str,\n"
        "    p10: str,\n"
        "    current_user = Depends(get_current_user),\n"
        ") -> dict:\n"
        "    return {}\n"
    )
    fa_eps = extract_http_endpoints_with_metadata(idx, Path("api.py"), fastapi_src)
    fa_map = {(ep.method, ep.path): ep for ep in fa_eps}
    assert fa_map[("GET", "/v1/items")].auth_mode == "authorize"
    assert fa_map[("GET", "/v1/items")].auth_policies == ("verify_token",)
    assert fa_map[("POST", "/reports")].auth_mode == "authorize"
    assert fa_map[("POST", "/reports")].auth_policies == ("get_current_user",)


def test_fastapi_app_level_global_dependencies_auth() -> None:
    """Routes attached to FastAPI(dependencies=[...]) (and included routers) inherit app-level auth."""
    idx = _ast_indexer()
    py_src = (
        "import fastapi\n"
        "from fastapi import APIRouter, Depends, FastAPI, Security\n"
        "\n"
        "app = FastAPI(dependencies=[Depends(verify_api_key)])\n"
        'billing_app: FastAPI = fastapi.FastAPI(dependencies=[Security(require_auth, scopes=["billing:read"])])\n'
        "public_app = FastAPI()\n"
        "sub_router = APIRouter()\n"
        "\n"
        '@app.get("/orders")\n'
        "def list_orders():\n"
        "    return []\n"
        "\n"
        '@billing_app.post("/invoices")\n'
        "def create_invoice():\n"
        "    return {}\n"
        "\n"
        '@sub_router.get("/items")\n'
        "def list_items():\n"
        "    return []\n"
        "\n"
        "app.include_router(sub_router)\n"
        "\n"
        '@public_app.get("/health")\n'
        "def health():\n"
        '    return {"ok": True}\n'
    )
    eps = {(ep.method, ep.path): ep for ep in extract_http_endpoints_with_metadata(idx, Path("main.py"), py_src)}
    assert eps[("GET", "/orders")].auth_mode == "authorize"
    assert eps[("GET", "/orders")].auth_policies == ("verify_api_key",)

    assert eps[("POST", "/invoices")].auth_mode == "authorize"
    assert eps[("POST", "/invoices")].auth_policies == ("require_auth", "billing:read")

    assert eps[("GET", "/items")].auth_mode == "authorize"
    assert eps[("GET", "/items")].auth_policies == ("verify_api_key",)

    assert eps[("GET", "/health")].auth_mode == "unannotated"
    assert eps[("GET", "/health")].auth_policies == ()


def test_fastapi_bottom_up_transitive_include_router_auth_and_cycles() -> None:
    """Bottom-up include_router chains propagate auth transitively and cyclic graphs terminate cleanly."""
    idx = _ast_indexer()
    py_src = (
        "from fastapi import APIRouter, Depends, FastAPI\n"
        "\n"
        "app = FastAPI(dependencies=[Depends(verify_api_key)])\n"
        "v1 = APIRouter(dependencies=[Depends(require_v1)])\n"
        "orders = APIRouter()\n"
        "items = APIRouter()\n"
        "\n"
        '@orders.get("/orders")\n'
        "def list_orders():\n"
        "    return []\n"
        "\n"
        '@items.post("/items")\n'
        "def create_item():\n"
        "    return {}\n"
        "\n"
        "# Bottom-up mounting order: deepest child mounted before parent is mounted on app\n"
        "orders.include_router(items, dependencies=[Depends(require_items_scope)])\n"
        "v1.include_router(orders)\n"
        "app.include_router(v1)\n"
        "\n"
        "# Cyclic router graph must terminate without hanging\n"
        "cyc_a = APIRouter(dependencies=[Depends(cyc_guard)])\n"
        "cyc_b = APIRouter()\n"
        "cyc_a.include_router(cyc_b)\n"
        "cyc_b.include_router(cyc_a)\n"
        '@cyc_b.get("/cycle")\n'
        "def cycle_ep():\n"
        "    return {}\n"
    )
    eps = {(ep.method, ep.path): ep for ep in extract_http_endpoints_with_metadata(idx, Path("main.py"), py_src)}

    assert eps[("GET", "/orders")].auth_mode == "authorize"
    assert set(eps[("GET", "/orders")].auth_policies) == {"verify_api_key", "require_v1"}

    assert eps[("POST", "/items")].auth_mode == "authorize"
    assert set(eps[("POST", "/items")].auth_policies) == {"verify_api_key", "require_v1", "require_items_scope"}

    assert eps[("GET", "/cycle")].auth_mode == "authorize"
    assert eps[("GET", "/cycle")].auth_policies == ("cyc_guard",)


def test_nextjs_app_router_destructured_reexport_and_root_route() -> None:
    """Next.js App Router supports Auth.js destructured exports, export aliases, re-exports, and root app/route.ts."""
    idx = _ast_indexer()

    auth_destructured = "export const { GET, POST } = handlers;\n"
    eps1 = {s.name for s in idx.extract_http_endpoints("src/app/api/auth/[...nextauth]/route.ts", auth_destructured)}
    assert eps1 == {"GET /api/auth/{*}", "POST /api/auth/{*}"}

    alias_export = "export { handler as GET, handler as POST };\n"
    eps2 = {s.name for s in idx.extract_http_endpoints("app/api/auth/[...nextauth]/route.ts", alias_export)}
    assert eps2 == {"GET /api/auth/{*}", "POST /api/auth/{*}"}

    reexport = 'export { GET, POST } from "@/auth";\n'
    eps3 = {s.name for s in idx.extract_http_endpoints("src/app/api/webhooks/route.ts", reexport)}
    assert eps3 == {"GET /api/webhooks", "POST /api/webhooks"}

    root_src = "export async function GET() { return Response.json({ ok: true }); }\n"
    assert {s.name for s in idx.extract_http_endpoints("app/route.ts", root_src)} == {"GET /"}
    assert {s.name for s in idx.extract_http_endpoints("src/app/route.ts", root_src)} == {"GET /"}


def test_http_false_positives_bare_httpx_and_ts_request() -> None:
    """Eliminate TS non-router false positives, support bare httpx/requests clients, and handle client.request()."""
    idx = _ast_indexer()

    # 1. Non-router TS calls must NOT emit http_endpoint
    non_router_ts = (
        'const v = customCache.get("/api/users", defaultVal);\n'
        'registry.delete("/api/orders", true);\n'
        'kvStore.post("/api/items", { a: 1 });\n'
    )
    assert idx.extract_http_endpoints("src/cache.ts", non_router_ts) == []

    # Legitimate declared router, router-named receiver, and inline-handler calls MUST still emit
    router_ts = (
        "const svc = new Hono();\n"
        'svc.get("/orders", listOrders);\n'
        "const sub = express.Router();\n"
        'sub.post("/items", createItem);\n'
        'customThing.delete("/legacy/:id", (req, res) => res.end());\n'
    )
    assert {s.name for s in idx.extract_http_endpoints("src/routes.ts", router_ts)} == {
        "GET /orders",
        "POST /items",
        "DELETE /legacy/{*}",
    }

    # 2. Bare imported httpx.AsyncClient / Client / requests.Session and aliased imports
    py_bare_httpx = (
        "from httpx import AsyncClient, Client as HxClient\n"
        "from requests import Session\n"
        "import httpx as hx\n"
        "async def run():\n"
        '    async with AsyncClient(base_url="https://api.internal/v1") as client:\n'
        '        await client.get("/orders")\n'
        '    with HxClient(base_url="/v2") as c2:\n'
        '        c2.post("/items")\n'
        "    with Session() as s:\n"
        '        s.delete("https://api.internal/v1/sessions/1")\n'
        '    hx.get("https://api.internal/healthz")\n'
    )
    assert {s.name for s in idx.extract_http_requests("src/client.py", py_bare_httpx)} == {
        "GET /v1/orders",
        "POST /v2/items",
        "DELETE /v1/sessions/1",
        "GET /healthz",
    }

    # 3. TS HTTP client .request({ method, url }) and .request("DELETE", url) and direct client(cfg)
    ts_req_src = (
        'const api = axios.create({ baseURL: "/v1" });\n'
        "export async function submit() {\n"
        '  await api.request({ method: "POST", url: "/orders" });\n'
        '  await api({ method: "PUT", url: "/orders/42" });\n'
        '  await this.http.request("DELETE", "/orders/42");\n'
        "}\n"
    )
    assert {s.name for s in idx.extract_http_requests("src/api_client.ts", ts_req_src)} == {
        "POST /v1/orders",
        "PUT /v1/orders/42",
        "DELETE /orders/42",
    }


# =============================================================================
# 6. ReDoS, Deep-AST Recursion & Sync TOCTOU Crasher Guardrails
# =============================================================================


def test_markdown_dialect_redos_inputs_execute_in_linear_time() -> None:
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


def test_markdown_dialect_linear_helpers_preserve_exact_semantics() -> None:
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


def test_flatten_ast_plus_operands_handles_1500_chain_and_preserves_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """1,500 `+`-chained TS fetch(...) args flatten iteratively without RecursionError in exact left-to-right order."""
    ts_code = 'export function f() { return fetch("/api" ' + '+ "a" ' * 1500 + "); }\n"
    reqs = _ast_indexer().extract_http_requests(Path("src/a.ts"), ts_code)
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


def test_php_tokens_handles_1500_dot_chain_and_preserves_order(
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
    assert sig is not None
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
    name_sig = hook_syms["$name"].signature
    greet_sig = hook_syms["greet"].signature
    assert name_sig is not None and greet_sig is not None
    assert "return 'secret'" not in name_sig
    assert "=>" not in name_sig
    assert "get" in name_sig and "set" in name_sig
    assert "' a  b '" in greet_sig
    assert "echo" not in greet_sig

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


def test_blank_comments_handles_1200_nested_blocks(monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_index_sync_e2e_handles_deep_ts_php_and_nested_files(tmp_path: Path) -> None:
    """Full ArchitecturalIndex.sync() indexes 1,500-chain TS/PHP and 1,200-nested files without RecursionError."""
    root, eidos_dir = _create_minimal_eidos_repo(tmp_path)
    write_text(root / "src" / "chain.ts", 'export function f() { return fetch("/api" ' + '+ "a" ' * 1500 + "); }\n")
    write_text(root / "src" / "Big.php", '<?php\nclass Big {\n    public const X = "a"' + ' . "b"' * 1500 + ";\n}\n")
    write_text(root / "src" / "nested.ts", "{ " * 1200 + "// inner\nexport const deepOk = 1;\n" + "} " * 1200)
    write_text(root / "src" / "DeepInclude.php", "<?php\nrequire " + " . ".join(['"a"'] * 1200) + ";\n")

    idx = ArchitecturalIndex(repo_root=root, eidos_dir=eidos_dir)
    try:
        stats = idx.sync()
        assert stats.indexed_new >= 4
        with contextlib.closing(sqlite3.connect(idx.db_path)) as conn:
            indexed = {r[0] for r in conn.execute("SELECT rel_path FROM indexed_files;").fetchall()}
        assert {"src/chain.ts", "src/Big.php", "src/nested.ts", "src/DeepInclude.php"}.issubset(indexed)
    finally:
        idx.close()


def test_sync_phase4_and_phase6_skip_unreadable_and_toctou_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreadable (chmod 000) and TOCTOU-deleted files in sync Phase 4 & 6 are skipped cleanly without aborting sync."""
    root, eidos_dir = _create_minimal_eidos_repo(tmp_path)
    src = root / "src"
    tests_dir = root / "tests"
    write_text(src / "good.ts", "export const goodVal = 1;\n")
    write_text(tests_dir / "test_good.py", "def test_good() -> None:\n    assert True\n")

    # Baseline sync
    idx = ArchitecturalIndex(repo_root=root, eidos_dir=eidos_dir)
    try:
        idx.sync()

        # 1. Real chmod 000 unreadable source (Phase 4) and test (Phase 6) files (when non-root enforces perms)
        bad_src = write_text(src / "unreadable.ts", "export const hidden = 1;\n")
        bad_test = write_text(tests_dir / "test_unreadable.py", "def test_hidden() -> None:\n    pass\n")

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
        write_text(src / "vanished_src.ts", "export const v = 1;\n")
        write_text(src / "sibling.ts", "export const ok = 2;\n")
        write_text(tests_dir / "test_vanished_stat.py", "def test_v1() -> None:\n    pass\n")
        write_text(tests_dir / "test_vanished_read.py", "def test_v2() -> None:\n    pass\n")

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
