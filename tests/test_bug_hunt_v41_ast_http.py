"""Regression tests for v0.41 functional bug hunt: Polyglot AST, Diff, Test Spans & HTTP (Bugs 2.1, 2.8, 6.1-6.20)."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.ast.indexer import AstGrepIndexer, extract_test_file_cache_payload
from eidos.core.index.ast.preprocess import (
    _extract_header_signature,
    _strip_commented_out_code_blocks,
    _strip_leading_decorators_from_signature,
    blank_comments_outside_strings,
)
from eidos.core.index.ast.references import extract_polyglot_references
from eidos.core.index.ast.test_spans import iter_test_function_spans, scan_and_strip_ts_calls
from eidos.core.index.ast_diff import (
    _extract_overload_param_suffix,
    diff_public_symbols,
    has_structural_changes,
)
from eidos.core.index.http.ast_http import extract_http_endpoints_with_metadata
from eidos.core.index.http.expr import (
    _eval_url_expr,
    _unquote_str_token,
    normalize_http_route_path,
)


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


# ---------------------------------------------------------------------------
# Bugs 2.1 & 2.8: TS/JS test scanning & test_binding_cache payload filtering
# ---------------------------------------------------------------------------


def test_bug_2_1_and_2_8_ts_playwright_skip_each_regex_and_variable_titles() -> None:
    """Bugs 2.1 & 2.8: Filter Playwright test.describe.skip, nested .each(), regex /`/, and keep variable-titled tests."""
    inv_skip = _inv("SKIPPED-001")
    inv_suite = _inv("SUITE-ONLY-001")
    inv_pw_skip = _inv("PW-SKIP-001")
    inv_pw_fixme = _inv("PW-FIXME-002")
    inv_pw_todo = _inv("PW-TODO-003")
    inv_pw_suite = _inv("PW-SUITE-004")
    inv_pw_real = _inv("PW-REAL-005")
    inv_each_skip = _inv("EACH-SKIP-006")
    inv_md_skip = _inv("MD-SKIP-007")
    inv_var = _inv("VAR-ACTIVE-008")
    inv_seq = _inv("SEQ-ACTIVE-009")
    inv_fails = _inv("FAILS-ACTIVE-010")

    idx = AstGrepIndexer()

    # Bug 2.1: test.skip and bare describe(...) tokens MUST NOT leak into file_tokens_list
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


# ---------------------------------------------------------------------------
# Bug 6.1: JSX closing tags & postfix ++/-- division vs JS/TS regex literals
# ---------------------------------------------------------------------------


def test_bug_6_1_jsx_closing_tag_and_postfix_inc_dec_do_not_trigger_regex_mode() -> None:
    """Bug 6.1: `</div>` and `x++ / 2` must not match as regex literals and leak trailing comments."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 6.2: Unexported JS/TS object-literal shorthand methods
# ---------------------------------------------------------------------------


def test_bug_6_2_unexported_js_ts_object_literal_shorthand_methods_visibility() -> None:
    """Bug 6.2: Local object-literal shorthand methods must not be public/boundary exports; exported ones remain public."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6.3: Nested JS/TS template literals containing // or /*
# ---------------------------------------------------------------------------


def test_bug_6_3_nested_js_ts_template_literals_preserve_urls_and_blank_comments() -> None:
    """Bug 6.3: Nested template literals with `//` or `/*` must not corrupt string state or drop fetch requests."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6.4: Multiline TS inline object return types & C++/C#/Kotlin/Swift inheritance
# ---------------------------------------------------------------------------


def test_bug_6_4_multiline_ts_return_object_and_polyglot_class_inheritance_headers() -> None:
    """Bug 6.4: Multiline TS object return types and C++/C#/Kotlin/Swift inheritance lists must appear in signatures."""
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


# ---------------------------------------------------------------------------
# Bug 6.5: Expression-bodied TS/JS arrow functions & Kotlin single-expression functions
# ---------------------------------------------------------------------------


