"""Behavioral coverage tests for polyglot AST HTTP extraction and framework auth enrichment."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.ast_http import (
    _blank_python_docstrings,
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    _resolve_ts_chain_receiver,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.ast_http_expr import HttpEndpointMeta
from eidos.core.index.ast_http_frameworks import (
    _decorator_block_for_endpoint,
    _extract_cs_base_names,
    _extract_fastapi_endpoint_snippet,
    _parse_cs_fluent_chain_auth,
    _parse_nestjs_auth_decorators,
    _parse_spring_auth_annotations,
)
from eidos.core.index.ast_indexer import AstGrepIndexer

# ---------------------------------------------------------------------------
# Python routes & docstring blanking edge cases (ast_http.py)
# ---------------------------------------------------------------------------


def test_python_docstrings_and_route_edge_cases() -> None:
    """Docstring blanking handles quote-free/syntax-broken files, and route extraction skips incomplete/invalid routes."""
    assert _blank_python_docstrings("") == ""
    no_quotes = "def ping(x):\n    return x + 1\n"
    assert _blank_python_docstrings(no_quotes) == no_quotes

    idx = AstGrepIndexer()

    # Syntax-broken WIP FastAPI file still extracts valid decorators without crashing.
    broken_py = '@app.get("/wip/health")\ndef check_health(:\n    pass\n'
    broken_eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("wip.py"), broken_py)}
    assert broken_eps == {"GET /wip/health"}

    # Class-attribute router (dotted name), duplicate/invalid methods, and empty/pathless decorators.
    src = (
        "from fastapi import APIRouter, FastAPI\n"
        "app = FastAPI()\n"
        "class OrderController:\n"
        "    def __init__(self):\n"
        '        self.router = APIRouter(prefix="/v1")\n'
        "\n"
        '@self.router.get("/items")\n'
        "def list_items():\n"
        "    return []\n"
        "\n"
        '@app.route("/dup", methods=["GET", "GET", "INVALID"])\n'
        "def dup_route():\n"
        "    return {}\n"
        "\n"
        "@app.get()\n"
        "def empty_decorator():\n"
        "    pass\n"
        "\n"
        '@app.get(tags=["users"])\n'
        "def missing_path_decorator():\n"
        "    pass\n"
        "\n"
        "app.add_api_route()\n"
        "app.add_api_route(endpoint=list_items)\n"
        'app.add_api_route("/explicit", list_items, methods=["POST"])\n'
    )
    eps = _extract_polyglot_http_endpoints(idx, Path("orders.py"), src)
    names = [s.name for s in eps]
    assert "GET /v1/items" in names
    assert names.count("GET /dup") == 1
    assert "POST /explicit" in names
    assert all("INVALID" not in n for n in names)
    assert len(names) == 3


# ---------------------------------------------------------------------------
# TypeScript / JavaScript router chains, generics, regex literals & mounts
# ---------------------------------------------------------------------------


def test_ts_router_chains_generics_regex_and_mounts() -> None:
    """TS/JS router extraction resolves chained generics, multiline regex/templates, mounts, and rejects malformed receivers."""
    idx = AstGrepIndexer()

    src = (
        'import express from "express";\n'
        'import { Hono } from "hono";\n'
        'const api = new Hono().basePath("/api/v1");\n'
        'api.get("/health", (c) => c.text("ok"));\n'
        "const itemsRouter = express.Router();\n"
        'app.use("/api/v2", itemsRouter);\n'
        'itemsRouter.get("/list", listItems);\n'
        'express().get("/direct", directHandler);\n'
        'createRouter().post("/factory", factoryHandler);\n'
        "class ApiModule {\n"
        "  init() {\n"
        "    this .\n"
        '      router.get("/spaced-prop", spacedPropHandler);\n'
        "    router.\n"
        '      use(mw).get("/multiline-dot", multilineDotHandler);\n'
        '    router.use  (mw).get("/spaced-paren", spacedParenHandler);\n'
        '    router.use <MyCtx>(mw).get("/spaced-generic", spacedGenericHandler);\n'
        '    router.get<User>  ("/generic-ws", genericWsHandler);\n'
        '    router.use<{ label: "a\\"b"; cb: (x: number) => void }>(mw).get("/typed-mw", typedMwHandler);\n'
        '    router.use("a\\"b", text.replace(/)/g, "")).get("/esc-rx", escRxHandler);\n'
        "    router\n"
        "      .use(`line1\n"
        'line2`, text.replace(/)/g, ""))\n'
        '      .get("/tpl-rx", tplRxHandler);\n'
        "    router\n"
        "      .use(`line1\n"
        "line2`, total / count)\n"
        '      .get("/tpl-div", tplDivHandler);\n'
        "  }\n"
        "}\n"
    )
    eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("routes.ts"), src)}
    assert {
        "GET /api/v1/health",
        "GET /api/v2/list",
        "GET /direct",
        "POST /factory",
        "GET /spaced-prop",
        "GET /multiline-dot",
        "GET /spaced-paren",
        "GET /spaced-generic",
        "GET /generic-ws",
        "GET /typed-mw",
        "GET /esc-rx",
        "GET /tpl-rx",
        "GET /tpl-div",
    } <= eps

    # Malformed / unresolvable receivers must not emit bogus endpoints.
    malformed_snippets = [
        '   .get("/orphan", handler);\n',
        '.foo().get("/leading-dot-chain", handler);\n',
        'bad).get("/unmatched-paren", handler);\n',
        'bad>(mw).get("/unmatched-angle", handler);\n',
        '(getRouter()).get("/iife", handler);\n',
        'routers[0].get("/indexed", handler);\n',
        'router.get<Resp("/unclosed-gen", handler);\n',
    ]
    for snippet in malformed_snippets:
        assert _extract_polyglot_http_endpoints(idx, Path("bad.ts"), snippet) == []

    assert _resolve_ts_chain_receiver("   .get()", 3) is None
    assert _resolve_ts_chain_receiver(".foo().get()", 6) is None


# ---------------------------------------------------------------------------
# NestJS controller path variants & hybrid NestJS/Express auth enrichment
# ---------------------------------------------------------------------------


def test_nestjs_controller_path_variants_and_hybrid_auth() -> None:
    """NestJS supports empty/array/local-const/concat controller paths and preserves non-controller routes during auth enrichment."""
    idx = AstGrepIndexer()

    src = (
        'const ORDERS_SLUG = "orders";\n'
        'const API_VERSION = "v2";\n'
        "const ITEM_SUB = `items/${API_VERSION}`;\n"
        'const API_BASE = "/api";\n'
        "\n"
        "@Controller()\n"
        "export class RootController {\n"
        '  @Get("ping")\n'
        "  ping() { return true; }\n"
        "}\n"
        "\n"
        '@Controller(["v1/batch", "v2/batch"])\n'
        "export class BatchController {\n"
        '  @Get(["list", "all"])\n'
        "  listAll() { return []; }\n"
        "}\n"
        "\n"
        "@Controller([])\n"
        "export class EmptyArrayController {\n"
        '  @Get("root")\n'
        "  root() { return {}; }\n"
        "}\n"
        "\n"
        "@Controller(ORDERS_SLUG)\n"
        "export class ConstSlugController {\n"
        "  @Get(ITEM_SUB)\n"
        "  list() { return []; }\n"
        "}\n"
        "\n"
        '@Controller(API_BASE + "/billing")\n'
        "export class ConcatController {\n"
        '  @Post("invoices")\n'
        "  create() { return {}; }\n"
        '  @Get("/unclosed"\n'
        "  broken() {}\n"
        "}\n"
        "\n"
        'app.get("/express/health", healthHandler);\n'
    )
    metas = extract_http_endpoints_with_metadata(idx, Path("hybrid.controller.ts"), src)
    by_key = {(m.method, m.path): m for m in metas}
    assert ("GET", "/ping") in by_key
    assert ("GET", "/v1/batch/list") in by_key
    assert ("GET", "/root") in by_key
    assert ("GET", "/orders/items/{*}") in by_key
    assert ("POST", "/api/billing/invoices") in by_key
    assert ("GET", "/express/health") in by_key
    assert by_key[("GET", "/express/health")].auth_mode is None

    # Pure Express TS file (no @Controller) returns raw metadata without NestJS enrichment.
    express_only = 'const router = express.Router();\nrouter.get("/status", statusHandler);\n'
    express_metas = extract_http_endpoints_with_metadata(idx, Path("express_only.ts"), express_only)
    assert [(m.method, m.path, m.auth_mode) for m in express_metas] == [("GET", "/status", None)]

    # Malformed NestJS auth decorators fail closed cleanly.
    pub, auth, guards, roles = _parse_nestjs_auth_decorators("@UseGuards(JwtAuthGuard\n@Roles()\n")
    assert pub is False
    assert auth is False
    assert guards == []
    assert roles == []


# ---------------------------------------------------------------------------
# Go & Spring endpoint and auth annotation edge cases
# ---------------------------------------------------------------------------


def test_go_and_spring_endpoint_edge_cases() -> None:
    """Go ignores unclosed route calls; Spring handles bare/array/no-path/unclosed mappings and unclosed auth annotations."""
    idx = AstGrepIndexer()

    go_src = 'package main\nfunc register(r *gin.Engine) {\n  r.GET("/ok", okHandler)\n  r.POST("/broken"\n}\n'
    go_eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("server.go"), go_src)}
    assert go_eps == {"GET /ok"}

    java_src = (
        "@RestController\n"
        '@RequestMapping("/api/orders")\n'
        "public class OrdersController {\n"
        "    @GetMapping\n"
        "    public String listRoot() { return null; }\n"
        "\n"
        '    @GetMapping({"/v1/items", "/v2/items"})\n'
        "    public String listArray() { return null; }\n"
        "\n"
        '    @GetMapping(produces = "application/json")\n'
        "    public String mediaOnly() { return null; }\n"
        "\n"
        '    @GetMapping(, value = "/trimmed")\n'
        "    public String leadingComma() { return null; }\n"
        "\n"
        '    @RequestMapping(method = RequestMethod.POST, value = "/created")\n'
        "    public String created() { return null; }\n"
        "}\n"
    )
    java_eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("OrdersController.java"), java_src)}
    assert {
        "GET /api/orders",
        "GET /api/orders/v1/items",
        "GET /api/orders/trimmed",
        "POST /api/orders/created",
    } <= java_eps

    # Unclosed Spring mappings in a separate broken file are handled gracefully.
    broken_java = (
        "@RestController\n"
        "public class BrokenController {\n"
        "    @RequestMapping(method = RequestMethod.DELETE\n"
        "    public String unclosedRequestMap() { return null; }\n"
        '    @PostMapping("/unclosed"\n'
        "    public String unclosedPost() { return null; }\n"
        "}\n"
    )
    broken_java_eps = {
        s.name for s in _extract_polyglot_http_endpoints(idx, Path("BrokenController.java"), broken_java)
    }
    assert broken_java_eps == {"POST /"}

    kt_src = (
        "@RestController\n"
        '@RequestMapping("/api/kt")\n'
        "class KotlinController {\n"
        '    @GetMapping(["/v1/list", "/v2/list"])\n'
        '    fun list(): String = "ok"\n'
        "}\n"
    )
    kt_eps = {s.name for s in _extract_polyglot_http_endpoints(idx, Path("KotlinController.kt"), kt_src)}
    assert kt_eps == {"GET /api/kt/v1/list"}

    # Malformed / unclosed Spring auth annotations are safely skipped.
    permit, auth, policies, roles = _parse_spring_auth_annotations(
        '@PreAuthorize("hasRole(\'ADMIN\')"\n@Secured("ROLE_OPS"\n'
    )
    assert permit is False
    assert auth is False
    assert policies == []
    assert roles == []


# ---------------------------------------------------------------------------
# Polyglot HTTP client request edge cases (Python + TypeScript)
# ---------------------------------------------------------------------------


def test_polyglot_http_request_edge_cases() -> None:
    """HTTP client extraction supports positional/keyword request() forms, deduplicates same-line calls, and skips incomplete calls."""
    idx = AstGrepIndexer()

    py_src = (
        "import requests\n"
        'requests.request("/api/orders", method="POST")\n'
        'requests.request("DELETE", "/api/orders/1")\n'
        'requests.request("INVALID", "/api/bad")\n'
        'requests.get("/api/dup"); requests.get("/api/dup")\n'
        "requests.get()\n"
        'requests.request("GET")\n'
        'requests.request(method_var, "/api/dynamic")\n'
        "requests.get(timeout=5)\n"
    )
    py_reqs = _extract_polyglot_http_requests(idx, Path("client.py"), py_src)
    py_names = [s.name for s in py_reqs]
    assert "POST /api/orders" in py_names
    assert "DELETE /api/orders/1" in py_names
    assert py_names.count("GET /api/dup") == 1
    assert all("INVALID" not in n and "dynamic" not in n for n in py_names)
    assert len(py_names) == 3

    ts_src = (
        'import axios from "axios";\n'
        "fetch();\n"
        'axios.get<User("/api/unclosed");\n'
        "axios.get();\n"
        'axios.get<User>  ("/api/users");\n'
        'fetch("/api/ping");\n'
    )
    ts_reqs = {s.name for s in _extract_polyglot_http_requests(idx, Path("client.ts"), ts_src)}
    assert ts_reqs == {"GET /api/users", "GET /api/ping"}


# ---------------------------------------------------------------------------
# ASP.NET Core attributes, preprocessors, partial classes & diamond bases
# ---------------------------------------------------------------------------


def test_aspnet_core_attributes_preprocessor_and_partial_inheritance() -> None:
    """ASP.NET Core extractor handles non-literal policies, #if directives, C# 12 primary constructors, partial classes, and diamond bases."""
    idx = AstGrepIndexer()

    assert _extract_cs_base_names("") == ()
    assert _extract_cs_base_names('BaseController("a\\"b,c", @"v""x,y"), IMarker') == (
        "BaseController",
        "IMarker",
    )

    # 1. Non-literal Policy constant, non-Template named args, trailing comma, #if preprocessor directives, C# 12 base args, malformed headers.
    controller_src = (
        '[Route("api/diag")]\n'
        "#if ENABLE_AUTH\n"
        '[Authorize(Policy = PolicyNames.Admin, Roles = "Ops")]\n'
        "#endif\n"
        "public class DiagController(string[] tags)\n"
        '    : BaseDiag("esc\\"quote", @"verb""str", tags[0])\n'
        "{\n"
        '    [Route(Name = "namedRoute")]\n'
        "    [HttpGet(Order = 1)]\n"
        "    public IActionResult DefaultRoot() => Ok();\n"
        "\n"
        "    [Authorize]\n"
        "    #if DEBUG\n"
        '    [HttpGet("debug")]\n'
        "    #endif\n"
        "    public IActionResult Debug() => Ok();\n"
        "\n"
        '    [Authorize, , HttpGet("trailing")]\n'
        "    public IActionResult Trailing() => Ok();\n"
        "}\n"
        '[Route("stray")]\n'
        "public class StrayHeader bar;\n"
        "public class BadGen<T { }\n"
        "public class BadCtor(int x\n"
        "public class UnclosedGen<T"
    )
    diag_eps = extract_http_endpoints_with_metadata(idx, Path("DiagController.cs"), controller_src)
    by_path = {(ep.method, ep.path): ep for ep in diag_eps}
    assert ("GET", "/api/diag") in by_path
    assert by_path[("GET", "/api/diag")].auth_mode == "authorize"
    assert by_path[("GET", "/api/diag")].auth_roles == ("Ops",)
    assert by_path[("GET", "/api/diag")].auth_policies == ()
    assert ("GET", "/api/diag/debug") in by_path
    assert ("GET", "/api/diag/trailing") in by_path

    # 2. Cross-file partial class merging & non-class file skipping in collect_aspnet_core_controller_bases.
    global_imports = "global using System;\n"
    partial_part1 = (
        '[Authorize(Policy = "OrdersPolicy")]\npublic partial class PartialOrdersController : ControllerBase\n{\n}\n'
    )
    partial_part2 = (
        '[Route("api/partial-orders")]\n'
        "[AllowAnonymous]\n"
        "public partial class PartialOrdersController\n"
        "{\n"
        '    [HttpGet("summary")]\n'
        "    public IActionResult Summary() => Ok();\n"
        "}\n"
    )
    partial_base_only = "public partial class LocalRouteController : ControllerBase\n{\n}\n"
    partial_local_route = (
        '[Route("api/local-route")]\n'
        "public partial class LocalRouteController\n"
        "{\n"
        '    [HttpGet("ping")]\n'
        "    public IActionResult Ping() => Ok();\n"
        "}\n"
    )
    bases = collect_aspnet_core_controller_bases(
        [
            (Path("GlobalImports.cs"), global_imports),
            (Path("PartialOrders.Part1.cs"), partial_part1),
            (Path("PartialOrders.Part2.cs"), partial_part2),
            (Path("LocalRoute.Part1.cs"), partial_base_only),
        ]
    )
    assert bases["PartialOrdersController"]["route_template"] == "api/partial-orders"
    assert bases["PartialOrdersController"]["auth_mode"] == "allow_anonymous"
    assert bases["PartialOrdersController"]["auth_policies"] == ()

    local_eps = extract_http_endpoints_with_metadata(
        idx,
        Path("LocalRoute.Part2.cs"),
        partial_local_route,
        base_controllers=bases,
    )
    assert [(ep.method, ep.path) for ep in local_eps] == [("GET", "/api/local-route/ping")]

    # 3. Diamond inheritance resolves root [Route] and [Authorize] without duplicating or looping.
    diamond_src = (
        '[Route("api/root/[controller]")]\n'
        '[Authorize(Policy = "RootPolicy")]\n'
        "public abstract class RootBase : ControllerBase { }\n"
        "public abstract class LeftBase : RootBase { }\n"
        "public abstract class RightBase : RootBase { }\n"
        "public class DiamondController : LeftBase, RightBase\n"
        "{\n"
        '    [HttpGet("status")]\n'
        "    public IActionResult Status() => Ok();\n"
        "}\n"
    )
    diamond_eps = extract_http_endpoints_with_metadata(idx, Path("DiamondController.cs"), diamond_src)
    assert len(diamond_eps) == 1
    assert diamond_eps[0].path == "/api/root/diamond/status"
    assert diamond_eps[0].auth_mode == "authorize"
    assert diamond_eps[0].auth_policies == ("RootPolicy",)


