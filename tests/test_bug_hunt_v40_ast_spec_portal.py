"""Regression tests for v0.40 functional bug hunt: AST, Spec Validation, Boundaries, Parity & Portal Backend."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from eidos.core.index.ast_diff import classify_design_changes, has_structural_changes
from eidos.core.index.ast_http import extract_http_endpoints_with_metadata
from eidos.core.index.ast_http_expr import (
    _extract_balanced_brace_body,
    _extract_js_object_prop_value,
    _split_top_level_plus,
)
from eidos.core.index.ast_indexer import AstGrepIndexer
from eidos.core.index.ast_preprocess import (
    _extract_header_signature,
    _looks_like_rust_lifetime_at,
    _skip_rust_raw_string,
)
from eidos.core.index.ast_references import extract_callee_leaf, extract_polyglot_references
from eidos.core.index.ast_test_spans import iter_test_function_spans
from eidos.core.index.graph_index import ArchitecturalIndex
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.core.spec.models import SpecDocument
from eidos.core.spec.source_contract_parity import (
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.validator import SpecValidator, ValidationReport
from eidos.portal.builder import _build_chunked_bootstrap_payload, build_static_portal
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid import _extract_or_generate_flow_mermaid, _sanitize_mermaid_block


def _inv(suffix: str) -> str:
    """Build synthetic invariant IDs without triggering orphan invariant scans."""
    return f"{'INV'}-{suffix}"


def _write_minimal_eidos(eidos_dir: Path) -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme System\nstatus: active\narchetypes: [service]\n---\n= Acme\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-ACME\ntitle: Acme Arch\nstatus: active\nc4_context:\n  actors: []\n---\n= Arch\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Wave 4: Polyglot AST, Test Spans & HTTP Extraction (Bugs 4.1 - 4.8)
# ---------------------------------------------------------------------------


def test_bug_4_1_rust_pub_crate_and_multi_qualifier_visibility() -> None:
    """Bug 4.1: Rust pub(crate)/pub(super) and multi-qualifier pub unsafe extern 'C' fn must be public."""
    idx = AstGrepIndexer()
    code = (
        "pub(crate) fn crate_fn(x: i32) -> i32 { x }\n"
        "pub(super) fn super_fn() {}\n"
        'pub unsafe extern "C" fn ffi_call() {}\n'
        "pub async unsafe fn async_unsafe_fn() {}\n"
        "pub(crate) const CRATE_MAX: usize = 64;\n"
        "pub(crate) type CrateAlias = u64;\n"
        "fn private_helper() {}\n"
    )
    syms = idx.extract_symbols(Path("lib.rs"), code)
    by_name = {s.name: s for s in syms}
    for name in ("crate_fn", "super_fn", "ffi_call", "async_unsafe_fn", "CRATE_MAX", "CrateAlias"):
        assert name in by_name, f"Missing symbol {name}: {list(by_name)}"
        assert by_name[name].is_public is True, f"{name} should be public"
    assert by_name["private_helper"].is_public is False


def test_bug_4_2_multiline_python_star_args_kwargs_structural_change() -> None:
    """Bug 4.2: Removing multiline `*,`, `*args`, or `**kwargs` in Python must trigger structural change."""
    old_py = (
        "def process(\n    user_id: str,\n    *,\n    *args: int,\n    **kwargs: str,\n) -> bool:\n    return True\n"
    )
    new_py = "def process(\n    user_id: str,\n) -> bool:\n    return True\n"
    changed, reasons = has_structural_changes(old_py, new_py, Path("src/service.py"))
    assert changed is True
    assert reasons


def test_bug_4_3_spring_nestjs_fastapi_auth_enrichment_does_not_steal_next_guard() -> None:
    """Bug 4.3: Public endpoints with param annotations or nested parens must not steal auth from next endpoint."""
    idx = AstGrepIndexer()

    # FastAPI with 2-level nested parentheses before next admin endpoint
    fastapi_code = (
        "from fastapi import FastAPI, Depends, Query\n"
        "app = FastAPI()\n"
        "@app.get('/public')\n"
        "def public_ep(\n"
        "    limit: int = Query(default=get_default()),\n"
        "):\n"
        "    return {'ok': True}\n"
        "@app.get('/admin')\n"
        "def admin_ep(user=Depends(require_admin)):\n"
        "    return {'ok': True}\n"
    )
    fa_eps = extract_http_endpoints_with_metadata(idx, Path("api.py"), fastapi_code)
    fa_by_path = {ep.path: ep for ep in fa_eps}
    assert fa_by_path["/public"].auth_mode == "unannotated"
    assert fa_by_path["/public"].auth_policies == ()
    assert fa_by_path["/public"].auth_roles == ()
    assert fa_by_path["/admin"].auth_mode == "authorize"

    # Spring with @PathVariable on public endpoint followed by @PreAuthorize on next
    spring_code = (
        "@RestController\n"
        "public class UsersController {\n"
        '    @GetMapping("/public/{id}")\n'
        "    public String getPublic(\n"
        "        @PathVariable String id\n"
        "    ) {\n"
        '        return "ok";\n'
        "    }\n"
        "    @PreAuthorize(\"hasRole('ADMIN')\")\n"
        '    @GetMapping("/admin")\n'
        '    public String getAdmin() { return "secret"; }\n'
        "}\n"
    )
    sp_eps = extract_http_endpoints_with_metadata(idx, Path("UsersController.java"), spring_code)
    sp_pub = next(ep for ep in sp_eps if "public" in ep.path)
    sp_adm = next(ep for ep in sp_eps if "admin" in ep.path)
    assert sp_pub.auth_mode == "unannotated"
    assert sp_pub.auth_policies == ()
    assert sp_pub.auth_roles == ()
    assert sp_adm.auth_mode == "authorize"

    # NestJS with @Param on public endpoint followed by @UseGuards on next
    nest_code = (
        "@Controller('users')\n"
        "export class UsersController {\n"
        "  @Get('public/:id')\n"
        "  getPublic(\n"
        "    @Param('id') id: string,\n"
        "  ) {\n"
        "    return id;\n"
        "  }\n"
        "  @UseGuards(AdminGuard)\n"
        "  @Get('admin')\n"
        "  getAdmin() { return 'secret'; }\n"
        "}\n"
    )
    ns_eps = extract_http_endpoints_with_metadata(idx, Path("users.controller.ts"), nest_code)
    ns_pub = next(ep for ep in ns_eps if "public" in ep.path)
    ns_adm = next(ep for ep in ns_eps if "admin" in ep.path)
    assert ns_pub.auth_mode == "unannotated"
    assert ns_pub.auth_policies == ()
    assert ns_pub.auth_roles == ()
    assert ns_adm.auth_mode == "authorize"


def test_bug_4_4_4_5_4_6_csharp_at_dollar_python_add_api_route_and_spring_request_mapping() -> None:
    """Bugs 4.4, 4.5, 4.6: C# @$\"...\" strings, Python add_api_route, and Spring method @RequestMapping."""
    idx = AstGrepIndexer()

    # Bug 4.4: C# @$"..." interpolated verbatim strings
    cs_code = (
        '[Route(@$"api/[controller]")]\n'
        "public class UsersController {\n"
        '    [HttpGet(@$"{id}")]\n'
        '    public string Get(int id) => "ok";\n'
        "}\n"
    )
    cs_syms = {s.name: s for s in idx.extract_symbols(Path("UsersController.cs"), cs_code)}
    assert cs_syms["UsersController"].is_public is True
    assert cs_syms["Get"].is_public is True
    cs_eps = extract_http_endpoints_with_metadata(idx, Path("UsersController.cs"), cs_code)
    assert any(ep.method == "GET" and "/api/users/{*}" in ep.path for ep in cs_eps), cs_eps

    # Bug 4.5: Python add_api_route / add_route without '@' or 'Route('
    py_routes = (
        "def list_users():\n"
        "    return []\n"
        'app.add_api_route("/api/users", list_users, methods=["GET"])\n'
        'app.add_route("/api/health", list_users, methods=["POST"])\n'
    )
    py_eps = extract_http_endpoints_with_metadata(idx, Path("routes.py"), py_routes)
    routes = {(ep.method, ep.path) for ep in py_eps}
    assert ("GET", "/api/users") in routes
    assert ("POST", "/api/health") in routes

    # Bug 4.6: Spring method-level @RequestMapping near top of controller must NOT hijack class prefix
    spring_code = (
        "@RestController\n"
        "public class OrderController {\n"
        '    @RequestMapping(value = "/users", method = RequestMethod.GET)\n'
        "    public String list() { return null; }\n"
        '    @PostMapping("/orders")\n'
        "    public String create() { return null; }\n"
        "}\n"
    )
    sp_eps = extract_http_endpoints_with_metadata(idx, Path("OrderController.java"), spring_code)
    sp_routes = {(ep.method, ep.path) for ep in sp_eps}
    assert ("GET", "/users") in sp_routes
    assert ("POST", "/orders") in sp_routes
    assert all("/users/users" not in ep.path and "/users/orders" not in ep.path for ep in sp_eps)