def test_bug_6_5_expression_bodied_ts_arrow_and_kotlin_single_expr_ignore_body_edits() -> None:
    """Bug 6.5: Body-only edits in TS/JS arrow functions and Kotlin single-expression functions are non-structural."""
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


# ---------------------------------------------------------------------------
# Bug 6.6: Overload diff key stability & => inside generic constraints
# ---------------------------------------------------------------------------


def test_bug_6_6_overload_diff_stability_and_generic_arrow_constraint() -> None:
    """Bug 6.6: Adding/removing first-sorting overload causes no false changes; `=>` inside `<...>` does not truncate."""
    # _extract_overload_param_suffix ignores `=>` inside generic type constraints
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


# ---------------------------------------------------------------------------
# Bug 6.7: TS/JS qualified class inheritance (`extends ns.BaseClass`)
# ---------------------------------------------------------------------------


def test_bug_6_7_ts_js_qualified_extends_emits_base_class_reference() -> None:
    """Bug 6.7: `extends ns.BaseClass` and `extends a.b.BaseClass` must emit inheritance ref to `BaseClass`."""
    ts_code = "export class Child extends ns.BaseClass implements pkg.IService {}\n"
    ts_refs = extract_polyglot_references(Path("child.ts"), ts_code)
    inherits = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in ts_refs if r.ref_kind == "inheritance"}
    assert inherits == {("Child", "BaseClass", "inheritance"), ("Child", "IService", "inheritance")}

    js_code = "class Sub extends a.b.BaseWidget {}\n"
    js_refs = extract_polyglot_references(Path("sub.js"), js_code)
    js_inherits = {(r.caller_symbol, r.referenced_symbol, r.ref_kind) for r in js_refs if r.ref_kind == "inheritance"}
    assert js_inherits == {("Sub", "BaseWidget", "inheritance")}


# ---------------------------------------------------------------------------
# Bug 6.8: PHP PHPDoc followed by // or # comment
# ---------------------------------------------------------------------------


def test_bug_6_8_php_phpdoc_preserved_with_intervening_line_comment() -> None:
    """Bug 6.8: `/** @test */` followed by `//` or `#` comment must still detect PHPUnit test and docstring."""
    idx = AstGrepIndexer()
    inv_auth = _inv("AUTH-PHP-001")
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


# ---------------------------------------------------------------------------
# Bug 6.9 & 6.10: Rust comments between #[test] and fn; C# comma-combined test attrs
# ---------------------------------------------------------------------------


def test_bug_6_9_and_6_10_rust_intervening_comments_and_csharp_comma_test_attrs() -> None:
    """Bugs 6.9 & 6.10: Rust comments between `#[test]` and `fn`, and C# `[Trait(...), Fact]` must be captured."""
    idx = AstGrepIndexer()
    inv_rs1 = _inv("RUST-CMT-001")
    inv_rs2 = _inv("RUST-DOC-002")
    inv_cs = _inv("CS-COMMA-003")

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


# ---------------------------------------------------------------------------
# Bug 6.11, 6.12, 6.13: HTTP route normalization, URL concat/unquote & helpers
# ---------------------------------------------------------------------------


