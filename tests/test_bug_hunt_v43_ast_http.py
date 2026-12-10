"""Regression tests for v0.43 bug hunt: Track 3 AST, Polyglot Extraction & Constants/References (Bugs 13, 14, 16-23)."""

from __future__ import annotations

from pathlib import Path

from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    diff_public_symbols,
    public_symbol_map,
)
from eidos.core.index.ast_http import (
    _extract_polyglot_http_requests,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.ast_http_expr import _extract_class_preamble, _extract_ts_http_method
from eidos.core.index.ast_indexer import AstGrepIndexer
from eidos.core.index.ast_preprocess import (
    _blank_cpp_export_macros,
    _extract_header_signature,
    _extract_ts_exported_names,
    _is_inline_type_brace,
    blank_comments_outside_strings,
)
from eidos.core.index.ast_references import extract_callee_leaf, extract_polyglot_references

# ---------------------------------------------------------------------------
# Bug 13: TS/JS local aliased exports vs barrel re-exports
# ---------------------------------------------------------------------------


def test_bug_13_ts_js_aliased_exports_preserve_local_visibility_and_clean_barrel_diff() -> None:
    """Bug 13: Local aliased TS/JS exports keep local declarations public/boundary without polluting barrel re-exports."""
    idx = AstGrepIndexer()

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


# ---------------------------------------------------------------------------
# Bug 14: `_is_inline_type_brace` on curried arrow types of generic functions
# ---------------------------------------------------------------------------


def test_bug_14_ts_curried_arrow_inline_object_return_type_on_generic_functions() -> None:
    """Bug 14: Curried arrow types on generic TS functions must not mistake outer `=>` for generic closing `>`."""
    assert _is_inline_type_brace("export function make<T>(x: T): (a: T) => (b: number) =>") is True
    assert _is_inline_type_brace("export const fn: <T>(a: T) => (b: number) =>") is True
    assert _is_inline_type_brace("export const fn: <T>(a: T) => <U>(b: U) =>") is True
    # Negative: actual arrow implementation bodies must return False
    assert _is_inline_type_brace("export const fn = <T>(a: T) => (b: number) =>") is False
    assert _is_inline_type_brace("export const fn = <T>(a: T) =>") is False

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 16: `_blank_cpp_export_macros` preserves names before single `:`
# ---------------------------------------------------------------------------


def test_bug_16_cpp_export_macro_preserves_names_before_single_colon() -> None:
    """Bug 16: C++ class/enum/constructor names before single `:` must not be blanked, while `::` return types still blank."""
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

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 17: `_blank_cpp_export_macros` preserves opaque pointer/const/multi-alias typedefs
# ---------------------------------------------------------------------------


def test_bug_17_cpp_opaque_pointer_const_and_multi_alias_typedefs() -> None:
    """Bug 17: Preserve opaque C/C++ typedef tags with cv-qualifiers, pointers, and comma-separated alias declarators."""
    src = (
        "typedef struct API_CTX *api_ctx_t;\n"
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
    assert "typedef struct API_CTX api_ctx_multi_t, *api_ctx_ptr_t;" in blanked
    assert "typedef const struct API_CTX *api_ctx_const_ptr_t;" in blanked
    assert "typedef volatile struct API_CTX *api_ctx_volatile_t, **api_ctx_volatile_pp_t;" in blanked
    assert "typedef const volatile struct API_CTX api_ctx_cv_t, * const api_ctx_cv_ptr_t;" in blanked
    assert "typedef enum API_STATUS api_status_t, *api_status_ptr_t;" in blanked
    assert "typedef const union API_VAL *api_val_t;" in blanked
    # Negative: real export macro before struct body is still blanked
    assert "MY_API" not in blanked
    assert "RealBody" in blanked

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 18: TS `as const` / `as Method` / `satisfies` on fetch/axios method
# ---------------------------------------------------------------------------


def test_bug_18_ts_fetch_and_axios_method_type_assertions() -> None:
    """Bug 18: TS `as const` / `as Method` / `satisfies` on fetch/axios `method` options must not regress to GET."""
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

    idx = AstGrepIndexer()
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


# ---------------------------------------------------------------------------
# Bug 19: `_extract_class_preamble` with TS generic decorators containing inline object types
# ---------------------------------------------------------------------------


def test_bug_19_nestjs_preamble_with_generic_inline_object_decorators() -> None:
    """Bug 19: TS generic decorators with inline object types (`@ApiSchema<{ id: string }>()`) must not truncate preambles."""
    idx = AstGrepIndexer()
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

    # Direct preamble verification confirms full decorator retention without cross-class bleed
    cleaned = blank_comments_outside_strings(src, ".ts")
    cls_syms = [s for s in idx.extract_symbols(Path("orders.controller.ts"), src) if s.kind == "class"]
    by_name = {s.name: s for s in cls_syms}
    orders_pre = _extract_class_preamble(cleaned, by_name["OrdersController"], cls_syms, is_ts=True)
    assert '@Controller("v1/orders")' in orders_pre
    assert "@UseGuards(JwtGuard)" in orders_pre
    assert "@ApiSchema<" in orders_pre
    public_pre = _extract_class_preamble(cleaned, by_name["PublicController"], cls_syms, is_ts=True)
    assert '@Controller("v1/public")' in public_pre
    assert "BillingGuard" not in public_pre
    assert "isSmall" not in public_pre


# ---------------------------------------------------------------------------
# Bug 20: `extract_callee_leaf` nested turbofish generics
# ---------------------------------------------------------------------------


def test_bug_20_extract_callee_leaf_nested_turbofish_generics() -> None:
    """Bug 20: `extract_callee_leaf` must strip nested turbofish/generic arguments cleanly."""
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


# ---------------------------------------------------------------------------
# Bug 21: Qualified generic base types preserve `type_ref` entries
# ---------------------------------------------------------------------------


def test_bug_21_qualified_generic_base_preserves_type_ref_and_skips_prefixes() -> None:
    """Bug 21: `skip_prefix` walk must stop at generic type-argument boundaries so type args emit `type_ref`."""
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


# ---------------------------------------------------------------------------
# Bug 22: `enclosing_caller_symbol` for TS abstract class, Swift protocol, Rust trait
# ---------------------------------------------------------------------------


def test_bug_22_enclosing_caller_symbol_ts_abstract_swift_protocol_rust_trait() -> None:
    """Bug 22: Resolve enclosing caller symbols inside TS abstract classes, Swift protocols, and Rust traits."""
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


# ---------------------------------------------------------------------------
# Bug 23: Private constants/types must not shadow later public ones
# ---------------------------------------------------------------------------


def test_bug_23_private_constant_or_type_does_not_shadow_later_public_symbol() -> None:
    """Bug 23: `_append_sym` must only record `seen_top` after confirming `sym.is_public`."""
    idx = AstGrepIndexer()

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