def test_bug_4_7_test_spans_disabled_skipped_parameterized_and_python_string_guard() -> None:
    """Bug 4.7: Skip Java @Disabled, C# [Ignore], TS describe.skip; keep @ParameterizedTest; ignore '@Test' in py strings."""
    inv_dis = _inv("ORD-DISABLED-1")
    inv_param = _inv("ORD-PARAM-2")
    inv_skip = _inv("SKIP-TS-3")
    inv_cs_skip = _inv("CS-SKIP-4")
    inv_py_str = _inv("PY-HELPER-5")

    java_code = (
        "class OrderTest {\n"
        '    @Disabled("broken")\n'
        "    @Test\n"
        f"    void testDisabled() {{ /* {inv_dis} */ }}\n"
        "    @ParameterizedTest\n"
        f"    void validates(String s) {{ /* {inv_param} */ }}\n"
        "}\n"
    )
    java_spans = iter_test_function_spans(Path("OrderTest.java"), java_code)
    java_names = {name for name, _, _, _ in java_spans}
    assert not any("testDisabled" in n for n in java_names), java_spans
    assert any("validates" in n for n in java_names), java_spans

    cs_code = (
        "public class OrderTests {\n"
        '    [Fact, Ignore("wip")]\n'
        f"    public void SkippedTest() {{ /* {inv_cs_skip} */ }}\n"
        "    [Fact]\n"
        "    public void ActiveTest() { }\n"
        "}\n"
    )
    cs_spans = iter_test_function_spans(Path("OrderTests.cs"), cs_code)
    cs_names = {name for name, _, _, _ in cs_spans}
    assert not any("SkippedTest" in n for n in cs_names), cs_spans
    assert any("ActiveTest" in n for n in cs_names), cs_spans

    ts_code = (
        'describe.skip("disabled suite", () => {\n'
        f'  it("should not bind {inv_skip}", () => {{}});\n'
        "});\n"
        'describe("active suite", () => {\n'
        '  it("active test", () => {});\n'
        "});\n"
    )
    ts_spans = iter_test_function_spans(Path("orders.test.ts"), ts_code)
    ts_names = {name for name, _, _, _ in ts_spans}
    assert not any(inv_skip in n for n in ts_names), ts_spans
    assert any("active test" in n for n in ts_names), ts_spans

    py_helper = f'def make_java_sample():\n    # {inv_py_str}\n    return "@Test\\nvoid f() {{}}"\n'
    py_spans = iter_test_function_spans(Path("helper.py"), py_helper)
    assert py_spans == []