def test_bug_6_11_6_12_6_13_http_route_normalization_url_expr_and_helpers() -> None:
    """Bugs 6.11, 6.12, 6.13: Optional `{id?}`/`:id?` params, concat templates/f-strings, `||`/ternary, and URL helpers."""
    # Bug 6.11: optional route parameters vs real query strings
    assert normalize_http_route_path("/users/{id?}") == "/users/{*}"
    assert normalize_http_route_path("/users/{id?}/orders") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/{id:int?}/orders?page=2") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/:id?/orders") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/:id?/orders?page=2") == "/users/{*}/orders"
    assert normalize_http_route_path("/users/123?page=2#top") == "/users/123"
    assert normalize_http_route_path("/users/:id?expand=items") == "/users/{*}"

    # Bug 6.12: _unquote_str_token rejects compound expressions; _eval_url_expr splits template/f-string `+`
    assert _unquote_str_token('"/api/a" || "/api/b"') == (None, False)
    assert _unquote_str_token('"/api/a" if flag else "/api/b"') == (None, False)
    assert _unquote_str_token("`${API_BASE}` + `/users/${id}`") == (None, False)

    assert _eval_url_expr("`${API_BASE}` + `/users/${id}`", {"API_BASE": "/api/v1"}, {}) == "/api/v1/users/{*}"
    assert _eval_url_expr('f"{API_BASE}" + f"/users/{uid}"', {"API_BASE": "/api/v1"}, {}) == "/api/v1/users/{*}"
    assert _eval_url_expr('"/api/a" || "/api/b"', {}, {}) == ""
    assert _eval_url_expr('"/api/a" if flag else "/api/b"', {}, {}) == ""

    # Bug 6.13: URL helpers with relative string literal args or runtime variables
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6.14: Go HTTP endpoint false positives vs real routers
# ---------------------------------------------------------------------------


def test_bug_6_14_go_http_endpoints_reject_non_router_calls_and_keep_valid_routes() -> None:
    """Bug 6.14: Reject `r.Header.Get`, `cache.Get`, `http.Get`/`http.Post` while preserving Gin/Echo/Chi/Fiber routes."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6.15: C# preprocessor directives & `=` inside positional route templates
# ---------------------------------------------------------------------------


def test_bug_6_15_csharp_preprocessor_and_equals_in_positional_route_templates() -> None:
    """Bug 6.15: C# `#nullable`/`#region` before attributes and `=` in ASP.NET & Spring positional templates."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6.16: Nested block comments (Rust/Kotlin/Swift), Kotlin raw strings, C++14 digit separators
# ---------------------------------------------------------------------------


def test_bug_6_16_nested_block_comments_kotlin_raw_strings_and_cpp_digit_separators() -> None:
    """Bug 6.16: Nested block comments in Rust/Kotlin/Swift, Kotlin raw `\"\"\"...\\\"\"\"`, and C++14 `1'000`."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 6.17: Rust raw-string attributes & Kotlin use-site target annotations
# ---------------------------------------------------------------------------


def test_bug_6_17_rust_raw_string_attrs_and_kotlin_use_site_annotations() -> None:
    """Bug 6.17: Rust `#[doc = r\"C:\\\"] pub fn` is public; Kotlin `@get:JvmName(\"secret\") private fun` is private."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 6.18: TS/JS dynamic import with comment, import = require, Ruby params.require
# ---------------------------------------------------------------------------


def test_bug_6_18_ts_js_and_ruby_import_extraction_edge_cases() -> None:
    """Bug 6.18: TS dynamic import with comment, `import x = require(...)`, and Ruby `params.require` rejection."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 6.19: TS arrow caller, C++ out-of-line caller, Ruby scope_resolution superclass
# ---------------------------------------------------------------------------


def test_bug_6_19_caller_attribution_and_ruby_qualified_superclass() -> None:
    """Bug 6.19: TS arrow callers, C++ `Child::run()` callers, and Ruby `Users::BaseUser` inheritance."""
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


# ---------------------------------------------------------------------------
# Bug 6.20: Pest PHP skip(false, message: ...), NestJS object Controller, Express chains, Spring multi-method
# ---------------------------------------------------------------------------


def test_bug_6_20_pest_conditional_skip_nestjs_object_express_chains_and_spring_multi_method() -> None:
    """Bug 6.20: Pest positional+named skip, NestJS `{ path }`, multiline/chained Express/`this.router`, Spring multi-method."""
    idx = AstGrepIndexer()
    inv_keep = _inv("PEST-KEEP-001")
    inv_cond = _inv("PEST-COND-002")
    inv_drop1 = _inv("PEST-DROP-003")
    inv_drop2 = _inv("PEST-DROP-004")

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


# ---------------------------------------------------------------------------
# Adversarial Review B (#3-#8, #10-#11): Polyglot AST, Test Spans & HTTP edge cases
# ---------------------------------------------------------------------------


def test_review_b_ts_generic_each_comment_rewind_and_csharp_method_skip() -> None:
    """Review #3, #4, #5: TS `it.each<T>(...)`, trailing `// ... */` comment rewind guard, C# `[method: Ignore/Fact(Skip=...)]`."""
    idx = AstGrepIndexer()
    inv_each_ok = _inv("EACH-GEN-001")
    inv_each_skip = _inv("EACH-GEN-002")
    inv_active_prev = _inv("PREV-ACTIVE-003")
    inv_skip_next = _inv("NEXT-SKIP-004")
    inv_cs_active = _inv("CS-ACTIVE-005")
    inv_cs_ign = _inv("CS-IGN-006")
    inv_cs_fact_skip = _inv("CS-FSKIP-007")
    inv_cs_theory_skip = _inv("CS-TSKIP-008")

    # #3: Generic type parameter on `.each<CaseRow>([...])(...)` for both active & skipped tests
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

    # #4: Active code line with trailing `// ... */` must NOT be rewound/erased when following `it.skip(...)` is stripped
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

    # #5: C# `[method: Ignore("...")]` and `[method: Fact(Skip = "...")]` / `[method: Theory(Skip = "...")]`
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


