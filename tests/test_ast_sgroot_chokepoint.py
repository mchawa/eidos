"""Guardrail and regression tests for DLT-2026-226 (INV-AST-SGROOT-CHOKEPOINT-GUARDRAIL)."""

from __future__ import annotations

import ast
from pathlib import Path

from eidos.core.index.ast import lexers as lexers_mod
from eidos.core.index.ast import preprocess as preprocess_mod
from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.lexers import (
    is_comment_node,
    is_rust_cfg_test_attr,
    non_comment_named_children,
    parse_sg_root,
)
from eidos.core.index.ast.test_spans import extract_test_file_cache_payload
from eidos.core.index.ast_diff import classify_design_changes, has_structural_changes
from eidos.core.index.http.expr import HttpEndpointMeta
from eidos.core.index.http.frameworks import _enrich_fastapi_endpoint_auth

REPO_ROOT = Path(__file__).resolve().parent.parent


def _find_direct_sgroot_calls(py_file: Path) -> list[tuple[int, str]]:
    """Return ``(line, enclosing_func_name)`` for every AST ``Call`` node invoking ``SgRoot(...)``."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    hits: list[tuple[int, str]] = []

    def _walk(node: ast.AST, func_name: str) -> None:
        next_fn = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else func_name
        if isinstance(node, ast.Call):
            fn = node.func
            if (isinstance(fn, ast.Name) and fn.id == "SgRoot") or (
                isinstance(fn, ast.Attribute) and fn.attr == "SgRoot"
            ):
                hits.append((node.lineno, next_fn))
        for child in ast.iter_child_nodes(node):
            _walk(child, next_fn)

    _walk(tree, "<module>")
    return hits


def _find_raw_is_named_child_comprehensions(py_file: Path) -> list[int]:
    """Return line numbers of list comprehensions filtering ``c.is_named()`` without comment exclusion."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"))
    hits: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ListComp):
            continue
        for gen in node.generators:
            for if_clause in gen.ifs:
                if (
                    isinstance(if_clause, ast.Call)
                    and isinstance(if_clause.func, ast.Attribute)
                    and if_clause.func.attr == "is_named"
                ):
                    hits.append(node.lineno)
    return hits


