"""Regression tests for v0.44 bug hunt: Track 3 AST, Polyglot Symbols, HTTP & References (Bugs 10-21)."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    diff_public_symbols,
    public_symbol_map,
)
from eidos.core.index.ast_http import (
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    collect_aspnet_core_controller_bases,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.ast_http_frameworks import _extract_cs_base_names
from eidos.core.index.ast_indexer import AstGrepIndexer
from eidos.core.index.ast_preprocess import (
    _blank_cpp_export_macros,
    _extract_header_signature,
    _extract_ts_exported_names,
    _looks_like_rust_lifetime_at,
)
from eidos.core.index.ast_references import extract_polyglot_references

# ---------------------------------------------------------------------------
# Bug 10: TS typed axios.create / ky.extend / no-arg & variable-arg clients
# ---------------------------------------------------------------------------


def test_bug_10_ts_typed_axios_create_and_ky_extend_requests_and_no_false_endpoints() -> None:
    """Bug 10: Typed axios.create, ky.extend, and no-arg/var-arg clients emit http_request and never false server endpoints."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 11: C# 12 primary-constructor ASP.NET Core controller inheritance
# ---------------------------------------------------------------------------


def test_bug_11_csharp_primary_constructor_controllers_inherit_route_and_authorize() -> None:
    """Bug 11: C# 12 primary-constructor controllers inherit base [Route] and [Authorize] metadata."""
    assert _extract_cs_base_names("AdminControllerBase(orders, logger), IMarker<string>, IComparable") == (
        "AdminControllerBase",
        "IMarker",
        "IComparable",
    )
    assert _extract_cs_base_names(
        'global::Acme.Api.AdminControllerBase<Order>(orders, Format("a,b")), IMarker<int> where T : class'
    ) == ("AdminControllerBase", "IMarker")
    assert _extract_cs_base_names("AnywhereControllerBase(svc)") == ("AnywhereControllerBase",)

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 12: NestJS & Spring multi-line decorator/annotation auth enrichment
# ---------------------------------------------------------------------------


def test_bug_12_nestjs_and_spring_multiline_decorator_auth_enrichment() -> None:
    """Bug 12: Multi-line decorators/annotations above and below route handlers preserve auth without cross-method bleed."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 13: TypeScript abstract_method_signature extraction & diffing
# ---------------------------------------------------------------------------


def test_bug_13_typescript_abstract_method_signatures_extracted_and_diffed() -> None:
    """Bug 13: TypeScript abstract methods inside abstract classes are extracted and tracked by diff_public_symbols."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 14: Swift protocol_function_declaration extraction & visibility
# ---------------------------------------------------------------------------


def test_bug_14_swift_protocol_methods_extracted_with_inherited_visibility_and_diffed() -> None:
    """Bug 14: Swift protocol methods are extracted, inherit protocol visibility, and diff structurally."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 15: `_blank_cpp_export_macros` preserves real C/C++ typedef types
# ---------------------------------------------------------------------------


def test_bug_15_cpp_export_macro_blanking_preserves_api_export_typedef_types() -> None:
    """Bug 15: Real C/C++ typedef types matching API_*/EXPORT_*/DLL_* are preserved while true export macros are blanked."""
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

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 16: Rust `#[cfg(test)]` and private `mod` items visibility
# ---------------------------------------------------------------------------


def test_bug_16_rust_cfg_test_and_private_mod_items_not_public_or_boundary() -> None:
    """Bug 16: Rust items inside #[cfg(test)] or private mod blocks must not leak as public/boundary symbols."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 17: Rust trait default methods with lifetime bounds
# ---------------------------------------------------------------------------


def test_bug_17_rust_trait_default_method_with_lifetime_bounds_strips_body() -> None:
    """Bug 17: Rust trait default methods with lifetime bounds must not leak method bodies into trait signatures."""
    assert _looks_like_rust_lifetime_at("fn decode<'a, T: 'a>(&'a self, x: &'a str)", 17) is True
    assert _looks_like_rust_lifetime_at("{ msg: 'hello world' }", 7) is False
    assert _looks_like_rust_lifetime_at("let c = 'a';", 8) is False
    assert _looks_like_rust_lifetime_at("let c = '\\n';", 8) is False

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

    idx = AstGrepIndexer()
    trait_sym = next(s for s in idx.extract_symbols(Path("src/codec.rs"), rust_v1) if s.name == "Decoder")
    assert "trimmed" not in (trait_sym.signature or "")
    assert "fn decode<'a, T: 'a>(&'a self, input: &'a str) -> &'a str" in (trait_sym.signature or "")

    assert not diff_public_symbols(rust_v1, rust_v2_body, Path("src/codec.rs"))
    sig_diff = diff_public_symbols(rust_v1, rust_v2_sig, Path("src/codec.rs"))
    assert ("interface", "", "Decoder") in sig_diff.changed


# ---------------------------------------------------------------------------
# Bug 18: TS/JS exported destructuring with default values, nesting & rest
# ---------------------------------------------------------------------------