def test_review_b_http_template_query_nestjs_templates_and_cpp_nested_template_caller() -> None:
    """Review #6, #7, #8: `{*}/` query guard, NestJS template-literal routes, C++ nested template out-of-line callers."""
    idx = AstGrepIndexer()

    # #6: Dynamic prefix `{*}/` with only query string after dynamic tail must return "" (not "/{*}")
    assert _eval_url_expr("`${base}/${id}?page=1`", {}, {}) == ""
    assert _eval_url_expr("`${base}/?page=1#top`", {}, {}) == ""
    assert _eval_url_expr("`${base}/users?page=1`", {}, {}) == "/users"

    # #7: NestJS `@Controller(\`${API}/orders\`)` and `@Get(\`${SUB}/:id\`)` expand template strings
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

    # #8: C++ nested template out-of-line caller `Container<std::vector<T>>::run()` -> `Container.run`
    cpp_tpl = "template <typename T>\nvoid Container<std::vector<T>>::run() {\n    processItem();\n}\n"
    cpp_refs = extract_polyglot_references(Path("container.cpp"), cpp_tpl)
    assert any(r.referenced_symbol == "processItem" and r.caller_symbol == "Container.run" for r in cpp_refs)


def test_review_b_kotlin_raw_strings_and_ts_function_return_object_type_signature() -> None:
    """Review #10 & #11: Kotlin sibling raw strings ending in `\\` and TS `(): () => { ... } {` signature headers."""
    # #10: Sibling Kotlin raw strings where first ends with `\` before `"""`
    kt_semi = 'val a = """C:\\dir\\"""; val b = """\n// inside b\n"""\n// outside comment\n'
    kt_semi_out = blank_comments_outside_strings(kt_semi, ".kt")
    assert "// inside b" in kt_semi_out
    assert "outside comment" not in kt_semi_out

    kt_pair = 'val p = Pair("""C:\\dir\\""", """\n// inside pair\n""")\n// outside pair\n'
    kt_pair_out = blank_comments_outside_strings(kt_pair, ".kt")
    assert "// inside pair" in kt_pair_out
    assert "outside pair" not in kt_pair_out

    # #11: TS function returning a function whose return type is an inline object type vs plain/curried arrow functions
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


def test_review_b_additional_lexer_and_signature_edge_cases() -> None:
    """Cover nested JS templates/generics in TS test spans, overload type-param strings, TS inline object strings, and Go/NestJS/Express edges."""
    idx = AstGrepIndexer()
    inv_deno = _inv("DENO-ACTIVE-001")
    inv_fdesc = _inv("FDESC-SKIP-002")
    inv_ctx = _inv("CTX-SKIP-003")
    inv_each_tpl = _inv("EACH-TPL-004")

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
