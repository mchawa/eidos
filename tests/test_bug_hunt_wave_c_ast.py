"""Regression tests for Wave C AST symbol extraction, visibility, ast_diff, test spans, and HTTP topology (C11-C22)."""

from __future__ import annotations

from pathlib import Path, PureWindowsPath

from eidos.core.index.ast.indexer import extract_test_file_cache_payload, get_ast_indexer
from eidos.core.index.ast.lexers import _extract_sfc_script_blocks, blank_comments_outside_strings
from eidos.core.index.ast.php import extract_php_imports
from eidos.core.index.ast.test_spans import iter_test_function_spans, scan_and_strip_ts_calls
from eidos.core.index.ast.visibility import _extract_ts_exported_names
from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    classify_design_changes,
    diff_public_symbols,
    has_structural_changes,
    public_symbol_map,
)


def test_c11_java_and_csharp_constructor_extraction_and_diff() -> None:
    """C11: Java and C# constructor_declaration signature changes are extracted and flagged by ast_diff."""
    idx = get_ast_indexer()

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


def test_c12_typescript_namespace_scope_and_visibility() -> None:
    """C12: TS namespaces extract parent scopes, hide private namespace exports, and expose export declare namespaces."""
    idx = get_ast_indexer()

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


def test_c13_sfc_script_scanner_strings_templates_regexes_and_comments() -> None:
    """C13: Vue/Svelte <script> scanner ignores </script> inside strings, template literals, regexes, and comments."""
    idx = get_ast_indexer()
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


def test_c14_commonjs_aliased_direct_and_anonymous_default_exports() -> None:
    """C14: CommonJS aliased/direct exports and anonymous export default callables detect breaking signature changes."""
    idx = get_ast_indexer()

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


def test_c17_enum_members_and_public_struct_dataclass_class_fields_diff() -> None:
    """C17: Removing or altering public enum members or struct/dataclass/TypedDict/TS class fields is structural."""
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


def test_c19_python_unittest_camelcase_test_methods() -> None:
    """C19: Python unittest camelCase test methods (def testLogin(self):) are discovered by test_spans."""
    idx = get_ast_indexer()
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


def test_c20_nextjs_app_router_destructured_reexport_and_root_route() -> None:
    """C20: Next.js App Router supports Auth.js destructured exports, export aliases, re-exports, and root app/route.ts."""
    idx = get_ast_indexer()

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


def test_c21_http_false_positives_bare_httpx_and_ts_request() -> None:
    """C21: Eliminate TS non-router false positives, support bare httpx/requests clients, and handle client.request()."""
    idx = get_ast_indexer()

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


def test_c22_ast_edge_cases() -> None:
    """C22: Ruby private/protected :sym, HCL // & /* */ comments, PHP __DIR__, TS export import require, node:test skip, theme.ts comments."""
    idx = get_ast_indexer()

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
    imps_win = extract_php_imports(PureWindowsPath("C:\\repo\\src\\a.php"), php_src)
    assert "./helper.php" in imps_win
    assert all("C:" not in i for i in imps_win)

    # 4. TS `export import x = require('./x')` extracted by extract_imports
    ts_imp = "export import x = require(\"./x\");\nexport import y = require('./y');\nexport import ns = Foo.Bar;\n"
    assert idx.extract_imports("src/reexp.ts", ts_imp) == ["./x", "./y"]

    # 5. `node:test` `{ skip: true }` / `{ skip: "reason" }` / `{ todo: true }` filtered out
    inv_p = "INV" + "-NODE"
    node_test_src = (
        'import test, { describe, it } from "node:test";\n'
        'test("skipped bool", { skip: true }, () => {\n'
        f"  // {inv_p}-SKIP-1\n"
        "});\n"
        'test("skipped msg", { skip: "not ready" }, () => {\n'
        f"  // {inv_p}-SKIP-2\n"
        "});\n"
        'test("todo test", { todo: true }, () => {\n'
        f"  // {inv_p}-TODO-1\n"
        "});\n"
        'describe("skipped suite", { skip: true }, () => {\n'
        '  it("nested in skipped", () => {\n'
        f"    // {inv_p}-NEST-1\n"
        "  });\n"
        "});\n"
        'test("active false", { skip: false }, () => {\n'
        f"  // {inv_p}-ACT-1\n"
        "});\n"
    )
    node_titles = {name for name, _, _, _ in iter_test_function_spans("tests/node.test.ts", node_test_src)}
    assert node_titles == {"active false"}
    stripped, active_titles, _ = scan_and_strip_ts_calls(node_test_src)
    assert active_titles == {"active false"}
    assert f"{inv_p}-SKIP-1" not in stripped
    assert f"{inv_p}-SKIP-2" not in stripped
    assert f"{inv_p}-TODO-1" not in stripped
    assert f"{inv_p}-NEST-1" not in stripped
    assert f"{inv_p}-ACT-1" in stripped
    fn_map, file_toks, _, _ = extract_test_file_cache_payload("tests/node.test.ts", node_test_src, idx)
    assert fn_map == {"active false": [f"{inv_p}-ACT-1"]}
    assert file_toks == [f"{inv_p}-ACT-1"]

    # 6. Comment-only edits in `theme.ts` / `tokens.js` classify as `body_only`, not `token`
    theme_v1 = '// v1 comment\nexport const PRIMARY = "#112233";\n/* block v1 */\n'
    theme_cmt = '// v2 comment\nexport const PRIMARY = "#112233";\n/* block v2 */\n'
    theme_v2 = '// v1 comment\nexport const PRIMARY = "#445566";\n/* block v1 */\n'
    assert classify_design_changes(theme_v1, theme_cmt, "src/theme.ts") == ("body_only", [])
    assert classify_design_changes(theme_v1, theme_cmt, "src/tokens.js") == ("body_only", [])
    assert classify_design_changes(theme_v1, theme_v2, "src/theme.ts")[0] == "token"


def test_c11_to_c22_edge_branches() -> None:
    """Cover edge branches across SFC lexing, CJS/namespace visibility, test spans, ast_diff, HCL, PHP, and HTTP."""
    from eidos.core.index.ast.iac import _compact_hcl_expr
    from eidos.core.index.ast.visibility import _ts_exported_class_expr_name
    from eidos.core.index.http.expr import _collect_ts_declared_routers, _is_ts_router_receiver_name, _parse_sg_root

    idx = get_ast_indexer()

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

    # 3. CJS named default function, parenthesized arrow default, variable alias, and anonymous default in namespace skipped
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
    from eidos.core.index.http.expr import (
        _eval_url_expr,
        _normalize_cs_empty_raw_strings,
        _scan_quoted_token_end,
        _scan_triple_token_end,
        _skip_cs_verbatim_string,
    )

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