def test_inv_ast_sgroot_chokepoint_guardrail() -> None:
    """Verify INV-AST-SGROOT-CHOKEPOINT-GUARDRAIL: single SgRoot chokepoint, comment-safe HTTP child scans, and all 13 AST/HTTP/diff regressions."""
    # 1. Static Python AST guardrail: single SgRoot(...) call site across ALL of src/eidos/ (inside parse_sg_root)
    src_dir = REPO_ROOT / "src/eidos"
    all_sgroot_calls: list[tuple[str, int, str]] = []
    for py_file in sorted(src_dir.rglob("*.py")):
        rel = py_file.relative_to(REPO_ROOT).as_posix()
        for lineno, fn_name in _find_direct_sgroot_calls(py_file):
            all_sgroot_calls.append((rel, lineno, fn_name))
    assert len(all_sgroot_calls) == 1, f"Expected exactly 1 SgRoot() call site in src/eidos/, got: {all_sgroot_calls}"
    assert all_sgroot_calls[0][0] == "src/eidos/core/index/ast/lexers.py"
    assert all_sgroot_calls[0][2] == "parse_sg_root"

    # Static AST guardrail: zero raw [c for c in ... if c.is_named()] comprehensions in core/index/http/
    http_dir = src_dir / "core/index/http"
    for py_file in sorted(http_dir.rglob("*.py")):
        raw_hits = _find_raw_is_named_child_comprehensions(py_file)
        assert not raw_hits, f"Comment-unsafe is_named() list comprehension in {py_file.name} at lines {raw_hits}"

    # Facade identity parity on ast/preprocess.py
    assert preprocess_mod.parse_sg_root is lexers_mod.parse_sg_root
    assert preprocess_mod.is_comment_node is lexers_mod.is_comment_node
    assert preprocess_mod.non_comment_named_children is lexers_mod.non_comment_named_children
    assert preprocess_mod.is_rust_cfg_test_attr is lexers_mod.is_rust_cfg_test_attr

    # Direct unit checks on is_comment_node / non_comment_named_children / is_rust_cfg_test_attr
    py_root = parse_sg_root("foo(\n  # cmt\n  1,\n  2,\n)\n", "python").root()
    args_node = py_root.find(kind="argument_list")
    assert args_node is not None
    assert any(is_comment_node(c) for c in args_node.children())
    assert [c.text() for c in non_comment_named_children(args_node)] == ["1", "2"]
    assert is_rust_cfg_test_attr("#[cfg(test)]") is True
    assert is_rust_cfg_test_attr("#[cfg(all(any(unix, windows), test))]") is True
    assert is_rust_cfg_test_attr("#[cfg(any(test, all(unix, test)))]") is True
    assert is_rust_cfg_test_attr("#[cfg(any(unix, test))]") is False
    assert is_rust_cfg_test_attr("#[cfg(not(test))]") is False
    assert is_rust_cfg_test_attr('#[cfg(feature = "test")]') is False

    idx = AstGrepIndexer()

    # 2. Bug 6.1: C# 11 empty raw string """""" across symbols, refs, imports, namespaces, diff, test_spans
    cs_src = (
        "using System.Collections.Generic;\n"
        "namespace Billing.Core;\n"
        "public class InvoiceService {\n"
        '    public string Empty() => """""";\n'
        "    public decimal ComputeTotal(int qty) => HelperCall(qty);\n"
        "}\n"
    )
    cs_syms = idx.extract_symbols(Path("InvoiceService.cs"), cs_src)
    assert {"InvoiceService", "Empty", "ComputeTotal"} <= {s.name for s in cs_syms}
    assert "System.Collections.Generic" in idx.extract_imports(Path("InvoiceService.cs"), cs_src)
    assert idx.extract_declared_namespaces(Path("InvoiceService.cs"), cs_src) == ["Billing.Core"]
    cs_refs = idx.extract_references(Path("InvoiceService.cs"), cs_src)
    assert any(r.referenced_symbol == "HelperCall" for r in cs_refs)
    cs_changed, _ = has_structural_changes(
        cs_src,
        cs_src.replace("int qty", "long qty"),
        "InvoiceService.cs",
    )
    assert cs_changed is True
    inv_pfx = "INV"
    raw_tok = f"{inv_pfx}-RAW-001"
    cs_test = (
        "using Xunit;\n"
        "public class RawStringTests {\n"
        '    private string Blank() => """""";\n'
        "    [Fact]\n"
        f"    public void TestInvRaw() {{ /* {raw_tok} */ }}\n"
        "}\n"
    )
    cs_fns, cs_toks, _, _ = extract_test_file_cache_payload("RawStringTests.cs", cs_test, idx)
    assert raw_tok in cs_toks and any("TestInvRaw" in k for k in cs_fns)

    # 3. Bug 6.2: Tree-sitter named comment nodes in HTTP endpoints, client requests, and FastAPI auth
    py_http = (
        "from fastapi import FastAPI, Depends\n"
        "app = FastAPI()\n"
        "@app.get(\n"
        "    # route path comment\n"
        '    "/api/users"\n'
        ")\n"
        "def list_users(\n"
        "    user=Depends(\n"
        "        # auth dependency comment\n"
        "        get_current_user\n"
        "    )\n"
        "):\n"
        "    return []\n"
    )
    py_eps = idx.extract_http_endpoints(Path("routes.py"), py_http)
    assert [e.name for e in py_eps] == ["GET /api/users"]
    enriched = _enrich_fastapi_endpoint_auth(
        py_http,
        [
            HttpEndpointMeta(
                method="GET", path="/api/users", raw_signature='@app.get("/api/users")', line_start=3, line_end=13
            )
        ],
    )
    assert enriched[0].auth_policies == ("get_current_user",)
    assert all("#" not in p for p in enriched[0].auth_policies)

    ts_http = (
        "app.get(\n"
        "  // route comment\n"
        '  "/api/users",\n'
        "  handler\n"
        ");\n"
        'fetch("/api/users", /* opts */ { method: "DELETE" });\n'
    )
    ts_eps = idx.extract_http_endpoints(Path("routes.ts"), ts_http)
    assert [e.name for e in ts_eps] == ["GET /api/users"]
    ts_reqs = idx.extract_http_requests(Path("client.ts"), ts_http)
    assert [r.name for r in ts_reqs] == ["DELETE /api/users"]

    # 4. Bug 6.3: CSS unquoted url(https://...) and .css // handling in classify_design_changes
    css_old = ":root { --bg: url(https://cdn.example.com/a.png); --accent: #111; }\n"
    css_new = ":root { --bg: url(https://cdn.example.com/a.png); --accent: #fff; }\n"
    cat, _ = classify_design_changes(css_old, css_new, "theme.css")
    assert cat == "token"
    scss_cat, _ = classify_design_changes(css_old, css_new, "theme.scss")
    assert scss_cat == "token"
    ff_old = "@font-face { font-family: Inter; src: url(https://cdn.example.com/v1.woff2); }\n"
    ff_new = "@font-face { font-family: Inter; src: url(https://cdn.example.com/v2.woff2); }\n"
    ff_cat, _ = classify_design_changes(ff_old, ff_new, "fonts.css")
    assert ff_cat == "token"
    q_old = ':root { --bg: url("https://cdn.example.com/a\\"b).png"); --accent: #111; }\n'
    q_new = ':root { --bg: url("https://cdn.example.com/a\\"b).png"); --accent: #222; }\n'
    q_cat, _ = classify_design_changes(q_old, q_new, "quoted.css")
    assert q_cat == "token"

    # 5. Bug 6.4: Skipped non-TS test preceding-comment INV-* rewinding
    auth_tok = f"{inv_pfx}-AUTH-001"
    py_skipped = f'# {auth_tok}\n@pytest.mark.skip(reason="wip")\ndef test_auth():\n    assert True\n'
    sk_fns, sk_toks, _, _ = extract_test_file_cache_payload("test_auth.py", py_skipped, idx)
    assert sk_fns == {}
    assert sk_toks == []
    java_tok = f"{inv_pfx}-AUTH-002"
    java_skipped = (
        "public class AuthTest {\n"
        f"    /*\n     * {java_tok}\n     */\n"
        "    @Disabled\n"
        "    @Test\n"
        "    void testDisabled() {}\n"
        "}\n"
    )
    j_fns, j_toks, _, _ = extract_test_file_cache_payload("AuthTest.java", java_skipped, idx)
    assert j_fns == {}
    assert j_toks == []

    # 6. Bug 6.5: Java Spring @RequestMapping / @*Mapping intra-file consts & concat
    java_spring = (
        "public class OrderController {\n"
        '    private static final String BASE_PATH = "/api/v1";\n'
        '    private static final String ITEM_PATH = "/orders/{id}";\n'
        "    @RequestMapping(BASE_PATH)\n"
        "    class Nested {\n"
        "        @GetMapping(ITEM_PATH)\n"
        "        public String getOrder() { return null; }\n"
        '        @PostMapping(BASE_PATH + "/bulk")\n'
        "        public String bulk() { return null; }\n"
        "    }\n"
        "}\n"
    )
    java_eps = idx.extract_http_endpoints(Path("OrderController.java"), java_spring)
    assert "GET /api/v1/orders/{*}" in {e.name for e in java_eps}
    assert "POST /api/v1/api/v1/bulk" in {e.name for e in java_eps} or "POST /api/v1/bulk" in {e.name for e in java_eps}

    # 7. Bug 6.6: FastAPI nested include_router + const prefix & Hono .basePath() + app.route()
    fastapi_nested = (
        "from fastapi import FastAPI, APIRouter\n"
        'API_PREFIX = "/api/v1"\n'
        "app = FastAPI()\n"
        "v1 = APIRouter(prefix=API_PREFIX)\n"
        'users = APIRouter(prefix="/users")\n'
        '@users.get("/{user_id}")\n'
        "def get_user(user_id: str):\n"
        "    return {}\n"
        "v1.include_router(users)\n"
        "app.include_router(v1)\n"
    )
    fa_eps = idx.extract_http_endpoints(Path("app.py"), fastapi_nested)
    assert [e.name for e in fa_eps] == ["GET /api/v1/users/{*}"]

    hono_nested = (
        "const app = new Hono();\n"
        'const sub = new Hono().basePath("/users");\n'
        'sub.get("/:id", (c) => c.json({}));\n'
        'app.route("/api/v1", sub);\n'
    )
    hono_eps = idx.extract_http_endpoints(Path("hono.ts"), hono_nested)
    assert [e.name for e in hono_eps] == ["GET /api/v1/users/{*}"]

    # 8. Bug 6.7: TS/JS suite(...) and context(...) wrappers stripped from file_tokens
    suite_tok = f"{inv_pfx}-SUITE-001"
    ts_suite = f'suite("{suite_tok}", () => {{ test("works", () => {{ expect(1).toBe(1); }}); }});\n'
    _, suite_toks, _, _ = extract_test_file_cache_payload("suite.test.ts", ts_suite, idx)
    assert suite_toks == []
    ctx_tok = f"{inv_pfx}-CTX-001"
    ts_ctx = f'context("{ctx_tok}", () => {{ it("works", () => {{ expect(1).toBe(1); }}); }});\n'
    _, ctx_toks, _, _ = extract_test_file_cache_payload("ctx.test.ts", ts_ctx, idx)
    assert ctx_toks == []

    # 9. Bug 6.8: Byte-offset class_ranges for same-line class closing brace + standalone function
    ts_same_line = "export class A {\n  x = 1;\n} export function b() {}\n"
    ts_syms = idx.extract_symbols(Path("same.ts"), ts_same_line)
    b_sym = next(s for s in ts_syms if s.name == "b")
    assert b_sym.kind == "function"
    assert b_sym.parent_symbol is None
    ts_diff, _ = has_structural_changes(
        ts_same_line,
        "export class A {\n  x = 1;\n}\nexport function b() {}\n",
        "same.ts",
    )
    assert ts_diff is False

    # 10. Bug 6.9: Nested public types inside non-public outer types (C#, Java, Kotlin, Swift)
    cs_nested = "internal class Outer {\n    public class Inner {\n        public void Run() {}\n    }\n}\n"
    cs_n_syms = {s.name: s.is_public for s in idx.extract_symbols(Path("Nested.cs"), cs_nested)}
    assert cs_n_syms == {"Outer": False, "Inner": False, "Run": False}

    java_nested = (
        "public class Holder {\n"
        "    private static class Outer {\n"
        "        public static class Inner {\n"
        "            public void run() {}\n"
        "        }\n"
        "    }\n"
        "}\n"
    )
    java_n_syms = {s.name: s.is_public for s in idx.extract_symbols(Path("Nested.java"), java_nested)}
    assert java_n_syms["Holder"] is True
    assert java_n_syms["Outer"] is False and java_n_syms["Inner"] is False and java_n_syms["run"] is False

    kt_nested = "internal class Outer {\n    public class Inner {\n        fun run() {}\n    }\n}\n"
    kt_n_syms = {s.name: s.is_public for s in idx.extract_symbols(Path("Nested.kt"), kt_nested)}
    assert kt_n_syms["Outer"] is False and kt_n_syms["Inner"] is False and kt_n_syms["run"] is False

    sw_nested = "private class Outer {\n    public class Inner {\n        public func run() {}\n    }\n}\n"
    sw_n_syms = {s.name: s.is_public for s in idx.extract_symbols(Path("Nested.swift"), sw_nested)}
    assert sw_n_syms["Outer"] is False and sw_n_syms["Inner"] is False and sw_n_syms["run"] is False

    # 11. Bug 6.10: Go generic slice receiver Store[[]byte]
    go_src = "package store\ntype Store[T any] struct{}\nfunc (s *Store[[]byte]) Get(k string) []byte { return helperFn(k) }\n"
    go_syms = idx.extract_symbols(Path("store.go"), go_src)
    get_sym = next(s for s in go_syms if s.name == "Get")
    assert get_sym.kind == "method" and get_sym.parent_symbol == "Store"
    go_refs = idx.extract_references(Path("store.go"), go_src)
    assert any(r.caller_symbol == "Store.Get" and r.referenced_symbol == "helperFn" for r in go_refs)

    # 12. Bug 6.11: Rust nested #[cfg(all(any(unix, windows), test))]
    rs_src = "#[cfg(all(any(unix, windows), test))]\npub fn test_only_helper() {}\npub fn prod_fn() {}\n"
    rs_syms = {s.name: s.is_public for s in idx.extract_symbols(Path("lib.rs"), rs_src)}
    assert rs_syms["test_only_helper"] is False
    assert rs_syms["prod_fn"] is True

    # 13. Bug 6.12: Vue/Svelte HTML-commented <!-- <script>...</script> -->
    vue_src = (
        '<!-- <script lang="ts">\n'
        'import ghost from "./ghost";\n'
        "export function ghostFn() {}\n"
        "</script> -->\n"
        '<script lang="ts">\n'
        'import real from "./real";\n'
        "export function realFn() {}\n"
        "</script>\n"
    )
    vue_syms = [s.name for s in idx.extract_symbols(Path("Comp.vue"), vue_src)]
    assert vue_syms == ["realFn"]
    assert idx.extract_imports(Path("Comp.vue"), vue_src) == ["./real"]

    # 14. Bug 6.13: TS/JS export vs export default signature diff
    changed_cls, _ = has_structural_changes("export class Svc {}", "export default class Svc {}", "svc.ts")
    assert changed_cls is True
    changed_fn, _ = has_structural_changes("export function run() {}", "export default function run() {}", "svc.ts")
    assert changed_fn is True


