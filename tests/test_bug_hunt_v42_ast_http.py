"""Regression tests for v0.42 bug hunt: Track C Polyglot AST, Preprocess, HTTP, Test Spans, Imports, PHP & Diff."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.preprocess import (
    _blank_cpp_export_macros,
    _extract_header_signature,
    _extract_sfc_script_blocks,
    _extract_ts_exported_names,
    _strip_commented_out_code_blocks,
    blank_comments_outside_strings,
    matches_bound_test_symbol,
)
from eidos.core.index.ast.test_spans import iter_test_function_spans
from eidos.core.index.ast_diff import (
    PublicSymbolDiff,
    boundary_symbol_map,
    classify_design_changes,
    diff_public_symbols,
    diff_symbol_maps,
    has_structural_changes,
    public_symbol_map,
)
from eidos.core.index.http.ast_http import (
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    extract_http_endpoints_with_metadata,
)


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


# ---------------------------------------------------------------------------
# Bug 1: C++ export macro blanking preserves `final` classes & opaque typedefs
# ---------------------------------------------------------------------------


def test_bug_1_cpp_export_macro_preserves_final_classes_and_opaque_typedefs() -> None:
    """Bug 1: `_blank_cpp_export_macros` must not blank uppercase `final` class names or opaque C/C++ typedef tags."""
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

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 2: NestJS & Spring multi-controller bleed + long decorator preambles
# ---------------------------------------------------------------------------


def test_bug_2_nestjs_and_spring_multi_controller_no_bleed_and_long_preambles() -> None:
    """Bug 2: Class decorator/annotation preamble must not bleed across controllers or truncate >220 chars / >8 lines."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 3: TS/JS fetch() & axios() top-level object property extraction
# ---------------------------------------------------------------------------


def test_bug_3_ts_js_fetch_and_axios_top_level_props_ignore_nested_and_strings() -> None:
    """Bug 3: `fetch()`, `axios({})`, and `axios.create({})` must only read depth-0 keys, ignoring nested props/strings."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 4: Typed TS arrow functions returning inline object types
# ---------------------------------------------------------------------------


def test_bug_4_ts_typed_arrow_functions_inline_object_return_type_signature() -> None:
    """Bug 4: Typed TS arrow functions returning inline object types must keep full signature and diff return-type edits."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 5: ASP.NET Core Minimal API fluent auth chain with generic methods
# ---------------------------------------------------------------------------


def test_bug_5_aspnet_minimal_api_fluent_auth_chain_with_generic_methods() -> None:
    """Bug 5: Minimal API fluent chains must walk past generic calls like `.Produces<List<T>>()` / `.AddEndpointFilter<T>()`."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 6: Vue 3.3+ generic <script setup lang="ts" generic="...">
# ---------------------------------------------------------------------------


def test_bug_6_vue3_generic_script_setup_opening_tag() -> None:
    """Bug 6: Vue 3.3+ `<script setup generic=\"T extends Record<string, unknown>\">` must not truncate at `>`."""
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

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 7: C++11 raw strings and Java JEP 378 `\"""` in comment strippers
# ---------------------------------------------------------------------------


def test_bug_7_strip_commented_out_code_cpp11_raw_strings_and_java_text_blocks() -> None:
    """Bug 7: Preserve C++11 raw strings and Java JEP 378 escaped triple-quote text blocks while blanking real comments."""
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


# ---------------------------------------------------------------------------
# Bug 8: Express/Fastify/Hono generics, JS regex handlers, >12 fluent routes
# ---------------------------------------------------------------------------


def test_bug_8_express_fastify_hono_generics_regex_handlers_and_long_chains() -> None:
    """Bug 8: Support TS generic route calls, JS regex literals with quotes/parens in handlers, and >12 fluent hops."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 9: Deno.test options/body isolation & TS test call title parity
# ---------------------------------------------------------------------------


def test_bug_9_deno_test_and_ts_test_spans() -> None:
    """Bug 9: Deno.test must check only options objects for `ignore`/`name`, and TS spans must support whitespace, fit/ftest, and shuffle."""
    inv1 = _inv("DENO-ACTIVE-1")
    inv2 = _inv("DENO-ACTIVE-2")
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


# ---------------------------------------------------------------------------
# Bug 10: NestJS @UseGuards/@Get & Python httpx/FastAPI auth
# ---------------------------------------------------------------------------