# ---------------------------------------------------------------------------
# ASP.NET Core Minimal API fluent chains & interpolated MapGroup templates
# ---------------------------------------------------------------------------


def test_aspnet_core_minimal_api_fluent_chains_and_templates() -> None:
    """Minimal API extractor expands interpolated MapGroup templates and handles generic/malformed fluent chains."""
    idx = AstGrepIndexer()

    src = (
        'const string ApiPrefix = "/api/v1";\n'
        'var orders = app.MapGroup($"{ApiPrefix}/orders").RequireAuthorization("OrdersPolicy");\n'
        "var emptyGroup = app.MapGroup();\n"
        'orders.MapGet("/list", ListOrders).Produces<Order> (200).RequireAuthorization("ReadOrders");\n'
        'app.MapGet("/meta", GetMeta).Metadata;\n'
        'app.MapGet("/unclosed-gen", GetGen).Produces<Order;\n'
        'app.MapGet("/unclosed-paren", GetParen).RequireAuthorization("Admin"\n'
        'app.MapGet("/dot-edge", GetDot)..;\n'
        "app.MapGet();\n"
        'app.MapGet("http://?invalid", EmptyHandler);\n'
    )
    eps = extract_http_endpoints_with_metadata(idx, Path("Program.cs"), src)
    by_path = {(ep.method, ep.path): ep for ep in eps}

    assert ("GET", "/api/v1/orders/list") in by_path
    assert by_path[("GET", "/api/v1/orders/list")].auth_mode == "authorize"
    assert by_path[("GET", "/api/v1/orders/list")].auth_policies == ("OrdersPolicy", "ReadOrders")
    assert by_path[("GET", "/meta")].auth_mode == "unannotated"
    assert by_path[("GET", "/unclosed-gen")].auth_mode == "unannotated"
    assert by_path[("GET", "/unclosed-paren")].auth_mode == "unannotated"
    assert by_path[("GET", "/dot-edge")].auth_mode == "unannotated"
    assert ("GET", "") not in by_path

    # Direct check for non-identifier after dot in fluent chain.
    assert _parse_cs_fluent_chain_auth(".123;", 0) == (None, [])