def test_track1_ast_http_rust_css_hardening_regressions() -> None:
    """Verify post-merge Track 1 fixes across C# raw strings, skipped-test AST comments, Spring/Hono/FastAPI, Rust cfg, CSS url(), and nested classes."""
    from eidos.core.spec.contracts.source_cli import _extract_rust_clap_arg_flags, _extract_rust_clap_cli_ast
    from eidos.core.spec.surface_ast import extract_polyglot_base_classes

    idx = AstGrepIndexer()
    inv_pfx = "INV"

    # 1. C# 11 empty raw string normalizer guards (unclosed EOL, multiline false close, same-line operators)
    cs_unclosed_eol = 'public class Svc {\n    public string A() =>\n        """"""\n        ?? "fallback";\n    public void RealMethod() {}\n}\n'
    assert {"Svc", "A", "RealMethod"}.issubset({s.name for s in idx.extract_symbols(Path("Svc.cs"), cs_unclosed_eol)})

    cs_two_eol = (
        'public class Svc {\n    public string A() =>\n        """"""\n        + "x";\n'
        '    [HttpGet("/api/orders")]\n    public void GetOrders() {}\n'
        '    public string B() => """""";\n}\n'
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("Svc.cs"), cs_two_eol)] == ["GET /api/orders"]
    assert {"Svc", "A", "GetOrders", "B"}.issubset({s.name for s in idx.extract_symbols(Path("Svc.cs"), cs_two_eol)})

    cs_same_line_ops = (
        'public class Svc { public bool Check(string a, string b) => a == """""" && HelperCall(b) == """"""; }\n'
    )
    assert any(r.referenced_symbol == "HelperCall" for r in idx.extract_references(Path("Svc.cs"), cs_same_line_ops))

    # surface_ast routes through parse_sg_root for C# """"""
    cs_base = 'public class Holder { public string Empty = """"""; }\npublic class Child : BaseService, IWorker {}\n'
    assert extract_polyglot_base_classes(cs_base, ".cs").get("Child") == {"BaseService", "IWorker"}

    # 2. Skipped-test comment rewinding uses AST comment nodes (never blanks file on // ... */ or # ... */)
    f_tok, h_tok = f"{inv_pfx}-FILE-001", f"{inv_pfx}-HELPER-002"
    java_src = (
        f"// Module enforces {f_tok}\n"
        "class MyTests {\n"
        f'    static final String TAG = "{h_tok}";\n'
        "    // note about closing */\n"
        "    @Disabled\n"
        "    @Test\n"
        "    void testSkipped() {}\n"
        "}\n"
    )
    _, j_toks, _, _ = extract_test_file_cache_payload("MyTests.java", java_src, idx)
    assert f_tok in j_toks and h_tok in j_toks

    py_src = f'"""Covers {f_tok}"""\nimport pytest\n# comment mentioning */\n@pytest.mark.skip(reason="wip")\ndef test_skipped():\n    pass\n'
    _, py_toks, _, _ = extract_test_file_cache_payload("test_a.py", py_src, idx)
    assert f_tok in py_toks

    # 3. Kotlin Spring additive_expression & Java Spring relative/concatenated constants + fail-closed unknown const
    kt_spring = (
        'const val API_BASE = "/api/v1"\n'
        "@RequestMapping(API_BASE)\n"
        "class OrderController {\n"
        '    @PostMapping("/create" + "/batch")\n'
        '    fun create() = "ok"\n'
        "}\n"
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("OrderController.kt"), kt_spring)] == [
        "POST /api/v1/create/batch"
    ]

    java_spring = (
        "public class OrdersController {\n"
        '    private static final String API_BASE = "/api/v1";\n'
        '    private static final String ORDERS_BASE = API_BASE + "/orders";\n'
        '    private static final String VERSION = "v2";\n'
        '    private static final String REL_SUB = "items";\n'
        "    @GetMapping(ORDERS_BASE) public void listOrders() {}\n"
        '    @GetMapping("/api/" + VERSION + "/health") public void health() {}\n'
        "    @GetMapping(REL_SUB) public void listItems() {}\n"
        "    @GetMapping(UNKNOWN_EXT_CONST) public void unknown() {}\n"
        "}\n"
    )
    java_eps = [e.name for e in idx.extract_http_endpoints(Path("OrdersController.java"), java_spring)]
    assert java_eps == ["GET /api/v1/orders", "GET /api/v2/health", "GET /items"]

    # 4. Rust #[cfg(any(unix, test))] stays public + Clap cfg(test) after #[arg(long)] and on enum_variant
    rs_any = "#[cfg(any(unix, test))]\npub fn unix_prod_api() {}\n"
    assert [(s.name, s.is_public) for s in idx.extract_symbols(Path("lib.rs"), rs_any)] == [("unix_prod_api", True)]

    assert is_rust_cfg_test_attr("#[cfg(/* c */ test)]") is True
    assert is_rust_cfg_test_attr("#[cfg(\n    // only tests\n    test\n)]") is True
    assert is_rust_cfg_test_attr("#[cfg(all(unix, /* c */ test))]") is True
    assert is_rust_cfg_test_attr("#[cfg(all())]") is False
    assert is_rust_cfg_test_attr("#[cfg(test") is False

    rs_clap = (
        "#[derive(Parser)]\nstruct Cli {\n"
        "    #[arg(long)]\n    // comment between attrs\n    #[allow(dead_code)]\n    #[cfg(test)]\n"
        "    test_after_arg: bool,\n"
        "    #[arg(long)]\n    prod_flag: bool,\n}\n"
        "#[derive(Subcommand)]\nenum Commands {\n    Run,\n    #[cfg(test)]\n    TestOnlyCmd,\n}\n"
    )
    assert _extract_rust_clap_arg_flags(rs_clap) == ["--prod-flag"]
    clap_cmds, clap_flags = _extract_rust_clap_cli_ast(rs_clap)
    assert clap_cmds == ["run"] and clap_flags == ["--prod-flag"]

    # 4b. AST skipped-test comment rewinding: Rust /// doc comments & active code after leading /* ... */
    rs_doc_tok, j_keep_tok = f"{inv_pfx}-RS-DOC", f"{inv_pfx}-KEEP-1"
    rs_doc_skip = f"/// Covers {rs_doc_tok}\n#[ignore]\n#[test]\nfn test_ignored() {{}}\n"
    _, rs_doc_toks, _, _ = extract_test_file_cache_payload("t.rs", rs_doc_skip, idx)
    assert rs_doc_toks == []
    java_active_cmt = (
        f'class T {{\n    /* note */ static final String TAG = "{j_keep_tok}";\n'
        "    @Disabled\n    @Test\n    void t() {}\n}\n"
    )
    _, j_active_toks, _, _ = extract_test_file_cache_payload("T.java", java_active_cmt, idx)
    assert j_active_toks == [j_keep_tok]

    # 5. Hono fluent chaining, multi-hop FastAPI factory routers, and Kotlin Spring const aliases
    hono_chained = (
        'const app = new Hono().basePath("/api");\n'
        "const users = new Hono();\nconst orders = new Hono();\n"
        'users.get("/:id", h);\norders.get("/", h);\n'
        'app.route("/users", users).route("/orders", orders);\n'
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("hono.ts"), hono_chained)] == [
        "GET /api/users/{*}",
        "GET /api/orders",
    ]
    hono_var_bp = (
        "const app = new Hono();\n"
        'const api = app.basePath("/api");\n'
        'const v1 = api.basePath("/v1");\n'
        'v1.get("/users", h);\n'
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("hono2.ts"), hono_var_bp)] == ["GET /api/v1/users"]
    hono_dbl_bp = 'const api = new Hono().basePath("/api").basePath("/v1");\napi.get("/users", h);\n'
    assert [e.name for e in idx.extract_http_endpoints(Path("hono3.ts"), hono_dbl_bp)] == ["GET /api/v1/users"]
    hono_inline = 'const users = new Hono();\nusers.get("/:id", h);\nconst app = new Hono().basePath("/api").route("/users", users);\n'
    assert [e.name for e in idx.extract_http_endpoints(Path("hono4.ts"), hono_inline)] == ["GET /api/users/{*}"]

    fa_factory = (
        'v1 = APIRouter(prefix="/api/v1")\n'
        "mid = make_mid()\n"
        "leaf = make_leaf()\n"
        '@leaf.get("/items")\ndef list_items(): return []\n'
        "mid.include_router(leaf)\n"
        "v1.include_router(mid)\n"
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("fa.py"), fa_factory)] == ["GET /api/v1/items"]

    kt_alias = (
        'const val API_BASE = "/api/v1"\n'
        "const val ALIAS_BASE = API_BASE\n"
        "@RestController\n@RequestMapping(ALIAS_BASE)\nclass AliasCtrl {\n"
        '    @GetMapping("/d")\n    fun d() = "ok"\n}\n'
    )
    assert [e.name for e in idx.extract_http_endpoints(Path("AliasCtrl.kt"), kt_alias)] == ["GET /api/v1/d"]

    # 6. TS/JS HTTP calls after // comment ending with '.'
    ts_comment_dot = '// Register users endpoint.\napp.get("/api/users", listUsers);\n// Fetch current users.\nfetch("/api/users");\n'
    assert [e.name for e in idx.extract_http_endpoints(Path("r.ts"), ts_comment_dot)] == ["GET /api/users"]
    assert [r.name for r in idx.extract_http_requests(Path("c.ts"), ts_comment_dot)] == ["GET /api/users"]

    # 7. CSS url(...) unquoted backslash escapes, /* ... */ comments, and /* inside unquoted URLs
    css_esc_old = ":root { --bg: url(https://cdn.example.com/it\\'s.png); --accent: /* a */ blue; }\n"
    css_esc_new = ":root { --bg: url(https://cdn.example.com/it\\'s.png); --accent: /* b */ blue; }\n"
    assert classify_design_changes(css_esc_old, css_esc_new, "theme.css")[0] == "body_only"
    css_cmt_old = ':root { --bg: url(/* old */ "https://cdn.example.com/a.png"); }\n'
    css_cmt_new = ':root { --bg: url(/* new */ "https://cdn.example.com/a.png"); }\n'
    assert classify_design_changes(css_cmt_old, css_cmt_new, "theme.css")[0] == "body_only"
    css_url_star_old = ":root { --bg: url(https://example.com/a/*b); --accent: red; }\n"
    css_url_star_new = ":root { --bg: url(https://example.com/a/*b); --accent: blue; }\n"
    assert classify_design_changes(css_url_star_old, css_url_star_new, "theme.css")[0] == "token"

    # 8. Same-named nested class visibility scoped by AST span
    java_same_inner = (
        "public class PubOuter {\n    public static class Inner { public void pubMethod() {} }\n}\n"
        "public class Holder {\n    private static class PrivOuter {\n"
        "        public static class Inner { public void privMethod() {} }\n    }\n}\n"
    )
    j_vis = {s.name: s.is_public for s in idx.extract_symbols(Path("A.java"), java_same_inner)}
    assert j_vis["pubMethod"] is True and j_vis["privMethod"] is False