def test_bug_4_8_ts_abstract_enum_vue_props_rust_raw_ts_regex_axios_and_refs() -> None:
    """Bug 4.8: TS abstract/enum/function*, Vue defineProps<>, Rust raw strings, TS regex, Axios options & refs."""
    idx = AstGrepIndexer()

    # 1. TS abstract class / enum / generator function + private methods on non-exported abstract class
    ts_code = (
        "export abstract class BaseService {\n"
        "  abstract run(): void;\n"
        "}\n"
        "export enum Status { Open = 1 }\n"
        "export function* streamItems() { yield 1; }\n"
        "abstract class InternalBase {\n"
        "  secretMethod(): void {}\n"
        "}\n"
    )
    ts_syms = idx.extract_symbols(Path("service.ts"), ts_code)
    by_name = {s.name: s for s in ts_syms}
    assert by_name["BaseService"].is_public is True
    assert by_name["Status"].is_public is True
    assert by_name["streamItems"].is_public is True
    assert by_name["secretMethod"].parent_symbol == "InternalBase"
    assert by_name["secretMethod"].is_public is False

    # 2. Vue defineProps<{ items: Array<string>; onClick: (id: string) => void }>() + quoted/escaped literal + runtime object
    old_vue = (
        '<script setup lang="ts">\n'
        "const props = defineProps<{\n"
        '  label: "a\\"b";\n'
        "  items: Array<string>;\n"
        "  onClick: (id: string) => void;\n"
        "}>();\n"
        "</script>\n"
    )
    new_vue = (
        '<script setup lang="ts">\n'
        "const props = defineProps<{\n"
        '  label: "a\\"b";\n'
        "  items: Array<number>;\n"
        "  onClick: (id: string) => void;\n"
        "}>();\n"
        "</script>\n"
    )
    kind, details = classify_design_changes(old_vue, new_vue, Path("List.vue"))
    assert kind != "body_only", (kind, details)
    changed, _ = has_structural_changes(old_vue, new_vue, Path("List.vue"))
    assert changed is True
    rt_changed, _ = has_structural_changes(
        '<script setup>\ndefineProps({ count: { type: Number, label: "x\\"y" } });\n</script>\n',
        '<script setup>\ndefineProps({ count: { type: String, label: "x\\"y" } });\n</script>\n',
        Path("Counter.vue"),
    )
    assert rt_changed is True

    # 3. Rust raw string r#"say "hi"#; & lifetime heuristics & header signature edge cases
    rust_code = (
        'fn build() -> &\'static str { r#"say "hi"# }\n'
        '// #[get("/api/commented_out")]\n'
        "fn dead_fn() {}\n"
        '#[get("/api/live")]\n'
        "fn live_fn() {}\n"
    )
    rs_eps = extract_http_endpoints_with_metadata(idx, Path("routes.rs"), rust_code)
    rs_paths = {ep.path for ep in rs_eps}
    assert "/api/live" in rs_paths
    assert "/api/commented_out" not in rs_paths
    assert _looks_like_rust_lifetime_at("&'a str", 1) is True
    assert _looks_like_rust_lifetime_at("mut 'a", 4) is True
    assert _looks_like_rust_lifetime_at("x: 'a", 3) is True
    assert _looks_like_rust_lifetime_at(" 'a", 1) is True
    assert _looks_like_rust_lifetime_at("'http://example.com'", 0) is False
    assert _skip_rust_raw_string("", 0) == -1
    assert _skip_rust_raw_string('br#"ok"#', 0) == 8
    hdr = _extract_header_signature(
        "/* leading\n * multiline\n */\nexport function get(): { ok: boolean } {\n  return { ok: true };\n}"
    )
    assert "ok: boolean" in hdr and "return" not in hdr

    # 4. TS regex literal `/\/*/` (plus character class `[/*]` & escape) must not swallow subsequent fetch("/api/users")
    ts_fetch = 'const re = /\\/*[a/\\]]/g;\nexport async function load() { return fetch("/api/users"); }\n'
    fetch_reqs = [s.name for s in idx.extract_http_requests(Path("client.ts"), ts_fetch)]
    assert any("/api/users" in name for name in fetch_reqs), fetch_reqs

    # 5. Axios nested headers + baseURL, template URL, nested/quoted generics, and expression helpers
    axios_code = (
        'const api = axios.create({ headers: { "X-App": "demo" }, baseURL: "/api/v1" });\n'
        'export const listUsers = () => api.get<Array<User>>("/users");\n'
        'export const listItems = () => api.get<"ok\\"1">("/items");\n'
        'export const getUser = (userId: string) => axios({ method: "GET", url: `/api/v1/users/${userId}` });\n'
    )
    ax_reqs = [s.name for s in idx.extract_http_requests(Path("apiClient.ts"), axios_code)]
    assert any("/api/v1/users" in name for name in ax_reqs), ax_reqs
    assert any("/api/v1/items" in name for name in ax_reqs), ax_reqs
    assert any("/api/v1/users/{*}" in name for name in ax_reqs), ax_reqs
    assert _split_top_level_plus('("a\\" + b") + c') == ['("a\\" + b")', "c"]
    assert _extract_balanced_brace_body("nope", 0) == ("", -1)
    assert _extract_balanced_brace_body('{ a: "x\\"}" }', 0)[0].strip() == 'a: "x\\"}"'
    assert _extract_balanced_brace_body("{ unclosed", 0)[1] == 10
    assert _extract_js_object_prop_value("{ a: 1 }", "missing") == ""
    assert _extract_js_object_prop_value('{ url: fn("a\\",b"), extra: 1 }', "url") == 'fn("a\\",b")'

    # 6. Go generic receiver, Rust impl type, and ast_references nested generics / interface inheritance
    go_code = "type Box[T any] struct{}\nfunc (b *Box[T]) Get() T { var z T; return z }\n"
    go_syms = {s.name: s for s in idx.extract_symbols(Path("box.go"), go_code)}
    assert go_syms["Get"].parent_symbol == "Box"

    assert extract_callee_leaf("api.get<Array<Map<string, User>>>") == "get"
    ts_iface_refs = extract_polyglot_references(
        Path("iface.ts"),
        "export interface BillingAdmin extends BaseAdmin, Auditable { run(): void; }\n",
    )
    ref_names = {r.referenced_symbol for r in ts_iface_refs}
    assert "BaseAdmin" in ref_names and "Auditable" in ref_names