# ---------------------------------------------------------------------------
# FastAPI stacked decorators, complex return annotations & router propagation
# ---------------------------------------------------------------------------


def test_fastapi_stacked_decorators_return_annotations_and_router_auth() -> None:
    """FastAPI auth enrichment traverses stacked decorators, quoted/bracketed return annotations, keyword include_router, and dotted routers."""
    idx = AstGrepIndexer()

    src = (
        "from typing import Annotated, Literal\n"
        "from fastapi import APIRouter, Depends, FastAPI\n"
        "\n"
        "app = FastAPI()\n"
        "admin_router = APIRouter()\n"
        "public_router = APIRouter()\n"
        "sub_router = APIRouter()\n"
        "\n"
        "class Service:\n"
        "    def __init__(self):\n"
        "        self.router = APIRouter(dependencies=[Depends(verify_token)])\n"
        "\n"
        "app.include_router(router=admin_router, dependencies=[Depends(require_admin)])\n"
        "app.include_router(public_router)\n"
        "app.include_router(orders.sub_router, dependencies=[Depends(require_orders)])\n"
        "\n"
        '@public_router.get("/items")\n'
        "@cache_response(\n"
        "    ttl=60,\n"
        '    key="items",\n'
        ")\n"
        "@audit_log\n"
        'async def list_items(user: Annotated[User, Depends(get_current_user)]) -> dict[str, Literal["a\\"b"]]:\n'
        "    return {}\n"
        "\n"
        '@admin_router.get("/admin/panel")\n'
        "def admin_panel():\n"
        "    return {}\n"
        "\n"
        '@sub_router.get("/sub/orders")\n'
        "def sub_orders():\n"
        "    return []\n"
        "\n"
        '@self.router.get("/svc/items")\n'
        "def svc_items():\n"
        "    return []\n"
        "\n"
        '@public_router.get("/non-def")\n'
        "sentinel = 1\n"
        "\n"
        '@public_router.get("/stub")\n'
        "async def incomplete_stub(user=Depends(get_current_user)) -> dict[str, int]\n"
    )
    metas = extract_http_endpoints_with_metadata(idx, Path("api.py"), src)
    by_path = {(m.method, m.path): m for m in metas}

    assert by_path[("GET", "/items")].auth_mode == "authorize"
    assert by_path[("GET", "/items")].auth_policies == ("get_current_user",)
    assert by_path[("GET", "/admin/panel")].auth_mode == "authorize"
    assert by_path[("GET", "/admin/panel")].auth_policies == ("require_admin",)
    assert by_path[("GET", "/sub/orders")].auth_mode == "authorize"
    assert by_path[("GET", "/sub/orders")].auth_policies == ("require_orders",)
    assert by_path[("GET", "/svc/items")].auth_mode == "authorize"
    assert by_path[("GET", "/svc/items")].auth_policies == ("verify_token",)
    assert by_path[("GET", "/non-def")].auth_mode == "unannotated"
    assert by_path[("GET", "/stub")].auth_mode == "authorize"
    assert by_path[("GET", "/stub")].auth_policies == ("get_current_user",)

    # Decorator at EOF with trailing whitespace stops cleanly without error.
    eof_src = '@app.get("/eof")\n   '
    eof_metas = extract_http_endpoints_with_metadata(idx, Path("eof.py"), eof_src)
    assert [(m.method, m.path, m.auth_mode) for m in eof_metas] == [("GET", "/eof", "unannotated")]

    # Empty line_offsets and ungrouped decorator block fallbacks.
    dummy_ep = HttpEndpointMeta(method="GET", path="/x", raw_signature="/x", line_start=1, line_end=1)
    assert _extract_fastapi_endpoint_snippet("", [0], dummy_ep) == ""
    assert _decorator_block_for_endpoint("", [0], [], dummy_ep) == ""
    assert _decorator_block_for_endpoint("app.get('/x')\n", [0, 14], [], dummy_ep) == "app.get('/x')\n"