def test_bug_18_ts_js_exported_destructuring_with_defaults_nested_and_rest() -> None:
    """Bug 18: Exported JS/TS destructuring bindings with defaults, nesting, and rest patterns are extracted."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 19: CommonJS `module.exports = { fn: (x) => { ... } }` strips body
# ---------------------------------------------------------------------------


def test_bug_19_commonjs_module_exports_object_callable_strips_body() -> None:
    """Bug 19: Callables inside CommonJS `module.exports = { ... }` strip bodies to avoid false structural drift."""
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
    idx = AstGrepIndexer()
    syms = {s.name: s for s in idx.extract_symbols(Path("math.cjs"), cjs_v1)}
    assert "step" not in (syms["compute"].signature or "")
    assert "x + 1" not in (syms["quick"].signature or "")
    assert "a + b" not in (syms["calc"].signature or "")
    assert "yield" not in (syms["gen"].signature or "")

    assert not diff_public_symbols(cjs_v1, cjs_v2_body, Path("math.cjs"))

    cjs_v2_sig = cjs_v1.replace("compute: (x) =>", "compute: (x, scale) =>")
    diff_sig = diff_public_symbols(cjs_v1, cjs_v2_sig, Path("math.cjs"))
    assert ("function", "", "compute") in diff_sig.changed


# ---------------------------------------------------------------------------
# Bug 20: Kotlin/Swift qualified inheritance & TS/JS generator caller symbol
# ---------------------------------------------------------------------------


def test_bug_20_kotlin_swift_qualified_inheritance_and_ts_generator_caller() -> None:
    """Bug 20: Skip Kotlin/Swift package/module prefixes in user_type inheritance and resolve TS/JS generator callers."""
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


# ---------------------------------------------------------------------------
# Bug 21: FastAPI global `FastAPI(dependencies=[Depends(...)])` auth
# ---------------------------------------------------------------------------


def test_bug_21_fastapi_app_level_global_dependencies_auth() -> None:
    """Bug 21: Routes attached to FastAPI(dependencies=[...]) (and included routers) inherit app-level auth."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Review Finding 1: Rust lifetime heuristic must not break non-Rust strings
# ---------------------------------------------------------------------------


def test_review_finding_1_rust_lifetime_heuristic_scoped_and_safe_for_non_rust_strings() -> None:
    """Finding 1: Non-Rust single-quoted strings after '+' or ',' are never misclassified as Rust lifetimes."""
    assert _looks_like_rust_lifetime_at("title='Billing' + 'v2 ) API'", 18) is False
    assert _looks_like_rust_lifetime_at("tags=['v1', 'admin ) x']", 12) is False
    assert _looks_like_rust_lifetime_at("tags = ['a', 'hello { world']", 13) is False
    assert _looks_like_rust_lifetime_at("fn decode<'a, T: 'a>(&'a self, x: &'a str)", 17) is True

    hdr = _extract_header_signature(
        "export function format(tags = ['a', 'hello { world']): void {\n  const secret = 1;\n}",
        lang="typescript",
    )
    assert hdr == "export function format(tags = ['a', 'hello { world']): void"
    assert "secret" not in hdr

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Review Finding 2 (AST half): Rust #[cfg(test)], private mod, pub(self), pub use
# ---------------------------------------------------------------------------


def test_review_finding_2_rust_pub_self_cfg_test_constants_and_boundary_use_exports() -> None:
    """Finding 2: Rust pub(self) mods/items, cfg(all(test,...))/#![cfg(test)] consts/types, and non-pub use never leak."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Review Finding 3: C# where constraints before comma split + record class
# ---------------------------------------------------------------------------


def test_review_finding_3_csharp_where_constraints_and_record_class_controllers() -> None:
    """Finding 3: C# where constraints never pollute bases, and record/record class controllers inherit route & auth."""
    assert _extract_cs_base_names("BaseBox<T>(svc) where T : class, AdminControllerBase") == ("BaseBox",)
    assert _extract_cs_base_names("where T : class, AdminControllerBase, IMarker") == ()

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Review Finding 5: TS function/multiline types, chained ky.extend, class fields
# ---------------------------------------------------------------------------


def test_review_finding_5_ts_complex_typed_clients_chained_extend_and_modifierless_fields() -> None:
    """Finding 5: TS axios/ky clients handle =>/multiline types, chained .extend(), and modifier-less class fields."""
    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Review Finding 8: Kotlin generic annotations & string-masked auth decorators
# ---------------------------------------------------------------------------


def test_review_finding_8_kotlin_generic_annotations_and_string_masked_auth_decorators() -> None:
    """Finding 8: Kotlin generic annotations keep decorator groups intact; string literals never spoof @Public/@PermitAll."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Review Finding 9: FastAPI bottom-up transitive include_router auth fixpoint
# ---------------------------------------------------------------------------


def test_review_finding_9_fastapi_bottom_up_transitive_include_router_auth_and_cycles() -> None:
    """Finding 9: Bottom-up include_router chains propagate auth transitively and cyclic graphs terminate cleanly."""
    idx = AstGrepIndexer()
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