def test_bug_10_nestjs_useguards_get_and_python_httpx_fastapi_auth() -> None:
    """Bug 10: Balanced parens for NestJS @UseGuards/@Get & Python httpx clients; kwargs & qualified/long FastAPI auth."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 11: C++ nested templates, anon/field methods, TS alias re-export, Rust `pub use Ident`, PublicSymbolDiff.boundary_removed
# ---------------------------------------------------------------------------


def test_bug_11_cpp_nested_templates_anon_field_methods_ts_alias_rust_pub_use_and_boundary_removed() -> None:
    """Bug 11 + Track E contract: nested C++ templates, anon/field methods, TS alias re-export, Rust pub use, boundary_removed."""
    idx = AstGrepIndexer()

    # 11a. C++ nested template out-of-line method
    cpp_src = "template<typename K, typename V>\nvoid Cache<K, std::vector<V>>::put(K k, V v) {}\n"
    cpp_syms = idx.extract_symbols(Path("cache.cpp"), cpp_src)
    put_sym = next((s for s in cpp_syms if s.name == "put"), None)
    assert put_sym is not None
    assert put_sym.kind == "method"
    assert put_sym.parent_symbol == "Cache"

    # 11b. Methods inside TS field object literal, Java anonymous class, Kotlin object literal must not attach to class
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

    # 11c. TS aliased re-export: export ONLY alias for re-exports and public boundary surfaces
    ts_reexport_src = 'export { Internal as Public } from "./internal";\n'
    assert _extract_ts_exported_names(ts_reexport_src, lang="typescript") == {"Public"}
    assert _extract_ts_exported_names(ts_reexport_src, lang="typescript", include_local_names=False) == {"Public"}
    ts_bmap = boundary_symbol_map(ts_reexport_src, Path("index.ts"))
    assert ("export", "", "Public") in ts_bmap
    assert all(k[2] != "Internal" for k in ts_bmap)
    ts_local_alias_src = "function Internal() { return 1; }\nexport { Internal as Public };\n"
    assert _extract_ts_exported_names(ts_local_alias_src, lang="typescript", include_local_names=False) == {"Public"}
    assert _extract_ts_exported_names(ts_local_alias_src, lang="typescript") == {"Internal", "Public"}

    # 11d. Rust bare `pub use MyType;` + PublicSymbolDiff.boundary_removed contract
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


# ---------------------------------------------------------------------------
# Bug 12: Remaining 7 targeted AST bugs
# ---------------------------------------------------------------------------


def test_bug_12_remaining_seven_targeted_ast_bugs() -> None:
    """Bug 12: Go HEAD/OPTIONS fast-path, Python docstrings, C# xUnit Skip, Rust #[test], Svelte export let, TS require, PHP 8 define."""
    idx = AstGrepIndexer()

    # 12.1 Go HTTP fast-path for HEAD / OPTIONS / Head / Options
    go_head = 'package main\nfunc routes(r *gin.Engine) { r.HEAD("/ping", h) }\n'
    go_opts = 'package main\nfunc routes(r *gin.Engine) { r.OPTIONS("/cors", h) }\n'
    go_chi = 'package main\nfunc routes(r chi.Router) { r.Head("/h", h); r.Options("/o", h) }\n'
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("a.go"), go_head)} == {"HEAD /ping"}
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("b.go"), go_opts)} == {"OPTIONS /cors"}
    assert {e.name for e in _extract_polyglot_http_endpoints(idx, Path("c.go"), go_chi)} == {"HEAD /h", "OPTIONS /o"}

    # 12.2 Python docstrings must not emit false endpoints or client requests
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

    # 12.3 C# xUnit Skip with parentheses inside DisplayName string & Skip= inside DisplayName string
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

    # 12.4 Rust #[test] checked on attributes ONLY, not function body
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

    # 12.5 Svelte `export let` inspects direct variable_declarator only (not inner arrow body vars)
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

    # 12.6 TS require(...) / import(...) requires string/non-interpolated template literal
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

    # 12.7 PHP 8 mixed positional + named define("APP_MODE", value: "prod")
    php_src = (
        "<?php\n"
        'define("APP_MODE", value: "prod");\n'
        'define(value: "dev", constant_name: "APP_ENV");\n'
        'define(value: "ignored", case_insensitive: false);\n'
    )
    php_consts = {s.name for s in idx.extract_symbols(Path("config.php"), php_src) if s.kind == "constant"}
    assert php_consts == {"APP_MODE", "APP_ENV"}


def test_bonus_classify_design_changes_plain_js_does_not_crash() -> None:
    """Bonus: `_extract_ui_contract` / `classify_design_changes` on `.js` must skip TS-only AST kinds (`interface_declaration`)."""
    old_js = "export function renderButton() { return '<button>Old</button>'; }\n"
    body_js = "export function renderButton() { return '<button>New</button>'; }\n"
    added_js = old_js + "export function renderBadge() { return '<span>ok</span>'; }\n"

    cat_body, reasons_body = classify_design_changes(old_js, body_js, Path("src/ui/button.js"))
    assert cat_body == "body_only"
    assert reasons_body == []

    cat_exp, reasons_exp = classify_design_changes(old_js, added_js, Path("src/ui/button.js"))
    assert cat_exp == "ui_contract"
    assert any("renderBadge" in r for r in reasons_exp)


# ---------------------------------------------------------------------------
# Adversarial Diff Review Findings 1 & 10
# ---------------------------------------------------------------------------