# ---------------------------------------------------------------------------
# Wave 5: Spec Validation, Boundaries & Contract Parity (Bugs 5.1 - 5.5)
# ---------------------------------------------------------------------------


def test_bug_5_1_and_5_2_validator_st_size_cache_invalidation_and_prose_adoc_strings(tmp_path: Path) -> None:
    """Bugs 5.1 & 5.2: Cache invalidates on st_size even with same mtime_ns; prose '.adoc' strings not broken refs."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)

    # Bug 5.2: prose rationale ending in `.adoc` must NOT trigger broken reference
    sys_file = ed / "system.adoc"
    sys_file.write_text(
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme System\n"
        "status: active\n"
        "archetypes: [service]\n"
        "decisions:\n"
        "  - id: DEC-META-1\n"
        "    title: Centralize Metadata\n"
        "    decision: Keep top-level metadata in system.adoc\n"
        "    rationale: Avoids scattering metadata outside system.adoc\n"
        "---\n= Acme\n",
        encoding="utf-8",
    )
    v = SpecValidator()
    r1 = v.validate_directory(ed)
    assert r1.is_clean, (r1.schema_errors, r1.broken_references)

    # Bug 5.1: Overwrite with invalid status of DIFFERENT byte size but IDENTICAL mtime_ns
    orig_stat = sys_file.stat()
    sys_file.write_text(
        sys_file.read_text(encoding="utf-8").replace("status: active", "status: TOTALLY_INVALID_STATUS_LONGER"),
        encoding="utf-8",
    )
    os.utime(sys_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

    r2 = v.validate_directory(ed)
    assert r2.is_clean is False
    assert r2.schema_errors


def test_bug_5_3_boundary_validator_component_ratchet_and_allowed_import_exclusion(tmp_path: Path) -> None:
    """Bug 5.3: Component ratchet baseline works when allow lists containers; allowed imports excluded from obs_rem."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "components").mkdir(parents=True)
    (repo / "src" / "a").mkdir(parents=True)
    (repo / "src" / "b").mkdir(parents=True)
    (repo / "src" / "c").mkdir(parents=True)

    (ed / "architecture" / "system-architecture.adoc").write_text(
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-ACME\n"
        "title: Acme Arch\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "import_boundaries:\n"
        "  ratchet_baseline:\n"
        "    - source: CMP-A\n"
        "      target: CMP-BAD\n"
        "      max_imports: 2\n"
        "    - source: CMP-A\n"
        "      target: CNT-2\n"
        "      max_imports: 2\n"
        "    - source: CMP-OK\n"
        "      target: CMP-BAD\n"
        "      max_imports: 1\n"
        "---\n= Arch\n",
        encoding="utf-8",
    )
    for cid, sp in (("CNT-1", "src/a"), ("CNT-2", "src/b"), ("CNT-3", "src/c")):
        (ed / "architecture" / "containers" / f"{cid.lower()}.adoc").write_text(
            f"---\ntype: tech/container\nid: {cid}\ntitle: {cid}\nstatus: active\ncontainer_type: service\nruntime: Python 3.12\nsource_path: [{sp}]\n---\n= {cid}\n",
            encoding="utf-8",
        )
    (ed / "architecture" / "components" / "cmp_a.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-A\n"
        "title: A\n"
        "status: active\n"
        "container: CNT-1\n"
        "source_path: [src/a]\n"
        "import_boundary:\n"
        "  allow: [CNT-2]\n"
        "---\n= A\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "cmp_ok.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-OK\ntitle: OK\nstatus: active\ncontainer: CNT-2\nsource_path: [src/b]\n---\n= OK\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "cmp_bad.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-BAD\ntitle: Bad\nstatus: active\ncontainer: CNT-3\nsource_path: [src/c]\n---\n= Bad\n",
        encoding="utf-8",
    )
    (repo / "src" / "b" / "ok.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "src" / "c" / "bad.py").write_text("Y = 2\n", encoding="utf-8")
    (repo / "src" / "a" / "main.py").write_text(
        "from src.b.ok import X\nfrom src.c.bad import Y\nZ = X + Y\n",
        encoding="utf-8",
    )

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
    finally:
        idx.close()

    violations, shrink = evaluate_import_boundaries(ed, repo_root=repo)
    assert violations == [], f"Unexpected false-positive violations: {violations}"
    # 1 import to CMP-BAD vs max_imports: 2 -> shrink candidate must lower to 1 (NOT 2)
    assert any(s.get("target") == "CMP-BAD" and s.get("observed_imports") == 1 for s in shrink), shrink
    # Allowed import from CMP-A -> CNT-2 must NOT count as disallowed remaining debt (observed_imports == 0 -> remove_entry)
    assert any(
        s.get("source") == "CMP-A" and s.get("target") == "CNT-2" and s.get("observed_imports") == 0 for s in shrink
    ), shrink
    # Remaining ratchet on CMP-OK (no import_boundary declared) also shrinks to 0 cleanly
    assert any(
        s.get("source") == "CMP-OK" and s.get("target") == "CMP-BAD" and s.get("observed_imports") == 0 for s in shrink
    ), shrink


def test_bug_5_4_surface_validator_fenced_h2_heading(tmp_path: Path) -> None:
    """Bug 5.4: `== Heading` inside fenced code block in Public Surface must not truncate section."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "components").mkdir(parents=True)
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "mod.py").write_text("def real_fn() -> int:\n    return 1\n", encoding="utf-8")

    (ed / "architecture" / "containers" / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: [src]\n---\n= Core\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "components" / "mod.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: [src/mod.py]\n"
        "---\n"
        "= Mod\n\n"
        "== Public Surface\n\n"
        "[source,asciidoc]\n"
        "----\n"
        "== Example Heading Inside Code Block\n"
        "`fake_example_fn()`\n"
        "----\n\n"
        "* `real_fn()`\n"
        "* `deleted_phantom_fn()`\n",
        encoding="utf-8",
    )

    report = SpecValidator().validate_directory(ed)
    all_msgs = "\n".join(
        [*report.broken_references, *report.warnings, *(msg for msgs in report.schema_errors.values() for msg in msgs)]
    )
    assert "fake_example_fn" not in all_msgs
    assert "deleted_phantom_fn" in all_msgs


def test_bug_5_5_contract_parity_trpc_java_rest_openapi_jsonschema_graphql_mcp_dtcg_mermaid(tmp_path: Path) -> None:
    """Bug 5.5: Contract parity across tRPC, Java default methods, Flask/Next REST, OpenAPI x-*, JSON Schema, GraphQL, MCP, DTCG, Mermaid."""
    # 1. tRPC multiline procedure + z.object({...}) + quoted/escaped strings must be detected when undocumented
    trpc_file = tmp_path / "router.ts"
    trpc_file.write_text(
        "export const appRouter = router({\n"
        '  meta: "a, \\"b\\"",\n'
        "  createOrder: publicProcedure\n"
        '    .input(z.object({ amount: z.number(), note: "x\\"y" }))\n'
        "    .mutation(async ({ input }) => input),\n"
        "});\n",
        encoding="utf-8",
    )
    trpc_doc = SpecDocument(
        file_path=tmp_path / "ctr-trpc.adoc",
        frontmatter={"type": "tech/contract", "id": "CTR-TRPC", "protocol": "trpc"},
        body="= tRPC\n\n== Procedures\n* `getOrder`\n",
        doc_type="tech/contract",
        doc_id="CTR-TRPC",
    )
    trpc_report = ValidationReport(documents=[trpc_doc])
    verify_trpc_contract(trpc_doc, trpc_file, trpc_report)
    trpc_errs = "\n".join(
        [*trpc_report.broken_references, *(m for ms in trpc_report.schema_errors.values() for m in ms)]
    )
    assert "createOrder" in trpc_errs

    # 2. Java interface default method body with escaped quotes `{ String s = "a\"{}"; Objects.nonNull(x); }` must NOT be flagged
    java_iface = tmp_path / "PaymentGateway.java"
    java_iface.write_text(
        "public interface PaymentGateway {\n"
        "    boolean charge(int amount);\n"
        "    default boolean isValid(Object x) {\n"
        '        String s = "escaped \\"quote\\" {}";\n'
        "        return Objects.nonNull(x) && !s.isEmpty();\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    java_doc = SpecDocument(
        file_path=tmp_path / "ctr-java.adoc",
        frontmatter={"type": "tech/contract", "id": "CTR-JAVA", "protocol": "code_interface"},
        body="= Gateway\n\n== Interface\n* `PaymentGateway`\n* `charge`\n* `isValid`\n",
        doc_type="tech/contract",
        doc_id="CTR-JAVA",
    )
    java_report = ValidationReport(documents=[java_doc])
    verify_code_interface_contract(java_doc, java_iface, java_report)
    java_errs = "\n".join(m for ms in java_report.schema_errors.values() for m in ms)
    assert "nonNull" not in java_errs
    assert java_report.is_clean, java_report.schema_errors

    # 3. OpenAPI x-*, JSON Schema required: [], GraphQL directive { ... }, Flask <int:id> & Next.js [id]
    repo = tmp_path / "parity_repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "architecture" / "containers").mkdir(parents=True)
    (ed / "architecture" / "contracts").mkdir(parents=True)
    (repo / "schemas").mkdir(parents=True)
    (repo / "src").mkdir(parents=True)

    (repo / "schemas" / "openapi.yaml").write_text(
        "openapi: 3.0.0\n"
        "info:\n  title: API\n  version: 1.0.0\n"
        "paths:\n"
        "  x-internal-group: billing\n"
        "  /users:\n"
        "    get:\n"
        "      summary: List users\n",
        encoding="utf-8",
    )
    (repo / "schemas" / "order.schema.json").write_text(
        json.dumps({"type": "object", "required": [], "properties": {"orderId": {"type": "string"}}}),
        encoding="utf-8",
    )
    (repo / "schemas" / "api.graphql").write_text(
        "type Query @meta(config: { version: 1 }) {\n  user(id: ID!): String\n}\n",
        encoding="utf-8",
    )
    (repo / "src" / "flask_app.py").write_text(
        "from flask import Flask\napp = Flask(__name__)\n"
        "@app.route('/users/<int:user_id>', methods=['GET'])\n"
        "def get_user(user_id):\n    return {}\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "containers" / "web.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\ncontainer_type: service\nruntime: Python 3.12\nsource_path: [src/flask_app.py]\n---\n= Web\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "contracts" / "openapi.adoc").write_text(
        "---\ntype: tech/contract\nid: CTR-OAPI\ntitle: OpenAPI\nstatus: active\nprotocol: openapi\ncontainer: CNT-WEB\nspecification_file: schemas/openapi.yaml\n---\n= OpenAPI\n\n== Endpoints\n* `GET /users`\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "contracts" / "jsonschema.adoc").write_text(
        "---\ntype: tech/contract\nid: CTR-JS\ntitle: Order Schema\nstatus: active\nprotocol: json_schema\ncontainer: CNT-WEB\nspecification_file: schemas/order.schema.json\n---\n= Order Schema\n\n== Fields\n* `unrelatedField`\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "contracts" / "graphql.adoc").write_text(
        "---\ntype: tech/contract\nid: CTR-GQL\ntitle: GraphQL\nstatus: active\nprotocol: graphql\ncontainer: CNT-WEB\nspecification_file: schemas/api.graphql\n---\n= GraphQL\n\n== Operations\n* `user`\n",
        encoding="utf-8",
    )
    (ed / "architecture" / "contracts" / "rest.adoc").write_text(
        "---\ntype: tech/contract\nid: CTR-REST\ntitle: REST\nstatus: active\nprotocol: rest_http\ncontainer: CNT-WEB\nspecification_file: src/flask_app.py\n---\n= REST\n\n== Endpoints\n* `GET /users/<int:user_id>`\n",
        encoding="utf-8",
    )

    rep = SpecValidator().validate_directory(ed)
    all_parity = "\n".join(rep.broken_references)
    assert "x-internal-group" not in all_parity
    assert "GraphQL operation 'version'" not in all_parity
    assert "GraphQL operation 'user'" not in all_parity
    assert "rest.adoc" not in all_parity, rep.broken_references
    assert "orderId" in all_parity, rep.broken_references

    # 4. MCP directory non-manifest JSON & malformed JSON skipped
    mcp_dir = tmp_path / "mcp_srv"
    mcp_dir.mkdir()
    (mcp_dir / "tsconfig.json").write_text(json.dumps({"compilerOptions": {"strict": True}}), encoding="utf-8")
    (mcp_dir / "broken.json").write_text("{ invalid json", encoding="utf-8")
    (mcp_dir / "server.ts").write_text(
        'server.tool("search_docs", "Search docs", async () => ({}));\n', encoding="utf-8"
    )
    mcp_doc = SpecDocument(
        file_path=tmp_path / "ctr-mcp.adoc",
        frontmatter={"type": "tech/contract", "id": "CTR-MCP", "protocol": "mcp"},
        body="= MCP\n\n== Tools\n* `search_docs`\n",
        doc_type="tech/contract",
        doc_id="CTR-MCP",
    )
    mcp_report = ValidationReport(documents=[mcp_doc])
    verify_mcp_contract(mcp_doc, mcp_dir, mcp_report)
    assert mcp_report.is_clean, mcp_report.schema_errors

    # 5. Mermaid validator skips `////` block comments (standalone & before opening fence) and Markdown fences
    adoc_body = (
        "////\n[mermaid]\n....\ngraph TD\n  BAD --> SYNTAX\n....\n////\n"
        "```markdown\n[mermaid]\n....\ngraph TD\n  ALSO_IGNORED --> X\n....\n```\n"
        "[mermaid]\n////\nblock comment between attr and fence\n////\n....\ngraph TD\n  A --> B\n....\n"
    )
    blocks = extract_mermaid_blocks(adoc_body)
    assert len(blocks) == 1
    assert "A --> B" in blocks[0].code


# ---------------------------------------------------------------------------
# Wave 7: Portal Backend (Bugs 7.1 - 7.7)
# ---------------------------------------------------------------------------


def test_bug_7_1_7_3_7_6_7_7_portal_orjson_keys_missing_id_decisions_and_empty_body_chunks(tmp_path: Path) -> None:
    """Bugs 7.1, 7.3, 7.6, 7.7: int/bool YAML keys, missing domain id, decisions on 7 spec types, empty-body frontmatter."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)
    (ed / "domains" / "billing" / "capabilities").mkdir(parents=True)
    (ed / "design" / "systems" / "core" / "components").mkdir(parents=True)
    (ed / "design" / "clients" / "web" / "screens").mkdir(parents=True)

    # Draft domain omitting `id:` in frontmatter (Bug 7.3)
    (ed / "domains" / "billing" / "domain.adoc").write_text(
        "---\ntype: product/domain\ntitle: Billing Draft\nstatus: draft\n---\n= Billing\n",
        encoding="utf-8",
    )
    # Design system + UI component with empty body, invariant (Bug 7.7), and decision (Bug 7.6)
    (ed / "design" / "systems" / "core" / "design-system.adoc").write_text(
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core DS\nstatus: active\n---\n= Core DS\n",
        encoding="utf-8",
    )
    inv_uic = _inv("UIC-BTN-1")
    (ed / "design" / "systems" / "core" / "components" / "btn.adoc").write_text(
        "---\n"
        "type: design/ui-component\n"
        "id: UIC-BTN\n"
        "title: Action Button\n"
        "status: active\n"
        "design_system: DS-CORE\n"
        "decisions:\n"
        "  - id: DEC-UIC-BTN-1\n"
        "    title: Use Native Button\n"
        "    decision: Render semantic button element\n"
        "    rationale: Accessibility\n"
        "invariants:\n"
        f"  - id: {inv_uic}\n"
        "    rule: Always keyboard focusable\n"
        "---\n",
        encoding="utf-8",
    )
    (ed / "design" / "clients" / "web" / "client.adoc").write_text(
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\ndesign_system: DS-CORE\nplatform: web\n---\n= Web\n",
        encoding="utf-8",
    )
    # Design screen with integer YAML key `200:` (Bug 7.1)
    (ed / "design" / "clients" / "web" / "screens" / "home.adoc").write_text(
        "---\n"
        "type: design/screen\n"
        "id: SCR-HOME\n"
        "title: Home Screen\n"
        "status: active\n"
        "client: CLT-WEB\n"
        "slots:\n"
        "  responses:\n"
        "    200: UIC-BTN\n"
        "---\n= Home\n",
        encoding="utf-8",
    )

    portal_data = get_portal_data(ed)
    # Bug 7.3: domain without frontmatter `id` still gets populated `id`
    assert portal_data["domains"]
    assert all(isinstance(d.get("id"), str) and d["id"] for d in portal_data["domains"])

    # Bug 7.6: decisions on design/ui-component are included
    dec_ids = {d["id"] for d in portal_data["decisions"]}
    assert "DEC-UIC-BTN-1" in dec_ids

    # Bug 7.7: empty-body spec retains full frontmatter (including invariants/decisions) in chunked payload
    specs_out = tmp_path / "chunk_out"
    chunked = _build_chunked_bootstrap_payload(portal_data, specs_out)
    uic_spec = next(s for s in chunked["specs"] if s["id"] == "UIC-BTN")
    assert uic_spec.get("body_chunk") is None
    assert uic_spec["frontmatter"].get("invariants")
    assert uic_spec["frontmatter"].get("decisions")

    # Bug 7.1: build_static_portal succeeds without TypeError on int YAML keys
    out_dir = tmp_path / "portal_dist"
    built = build_static_portal(ed, out_dir)
    assert built.exists()


def test_bug_7_2_and_7_5_mermaid_sanitizer_bypass_and_cross_client_sequence_diagram() -> None:
    """Bugs 7.2 & 7.5: Strip YAML frontmatter + nested directives; emit Mermaid numeric entities in sequenceDiagram."""
    # Bug 7.2: nested decoy directive & Mermaid v12 YAML frontmatter
    nested_payload = (
        '%%%%{x}%%{init: {"themeCSS": "body { background: url(https://evil.example/x); }"}}%%\ngraph TD\nA-->B'
    )
    sanitized_nested = _sanitize_mermaid_block(nested_payload)
    assert "themeCSS" not in sanitized_nested
    assert "evil.example" not in sanitized_nested
    assert "A-->B" in sanitized_nested

    yaml_fm_payload = (
        "%%{decoy}%%\n---\nconfig:\n  themeCSS: 'body { background: url(https://evil.example/y); }'\n---\ngraph TD\nA-->B\n"
        "A->>B: a#59;b; click A call evil()"
    )
    sanitized_fm = _sanitize_mermaid_block(yaml_fm_payload)
    assert "themeCSS" not in sanitized_fm
    assert "evil.example" not in sanitized_fm
    assert "A-->B" in sanitized_fm
    assert "a#59;b" in sanitized_fm
    assert "evil()" not in sanitized_fm

    # Bug 7.5: cross_client flow with &, ", <, >, ; and fallback participant IDs
    steps = [
        {"client": "CLT-WEB", "action": 'Click "Save"; <img onerror=1> & Exit'},
        {"client": "", "action": "Fallback step"},
    ]
    seq = _extract_or_generate_flow_mermaid(
        "FLOW-X",
        "cross_client",
        steps,
        body="",
        clients_by_id={"CLT-WEB": "Web & Mobile"},
    )
    assert "sequenceDiagram" in seq
    assert "&amp;" not in seq and "&lt;" not in seq and "&quot;" not in seq
    assert "<img" not in seq
    assert "#60;img" in seq
    assert "#59;" in seq
    assert "#34;" in seq


def test_bug_7_4_graph_index_prunes_dead_thread_sqlite_connections(tmp_path: Path) -> None:
    """Bug 7.4: ArchitecturalIndex._get_connection prunes and closes dead worker thread connections."""
    repo = tmp_path / "repo"
    ed = repo / "eidos"
    _write_minimal_eidos(ed)

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()

        def _worker() -> None:
            conn = idx._get_connection()
            conn.execute("SELECT 1").fetchone()

        for _ in range(8):
            t = threading.Thread(target=_worker)
            t.start()
            t.join()

        # Next call on main thread prunes dead worker connections so only live thread(s) remain
        idx._get_connection().execute("SELECT 1").fetchone()
        assert len(idx._conns) <= 2
    finally:
        idx.close()