def test_adversarial_1_ts_aliased_local_vs_reexport_and_es2022_string_aliases() -> None:
    """Finding 1: Local aliased TS/JS exports preserve local declaration visibility while boundary re-exports emit public aliases only."""
    idx = AstGrepIndexer()

    # 1. Local aliased class export keeps class + methods is_public=True in indexer & public_symbol_map
    local_cls_src = (
        "class AuthServiceImpl {\n"
        "  login(user: string): boolean { return Boolean(user); }\n"
        "}\n"
        "export { AuthServiceImpl as AuthService };\n"
    )
    assert _extract_ts_exported_names(local_cls_src, lang="typescript") == {"AuthServiceImpl", "AuthService"}
    assert _extract_ts_exported_names(local_cls_src, lang="typescript", include_local_names=False) == {"AuthService"}
    syms = idx.extract_symbols(Path("auth.ts"), local_cls_src)
    cls_sym = next(s for s in syms if s.kind == "class" and s.name == "AuthServiceImpl")
    method_sym = next(s for s in syms if s.kind == "method" and s.name == "login")
    assert cls_sym.is_public is True
    assert method_sym.is_public is True
    pmap = public_symbol_map(local_cls_src, Path("auth.ts"))
    assert ("class", "", "AuthServiceImpl") in pmap
    assert ("method", "AuthServiceImpl", "login") in pmap

    # 2. Local `export { MyButton as default }` preserves local visibility in both TS and JS
    for fname, lang in (("btn.ts", "typescript"), ("btn.js", "javascript")):
        default_src = "function MyButton() { return null; }\nexport { MyButton as default };\n"
        assert "MyButton" in _extract_ts_exported_names(default_src, lang=lang)
        assert _extract_ts_exported_names(default_src, lang=lang, include_local_names=False) == {"default"}
        btn_sym = next(s for s in idx.extract_symbols(Path(fname), default_src) if s.name == "MyButton")
        assert btn_sym.is_public is True

    # 3. Re-export `export { InternalImpl as PublicApi } from "./internal"` emits ONLY PublicApi
    reexp_src = 'export { InternalImpl as PublicApi } from "./internal";\n'
    assert _extract_ts_exported_names(reexp_src, lang="typescript") == {"PublicApi"}
    assert _extract_ts_exported_names(reexp_src, lang="typescript", include_local_names=False) == {"PublicApi"}
    bmap = boundary_symbol_map(reexp_src, Path("index.ts"))
    assert ("export", "", "PublicApi") in bmap
    assert all(k[2] != "InternalImpl" for k in bmap)

    # 4. ES2022 string aliases preserve local visibility and expose unquoted alias when include_local_names=False
    str_local_src = 'function foo() { return 1; }\nexport { foo as "bar-baz" };\n'
    assert _extract_ts_exported_names(str_local_src, lang="typescript") == {"foo"}
    assert _extract_ts_exported_names(str_local_src, lang="typescript", include_local_names=False) == {"bar-baz"}
    foo_sym = next(s for s in idx.extract_symbols(Path("es2022.ts"), str_local_src) if s.name == "foo")
    assert foo_sym.is_public is True

    str_reexp_src = 'export { orig as "pub-str" } from "./other";\n'
    assert _extract_ts_exported_names(str_reexp_src, lang="typescript") == set()
    assert _extract_ts_exported_names(str_reexp_src, lang="typescript", include_local_names=False) == {"pub-str"}


def test_adversarial_10_cpp_pointer_typedef_and_matches_bound_test_symbol_spaces() -> None:
    """Finding 10: Preserve C/C++ pointer typedef tags and avoid `.` -> `::` false matches on prose test titles."""
    cpp_src = (
        "typedef struct API_CTX *api_ctx_t;\n"
        "typedef struct API_CTX **api_ctx_pp_t;\n"
        "typedef struct API_CTX const *api_ctx_const_t;\n"
        "typedef struct API_CTX &api_ctx_ref_t;\n"
        "typedef struct MY_API ExportedBody {\n"
        "    int value;\n"
        "} exported_body_t;\n"
    )
    blanked = _blank_cpp_export_macros(cpp_src)
    assert "typedef struct API_CTX *api_ctx_t;" in blanked
    assert "typedef struct API_CTX **api_ctx_pp_t;" in blanked
    assert "typedef struct API_CTX const *api_ctx_const_t;" in blanked
    assert "typedef struct API_CTX &api_ctx_ref_t;" in blanked
    assert "MY_API" not in blanked
    assert "ExportedBody" in blanked

    # Vitest/Jest prose titles containing spaces and dots must never false-match broken `::` or `.` bindings
    assert matches_bound_test_symbol("reads a.b.c", "b::c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("Suite::reads a.b.c", "b::c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("reads a.b.c", "b.c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("reads a.b.c", "c", "web/app.test.ts") is False
    assert matches_bound_test_symbol("Suite::reads a.b.c", "reads a.b.c", "web/app.test.ts") is True
    assert matches_bound_test_symbol("Outer::Suite::reads a.b.c", "Suite::reads a.b.c", "web/app.test.ts") is True
    assert matches_bound_test_symbol("OrdersTest::testCreate", "OrdersTest.testCreate", "OrdersTest.java") is True
