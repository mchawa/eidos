"""Consolidated regression tests for AST, HTTP extraction, spec validation, contracts, lifecycle, plugin, and portal."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import orjson
import pytest
import yaml

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.php import (
    extract_php_references,
    extract_php_symbols,
    extract_php_test_spans,
)
from eidos.core.index.ast.preprocess import (
    CodeSymbol,
    _collect_ast_non_comment_idents_optional,
    _extract_header_signature,
    _extract_preceding_context,
    blank_comments_outside_strings,
)
from eidos.core.index.ast.references import extract_callee_leaf, extract_polyglot_references
from eidos.core.index.ast.signatures import _parse_python_ast
from eidos.core.index.ast.test_spans import (
    _fixture_slice_blank_target,
    _has_function_level_fixture,
    extract_test_file_cache_payload,
    iter_test_function_spans,
    scan_and_strip_ts_calls,
)
from eidos.core.index.ast.visibility import (
    _extract_signature_modifiers_ast,
    _is_component_surface_symbol,
    _is_public_symbol,
)
from eidos.core.index.ast_diff import (
    boundary_symbol_map,
    classify_design_changes,
    has_structural_changes,
)
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import load_spec_validation_cache
from eidos.core.index.http.ast_http import (
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.expr import (
    _collect_intra_file_url_env,
    _eval_url_expr,
    _extract_js_object_prop_value,
    _skip_cs_verbatim_string,
    _unquote_str_token,
)
from eidos.core.index.http.expr import (
    _normalize_cs_empty_raw_strings as _http_normalize_cs_raw,
)
from eidos.core.index.http.linker import _HTTP_BACKTICK_ROUTE_RE, _route_segments_match
from eidos.core.lifecycle.archiver import _rewrite_spec_path_ref, archive_deltas, archive_explorations
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import create_delta
from eidos.core.lifecycle.delta_verifier import _resolve_target_path_and_id, verify_delta_mutations
from eidos.core.lifecycle.design_engine import _resolve_design_entity_ref, build_design_spec
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import (
    _is_source_path_mapped,
    create_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import (
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.dsl_parsers import (
    parse_graphql_declarations,
    parse_proto_declarations,
    parse_sql_ddl_declarations,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    check_forward_and_reverse_symbols,
    collect_protocol_source_files,
    iter_markdown_section_rows,
    load_contract_mapping_file,
    strip_c_comments,
    verify_avro_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.contracts.source_cli import (
    _extract_cs_cli_ast,
    _extract_go_cobra_cli_ast,
    _extract_js_ts_cli_ast,
    _extract_rust_clap_cli_ast,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_js_ts_websocket_events_ast,
    _extract_python_websocket_events_ast,
    _extract_signalr_hub_methods_ast,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.contracts.source_rpc import (
    _extract_trpc_file_procedures_ast,
    _scan_js_ts_handlers_ast,
    _scan_python_handlers_sg_fallback,
)
from eidos.core.spec.mermaid_validator import extract_mermaid_blocks
from eidos.core.spec.models import (
    ArchitectureImportBoundariesModel,
    DeltaMutationModel,
    FrontmatterModel,
    SpecDocument,
    ValidationReport,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.references import resolve_contained_spec_ref, schema_error_key
from eidos.core.spec.surface_validator import PublicSurfaceValidator
from eidos.core.spec.test_bindings import extract_cached_test_symbols
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import resolve_workspace_context
from eidos.plugin.agents_md import project_claude_import_block
from eidos.plugin.managed_block import (
    is_valid_skills_dir,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.version import (
    _to_comparable_semver,
    check_cli_update_status,
    compare_semver,
    find_installed_eidos_skill,
    normalize_to_semver,
)
from eidos.portal.builder import _build_chunked_bootstrap_payload, build_static_portal
from eidos.portal.generator import get_portal_data
from eidos.portal.mermaid import (
    _escape_mermaid_html_text,
    _extract_or_generate_flow_mermaid,
    _generate_screen_state_mermaid,
)
from tests._helpers import (
    commit_all,
    init_git_repo,
    inv_id,
    make_contract_doc,
    run_git,
    write_minimal_eidos,
    write_text,
)


def _symlink(link_path: Path, target: Path, *, is_dir: bool = False) -> None:
    try:
        os.symlink(target, link_path, target_is_directory=is_dir)
    except OSError as exc:
        pytest.skip(f"Symlink creation unsupported in this environment: {exc}")


def _write_spec(path: Path, frontmatter: dict[str, Any], body: str = "# Spec\n\nBody text.\n") -> Path:
    fm_yaml = yaml.safe_dump(frontmatter, sort_keys=False).strip()
    return write_text(path, f"---\n{fm_yaml}\n---\n\n{body}")


def _scaffold_demo_eidos(repo_root: Path) -> Path:
    return write_minimal_eidos(repo_root, system_id="SYS-DEMO", title="Demo System", include_arch=False)


# =============================================================================
# 1. AST Extraction, Visibility, Signatures, Lexers, Test Spans & AST Diff
# =============================================================================


def test_ast_rust_pub_crate_and_multi_qualifier_visibility() -> None:
    """Rust pub(crate)/pub(super) and multi-qualifier pub unsafe extern 'C' fn must be public."""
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


def test_ast_diff_multiline_python_star_args_kwargs_structural_change() -> None:
    """Removing multiline `*,`, `*args`, or `**kwargs` in Python must trigger structural change."""
    old_py = (
        "def process(\n    user_id: str,\n    *,\n    *args: int,\n    **kwargs: str,\n) -> bool:\n    return True\n"
    )
    new_py = "def process(\n    user_id: str,\n) -> bool:\n    return True\n"
    changed, reasons = has_structural_changes(old_py, new_py, Path("src/service.py"))
    assert changed is True
    assert reasons


def test_ast_test_spans_disabled_skipped_parameterized_and_python_string_guard() -> None:
    """Skip Java @Disabled, C# [Ignore], TS describe.skip; keep @ParameterizedTest; ignore '@Test' in py strings."""
    inv_dis = inv_id("ORD-DISABLED-1")
    inv_param = inv_id("ORD-PARAM-2")
    inv_skip = inv_id("SKIP-TS-3")
    inv_cs_skip = inv_id("CS-SKIP-4")
    inv_py_str = inv_id("PY-HELPER-5")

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
    assert iter_test_function_spans(Path("helper.py"), py_helper) == []


def test_ast_ts_abstract_enum_vue_props_rust_raw_ts_regex_axios_and_refs() -> None:
    """TS abstract/enum/function*, Vue defineProps<>, Rust raw strings, TS regex, Axios options & refs."""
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
    assert "drop_rs" not in blank_comments_outside_strings(
        "fn f<'a>(s: &'a str) { let _ = br#\"ok // keep\"#; } // drop_rs\n", ".rs"
    )
    assert "ok // keep" in blank_comments_outside_strings(
        "fn f<'a>(s: &'a str) { let _ = br#\"ok // keep\"#; } // drop_rs\n", ".rs"
    )
    assert "'http://example.com'" in blank_comments_outside_strings("const u = 'http://example.com'; // drop\n", ".ts")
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
    assert _eval_url_expr('("/api/a\\" + b") + "/c"', {}, {}) == '/api/a\\" + b/c'
    assert _extract_js_object_prop_value("{ a: 1 }", "missing") == ""
    assert _extract_js_object_prop_value('{ a: "x\\"}" }', "a") == '"x\\"}"'
    assert _extract_js_object_prop_value('{ url: fn("a\\",b"), extra: 1 }', "url") == 'fn("a\\",b")'

    # 6. Go generic receiver and ast_references nested generics / interface inheritance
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


def test_ast_visibility_unwrap_rust_attrs_ts_decorators_cpp_templates_and_extern_c() -> None:
    """_unwrap_probe_decl unwraps Rust attributes, TS decorators, C++ template, and extern 'C'."""
    assert "pub" in _extract_signature_modifiers_ast("#[inline]\npub fn fast() -> i32", ".rs")
    assert "pub" not in _extract_signature_modifiers_ast("#[inline]\nfn hidden() -> i32", ".rs")
    assert "pub" in _extract_signature_modifiers_ast("#[derive(Debug)]\npub struct Model", ".rs")

    assert "private" in _extract_signature_modifiers_ast("@Memoize()\nprivate secret(): void", ".ts")
    assert "protected" in _extract_signature_modifiers_ast("@Memoize()\nprotected guarded(): void", ".ts")
    assert "public" in _extract_signature_modifiers_ast("@Memoize()\npublic openApi(): void", ".ts")

    assert "static" in _extract_signature_modifiers_ast("template<typename T>\nstatic void helper(T x)", ".cpp")
    assert "static" not in _extract_signature_modifiers_ast('extern "C" void exported_c_api()', ".cpp")
    assert "static" in _extract_signature_modifiers_ast('extern "C" { static void internal_c(); }', ".cpp")

    ts_priv = CodeSymbol(
        "secret", "method", "svc.ts", 1, 1, parent_symbol="Svc", signature="@Memoize()\nprivate secret()"
    )
    ts_pub = CodeSymbol(
        "openApi", "method", "svc.ts", 2, 2, parent_symbol="Svc", signature="@Memoize()\npublic openApi()"
    )
    assert _is_public_symbol(ts_priv) is False
    assert _is_component_surface_symbol(ts_priv) is False
    assert _is_public_symbol(ts_pub) is True


def test_ast_visibility_modifiers_do_not_leak_nested_param_or_member_modifiers() -> None:
    """_extract_signature_modifiers_ast inspects only direct declaration modifiers across polyglot signatures."""
    assert _extract_signature_modifiers_ast("class UserService(private val repo: UserRepo)", ".kt") == set()
    assert _extract_signature_modifiers_ast("internal class InternalService(public val repo: UserRepo)", ".kt") == {
        "internal"
    }
    assert _extract_signature_modifiers_ast("constructor(private readonly repo: UserRepo)", ".ts") == set()
    assert _extract_signature_modifiers_ast("private constructor(readonly repo: UserRepo)", ".ts") == {"private"}
    assert (
        _extract_signature_modifiers_ast("interface PackageGateway { void charge(); private void log() }", ".java")
        == set()
    )
    assert _extract_signature_modifiers_ast("interface IInternal { public void Bar() }", ".cs") == set()
    assert (
        _extract_signature_modifiers_ast("interface IInternalService { void Execute(); private void Audit() }", ".cs")
        == set()
    )
    assert _extract_signature_modifiers_ast("public int Foo(int x)", ".cs") == {"public"}
    assert _extract_signature_modifiers_ast("public function __construct(private string $name)", ".php") == {"public"}
    assert _extract_signature_modifiers_ast("[[nodiscard]] static int helper(int x)", ".cpp") == {"static"}
    assert _extract_signature_modifiers_ast(
        '__attribute__((visibility("default"))) static int helper(int x)', ".c"
    ) == {"static"}
    assert "export" in _extract_signature_modifiers_ast("export function runApi()", ".ts")
    assert "export" in _extract_signature_modifiers_ast("export declare function runDecl(): void;", ".ts")
    assert _extract_signature_modifiers_ast("declare function localDecl(): void;", ".ts") == set()
    assert _extract_signature_modifiers_ast("pub struct S {}", ".rs") == {"pub"}
    assert _extract_signature_modifiers_ast("public class SwiftSvc {}", ".swift") == {"public"}
    assert _extract_signature_modifiers_ast("private func swiftHelper()", ".swift") == {"private"}


def test_ast_signatures_decorated_ts_member_wrapped_fallback() -> None:
    """_extract_header_signature preserves decorators AND member header on decorated TS methods."""
    sig = _extract_header_signature(
        "@Memoize()\nprivate compute(x: number): number {\n    return x * 2;\n}",
        lang="typescript",
    )
    assert "@Memoize()" in sig
    assert "private compute(x: number): number" in sig
    assert "return x * 2" not in sig


def test_ast_signatures_large_headers_bodyless_ts_pep695_and_empty_ruby() -> None:
    """>4KB headers, standalone C#/TS methods, bodyless TS type alias, PEP 695 line numbers, empty Ruby class/module."""
    big_rs = "pub fn big_fn(x: i32) -> i32 {\n" + ("    let a = 1;\n" * 400) + "}\n"
    assert _extract_header_signature(big_rs, lang="rust") == "pub fn big_fn(x: i32) -> i32"
    big_java = "public class BigJava {\n" + ("    int a = 1;\n" * 400) + "}\n"
    assert _extract_header_signature(big_java, lang="java") == "public class BigJava"
    assert (
        _extract_header_signature("public int Compute(int x) {\n    return x + 1;\n}", lang="csharp")
        == "public int Compute(int x)"
    )
    assert (
        _extract_header_signature("public compute(x: number): number {\n    return x + 1;\n}", lang="typescript")
        == "public compute(x: number): number"
    )

    idx = AstGrepIndexer()
    syms_ts = idx.extract_symbols("a.ts", 'export type T =\n  | "a"\n  | "b"; const AFTER = 1;\n')
    t_sym = next(s for s in syms_ts if s.name == "T")
    assert t_sym.signature == 'export type T = | "a" | "b";'

    py_695 = 'class Box[\n    T,\n    U,\n]:\n    pass\n\ndef fn[\n    V,\n](x: V) -> V:\n    return x\n\nAPI_VERSION = "2.0"\n'
    tree = _parse_python_ast(py_695)
    assert tree.body[-1].lineno == 12

    syms_rb = idx.extract_symbols("a.rb", "class Empty < Base\nend\nmodule EmptyMod\nend\n")
    sig_by_name = {s.name: s.signature for s in syms_rb}
    assert sig_by_name["Empty"] == "class Empty < Base"
    assert sig_by_name["EmptyMod"] == "module EmptyMod"


def test_ast_cs_multiline_6quote_raw_string_and_form_feed_lines() -> None:
    """C# 6-quote multiline raw string normalization and Tree-sitter line splitting on \\x0c / \\u2028."""
    cs_raw = 'var s = """"""\n    hello // not a comment\n    """""";\n// real comment after raw string\n'
    blanked = blank_comments_outside_strings(cs_raw, ".cs")
    assert "// not a comment" in blanked
    assert "real comment" not in blanked

    cs_seven = 'var s = """"""\n    """""""\n    """""";\n// after\n'
    assert "after" not in blank_comments_outside_strings(cs_seven, ".cs")
    cs_unclosed = 'var u = """"""\n    unclosed\n'
    assert '""""""' in blank_comments_outside_strings(cs_unclosed, ".cs")

    cs_concat = 'var a = """""" + """""";\n'
    assert _http_normalize_cs_raw(cs_concat) == 'var a = ""     + ""    ;\n'

    idx = AstGrepIndexer()
    syms_py = idx.extract_symbols("ff.py", 'SEP = "\x0c"\ndef after_ff(x: int) -> int:\n    return x\n')
    assert next(s for s in syms_py if s.name == "after_ff").signature == "def after_ff(x: int) -> int"
    syms_ts = idx.extract_symbols(
        "ls.ts", 'const sep = "\u2028";\nexport function afterSep(x: number): number {\n  return x;\n}\n'
    )
    assert next(s for s in syms_ts if s.name == "afterSep").signature == "export function afterSep(x: number): number"


def test_ast_constants_imports_php_preprocess_references_and_test_spans() -> None:
    """AST constants, imports, PHP, preprocess, references, and test_spans edge cases."""
    idx = AstGrepIndexer()

    # 1. constants.py: Python nested tuple unpacking, Ruby private_constant %i/delimited, Swift multi-binding
    py_consts = idx.extract_symbols(Path("a.py"), "(ALPHA, (BETA, GAMMA)) = (1, (2, 3))\n")
    assert {c.name for c in py_consts} >= {"ALPHA", "BETA", "GAMMA"}

    rb_consts = idx.extract_symbols(
        Path("m.rb"),
        'module M\n  PUB = 1\n  SECRET_A = 2\n  SECRET_B = 3\n  private_constant :"SECRET_A", %i[SECRET_B]\nend\n',
    )
    rb_names = {c.name for c in rb_consts}
    assert "PUB" in rb_names
    assert "SECRET_A" not in rb_names
    assert "SECRET_B" not in rb_names

    sw_v1 = "public let A: Int = 1, B: Int = 2\n"
    sw_v2 = 'public let A: Int = 1, B: String = "3"\n'
    sw_c1 = {c.name: c.signature for c in idx.extract_symbols(Path("s.swift"), sw_v1)}
    sw_c2 = {c.name: c.signature for c in idx.extract_symbols(Path("s.swift"), sw_v2)}
    assert sw_c1["A"] == sw_c2["A"]
    assert sw_c1["B"] != sw_c2["B"]

    # 2. imports.py: Rust #![cfg(test)] and nested #[cfg(test)], Kotlin comments/tab as, C# generic/global::, Ruby interpolated require
    rs_file_test = "#![cfg(test)]\nuse crate::only_tests;\n"
    assert idx.extract_imports("t.rs", rs_file_test) == []
    rs_nested_test = "use crate::prod;\nimpl Foo { #[cfg(test)] fn t() { use crate::test_helper; } }\n"
    rs_imps = idx.extract_imports("lib.rs", rs_nested_test)
    assert "crate::prod" in rs_imps and "crate::test_helper" not in rs_imps

    kt_imps = idx.extract_imports("App.kt", "import com.example.Foo\t/* alias */ as Bar\n")
    assert kt_imps == ["com.example.Foo"]

    cs_imps = idx.extract_imports("App.cs", "using MyList = global::System.Collections.Generic.List<string>;\n")
    assert any("System.Collections.Generic.List" in i for i in cs_imps)

    rb_imps = idx.extract_imports(
        "app.rb", 'require "real_lib"\nrequire "#{dynamic_mod}"\nrequire_relative File.join("a", "b")\n'
    )
    assert rb_imps == ["real_lib"]

    # 3. php.py: private promoted property in anon class, Pest chained line_end, namespace\ relative_name
    php_src = (
        "<?php\n"
        "namespace App;\n"
        "class Outer {\n"
        "  public function make() {\n"
        "    return new class {\n"
        "      public function __construct(private string $secret) {}\n"
        "    };\n"
        "  }\n"
        "}\n"
        "function run() { return new namespace\\Helper(); }\n"
        "class Sub extends namespace\\Base {}\n"
    )
    php_syms = extract_php_symbols("Outer.php", php_src)
    assert not any(s.name == "$secret" for s in php_syms)
    php_refs = extract_php_references("Outer.php", php_src)
    php_ref_names = {r.referenced_symbol for r in php_refs}
    assert "Helper" in php_ref_names
    assert "Base" in php_ref_names

    pest_src = "<?php\nit('chains', function () {\n  expect(1)->toBe(1);\n})->group('smoke');\n"
    pest_spans = extract_php_test_spans(pest_src)
    assert len(pest_spans) == 1
    assert pest_spans[0][2] == 4

    # 4. preprocess.py: interpolated identifiers across languages & multi-line /* ... */ context
    assert "SecretToken" in (_collect_ast_non_comment_idents_optional("const s = `${SecretToken}`;", ".ts") or set())
    assert "SecretToken" in (_collect_ast_non_comment_idents_optional('s = f"{SecretToken}"', ".py") or set())
    assert "SecretToken" in (_collect_ast_non_comment_idents_optional('var s = $"{SecretToken}";', ".cs") or set())
    ctx = _extract_preceding_context(["/*", "leading doc without stars", "*/", "function foo() {}"], 4)
    assert "leading doc without stars" in ctx

    # 5. references.py: JS field_definition, C# global::, Rust &'a T / &mut T
    js_refs = idx.extract_references("a.js", "class Box { prop = () => Helper(); }\n")
    assert any(r.caller_symbol == "Box.prop" and r.referenced_symbol == "Helper" for r in js_refs)
    cs_refs = idx.extract_references("a.cs", "class C { void M() { global::MyNs.Target.Run(); } }\n")
    assert any(r.referenced_symbol == "Run" for r in cs_refs)
    rs_refs = idx.extract_references("a.rs", "impl<'a> Trait for &'a mut Widget { fn go(&self) { helper(); } }\n")
    assert any(r.caller_symbol == "Widget.go" and r.referenced_symbol == "helper" for r in rs_refs)

    # 6. test_spans.py: class-level skip, suite/context, Kotlin = / C# => header termination, fixture blanking
    inv_cls = inv_id("CLASS-SKIP")
    inv_kt = inv_id("KOTLIN-FIX")
    py_cls_skip = f"@pytest.mark.skip(reason='off')\nclass TestSkipped:\n    def test_one(self):\n        # {inv_cls}\n        assert True\n"
    assert iter_test_function_spans("tests/test_cls.py", py_cls_skip) == []
    fns_cls, file_toks_cls, _, _ = extract_test_file_cache_payload("tests/test_cls.py", py_cls_skip, ast_idx=idx)
    assert fns_cls == {}
    assert inv_cls not in file_toks_cls

    ts_suite = "suite('s', () => { it.skip('dead', () => {}); it('live', () => {}); });\n"
    _, active_t, all_t = scan_and_strip_ts_calls(ts_suite)
    assert "live" in active_t and "dead" not in active_t and "dead" in all_t

    assert (
        _has_function_level_fixture(f'fun testOne() =\n    // eidos:fixture\n    "{inv_kt}"\n', rel_path="T.kt") is True
    )
    assert (
        _has_function_level_fixture(f'void TestOne() =>\n    // eidos:fixture\n    "{inv_kt}";\n', rel_path="T.cs")
        is True
    )
    assert _fixture_slice_blank_target(
        "# top\ndef test_x():\n    # eidos:fixture\n    pass\n", is_rust=False
    ).startswith("def test_x")
    assert _fixture_slice_blank_target("/* a */\n/* eidos:fixture */\ndef test_y(): pass\n", is_rust=False).startswith(
        "/* eidos:fixture"
    )


def test_ast_diff_ts_const_rust_reexports_py_init_design_comments_and_php_define() -> None:
    """TS export const value-only, Rust pub use */mod, Py __init__ method/try/alias/__all__, CSS/Vue comments, PHP define()."""
    assert (
        has_structural_changes("export const LIMIT: number = 10;\n", "export const LIMIT: number = 20;\n", "cfg.ts")[0]
        is False
    )

    assert has_structural_changes("pub use crate::a::*;\n", "pub use crate::b::*;\n", "src/lib.rs")[0] is True
    assert (
        has_structural_changes("pub use crate::foo::{self, Bar};\n", "pub use crate::foo::{Bar};\n", "src/lib.rs")[0]
        is True
    )
    assert has_structural_changes("pub mod alpha;\n", "pub mod beta;\n", "src/lib.rs")[0] is True

    init_src = (
        "from .m import Helper as PublicHelper\n"
        "from .priv import _secret\n"
        "try:\n"
        "    from .opt import OptionalSvc\n"
        "except ImportError:\n"
        "    pass\n"
        "class Box:\n"
        "    def PublicHelper(self): pass\n"
        "__all__ = ['PublicHelper', '_secret', 'OptionalSvc']\n"
    )
    bmap = boundary_symbol_map(init_src, "pkg/__init__.py")
    assert ("export", "", "PublicHelper") in bmap
    assert ("export", "", "_secret") in bmap
    assert ("export", "", "OptionalSvc") in bmap

    assert (
        classify_design_changes(":root { --c: red; }\n", "// --c: blue;\n:root { --c: red; }\n", "a.scss")[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            '.btn { content: "}"; --x: 1; }\n',
            '.btn { content: "}"; --x: 2; }\n',
            "a.css",
        )[0]
        == "token"
    )
    assert (
        classify_design_changes(
            "<script setup lang='ts'>\nconst props = defineProps<{ /* > */ label: string }>();\n</script>\n",
            "<script setup lang='ts'>\nconst props = defineProps<{ /* changed > */ label: string }>();\n</script>\n",
            "Btn.vue",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "export interface BtnProps { label: string }\n",
            "// export interface FakeProps { x: number }\nexport interface BtnProps { label: string }\n",
            "Btn.tsx",
        )[0]
        == "body_only"
    )

    assert (
        has_structural_changes(
            "<?php define('MSG', 'constant_name: old');\n",
            "<?php define('MSG', 'constant_name: new');\n",
            "cfg.php",
        )[0]
        is False
    )


# =============================================================================
# 2. HTTP Endpoint, Request Extraction & Linker
# =============================================================================


def test_http_auth_enrichment_does_not_steal_next_guard() -> None:
    """Public endpoints with param annotations or nested parens must not steal auth from next endpoint."""
    idx = AstGrepIndexer()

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


def test_http_csharp_at_dollar_python_add_api_route_and_spring_request_mapping() -> None:
    """C# @$\"...\" strings, Python add_api_route, and Spring method @RequestMapping."""
    idx = AstGrepIndexer()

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


def test_http_vue_sfc_request_offset_and_express_two_pass_mounts() -> None:
    """Vue SFC fetch offset uses block_text; Express app.use works when declared after router.get."""
    idx = AstGrepIndexer()
    vue_src = (
        "<template><p>Welcome to Eidos app.</p></template>\n"
        '<script setup lang="ts">\n'
        "async function load() {\n"
        '  return fetch("/api/users");\n'
        "}\n"
        "</script>\n"
    )
    reqs = _extract_polyglot_http_requests(idx, Path("App.vue"), vue_src)
    assert any(r.name == "GET /api/users" for r in reqs), reqs

    express_src = (
        'import express from "express";\n'
        "const app = express();\n"
        "const usersRouter = express.Router();\n"
        'usersRouter.get("/profile", getProfile);\n'
        'app.use("/api/v1/users", usersRouter);\n'
    )
    eps = _extract_polyglot_http_endpoints(idx, Path("routes.ts"), express_src)
    assert any(e.name == "GET /api/v1/users/profile" for e in eps), eps


def test_http_expr_shorthand_binary_wildcard_cs_raw_and_py_triple_raw() -> None:
    """JS shorthand props, binary + leading {*}, C# 6-quote raw & empty raw, Python r'''...'''."""
    idx = AstGrepIndexer()

    ts_src = (
        "const baseURL = '/api/v1';\n"
        "const url = '/orders';\n"
        "const client = axios.create({ baseURL });\n"
        "client.get(url);\n"
        "fetch(unknownHost + '/api/items');\n"
    )
    calls = _extract_polyglot_http_requests(idx, Path("client.ts"), ts_src)
    call_names = {c.name for c in calls}
    assert "GET /api/v1/orders" in call_names
    assert "GET /api/items" in call_names

    assert _unquote_str_token('r"""hello""" + r"""world"""')[0] is None
    assert _unquote_str_token('rf"""hello"""') == ("hello", True)
    assert _unquote_str_token('fr"""world"""') == ("world", True)

    cs_src = (
        "public class C {\n"
        '  const string Empty = """""" ?? "/fallback";\n'
        '  const string RealRaw = """"""/api/raw"""""";\n'
        "}\n"
    )
    cs_consts, _, _ = _collect_intra_file_url_env(cs_src, ".cs")
    assert cs_consts.get("RealRaw") == "/api/raw"
    raw_lit = '""""""/api/raw""""""'
    assert _skip_cs_verbatim_string(raw_lit, 0) == len(raw_lit)


def test_http_frameworks_nestjs_comment_fastapi_routers_cs_mapgroup_and_linker() -> None:
    """NestJS comments, FastAPI router isolation, C# inline MapGroup + const + lowercase args, asymmetric linker."""
    idx = AstGrepIndexer()

    nest_src = (
        "import * as common from '@nestjs/common';\n"
        "@common.Controller('orders')\n"
        "export class OrdersCtrl {\n"
        "  @UseGuards(JwtAuthGuard)\n"
        "  // important audit comment\n"
        "  @common.Get(':id')\n"
        "  getOne() {}\n"
        "}\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(idx, Path("orders.controller.ts"), nest_src)
    assert len(nest_eps) == 1
    assert nest_eps[0].path == "/orders/{*}"
    assert nest_eps[0].auth_mode == "authorize"
    assert "JwtAuthGuard" in nest_eps[0].auth_policies

    fa_src = (
        "from fastapi import APIRouter, Depends\n"
        "admin_ns.router = APIRouter(dependencies=[Depends(require_admin)])\n"
        "public_ns.router = APIRouter()\n"
        "@admin_ns.router.get('/admin')\n"
        "def admin_ep(): return {}\n"
        "@public_ns.router.get('/public')\n"
        "def public_ep(): return {}\n"
    )
    fa_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("api.py"), fa_src)}
    assert fa_eps[("GET", "/admin")].auth_mode == "authorize"
    assert fa_eps[("GET", "/public")].auth_mode == "unannotated"

    cs_src = (
        'const string ItemsRoute = "/items";\n'
        'app.MapGroup("/api").MapGroup("/v2").RequireAuthorization("AdminPolicy").MapGet(ItemsRoute, () => "ok");\n'
        "[ApiController]\n"
        '[Route(template: "api/ctrl")]\n'
        '[Authorize(policy: "CanRead")]\n'
        "public class MyController {\n"
        '  [HttpGet(template: "ping")]\n'
        '  public string Ping() => "ok";\n'
        "}\n"
    )
    cs_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("Program.cs"), cs_src)}
    assert ("GET", "/api/v2/items") in cs_eps
    assert cs_eps[("GET", "/api/v2/items")].auth_mode == "authorize"
    assert "AdminPolicy" in cs_eps[("GET", "/api/v2/items")].auth_policies
    assert ("GET", "/api/ctrl/ping") in cs_eps
    assert cs_eps[("GET", "/api/ctrl/ping")].auth_mode == "authorize"
    assert "CanRead" in cs_eps[("GET", "/api/ctrl/ping")].auth_policies

    assert _route_segments_match("/api/items", "/api/{*}") is True
    assert _route_segments_match("/api/{*}", "/api/items") is False
    for sample in ("`GET /users/[id]`", "`GET /orders/<int:id>`", "`GET /items/{id?}`", "`GET /search?q=1`"):
        assert _HTTP_BACKTICK_ROUTE_RE.search(sample) is not None


# =============================================================================
# 3. Spec Validation, Models, Boundaries & Public Surface
# =============================================================================


def test_validator_st_size_cache_invalidation_and_prose_md_strings(tmp_path: Path) -> None:
    """Cache invalidates on st_size even with same mtime_ns; prose '.md' strings are not broken refs."""
    ed = write_minimal_eidos(tmp_path / "repo", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    sys_file = write_text(
        ed / "system.md",
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme System\n"
        "status: active\n"
        "archetypes: [service]\n"
        "decisions:\n"
        "  - id: DEC-META-1\n"
        "    title: Centralize Metadata\n"
        "    decision: Keep top-level metadata in system.md\n"
        "    rationale: Avoids scattering metadata outside system.md\n"
        "---\n# Acme\n",
    )
    v = SpecValidator()
    r1 = v.validate_directory(ed)
    assert r1.is_clean, (r1.schema_errors, r1.broken_references)

    orig_stat = sys_file.stat()
    sys_file.write_text(
        sys_file.read_text(encoding="utf-8").replace("status: active", "status: TOTALLY_INVALID_STATUS_LONGER"),
        encoding="utf-8",
    )
    os.utime(sys_file, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))

    r2 = v.validate_directory(ed)
    assert r2.is_clean is False
    assert r2.schema_errors


def test_boundary_validator_component_ratchet_and_allowed_import_exclusion(tmp_path: Path) -> None:
    """Component ratchet baseline works when allow lists containers; allowed imports excluded from obs_rem."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    write_text(
        ed / "architecture" / "system-architecture.md",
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
        "---\n# Arch\n",
    )
    for cid, sp in (("CNT-1", "src/a"), ("CNT-2", "src/b"), ("CNT-3", "src/c")):
        write_text(
            ed / "architecture" / "containers" / f"{cid.lower()}.md",
            f"---\ntype: tech/container\nid: {cid}\ntitle: {cid}\nstatus: active\ncontainer_type: service\nruntime: Python 3.12\nsource_path: [{sp}]\n---\n= {cid}\n",
        )
    write_text(
        ed / "architecture" / "components" / "cmp_a.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-A\n"
        "title: A\n"
        "status: active\n"
        "container: CNT-1\n"
        "source_path: [src/a]\n"
        "import_boundary:\n"
        "  allow: [CNT-2]\n"
        "---\n# A\n",
    )
    write_text(
        ed / "architecture" / "components" / "cmp_ok.md",
        "---\ntype: tech/component\nid: CMP-OK\ntitle: OK\nstatus: active\ncontainer: CNT-2\nsource_path: [src/b]\n---\n# OK\n",
    )
    write_text(
        ed / "architecture" / "components" / "cmp_bad.md",
        "---\ntype: tech/component\nid: CMP-BAD\ntitle: Bad\nstatus: active\ncontainer: CNT-3\nsource_path: [src/c]\n---\n# Bad\n",
    )
    write_text(repo / "src" / "b" / "ok.py", "X = 1\n")
    write_text(repo / "src" / "c" / "bad.py", "Y = 2\n")
    write_text(repo / "src" / "a" / "main.py", "from src.b.ok import X\nfrom src.c.bad import Y\nZ = X + Y\n")

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ed)
    try:
        idx.sync()
    finally:
        idx.close()

    violations, shrink = evaluate_import_boundaries(ed, repo_root=repo)
    assert violations == [], f"Unexpected false-positive violations: {violations}"
    assert any(s.get("target") == "CMP-BAD" and s.get("observed_imports") == 1 for s in shrink), shrink
    assert any(
        s.get("source") == "CMP-A" and s.get("target") == "CNT-2" and s.get("observed_imports") == 0 for s in shrink
    ), shrink
    assert any(
        s.get("source") == "CMP-OK" and s.get("target") == "CMP-BAD" and s.get("observed_imports") == 0 for s in shrink
    ), shrink


def test_surface_validator_fenced_h2_heading(tmp_path: Path) -> None:
    """`## Heading` inside fenced code block in Public Surface must not truncate section."""
    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    write_text(repo / "src" / "mod.py", "def real_fn() -> int:\n    return 1\n")
    write_text(
        ed / "architecture" / "containers" / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python 3.12\nsource_path: [src]\n---\n# Core\n",
    )
    write_text(
        ed / "architecture" / "components" / "mod.md",
        "---\n"
        "type: tech/component\n"
        "id: CMP-MOD\n"
        "title: Mod\n"
        "status: active\n"
        "container: CNT-CORE\n"
        "source_path: [src/mod.py]\n"
        "---\n"
        "# Mod\n\n"
        "## Public Surface\n\n"
        "```markdown\n"
        "## Example Heading Inside Code Block\n"
        "`fake_example_fn()`\n"
        "```\n\n"
        "* `real_fn()`\n"
        "* `deleted_phantom_fn()`\n",
    )

    report = SpecValidator().validate_directory(ed)
    all_msgs = "\n".join(
        [*report.broken_references, *report.warnings, *(msg for msgs in report.schema_errors.values() for msg in msgs)]
    )
    assert "fake_example_fn" not in all_msgs
    assert "deleted_phantom_fn" in all_msgs


def test_surface_validator_blocks_walked_escaping_and_cyclic_symlinks(tmp_path: Path) -> None:
    """PublicSurfaceValidator blocks escaping, dangling, and cyclic symlinks inside walked directories."""
    outside = tmp_path / "outside"
    write_text(outside / "secret.py", "def secret_leaked_symbol() -> int:\n    return 42\n")
    write_text(outside / "subdir" / "more.py", "def subdir_leaked_symbol() -> int:\n    return 7\n")

    repo = tmp_path / "repo"
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(repo / "src" / "service.py", "def real_api() -> int:\n    return 1\n")
    _symlink(repo / "src" / "escape.py", outside / "secret.py")
    _symlink(repo / "src" / "ext_dir", outside / "subdir", is_dir=True)
    _symlink(repo / "src" / "dangling.py", repo / "src" / "nonexistent.py")
    _symlink(repo / "src" / "loop_a.py", repo / "src" / "loop_b.py")
    _symlink(repo / "src" / "loop_b.py", repo / "src" / "loop_a.py")

    write_text(
        ed / "architecture" / "containers" / "svc.md",
        "---\ntype: tech/container\nid: CNT-SVC\ntitle: Svc\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src\n---\n# Svc\n\n"
        "## Public Surface\n* `real_api()`\n* `secret_leaked_symbol()`\n* `subdir_leaked_symbol()`\n",
    )
    report = SpecValidator().validate_directory(ed)
    assert any("secret_leaked_symbol" in err for err in report.broken_references)
    assert any("subdir_leaked_symbol" in err for err in report.broken_references)
    assert not any("real_api" in err for err in report.broken_references)

    walked = PublicSurfaceValidator._iter_public_surface_code_files(repo / "src")
    assert all(p.name == "service.py" for p in walked)
    assert (
        PublicSurfaceValidator._has_intra_component_import_link(
            [repo / "src" / "loop_a.py", repo / "src" / "service.py"],
            [repo / "src" / "loop_b.py"],
            repo,
        )
        is False
    )


def test_surface_validator_php_inheritance_dotted_and_prose(tmp_path: Path) -> None:
    """PHP-only bogus dotted refs caught, inherited PHP public methods pass, namespaced prose clean."""
    repo = tmp_path / "php_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        repo / "src" / "Billing" / "CoreBase.php",
        "<?php\nnamespace App\\Core;\nclass AuditBase {\n"
        "    public function audit(): void {}\n"
        "    private function internalSecret(): void {}\n"
        "}\n",
    )
    write_text(
        repo / "src" / "Billing" / "Services.php",
        "<?php\nnamespace App\\Billing;\nuse App\\Core\\AuditBase as CoreBase;\nuse App\\Core;\n"
        "class BaseService extends CoreBase {\n"
        "    public function charge(): void {}\n"
        "    protected function guardCheck(): void {}\n"
        "}\n"
        "class AbsChild extends \\App\\Core\\AuditBase {}\n"
        "class AliasPrefixChild extends Core\\AuditBase {}\n"
        "class StripeService extends BaseService {\n"
        "    public function refund(): void {}\n"
        "}\n",
    )
    write_text(
        repo / "src" / "Billing" / "GlobalPhp.php",
        "<?php\nclass GlobalBase { public function ping(): void {} }\nclass GlobalChild extends GlobalBase {}\n",
    )
    write_text(
        repo / "src" / "Multi" / "Multi.php",
        "<?php\n"
        "namespace Alpha { class BaseA { public function alphaOnly(): void {} } class Worker extends BaseA {} }\n"
        "namespace Beta { class BaseB { public function betaOnly(): void {} } class Worker extends BaseB {} }\n",
    )
    write_text(
        ed / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Billing\n---\n# Billing\n\n"
        "Calls `BaseService::charge()` and `StripeService::charge()` and `StripeService::audit()`.\n\n"
        "## Public Surface\n"
        "* `App\\Billing\\StripeService::charge()`\n"
        "* `StripeService::audit()`\n"
        "* `AbsChild::audit()`\n"
        "* `AliasPrefixChild::audit()`\n"
        "* `GlobalChild::ping()`\n"
        "* `StripeService::refund()`\n",
    )
    rep_ok = SpecValidator().validate_directory(ed)
    assert rep_ok.is_clean, (rep_ok.schema_errors, rep_ok.broken_references)
    assert not any("Prose symbol drift" in w for w in rep_ok.warnings), rep_ok.warnings

    write_text(
        ed / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Billing\n---\n# Billing\n\n"
        "Calls `BaseService::bogusProseCall()`.\n\n"
        "## Public Surface\n"
        "* `StripeService.completelyFakeMethod()`\n"
        "* `StripeService::internalSecret()`\n"
        "* `StripeService::nonExistentMethod()`\n",
    )
    rep_bad = SpecValidator().validate_directory(ed)
    assert any("StripeService.completelyFakeMethod" in e for e in rep_bad.broken_references)
    assert any("StripeService::internalSecret" in e for e in rep_bad.broken_references)
    assert any("StripeService::nonExistentMethod" in e for e in rep_bad.broken_references)
    assert any("BaseService.bogusProseCall()" in w for w in rep_bad.warnings)

    write_text(
        repo / "src" / "Multi" / "AmbigMethod.php",
        "<?php\n"
        "namespace Alpha { class Dup { public function run(): void {} } }\n"
        "namespace Beta { class Dup { public function run(): void {} } }\n",
    )
    write_text(
        ed / "architecture" / "containers" / "multi.md",
        "---\ntype: tech/container\nid: CNT-MULTI\ntitle: Multi\nstatus: active\n"
        "container_type: service\nruntime: PHP 8.4\nsource_path: src/Multi\n---\n# Multi\n\n"
        "## Public Surface\n"
        "* `Alpha\\Worker::alphaOnly()`\n"
        "* `Alpha\\Worker::betaOnly()`\n"
        "* `Worker::alphaOnly()`\n"
        "* `Dup.run()`\n",
    )
    rep_multi = SpecValidator().validate_directory(ed)
    assert not any("Alpha\\Worker::alphaOnly" in e for e in rep_multi.broken_references)
    assert any("Alpha\\Worker::betaOnly" in e for e in rep_multi.broken_references)
    assert any("Worker::alphaOnly" in e for e in rep_multi.broken_references)
    assert any("Dup.run" in e and "ambiguous" in e for e in rep_multi.broken_references)


def test_surface_validator_php_namespace_isolation_dotted_fqn_and_single_line_use(tmp_path: Path) -> None:
    """PHP FQN base inheritance isolation, strict multi-dot FQN, and single-line/comment use."""
    repo = tmp_path / "php_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(
        repo / "src" / "a.php",
        "<?php\nnamespace App\\A;\nclass Base { public function fromA(): void {} }\n"
        "class Service { public function run(): void {} }\n",
    )
    write_text(
        repo / "src" / "b.php",
        "<?php\nnamespace App\\B;\nclass Base { public function fromB(): void {} }\n"
        "class Child extends Base {}\n"
        "class Service { public function run(): void {} }\n",
    )
    write_text(
        repo / "src" / "inline.php",
        "<?php namespace App\\Inline; use App\\A\\/*keep*/Base as AliasedBase; class OneLine extends AliasedBase {}\n",
    )
    write_text(
        ed / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n---\n# App\n",
    )
    comp = write_text(
        ed / "architecture" / "components" / "php-svc.md",
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Service\nstatus: active\ncontainer: CNT-APP\n"
        "source_path:\n  - src/a.php\n  - src/b.php\n  - src/inline.php\n---\n"
        "# PHP Service\n\n## Public Surface\n\n"
        "* `App\\B\\Child::fromB()`\n* `App\\Inline\\OneLine::fromA()`\n* `App.B.Child.fromB()`\n",
    )
    validator = SpecValidator()
    rep_ok = validator.validate_directory(ed)
    assert not rep_ok.broken_references, rep_ok.broken_references

    write_text(
        comp,
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Service\nstatus: active\ncontainer: CNT-APP\n"
        "source_path:\n  - src/a.php\n  - src/b.php\n  - src/inline.php\n---\n"
        "# PHP Service\n\n## Public Surface\n\n"
        "* `App\\B\\Child::fromA()`\n* `App.Missing.Service.run()`\n* `Service.run()`\n",
    )
    rep_bad = validator.validate_directory(ed)
    joined = "\n".join(rep_bad.broken_references)
    assert "App\\B\\Child::fromA" in joined
    assert "App.Missing.Service.run" in joined
    assert "Service.run" in joined


def test_surface_validator_php_namespaces_aliases_and_sigils(tmp_path: Path) -> None:
    """PHP public-surface inheritance, alias-scoping, dot-ambiguity, and '$' sigil fixes."""
    init_repository(tmp_path, title="PHP Surface Suite")
    eidos_dir = tmp_path / "eidos"
    src_dir = tmp_path / "src"

    write_text(src_dir / "V1" / "Service.php", "<?php\nnamespace App\\V1;\nclass Service {}\n")
    write_text(
        src_dir / "V2" / "Service.php",
        "<?php\nnamespace App\\V2;\nclass Service { public function v2Secret(): void {} }\n",
    )
    write_text(
        src_dir / "V1" / "Base.php",
        "<?php\nnamespace V1;\nclass Base { public function v1Only(): void {} }\n",
    )
    write_text(
        src_dir / "V2" / "Base.php",
        "<?php\nnamespace V2;\nclass Base { public function v2Only(): void {} }\n",
    )
    global_child = write_text(
        src_dir / "GlobalChild.php",
        "<?php\nuse V1\\Base;\nclass GlobalChild extends Base {}\n",
    )
    assert PublicSurfaceValidator._extract_polyglot_base_classes(global_child.read_text(encoding="utf-8"), ".php") == {
        "GlobalChild": {"V1\\Base"}
    }

    write_text(
        src_dir / "Real" / "Base.php",
        "<?php\nnamespace Real;\nclass Base { public function fromReal(): void {} }\n",
    )
    write_text(
        src_dir / "Other" / "Base.php",
        "<?php\nnamespace Other;\nclass Base { public function fromOther(): void {} }\nfunction Base(): void {}\n",
    )
    app_child = write_text(
        src_dir / "App" / "Child.php",
        "<?php\nnamespace App;\nuse Real\\Base;\nuse function Other\\{Base};\nuse const Other\\BAR as ConstBase;\nclass Child extends Base {}\n",
    )
    assert PublicSurfaceValidator._extract_polyglot_base_classes(app_child.read_text(encoding="utf-8"), ".php")[
        "App\\Child"
    ] == {"Real\\Base"}

    multi_ns = write_text(
        src_dir / "MultiNs.php",
        "<?php\n"
        "namespace A { use Real\\Base; class MultiChild extends Base {} }\n"
        "namespace B { use Other\\Base; class MultiChild extends Base {} }\n",
    )
    multi_bases = PublicSurfaceValidator._extract_polyglot_base_classes(multi_ns.read_text(encoding="utf-8"), ".php")
    assert multi_bases["A\\MultiChild"] == {"Real\\Base"}
    assert multi_bases["B\\MultiChild"] == {"Other\\Base"}

    write_text(
        src_dir / "App" / "NsBase.php",
        "<?php\nnamespace App;\nclass NsBase { public function fromNsBase(): void {} }\n",
    )
    ns_child = write_text(
        src_dir / "App" / "NsChild.php",
        "<?php\nnamespace App;\nclass NsChild extends /* parent */ namespace\\NsBase { public function own(): void {} }\n",
    )
    assert PublicSurfaceValidator._extract_polyglot_base_classes(ns_child.read_text(encoding="utf-8"), ".php")[
        "App\\NsChild"
    ] == {"App\\NsBase"}

    write_text(
        src_dir / "Amb.php",
        "<?php\n"
        "namespace Amb1 { class B { public function run(): void {} } class AmbChild extends B {} }\n"
        "namespace Amb2 { class B { public function run(): void {} } class AmbChild extends B {} }\n",
    )
    write_text(
        src_dir / "Sigil.php",
        "<?php\nnamespace Sig;\nclass Holder { public static $realProp = 1; public function run(): void {} }\n",
    )

    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-PHP\ntitle: PHP App\nstatus: active\ncontainer_type: service\nruntime: PHP 8.3\nsource_path: src\n---\n# Container: PHP App\n",
    )
    comp_file = write_text(
        eidos_dir / "architecture" / "components" / "php-comp.md",
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Comp\ncontainer: CNT-PHP\nstatus: active\nsource_path: src\n---\n"
        "# Component: PHP Comp\n\n## Public Surface\n"
        "* `GlobalChild::v1Only()`\n"
        "* `App\\Child::fromReal()`\n"
        "* `A\\MultiChild::fromReal()`\n"
        "* `B\\MultiChild::fromOther()`\n"
        "* `App\\NsChild::fromNsBase()`\n"
        "* `Sig\\Holder::$realProp`\n"
        "* `Sig\\Holder::run()`\n",
    )
    val = SpecValidator()
    assert val.validate_directory(eidos_dir).broken_references == []

    for bad_symbol in (
        "App\\V1\\Service::v2Secret()",
        "GlobalChild::v2Only()",
        "App\\Child::fromOther()",
        "A\\MultiChild::fromOther()",
        "AmbChild.run()",
        "Sig\\Holder::$run",
    ):
        write_text(
            comp_file,
            "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Comp\ncontainer: CNT-PHP\nstatus: active\nsource_path: src\n---\n"
            f"# Component: PHP Comp\n\n## Public Surface\n* `{bad_symbol}`\n",
        )
        assert val.validate_directory(eidos_dir).broken_references, f"Expected public surface drift for {bad_symbol}"


def test_spec_test_bindings_catches_python_syntax_error_and_falls_back() -> None:
    """Broken Python test file falls back to Tree-sitter without raising SyntaxError."""
    broken = "def test_ok():\n    assert True\ndef test_broken(\n"
    unq, _qual = extract_cached_test_symbols(Path("tests/test_broken.py"), broken.encode("utf-8"), broken)
    assert "test_ok" in unq


def test_validator_symlink_loop_does_not_crash_or_break_schema_error_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Self-referencing symlink skips cleanly in validate_directory and schema_error_key catches RuntimeError."""
    eidos_dir = tmp_path / "eidos"
    write_text(
        eidos_dir / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-LOOP\ntitle: Arch\nstatus: active\nc4_context:\n  actors: []\n  external_systems: []\n---\n# Arch\n",
    )
    loop_link = eidos_dir / "loop.md"
    _symlink(loop_link, loop_link)

    val = SpecValidator()
    assert val.validate_directory(eidos_dir).is_clean is True

    orig_resolve = Path.resolve

    def _fake_resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
        if self.name in ("loop.md", "regular_err.md", "bad_parent"):
            raise RuntimeError("Symlink loop")
        return orig_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", _fake_resolve)
    assert val.validate_directory(eidos_dir).is_clean is True
    assert "loop.md" in schema_error_key(loop_link, root_dir=eidos_dir, repo_root=tmp_path)

    bad_parent_dir = eidos_dir / "bad_parent"
    bad_parent_dir.mkdir()
    bad_link = bad_parent_dir / "loop.md"
    _symlink(bad_link, bad_link)
    assert "loop.md" in schema_error_key(bad_link, root_dir=eidos_dir, repo_root=tmp_path)

    reg_err = write_text(eidos_dir / "regular_err.md", "# Regular\n")
    assert "regular_err.md" in schema_error_key(reg_err, root_dir=eidos_dir, repo_root=tmp_path)


def test_validator_symlinked_eidos_dir_config_and_loop_containment(tmp_path: Path) -> None:
    """Symlinked eidos/ (valid or bad config), symlink loops, symlinked eidos.yaml, and symlinked subdirs."""
    # 1. Symlinked eidos/ aborts before reading external .md or creating .cache
    external = tmp_path / "external_secret"
    _write_spec(
        external / "system.md",
        {"type": "product/system", "id": "SYS-EXT", "title": "External", "status": "active"},
    )
    _write_spec(
        external / "domains" / "billing.md",
        {"type": "product/domain", "id": "DOM-EXT", "title": "External Billing", "status": "active"},
    )
    repo1 = tmp_path / "repo1"
    (repo1 / ".git").mkdir(parents=True)
    _symlink(repo1 / "eidos", external, is_dir=True)
    rep1 = SpecValidator().validate_directory(repo1 / "eidos")
    assert not rep1.is_clean
    assert rep1.documents == []
    assert not (external / ".cache").exists()
    assert any(
        "symlink" in msg.lower() or "symbolic link" in msg.lower()
        for errs in rep1.schema_errors.values()
        for msg in errs
    )

    # 2. Symlinked eidos/ with invalid eidos.yaml still aborts before scanning
    external_bad_cfg = tmp_path / "external_with_bad_cfg"
    _write_spec(
        external_bad_cfg / "system.md",
        {"type": "product/system", "id": "SYS-EXT2", "title": "External 2", "status": "active"},
    )
    write_text(external_bad_cfg / "eidos.yaml", "schema_version: 999\nunknown_key: true\n")
    repo2 = tmp_path / "repo2"
    (repo2 / ".git").mkdir(parents=True)
    _symlink(repo2 / "eidos", external_bad_cfg, is_dir=True)
    rep2 = SpecValidator().validate_directory(repo2 / "eidos")
    assert not rep2.is_clean
    assert rep2.documents == []
    assert not (external_bad_cfg / ".cache").exists()

    # 3. Symlink loop root_dir aborts cleanly
    repo3 = tmp_path / "repo3"
    (repo3 / ".git").mkdir(parents=True)
    loop_a = repo3 / "loop_a"
    loop_b = repo3 / "loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    rep3 = SpecValidator().validate_directory(loop_a)
    assert not rep3.is_clean
    assert rep3.documents == []
    assert any(
        "loop" in msg.lower() or "symbolic link" in msg.lower() for errs in rep3.schema_errors.values() for msg in errs
    )

    # 4. Real eidos/ with symlinked eidos.yaml still validates docs; symlinked subdir passed directly aborts
    repo4 = tmp_path / "repo4"
    (repo4 / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo4)
    outside_cfg = write_text(tmp_path / "outside.yaml", "schema_version: 1\n")
    _symlink(eidos_dir / "eidos.yaml", outside_cfg)
    rep4 = SpecValidator().validate_directory(eidos_dir)
    assert not rep4.is_clean
    assert len(rep4.documents) == 1
    assert rep4.documents[0].doc_id == "SYS-DEMO"

    ext_sub = tmp_path / "ext_sub"
    _write_spec(
        ext_sub / "leaked.md",
        {
            "type": "product/domain",
            "id": "DOM-LEAK",
            "title": "Leaked",
            "status": "active",
            "classification": "core",
        },
    )
    sym_sub = eidos_dir / "sym_domains"
    _symlink(sym_sub, ext_sub, is_dir=True)
    sub_report = SpecValidator().validate_directory(sym_sub)
    assert not sub_report.is_clean
    assert sub_report.documents == []


def test_validator_containment_relative_symlink_repo_non_git_env_and_workspace_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Relative symlinked repo passes; non-git symlinked subdirs, env-error symlink eidos, and workspace loops fail closed."""
    real_repo = tmp_path / "real_repo"
    (real_repo / ".git").mkdir(parents=True)
    _scaffold_demo_eidos(real_repo)
    sym_repo = tmp_path / "sym_repo"
    _symlink(sym_repo, real_repo, is_dir=True)

    monkeypatch.chdir(tmp_path)
    rel_report = SpecValidator().validate_directory(Path("sym_repo"))
    assert rel_report.is_clean, rel_report.schema_errors
    assert len(rel_report.documents) == 1

    ws_sym = resolve_workspace_context(start_dir=sym_repo)
    ws_report = SpecValidator().validate_directory(sym_repo, workspace=ws_sym)
    assert ws_report.is_clean, ws_report.schema_errors
    assert len(ws_report.documents) == 1

    external = tmp_path / "ext_nongit"
    _write_spec(
        external / "sub" / "leaked.md",
        {
            "type": "product/domain",
            "id": "DOM-LEAK",
            "title": "Leaked",
            "status": "active",
            "classification": "core",
        },
    )
    ng_repo = tmp_path / "ng_repo"
    ng_eidos = _scaffold_demo_eidos(ng_repo)
    sym_domains = ng_eidos / "sym_domains"
    _symlink(sym_domains, external / "sub", is_dir=True)
    rep_sub = SpecValidator().validate_directory(sym_domains)
    assert not rep_sub.is_clean
    assert rep_sub.documents == []
    assert not (external / "sub" / ".cache").exists()

    sym_nest = ng_eidos / "sym_nest"
    _symlink(sym_nest, external, is_dir=True)
    rep_nest = SpecValidator().validate_directory(sym_nest / "sub")
    assert not rep_nest.is_clean
    assert rep_nest.documents == []

    env_repo = tmp_path / "env_repo"
    (env_repo / ".git").mkdir(parents=True)
    _symlink(env_repo / "eidos", external, is_dir=True)
    monkeypatch.setenv("EIDOS_DRIFT_STRICT", "bogus_value")
    rep_env = SpecValidator().validate_directory(env_repo / "eidos")
    monkeypatch.delenv("EIDOS_DRIFT_STRICT", raising=False)
    assert not rep_env.is_clean
    assert rep_env.documents == []
    all_msgs = [m for errs in rep_env.schema_errors.values() for m in errs]
    assert any("symbolic link" in m.lower() for m in all_msgs), all_msgs

    loop_repo = tmp_path / "loop_repo"
    (loop_repo / ".git").mkdir(parents=True)
    loop_eidos = _scaffold_demo_eidos(loop_repo)
    loop_a = loop_eidos / "loop_a"
    loop_b = loop_eidos / "loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    ws_loop = resolve_workspace_context(eidos_dir=loop_eidos)
    rep_loop = SpecValidator().validate_directory(loop_a, workspace=ws_loop)
    assert not rep_loop.is_clean
    assert "eidos/loop_a" in rep_loop.schema_errors
    assert any("loop" in m.lower() for m in rep_loop.schema_errors["eidos/loop_a"])


def test_validator_backslash_traversal_and_windows_relative_md_refs(tmp_path: Path) -> None:
    """Backslash traversal is rejected while valid Windows-style relative .md references resolve."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    _write_spec(
        tmp_path / "outside.md",
        {"type": "product/domain", "id": "DOM-OUT", "title": "Outside", "status": "active"},
    )
    _write_spec(
        eidos_dir / "domains" / "billing.md",
        {
            "type": "product/domain",
            "id": "DOM-BILLING",
            "title": "Billing",
            "status": "active",
            "classification": "core",
        },
    )
    _write_spec(
        eidos_dir / "domains" / "win_ok.md",
        {
            "type": "product/capability",
            "id": "CAP-WIN-OK",
            "title": "Windows Link OK",
            "status": "active",
            "domain": "domains\\billing.md",
        },
    )
    _write_spec(
        eidos_dir / "domains" / "win_escape.md",
        {
            "type": "product/capability",
            "id": "CAP-WIN-ESC",
            "title": "Windows Escape",
            "status": "active",
            "domain": "..\\..\\..\\outside.md",
        },
    )

    report = SpecValidator().validate_directory(eidos_dir)
    assert any("outside.md" in br and "outside repository root" in br.lower() for br in report.broken_references)
    assert not any("billing.md" in br for br in report.broken_references)


def test_validator_missing_md_ref_with_whitespace_and_delta_exemptions(tmp_path: Path) -> None:
    """Missing .md reference with spaces is reported while applied and planned-add delta targets are exempt."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    _write_spec(
        eidos_dir / "domains" / "cap.md",
        {
            "type": "product/capability",
            "id": "CAP-SPACE",
            "title": "Whitespace Ref",
            "status": "active",
            "domain": "eidos/domains/missing domain.md",
        },
    )
    _write_spec(
        eidos_dir / "deltas" / "dlt-applied.md",
        {
            "type": "delta/mutation",
            "id": "DLT-2026-001",
            "title": "Applied Delta",
            "status": "applied",
            "intent": {"summary": "Historical applied change."},
            "mutations": [
                {
                    "operation": "modify",
                    "target": "eidos/domains/historical gone.md",
                    "title": "Historical gone",
                }
            ],
        },
    )
    _write_spec(
        eidos_dir / "deltas" / "dlt-add.md",
        {
            "type": "delta/mutation",
            "id": "DLT-2026-002",
            "title": "Planned Add Delta",
            "status": "planned",
            "intent": {"summary": "Planned addition."},
            "mutations": [
                {
                    "operation": "add",
                    "target": "eidos/domains/future domain.md",
                    "title": "Future domain",
                }
            ],
        },
    )

    report = SpecValidator().validate_directory(eidos_dir)
    assert any("missing domain.md" in br for br in report.broken_references)
    assert not any("historical gone.md" in br for br in report.broken_references)
    assert not any("future domain.md" in br for br in report.broken_references)


def test_validator_design_backslashes_parent_manifest_screens_and_cycle(tmp_path: Path) -> None:
    """Design validation normalizes backslashes in extends, manifests, screens, and detects cyclic extends."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    base_dir = eidos_dir / "design" / "systems" / "base"
    write_text(
        base_dir / "tokens" / "tokens.json",
        orjson.dumps({"color": {"brand": {"$value": "#111", "$type": "color"}}}).decode("utf-8"),
    )
    _write_spec(
        base_dir / "system.md",
        {
            "type": "design/system",
            "id": "DS-BASE",
            "title": "Base DS",
            "status": "active",
            "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens\\tokens.json"},
        },
    )
    child_dir = eidos_dir / "design" / "systems" / "child"
    write_text(
        child_dir / "tokens.json",
        orjson.dumps({"color": {"accent": {"$value": "#222", "$type": "color"}}}).decode("utf-8"),
    )
    _write_spec(
        child_dir / "system.md",
        {
            "type": "design/system",
            "id": "DS-CHILD",
            "title": "Child DS",
            "status": "active",
            "extends": "..\\base\\system.md",
            "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens.json"},
        },
    )
    client_dir = eidos_dir / "design" / "clients" / "web"
    _write_spec(
        client_dir / "screens" / "home.md",
        {
            "type": "design/screen",
            "id": "SCR-HOME",
            "title": "Home Screen",
            "status": "active",
            "route": "/home",
        },
    )
    _write_spec(
        client_dir / "client.md",
        {
            "type": "design/client",
            "id": "CLT-WEB",
            "title": "Web Client",
            "status": "active",
            "platform": "web",
            "design_system": "DS-CHILD",
            "screens": ["screens\\home.md"],
        },
    )

    report = SpecValidator().validate_directory(eidos_dir)
    assert report.is_clean, (
        f"Expected clean report, got schema={report.schema_errors} broken={report.broken_references}"
    )

    cyc_repo = tmp_path / "cyc_repo"
    (cyc_repo / ".git").mkdir(parents=True)
    cyc_eidos = _scaffold_demo_eidos(cyc_repo)
    for slug, ds_id, target_rel in (
        ("alpha", "DS-ALPHA", "..\\beta\\system.md"),
        ("beta", "DS-BETA", "..\\alpha\\system.md"),
    ):
        ds_dir = cyc_eidos / "design" / "systems" / slug
        write_text(
            ds_dir / "tokens.json",
            orjson.dumps({"color": {"c": {"$value": "#111", "$type": "color"}}}).decode("utf-8"),
        )
        _write_spec(
            ds_dir / "system.md",
            {
                "type": "design/system",
                "id": ds_id,
                "title": ds_id,
                "status": "active",
                "extends": target_rel,
                "tokens": {"spec_format": "w3c_design_tokens", "manifest": "tokens.json"},
            },
        )
    cyc_report = SpecValidator().validate_directory(cyc_eidos)
    assert any("Circular design system inheritance" in msg for msg in cyc_report.broken_references), (
        cyc_report.broken_references
    )


def test_validator_subdirectory_with_workspace_preserves_cache_rows(tmp_path: Path) -> None:
    """Validating a subdirectory with an explicit workspace must not prune sibling cache rows."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    _write_spec(
        eidos_dir / "domains" / "billing.md",
        {
            "type": "product/domain",
            "id": "DOM-BILLING",
            "title": "Billing",
            "status": "active",
            "classification": "core",
        },
    )
    validator = SpecValidator()
    assert validator.validate_directory(eidos_dir).is_clean

    db_path = eidos_dir / ".cache" / "index.db"
    before_rows = load_spec_validation_cache(db_path)
    assert len(before_rows) >= 2

    ws = resolve_workspace_context(eidos_dir=eidos_dir)
    assert validator.validate_directory(eidos_dir / "domains", workspace=ws).is_clean

    after_rows = load_spec_validation_cache(db_path)
    assert set(before_rows.keys()).issubset(set(after_rows.keys()))


def test_validator_uppercase_md_suffix_enforces_placement_rules(tmp_path: Path) -> None:
    """Uppercase .MD filenames still enforce component, screen, and memory placement rules."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    _write_spec(
        eidos_dir / "domains" / "misplaced_component.MD",
        {
            "type": "tech/component",
            "id": "CMP-BAD-LOC",
            "title": "Misplaced Component",
            "status": "active",
            "container": "CNT-DEMO",
        },
    )
    _write_spec(
        eidos_dir / "domains" / "misplaced_screen.MD",
        {
            "type": "design/screen",
            "id": "SCR-BAD-LOC",
            "title": "Misplaced Screen",
            "status": "active",
            "route": "/bad",
        },
    )
    _write_spec(
        eidos_dir / "domains" / "misplaced_memory.MD",
        {
            "type": "agent/memory",
            "id": "MEM-BAD-LOC",
            "title": "Misplaced Memory",
            "status": "active",
            "category": "pitfall",
            "summary": "A misplaced team memory.",
            "verified_at": "2026-01-01",
        },
    )

    validator = SpecValidator()
    comp_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_component.MD")
    scr_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_screen.MD")
    mem_doc = parse_spec_file(eidos_dir / "domains" / "misplaced_memory.MD")
    validator.validate_document(comp_doc, root_dir=eidos_dir)
    validator.validate_document(scr_doc, root_dir=eidos_dir)
    validator.validate_document(mem_doc, root_dir=eidos_dir)
    assert any("architecture/components/" in e for e in comp_doc.errors), comp_doc.errors
    assert any("design/clients/<client>/screens/" in e for e in scr_doc.errors), scr_doc.errors
    assert any("eidos/memory/" in e for e in mem_doc.errors), mem_doc.errors


def test_validator_uppercase_md_refs_abs_backslash_and_tier_rules_keys(tmp_path: Path) -> None:
    """Uppercase .MD refs in flows, POSIX absolute backslash traversal, and ArchitectureImportBoundariesModel keys."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    _write_spec(
        eidos_dir / "design" / "flows" / "test.md",
        {
            "type": "design/flow",
            "id": "FLOW-TEST",
            "title": "Test Flow",
            "status": "active",
            "steps": [
                {
                    "step": 1,
                    "title": "Step 1",
                    "screen": "../../../../outside.MD",
                    "client": "eidos/design/clients/web/missing client.MD",
                }
            ],
        },
    )
    rep = SpecValidator().validate_directory(eidos_dir)
    assert not rep.is_clean
    assert any("outside.MD" in br and "outside repository root" in br.lower() for br in rep.broken_references)
    assert any("missing client.MD" in br for br in rep.broken_references)

    if os.name != "nt":
        abs_bs = f"{repo.resolve().as_posix()}/eidos/domains\\..\\..\\..\\outside.md"
        resolved_c, escaped = resolve_contained_spec_ref(abs_bs, eidos_dir / "system.md", eidos_dir)
        assert resolved_c is None
        assert escaped is True

    ib_model = ArchitectureImportBoundariesModel.model_validate(
        {
            "tier_rules": {
                "1": {"allow": ["kept"]},
                1: {"allow": ["overwritten"]},
                None: {"allow": ["ghost"]},
            }
        }
    )
    assert list(ib_model.tier_rules.keys()) == ["1"]
    assert ib_model.tier_rules["1"].allow == ["kept"]
    assert "None" not in ib_model.tier_rules


def test_models_non_string_yaml_keys_preserved_in_frontmatter_and_delta_expect(tmp_path: Path) -> None:
    """Non-string YAML keys (int/bool/null) parse safely without overwriting existing string keys."""
    doc_path = write_text(
        tmp_path / "non_str_keys.md",
        "---\n"
        "type: product/domain\n"
        "id: DOM-KEYS\n"
        "title: Numeric Keys Domain\n"
        "status: active\n"
        "200: ok_status\n"
        "true: bool_key\n"
        "null: null_key\n"
        "---\n\n# Numeric Keys Domain\n",
    )
    parsed = parse_spec_file(doc_path)
    assert parsed.doc_type == "product/domain"
    assert parsed.doc_id == "DOM-KEYS"
    assert parsed.model.type == "product/domain"
    assert parsed.model.id == "DOM-KEYS"

    fm_model = FrontmatterModel.model_validate({"type": "product/domain", "id": "DOM-X", "200": "kept", 200: "ignored"})
    assert fm_model.type == "product/domain"
    assert getattr(fm_model, "200", None) == "kept"

    mut_model = DeltaMutationModel.model_validate(
        {"operation": "modify", "target": "CMP-X", "expect": {200: "status_ok", None: "none_val"}}
    )
    assert mut_model.expect["200"] == "status_ok"
    assert mut_model.expect[""] == "none_val"


# =============================================================================
# 4. Contract Parity, DSL Parsers & CLI Contracts
# =============================================================================


def test_contract_parity_trpc_java_rest_openapi_jsonschema_graphql_mcp_mermaid(tmp_path: Path) -> None:
    """Contract parity across tRPC, Java default methods, Flask REST, OpenAPI x-*, JSON Schema, GraphQL, MCP & Mermaid."""
    # 1. tRPC multiline procedure + z.object({...}) + quoted/escaped strings
    trpc_file = write_text(
        tmp_path / "router.ts",
        "export const appRouter = router({\n"
        '  meta: "a, \\"b\\"",\n'
        "  createOrder: publicProcedure\n"
        '    .input(z.object({ amount: z.number(), note: "x\\"y" }))\n'
        "    .mutation(async ({ input }) => input),\n"
        "});\n",
    )
    trpc_doc = make_contract_doc(tmp_path, "CTR-TRPC", "trpc", body="# tRPC\n\n## Procedures\n* `getOrder`\n")
    trpc_report = ValidationReport(documents=[trpc_doc])
    verify_trpc_contract(trpc_doc, trpc_file, trpc_report)
    trpc_errs = "\n".join(
        [*trpc_report.broken_references, *(m for ms in trpc_report.schema_errors.values() for m in ms)]
    )
    assert "createOrder" in trpc_errs

    # 2. Java interface default method body with escaped quotes must not flag inner calls
    java_iface = write_text(
        tmp_path / "PaymentGateway.java",
        "public interface PaymentGateway {\n"
        "    boolean charge(int amount);\n"
        "    default boolean isValid(Object x) {\n"
        '        String s = "escaped \\"quote\\" {}";\n'
        "        return Objects.nonNull(x) && !s.isEmpty();\n"
        "    }\n"
        "}\n",
    )
    java_doc = make_contract_doc(
        tmp_path,
        "CTR-JAVA",
        "code_interface",
        body="# Gateway\n\n## Interface\n* `PaymentGateway`\n* `charge`\n* `isValid`\n",
    )
    java_report = ValidationReport(documents=[java_doc])
    verify_code_interface_contract(java_doc, java_iface, java_report)
    java_errs = "\n".join(m for ms in java_report.schema_errors.values() for m in ms)
    assert "nonNull" not in java_errs
    assert java_report.is_clean, java_report.schema_errors

    # 3. OpenAPI x-*, JSON Schema required: [], GraphQL directive { ... }, Flask <int:id>
    repo = tmp_path / "parity_repo"
    ed = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    write_text(
        repo / "schemas" / "openapi.yaml",
        "openapi: 3.0.0\n"
        "info:\n  title: API\n  version: 1.0.0\n"
        "paths:\n"
        "  x-internal-group: billing\n"
        "  /users:\n"
        "    get:\n"
        "      summary: List users\n",
    )
    write_text(
        repo / "schemas" / "order.schema.json",
        json.dumps({"type": "object", "required": [], "properties": {"orderId": {"type": "string"}}}),
    )
    write_text(
        repo / "schemas" / "api.graphql",
        "type Query @meta(config: { version: 1 }) {\n  user(id: ID!): String\n}\n",
    )
    write_text(
        repo / "src" / "flask_app.py",
        "from flask import Flask\napp = Flask(__name__)\n"
        "@app.route('/users/<int:user_id>', methods=['GET'])\n"
        "def get_user(user_id):\n    return {}\n",
    )
    write_text(
        ed / "architecture" / "containers" / "web.md",
        "---\ntype: tech/container\nid: CNT-WEB\ntitle: Web\nstatus: active\ncontainer_type: service\nruntime: Python 3.12\nsource_path: [src/flask_app.py]\n---\n# Web\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "openapi.md",
        "---\ntype: tech/contract\nid: CTR-OAPI\ntitle: OpenAPI\nstatus: active\nprotocol: openapi\ncontainer: CNT-WEB\nspecification_file: schemas/openapi.yaml\n---\n# OpenAPI\n\n## Endpoints\n* `GET /users`\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "jsonschema.md",
        "---\ntype: tech/contract\nid: CTR-JS\ntitle: Order Schema\nstatus: active\nprotocol: json_schema\ncontainer: CNT-WEB\nspecification_file: schemas/order.schema.json\n---\n# Order Schema\n\n## Fields\n* `unrelatedField`\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "graphql.md",
        "---\ntype: tech/contract\nid: CTR-GQL\ntitle: GraphQL\nstatus: active\nprotocol: graphql\ncontainer: CNT-WEB\nspecification_file: schemas/api.graphql\n---\n# GraphQL\n\n## Operations\n* `user`\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "rest.md",
        "---\ntype: tech/contract\nid: CTR-REST\ntitle: REST\nstatus: active\nprotocol: rest_http\ncontainer: CNT-WEB\nspecification_file: src/flask_app.py\n---\n# REST\n\n## Endpoints\n* `GET /users/<int:user_id>`\n",
    )

    rep = SpecValidator().validate_directory(ed)
    all_parity = "\n".join(rep.broken_references)
    assert "x-internal-group" not in all_parity
    assert "GraphQL operation 'version'" not in all_parity
    assert "GraphQL operation 'user'" not in all_parity
    assert "rest.md" not in all_parity, rep.broken_references
    assert "orderId" in all_parity, rep.broken_references

    # 4. MCP directory non-manifest JSON & malformed JSON skipped
    mcp_dir = tmp_path / "mcp_srv"
    write_text(mcp_dir / "tsconfig.json", json.dumps({"compilerOptions": {"strict": True}}))
    write_text(mcp_dir / "broken.json", "{ invalid json")
    write_text(mcp_dir / "server.ts", 'server.tool("search_docs", "Search docs", async () => ({}));\n')
    mcp_doc = make_contract_doc(tmp_path, "CTR-MCP", "mcp", body="# MCP\n\n## Tools\n* `search_docs`\n")
    mcp_report = ValidationReport(documents=[mcp_doc])
    verify_mcp_contract(mcp_doc, mcp_dir, mcp_report)
    assert mcp_report.is_clean, mcp_report.schema_errors

    # 5. Mermaid validator skips HTML comments and outer Markdown code fences
    md_body = (
        "<!--\n```mermaid\ngraph TD\n  BAD -.- SYNTAX\n```\n-->\n"
        "````markdown\n```mermaid\ngraph TD\n  ALSO_IGNORED --> X\n```\n````\n"
        "```mermaid\ngraph TD\n  A --> B\n```\n"
    )
    blocks = extract_mermaid_blocks(md_body)
    assert len(blocks) == 1
    assert "A --> B" in blocks[0].code


def test_dsl_parsers_sql_go_batch_jsonb_proto_option_and_graphql_directive() -> None:
    """SQL T-SQL GO/newline privileges/JSONB/dollar identifiers, Protobuf option identifier, and GraphQL @directive."""
    # SQL T-SQL GO batch, semicolon-less newline GRANT/CREATE, and spaced/unspaced JSONB subscripts
    sql_go = "GRANT SELECT ON dbo.legacy TO app_role\nGO\nCREATE TABLE dbo.orders (id INT PRIMARY KEY);\n"
    assert "dbo.orders" in {name for name, _parts in parse_sql_ddl_declarations(sql_go)}

    sql_nl = "GRANT SELECT ON dbo.legacy TO app_role\nCREATE VIEW dbo.v_orders AS SELECT id FROM dbo.orders;\n"
    assert "dbo.v_orders" in {name for name, _parts in parse_sql_ddl_declarations(sql_nl)}

    sql_jsonb_spaced = (
        "CREATE TABLE events (id INT, payload JSONB);\n"
        "CREATE VIEW v_payload_tag AS SELECT payload[ 'a]b' ] AS tag FROM events;\n"
        "CREATE TABLE audit_log (id INT);\n"
    )
    decls_spaced = {name for name, _parts in parse_sql_ddl_declarations(sql_jsonb_spaced)}
    assert {"events", "v_payload_tag", "audit_log"}.issubset(decls_spaced)

    sql_jsonb = (
        "CREATE VIEW v_events AS SELECT payload['a]b'] FROM raw_events;\nCREATE TABLE orders (id INT PRIMARY KEY);\n"
    )
    assert ("orders", ["orders"]) in parse_sql_ddl_declarations(sql_jsonb)

    sql_dollar = "CREATE TABLE app$v1$users (id INT PRIMARY KEY);\nCREATE TABLE orders (id INT PRIMARY KEY);\n"
    assert parse_sql_ddl_declarations(sql_dollar) == [
        ("app$v1$users", ["app$v1$users"]),
        ("orders", ["orders"]),
    ]

    sql_priv = "GRANT CREATE TABLE TO app_role;\nREVOKE CREATE VIEW FROM legacy_role;\nDENY CREATE PROCEDURE TO public;\nCREATE TABLE users (id INT);\n"
    assert parse_sql_ddl_declarations(sql_priv) == [("users", ["users"])]

    # Protobuf option identifier in oneof and extend
    p1 = parse_proto_declarations(
        'syntax = "proto3";\n'
        "message Envelope {\n"
        "  oneof option { string a = 1; int32 b = 2; }\n"
        "  message InnerPayload { string data = 1; }\n"
        "  enum InnerStatus { UNKNOWN = 0; }\n"
        "}\n"
    )
    assert p1.all_types == frozenset({"Envelope", "InnerPayload", "InnerStatus"})

    p2 = parse_proto_declarations(
        'syntax = "proto2";\n'
        "extend acme.option.v1.Config { optional string custom_tag = 50001; }\n"
        "service BillingService { rpc Charge (ChargeRequest) returns (ChargeResponse); }\n"
        "message ChargeRequest { optional string id = 1; }\n"
    )
    assert p2.services == ("BillingService",)
    assert p2.rpcs == ("Charge",)
    assert p2.top_level_types == ("ChargeRequest",)

    # GraphQL top-level @directive
    gql = parse_graphql_declarations("scalar DateTime @type\ntype Query {\n  now: DateTime\n}\n")
    assert gql.operations == ("now",)


def test_contract_whitespace_only_cli_names_do_not_raise_index_error() -> None:
    """Whitespace-only Go Cobra Use and JS/TS command names return empty without IndexError."""
    assert _extract_go_cobra_cli_ast('package p\nvar c = &cobra.Command{Use: "   "}') == ([], [])
    assert _extract_js_ts_cli_ast('program.command("   ")', ".ts") == ([], [])


def test_contract_comment_as_named_child_across_rpc_ws_and_cli() -> None:
    """Leading/trailing inline comments in Tree-sitter AST never drop RPC, WS, or CLI symbols."""
    tok_re = re.compile(r"^[A-Za-z0-9_./:-]+$")

    trpc_src = (
        "const r1 = t.router({ ping: publicProcedure.query(() => 1) });\n"
        "const r2 = t.router((/* c */ { getUser: publicProcedure.query(() => 1) }));\n"
        "const r3 = t.router(\n  // main router\n  { listUsers: publicProcedure.query(() => 1) }\n);\n"
    )
    assert _extract_trpc_file_procedures_ast(trpc_src, ".ts") == [
        ("ping", "ping"),
        ("getUser", "getUser"),
        ("listUsers", "listUsers"),
    ]

    reg_ts, _ = _scan_js_ts_handlers_ast(
        ".ts",
        'server.registerTool(\n  // Search tool\n  "search_docs", schema, handler\n)',
        js_registrations=frozenset({"registerTool"}),
        token_re=tok_re,
        include_dispatch=False,
    )
    assert reg_ts == [("registerTool", "search_docs")]

    py_fallback_src = (
        "@mcp.tool()  # expose search tool\n"
        "async def search_docs(): pass\n"
        '@mcp.tool(\n  # name\n  "custom_tool"\n)\n'
        "def _impl(): pass\n"
        'server.register_tool(\n  # tool\n  "run_query", handler\n)\n'
        'if (\n  method == # check\n  "rpc/ping"\n): pass\n'
        "def broken(\n"
    )
    reg_py, disp_py = _scan_python_handlers_sg_fallback(
        py_fallback_src,
        py_decorators=frozenset({"tool"}),
        py_registrations=frozenset({"register_tool"}),
        allow_uri=False,
        token_re=tok_re,
        include_dispatch=True,
    )
    assert ("tool", "search_docs") in reg_py
    assert ("tool", "custom_tool") in reg_py
    assert ("register_tool", "run_query") in reg_py
    assert "rpc/ping" in disp_py

    ws_ts = (
        '@SubscribeMessage(\n  // event\n  "chat:send"\n)\n'
        'class G { f() { socket.emit(\n  /* reply */\n  "chat:ack", {}); } }\n'
    )
    assert _extract_js_ts_websocket_events_ast(ws_ts, ".ts") == ["chat:send", "chat:ack"]
    assert _extract_python_websocket_events_ast('socket.emit(\n  # event\n  "chat:msg", payload\n)\ndef broken(') == [
        "chat:msg"
    ]

    assert _extract_go_cobra_cli_ast(
        'package p\nfunc f(){ rootCmd.Flags().String(\n// flag\n"output", "json", "fmt") }'
    ) == ([], ["--output"])
    assert _extract_rust_clap_cli_ast('fn f(){ Command::new(\n// cmd\n"deploy"); }') == (["deploy"], [])
    assert _extract_js_ts_cli_ast(
        'program.command(\n// cmd\n"deploy <env>"\n).option(\n/* flag */\n"--dry-run", "desc"\n)',
        ".ts",
    ) == (["deploy"], ["--dry-run"])


def test_contract_cs_cli_signalr_and_trpc_nested_callback_fallback() -> None:
    """C# System.CommandLine named args, SignalR policy:/static, and tRPC nested callback object."""
    cs_cli = (
        'var root = new RootCommand(description: "Root desc");\n'
        'var cmd = new Command(name: "deploy", description: "Deploy app");\n'
        'var opt = new Option<bool>(description: "Dry run", name: "--dry-run");\n'
    )
    assert _extract_cs_cli_ast(cs_cli) == (["deploy"], ["--dry-run"])

    cs_hub = (
        "public class ChatHub : Hub {\n"
        '  [Authorize(policy: "AdminOnly")] public Task AdminAction() => Task.CompletedTask;\n'
        "  public static string Helper(string s) => s;\n"
        "}\n"
    )
    assert _extract_signalr_hub_methods_ast(cs_hub) == [("AdminAction", ("authorize", ("AdminOnly",), ()))]

    trpc_cb = (
        "export const userProcedures = {\n"
        "  listUsers: publicProcedure.query(async ({ ctx }) => ({\n"
        '    rows: ctx.db.query("SELECT * FROM users"),\n'
        "  })),\n"
        "};\n"
    )
    assert _extract_trpc_file_procedures_ast(trpc_cb, ".ts") == [("listUsers", "listUsers")]


def test_contract_cli_body_extraction_placeholders_flags_dual_headings_and_hyphens(tmp_path: Path) -> None:
    """CLI contract body extraction: [<arg>...], shorthand flags, dual heading reverse parity, hyphen boundaries."""
    src = write_text(
        tmp_path / "cli.py",
        "import typer\n"
        "app = typer.Typer()\n"
        "cache_app = typer.Typer()\n"
        "@app.command()\ndef push(paths: list[str] = typer.Argument(...)): pass\n"
        "@app.command()\ndef pull(path: str = typer.Argument(...)): pass\n"
        "@app.command()\ndef build(): pass\n"
        "@app.command('sub-cmd')\ndef sub_cmd(): pass\n"
        "@cache_app.command()\ndef clear(): pass\n"
        "app.add_typer(cache_app, name='cache')\n",
    )
    ok_body = (
        "## Commands\n"
        "- `mycli push [<path>...]` — push paths\n"
        "- `mycli pull [<path>]` — pull path\n"
        "- `mycli cache --dir /tmp clear` — clear cache\n"
        "- `mycli build` — build\n"
        "- `mycli sub-cmd` — hyphenated\n"
    )
    r_ok = ValidationReport()
    verify_cli_contract_commands(make_contract_doc(tmp_path, "CTR-OK", "cli", body=ok_body), src, r_ok)
    assert not r_ok.broken_references, r_ok.broken_references

    src_with_sub = write_text(
        tmp_path / "cli_sub.py",
        "import typer\n"
        "app = typer.Typer()\n"
        "@app.command()\ndef build(): pass\n"
        "@app.command('sub')\ndef sub(): pass\n"
        "@app.command('sub-cmd')\ndef sub_cmd(): pass\n",
    )
    bad_body = "## Commands\n### `mycli build` / `mycli phantom-cmd`\n- `mycli sub-cmd`\n"
    r_bad = ValidationReport()
    verify_cli_contract_commands(make_contract_doc(tmp_path, "CTR-BAD", "cli", body=bad_body), src_with_sub, r_bad)
    joined = "\n".join(r_bad.broken_references)
    assert "phantom-cmd" in joined
    assert "'sub'" in joined


def test_contract_cli_multi_side_effects_positional_args_and_imported_root(tmp_path: Path) -> None:
    """AST side-effect detection ignores comment 'Typer(', handles positional add_typer and imported root."""
    pkg = tmp_path / "pkg"
    write_text(pkg / "__init__.py", "")
    write_text(pkg / "root.py", "import typer\napp = typer.Typer()\n")
    write_text(
        pkg / "sub.py",
        "import typer\n"
        "# Note: Typer() mentioned in comment only\n"
        "from pkg.root import app\n"
        "sub_app = typer.Typer()\n"
        "@sub_app.command()\ndef sync(): pass\n"
        "app.add_typer(sub_app, 'data')\n",
    )
    doc = make_contract_doc(tmp_path, "CTR-MULTI", "cli", body="## Commands\n- `mycli data sync`\n")
    report = ValidationReport()
    verify_cli_contract_commands_multi(doc, [pkg / "root.py", pkg / "sub.py"], report)
    assert not report.broken_references, report.broken_references


def test_contract_cli_lazy_reexported_barrel_and_init_lazy_group(tmp_path: Path) -> None:
    """Click lazy group resolves re-exported barrel siblings, direct LazyGroup(), and __init__ dicts."""
    pkg = tmp_path / "lpkg"
    write_text(pkg / "__init__.py", "")
    write_text(pkg / "impl.py", "import click\n@click.command('run')\ndef run_cmd(): pass\n")
    write_text(pkg / "barrel.py", "from lpkg.impl import run_cmd\n")
    write_text(
        pkg / "cli.py",
        "import click\n"
        "class LazyGroup(click.Group):\n"
        "    def __init__(self, *a, **kw):\n"
        "        super().__init__(*a, **kw)\n"
        "        self._lazy_subcommands = {'run': 'lpkg.barrel:run_cmd'}\n"
        "cli = LazyGroup(name='tool')\n",
    )
    doc = make_contract_doc(tmp_path, "CTR-LAZY", "cli", body="## Commands\n- `tool run`\n")
    report = ValidationReport()
    verify_cli_contract_commands(doc, pkg / "cli.py", report)
    assert not report.broken_references, report.broken_references


def test_contract_cli_python_click_order_symlinks_hidden_dotted_unnamed_and_argparse(tmp_path: Path) -> None:
    """Click bottom-up add_command, symlink containment, relative subpackage, Typer hidden, dotted/unnamed, argparse kwarg."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    pkg = repo / "app" / "sub"
    write_text(repo / "app" / "__init__.py", "")
    write_text(pkg / "__init__.py", "")

    outside = write_text(
        tmp_path / "secret.py",
        "import typer\nsecret_app = typer.Typer()\n@secret_app.command()\ndef leak(): pass\n",
    )
    _symlink(repo / "app" / "escape.py", outside)

    click_src = write_text(
        repo / "app" / "click_cli.py",
        "import click\n"
        "@click.group()\ndef root(): pass\n"
        "@click.group()\ndef db(): pass\n"
        "@click.group()\ndef schema(): pass\n"
        "@click.command('migrate')\ndef migrate_cmd(): pass\n"
        "schema.add_command(migrate_cmd)\n"
        "db.add_command(schema)\n"
        "root.add_command(db)\n",
    )
    r_click = ValidationReport()
    verify_cli_contract_commands(
        make_contract_doc(tmp_path, "CTR-CLK", "cli", body="## Commands\n- `tool db schema migrate`\n"),
        click_src,
        r_click,
    )
    assert not r_click.broken_references, r_click.broken_references

    write_text(
        pkg / "leaf.py",
        "import typer\n"
        "leaf_app = typer.Typer()\n"
        "@leaf_app.command()\ndef ping(): pass\n"
        "hidden_ctor = typer.Typer(hidden=True)\n"
        "@hidden_ctor.command()\ndef secret_ctor(): pass\n",
    )
    write_text(pkg / "reexp.py", "from .leaf import leaf_app, hidden_ctor\n")
    write_text(
        pkg / "flat.py",
        "import typer\n"
        "flat_app = typer.Typer()\n"
        "nested = typer.Typer()\n"
        "@nested.command()\ndef inner(): pass\n"
        "flat_app.add_typer(nested, name='grp')\n",
    )
    typer_src = write_text(
        repo / "app" / "typer_cli.py",
        "import typer\n"
        "import app.sub.reexp\n"
        "from app.sub.flat import flat_app\n"
        "from app import escape\n"
        "main_app = typer.Typer()\n"
        "main_app.add_typer(app.sub.reexp.leaf_app, name='net')\n"
        "main_app.add_typer(app.sub.reexp.hidden_ctor, name='hid1')\n"
        "main_app.add_typer(app.sub.reexp.leaf_app, name='hid2', hidden=True)\n"
        "main_app.add_typer(flat_app)\n"
        "main_app.add_typer(escape.secret_app)\n",
    )
    r_typer = ValidationReport()
    verify_cli_contract_commands(
        make_contract_doc(
            tmp_path,
            "CTR-TYP",
            "cli",
            body=(
                "## Commands\n"
                "### `tool net`\n"
                "* **Sub-commands**:\n"
                "- `tool net ping`\n"
                "### `tool grp`\n"
                "* **Sub-commands**:\n"
                "- `tool grp inner`\n"
            ),
        ),
        typer_src,
        r_typer,
    )
    assert not r_typer.broken_references, r_typer.broken_references

    arg_src = write_text(
        repo / "app" / "arg_cli.py",
        "import argparse\n"
        "p = argparse.ArgumentParser()\n"
        "sp = p.add_subparsers(dest='cmd')\n"
        "sp.add_parser(name='deploy')\n",
    )
    r_arg = ValidationReport()
    verify_cli_contract_commands(
        make_contract_doc(tmp_path, "CTR-ARG", "cli", body="## Commands\n- `tool deploy`\n"), arg_src, r_arg
    )
    assert not r_arg.broken_references, r_arg.broken_references


def test_contract_parity_routes_auth_negation_protocol_openapi_asyncapi_jsonrpc_jsonschema(tmp_path: Path) -> None:
    """Next.js/ASP.NET/Express wildcards, negated Auth, Protocol ABCMeta/dunders, multi-verb OpenAPI, JSON Schema 2020-12."""
    validator = ContractParityValidator()

    rest_body = (
        "## Endpoints\n"
        "| Method | Path | Auth | Contrast |\n"
        "| --- | --- | --- | --- |\n"
        "| GET | `/files/[...slug]` | not required | vs `/old/path` |\n"
        "| GET | `/docs/{*filepath}` | no auth | - |\n"
        "| GET | `/users/{id:min(1)}` | none | - |\n"
        "| GET | `/items/:id(\\d+)?` | Bearer | - |\n"
    )
    routes = validator._extract_documented_rest_http_routes(rest_body)
    assert ("GET", "/files/{*}") in routes
    assert ("GET", "/docs/{*}") in routes
    assert ("GET", "/users/{*}") in routes
    assert ("GET", "/items/{*}") in routes
    assert ("GET", "/old/path") not in routes
    files_auth = routes[("GET", "/files/{*}")]
    docs_auth = routes[("GET", "/docs/{*}")]
    items_auth = routes[("GET", "/items/{*}")]
    assert files_auth is not None and files_auth[0] == "allow_anonymous"
    assert docs_auth is not None and docs_auth[0] == "allow_anonymous"
    assert items_auth is not None and items_auth[0] == "authorize"

    proto_py = write_text(
        tmp_path / "iface.py",
        "from abc import ABCMeta, abstractmethod\n"
        "class Store(metaclass=ABCMeta):\n"
        "    @abstractmethod\n"
        "    def __getitem__(self, key: str) -> bytes: ...\n"
        "    @abstractmethod\n"
        "    def save(self, data: bytes) -> bool: ...\n",
    )
    r_proto = ValidationReport()
    validator._verify_python_protocol_contract(
        make_contract_doc(
            tmp_path,
            "CTR-PROTO",
            "python_protocol",
            body="## Interface\n- `Store.__getitem__(key) -> bytes`\n- `Store.save(data) -> bool`\n",
        ),
        proto_py,
        r_proto,
    )
    assert not r_proto.broken_references, r_proto.broken_references

    bad_proto = tmp_path / "bad.proto"
    bad_proto.write_bytes(
        b'syntax = "proto3";\n// \xff\xfe\nservice PingSvc { rpc Ping (Req) returns (Resp); }\nmessage Req {}\nmessage Resp {}\n'
    )
    r_grpc = ValidationReport()
    validator._verify_grpc_proto_contract(
        make_contract_doc(
            tmp_path,
            "CTR-GRPC",
            "grpc",
            body="## Interface\n| Service | RPC |\n| --- | --- |\n| `PingSvc` | `Ping` |\n- `Req`\n- `Resp`\n",
        ),
        bad_proto,
        r_grpc,
    )
    assert not r_grpc.broken_references, r_grpc.broken_references

    bad_gql = tmp_path / "bad.graphql"
    bad_gql.write_bytes(b"# \xff\xfe\ntype Query { ping: String }\n")
    r_gql = ValidationReport()
    validator._verify_graphql_contract(
        make_contract_doc(tmp_path, "CTR-GQL", "graphql", body="## Schema\n- `Query`\n- `ping`\n"), bad_gql, r_gql
    )
    assert not r_gql.broken_references, r_gql.broken_references

    oa = write_text(
        tmp_path / "openapi.yaml",
        "openapi: '3.1.0'\ninfo:\n  title: T\n  version: '1'\npaths:\n"
        "  /orders:\n    get:\n      responses: {'200': {description: ok}}\n"
        "    post:\n      responses: {'201': {description: ok}}\n",
    )
    r_oa = ValidationReport()
    validator._verify_rest_openapi_contract(
        make_contract_doc(
            tmp_path,
            "CTR-OA",
            "openapi",
            body="## Endpoints\n| Method | Path |\n| --- | --- |\n| `GET / POST` | `/orders` |\n",
        ),
        oa,
        r_oa,
    )
    assert not r_oa.broken_references, r_oa.broken_references

    aa = write_text(
        tmp_path / "asyncapi.yaml",
        "asyncapi: '2.6.0'\ninfo:\n  title: A\n  version: '1'\nchannels:\n"
        "  orders:created:\n    publish:\n      message:\n        name: OrderCreated\n",
    )
    r_aa = ValidationReport()
    validator._verify_asyncapi_contract(
        make_contract_doc(
            tmp_path,
            "CTR-AA",
            "asyncapi",
            body="## Channels\n| Channel | Event |\n| --- | --- |\n| `orders:created` | `OrderCreated` |\n",
        ),
        aa,
        r_aa,
    )
    assert not r_aa.broken_references, r_aa.broken_references

    jrpc = write_text(tmp_path / "openrpc.json", '{"openrpc":"1.2.6","methods":[{"name":"math.add"}]}\n')
    r_jrpc = ValidationReport()
    validator._verify_json_rpc_stdio_contract(
        make_contract_doc(
            tmp_path,
            "CTR-JRPC",
            "json_rpc",
            body="## Methods\n| Op | Notes |\n| --- | --- |\n| `math.add(a, b)` | adds |\n",
        ),
        jrpc,
        r_jrpc,
    )
    assert not r_jrpc.broken_references, r_jrpc.broken_references

    js = write_text(
        tmp_path / "schema.json",
        '{"type":"object","allOf":[{"required":["id"]}],"prefixItems":[{"properties":{"head":{"type":"string"}}}],'
        '"patternProperties":{"^x-":{"properties":{"meta":{"type":"string"}}}},"contains":{"properties":{"tag":{"type":"string"}}}}\n',
    )
    r_js = ValidationReport()
    validator._verify_json_schema_contract(
        make_contract_doc(
            tmp_path,
            "CTR-JS",
            "json_schema",
            body="## Schema\n| Field |\n| --- |\n| `id` |\n| `head` |\n| `meta` |\n| `tag` |\n",
        ),
        js,
        r_js,
    )
    assert not r_js.broken_references, r_js.broken_references


def test_contract_schema_symlinks_colspan_non_utf8_parenthetical_and_nested_comments(tmp_path: Path) -> None:
    """Symlink/broken-symlink containment, skip_tests on list, GFM table rows, non-UTF-8 YAML/WSDL/Avro, nested comments."""
    src_dir = tmp_path / "repo" / "src"
    ok_file = write_text(src_dir / "service.py", "x = 1\n")
    test_file = write_text(src_dir / "test_service.py", "x = 2\n")

    outside = write_text(tmp_path / "outside.py", "secret = 1\n")
    _symlink(src_dir / "escape.py", outside)
    _symlink(src_dir / "broken.py", tmp_path / "missing.py")

    collected = collect_protocol_source_files(src_dir, frozenset({".py"}), skip_tests=True)
    assert [p.resolve() for p in collected] == [ok_file.resolve()]

    collected_list = collect_protocol_source_files(
        [ok_file, ok_file, test_file, src_dir / "escape.py", src_dir / "broken.py"],
        frozenset({".py"}),
        skip_tests=True,
    )
    assert [p.resolve() for p in collected_list] == [ok_file.resolve()]

    rows = [
        cells
        for _, cells, in_delim, _ in iter_markdown_section_rows(
            "| A | B | C |\n| --- | --- | --- |\n| v1 | merged |  |\n| r2a | r2b | r2c |\n"
        )
        if in_delim and cells
    ]
    assert len(rows) == 3
    assert rows[1] == ["v1", "merged", ""]
    assert rows[2] == ["r2a", "r2b", "r2c"]

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_bytes(b"\xff\xfe: invalid")
    r_yaml = ValidationReport()
    assert (
        load_contract_mapping_file(
            make_contract_doc(tmp_path, "CTR-Y", "openapi", body=""), bad_yaml, "OpenAPI", r_yaml
        )
        is None
    )
    assert r_yaml.broken_references

    wsdl_file = tmp_path / "svc.wsdl"
    wsdl_file.write_bytes(
        b'<?xml version="1.0" encoding="ISO-8859-1"?>'
        b'<definitions xmlns="http://schemas.xmlsoap.org/wsdl/">'
        b'<portType name="Latin\xe9Port"><operation name="Ping"/></portType>'
        b"</definitions>"
    )
    r_wsdl = ValidationReport()
    verify_wsdl_contract(
        make_contract_doc(tmp_path, "CTR-W", "wsdl", body="## Operations\n- `Ping`\n"), wsdl_file, r_wsdl
    )
    assert not r_wsdl.broken_references and not r_wsdl.schema_errors

    bad_avsc = tmp_path / "bad.avsc"
    bad_avsc.write_bytes(b"\xff\xfe{}")
    r_avro = ValidationReport()
    verify_avro_contract(make_contract_doc(tmp_path, "CTR-A", "avro", body="- `Foo`\n"), bad_avsc, r_avro)
    assert r_avro.broken_references

    r_sym = ValidationReport()
    sym_body = "## Operations\n| Item |\n| --- |\n| `GetOrder(id)` |\n"
    check_forward_and_reverse_symbols(
        make_contract_doc(tmp_path, "CTR-SYM", "code_interface", body=sym_body),
        "service.py",
        sym_body,
        ["GetOrder"],
        entity_label="operation",
        table_header_re=r"\bmethod\b",
        fallback_table_header_re=r"\bitem\b",
        backtick_prefixes=("op",),
        report=r_sym,
    )
    assert not r_sym.broken_references, r_sym.broken_references

    rs_stripped = strip_c_comments("/* outer /* inner */ still comment */ pub fn ok() {}", is_rust=True)
    assert "still comment" not in rs_stripped
    assert "pub fn ok()" in rs_stripped

    ts_code = "const s = `outer ${`inner // keep`} // also keep`; // drop me"
    ts_stripped = strip_c_comments(ts_code)
    assert "inner // keep" in ts_stripped
    assert "also keep" in ts_stripped
    assert "drop me" not in ts_stripped


# =============================================================================
# 5. Lifecycle (Delta, Archiver, Scaffolder, Audit, Changelog, Design) & Plugin
# =============================================================================


def test_delta_verifier_does_not_leak_cwd_files_into_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_resolve_target_path_and_id stays strictly inside eidos_dir and never falls back to CWD."""
    live_repo = tmp_path / "live"
    write_minimal_eidos(live_repo / "eidos", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")
    snapshot_eidos = tmp_path / "empty_snapshot" / "eidos"
    snapshot_eidos.mkdir(parents=True)

    monkeypatch.chdir(live_repo)
    _label, resolved_path, exists = _resolve_target_path_and_id("eidos/system.md", snapshot_eidos, {})
    assert exists is False
    assert resolved_path is None or resolved_path.resolve().is_relative_to(snapshot_eidos.resolve())

    _label2, resolved_path2, exists2 = _resolve_target_path_and_id("../live/eidos/system.md", snapshot_eidos, {})
    assert exists2 is False
    assert resolved_path2 is None


def test_delta_verifier_scalar_actual_vs_list_expectation(tmp_path: Path) -> None:
    """_evaluate_declarative_postcondition handles scalar actual vs list expectation symmetrically."""
    ed = write_minimal_eidos(tmp_path / "eidos", system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/foo.py\n"
        "description: Handles incoming payment webhooks reliably.\n---\n# API\n",
    )

    dlt_ok = write_text(
        ed / "deltas" / "dlt-2026-810-ok.md",
        "---\ntype: delta/mutation\nid: DLT-2026-810-OK\ntitle: Ok\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: ['src/foo.py']\n"
        "        description: ['payment webhooks']\n---\n# Ok\n",
    )
    ok, msg, _ = verify_delta_mutations(ed, str(dlt_ok))
    assert ok is True, msg

    dlt_miss = write_text(
        ed / "deltas" / "dlt-2026-811-miss.md",
        "---\ntype: delta/mutation\nid: DLT-2026-811-MISS\ntitle: Miss\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: ['src/foo.py', 'src/bar.py']\n---\n# Miss\n",
    )
    ok_miss, _msg_miss, rep_miss = verify_delta_mutations(ed, str(dlt_miss))
    assert ok_miss is False
    assert rep_miss is not None and any("src/bar.py" in (m.failure_reason or "") for m in rep_miss.mutations)

    dlt_empty = write_text(
        ed / "deltas" / "dlt-2026-812-empty.md",
        "---\ntype: delta/mutation\nid: DLT-2026-812-EMPTY\ntitle: Empty\nstatus: applied\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        source_path: []\n---\n# Empty\n",
    )
    ok_empty, _, _ = verify_delta_mutations(ed, str(dlt_empty))
    assert ok_empty is False


def test_delta_verifier_duplicate_decision_under_expect_custom(tmp_path: Path) -> None:
    """_extract_expected_decision_ids inspects expect.frontmatter.custom to block DUPLICATE_DECISION bypass."""
    ed = write_minimal_eidos(tmp_path / "eidos", system_id="SYS-AUDIT", title="Audit Repo", include_arch=False)
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/foo.py\n"
        "decisions:\n  - id: DEC-CUSTOM-DUP\n    title: Dup\n    decision: Yes\n    rationale: Test\n"
        "  - id: DEC-CUSTOM-LIST\n    title: List\n    decision: Yes\n    rationale: Test\n---\n# API\n",
    )

    dlt_str = write_text(
        ed / "deltas" / "dlt-2026-813-custom-str.md",
        "---\ntype: delta/mutation\nid: DLT-2026-813-CUSTOM-STR\ntitle: Dup str\nstatus: applied\n"
        "decisions:\n  - id: DEC-CUSTOM-DUP\n    title: Dup\n    decision: Yes\n    rationale: Test\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        custom:\n          decisions.id: DEC-CUSTOM-DUP\n---\n# Dup\n",
    )
    ok_str, _, rep_str = verify_delta_mutations(ed, str(dlt_str))
    assert ok_str is False
    assert rep_str is not None and rep_str.mutations[0].status == "DUPLICATE_DECISION"

    dlt_lst = write_text(
        ed / "deltas" / "dlt-2026-814-custom-list.md",
        "---\ntype: delta/mutation\nid: DLT-2026-814-CUSTOM-LIST\ntitle: Dup list\nstatus: applied\n"
        "decisions:\n  - id: DEC-CUSTOM-LIST\n    title: List\n    decision: Yes\n    rationale: Test\n"
        "mutations:\n  - operation: modify\n    target: CNT-API\n"
        "    expect:\n      frontmatter:\n        custom:\n          decisions.id:\n            - DEC-CUSTOM-LIST\n---\n# Dup\n",
    )
    ok_lst, _, rep_lst = verify_delta_mutations(ed, str(dlt_lst))
    assert ok_lst is False
    assert rep_lst is not None and rep_lst.mutations[0].status == "DUPLICATE_DECISION"


def test_archiver_rewrites_md_path_references_on_archive(tmp_path: Path) -> None:
    """Archiving explorations or deltas rewrites .md path references so validation stays clean."""
    ed = write_minimal_eidos(tmp_path / "repo", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    write_text(
        ed / "explorations" / "exp-2026-001.md",
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-001\n"
        "title: Billing Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - eidos/deltas/dlt-2026-001.md\n"
        "---\n# Spike\n",
    )
    write_text(
        ed / "explorations" / "exp-2026-002.md",
        "---\n"
        "type: product/exploration\n"
        "id: EXP-2026-002\n"
        "title: Relative Ref Spike\n"
        "status: adopted\n"
        "decision:\n"
        "  outcome: adopted\n"
        "  resulting_deltas:\n"
        "    - ../deltas/dlt-2026-001.md\n"
        "---\n# Relative Spike\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-001.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: Apply Spike\n"
        "status: applied\n"
        "graduated_from: explorations/exp-2026-001.md\n"
        "intent:\n"
        "  kind: feature\n"
        "  motivation: Apply billing spike\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: SYS-ACME\n"
        "---\n# Apply Spike\n",
    )
    write_text(
        ed / "system.md",
        "---\n"
        "type: product/system\n"
        "id: SYS-ACME\n"
        "title: Acme System\n"
        "status: active\n"
        "archetypes: [service]\n"
        "decisions:\n"
        "  - id: DEC-SPIKE-1\n"
        "    title: Adopt Spike\n"
        "    decision: Adopted spike output\n"
        "    rationale: Cleaner architecture\n"
        "    graduated_from: eidos/explorations/exp-2026-001.md\n"
        "  - id: DEC-SPIKE-2\n"
        "    title: Relative Spike\n"
        "    decision: Adopted relative spike\n"
        "    rationale: Cleaner relative links\n"
        "    graduated_from: ./explorations/exp-2026-002.md\n"
        "---\n# Acme\n",
    )

    archive_explorations(ed, keep_recent=0)
    assert "explorations/archive/exp-2026-001.md" in (ed / "deltas" / "dlt-2026-001.md").read_text(encoding="utf-8")
    assert "eidos/explorations/archive/exp-2026-001.md" in (ed / "system.md").read_text(encoding="utf-8")
    assert "../../deltas/dlt-2026-001.md" in (ed / "explorations" / "archive" / "exp-2026-002.md").read_text(
        encoding="utf-8"
    )
    archive_deltas(ed, keep_recent=0, include_explorations=False)
    assert "eidos/deltas/archive/dlt-2026-001.md" in (ed / "explorations" / "archive" / "exp-2026-001.md").read_text(
        encoding="utf-8"
    )
    assert "../../deltas/archive/dlt-2026-001.md" in (ed / "explorations" / "archive" / "exp-2026-002.md").read_text(
        encoding="utf-8"
    )

    val_res = SpecValidator().validate_directory(ed)
    assert val_res.is_clean, (val_res.schema_errors, val_res.broken_references)


def test_archiver_rewrite_md_path_ref_distinguishes_dot_slash_repo_vs_sibling(tmp_path: Path) -> None:
    """./eidos/... and live repo ./src/... stay uncorrupted; sibling ./other.md and ../ rebase."""
    ed = write_minimal_eidos(tmp_path, system_id="SYS-TEST", title="Test System", include_arch=False)
    write_text(tmp_path / "src" / "app.py", "x = 1\n")

    kw: dict[str, Any] = {
        "source_file": ed / "deltas" / "dlt-2026-001.md",
        "new_source_file": ed / "deltas" / "archive" / "dlt-2026-001.md",
        "moved_map": {},
        "spec_root": ed,
        "repo_root": tmp_path,
    }
    assert _rewrite_spec_path_ref("./eidos/architecture/foo.md", **kw) == "./eidos/architecture/foo.md"
    assert _rewrite_spec_path_ref("./architecture/foo.md", **kw) == "./architecture/foo.md"
    assert _rewrite_spec_path_ref("./src/app.py", **kw) == "./src/app.py"
    assert _rewrite_spec_path_ref("./sibling.md", **kw) == "../sibling.md"
    assert _rewrite_spec_path_ref("../architecture/foo.md", **kw) == "../../architecture/foo.md"


def test_scaffolder_underscore_slug_parent_child_no_orphan_dirs(tmp_path: Path) -> None:
    """Child specs (CAP-*, UIC-*, SCR-*) resolve existing parent directory with hyphenated slug."""
    ed = tmp_path / "eidos"
    write_text(
        ed / "system.md",
        "---\ntype: product/system\nid: SYS-ACME\ntitle: Acme System\nstatus: active\narchetypes: [service]\n---\n# Acme System\n",
    )

    dom_path = create_spec(ed, "domain", "DOM-USER_AUTH", "User Auth")
    cap_path = create_spec(ed, "capability", "CAP-LOGIN", "Login")
    assert dom_path.parent.name == "user-auth"
    assert cap_path.parent.parent == dom_path.parent
    assert sorted(p.name for p in (ed / "domains").iterdir()) == ["user-auth"]

    ds_path = create_spec(ed, "design/system", "DS-WEB_CORE", "Web Core")
    uic_path = create_spec(ed, "design/ui-component", "UIC-BTN", "Button", design_system="DS-WEB_CORE")
    assert uic_path.parent.parent == ds_path.parent
    assert sorted(p.name for p in (ed / "design" / "systems").iterdir()) == ["web-core"]

    clt_path = create_spec(ed, "design/client", "CLT-WEB_APP", "Web App", design_system="DS-WEB_CORE")
    scr_path = create_spec(ed, "design/screen", "SCR-HOME", "Home", client="CLT-WEB_APP")
    assert scr_path.parent.parent == clt_path.parent
    assert sorted(p.name for p in (ed / "design" / "clients").iterdir()) == ["web-app"]


def test_scaffolder_mount_symlink_explorations_symlink_and_blueprint_symlink_tests(tmp_path: Path) -> None:
    """create_spec/delta under mount symlink, symlinked explorations/, and symlinked tests/ in blueprint."""
    real_mount = tmp_path / "real_ws"
    repo = real_mount / "repo"
    write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)
    (repo / ".git").mkdir()
    mount_link = tmp_path / "ws_link"
    _symlink(mount_link, real_mount, is_dir=True)

    (repo / "eidos" / "deltas").mkdir(parents=True, exist_ok=True)
    assert create_spec(mount_link / "repo" / "eidos", "domain", "DOM-BILLING", "Billing").is_file()
    assert create_delta(mount_link / "repo" / "eidos", "auto", "Mount Delta").is_file()

    ext_exp = tmp_path / "ext_exp"
    (ext_exp / "archive").mkdir(parents=True)
    _symlink(repo / "eidos" / "explorations", ext_exp, is_dir=True)
    with pytest.raises(ValueError, match=r"symlink|escapes"):
        create_spec(repo / "eidos", "exploration", "EXP-2026-001", "Bad Exploration")

    ext_tests = tmp_path / "ext_tests"
    write_text(ext_tests / "test_ext.py", "def test_ext(): pass\n")
    _symlink(repo / "tests", ext_tests, is_dir=True)
    bp = discover_repository_blueprint(repo)
    assert "tests" not in bp["test_roots"]


def test_scaffolder_symlinks_archives_and_blueprint(tmp_path: Path) -> None:
    """Scaffolder symlink chain rejection, exploration archive ID collision, blueprint symlink skip, and './' mapping."""
    repo = tmp_path / "scaf_repo"
    init_repository(repo, title="Scaf Repo")
    eidos_dir = repo / "eidos"

    arch_dir = eidos_dir / "architecture"
    if arch_dir.exists():
        shutil.rmtree(arch_dir)
    _symlink(arch_dir, eidos_dir / "policies", is_dir=True)
    with pytest.raises(ValueError, match="symbolic link"):
        create_spec(eidos_dir, "component", "CMP-NEW", "New Comp")
    arch_dir.unlink()

    loop_dir = tmp_path / "loop_eidos"
    _symlink(loop_dir, loop_dir, is_dir=True)
    with pytest.raises(ValueError):
        create_spec(loop_dir, "policy", "POL-LOOP", "Loop")

    write_text(
        eidos_dir / "explorations" / "archive" / "exp-2026-001-spike.md",
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Old Spike\nstatus: archived\n---\n# Old Spike\n",
    )
    with pytest.raises(FileExistsError):
        create_spec(eidos_dir, "exploration", "2026-001", "Another Spike")

    outside_openapi = write_text(
        tmp_path / "outside_openapi.yaml",
        "openapi: 3.0.0\ninfo:\n  title: Secret\n  version: 1.0\npaths: {}\n",
    )
    (repo / "api").mkdir(exist_ok=True)
    _symlink(repo / "api" / "openapi.yaml", outside_openapi)
    bp = discover_repository_blueprint(repo_root=repo, eidos_dir=eidos_dir)
    assert not any(c["specification_file"] == "api/openapi.yaml" for c in bp["contracts"])

    assert _is_source_path_mapped("src", ["./src/api"]) is True
    assert _is_source_path_mapped("./src", ["./src/api"]) is True


def test_lifecycle_blueprint_audit_archived_memory_and_monorepo_changelog(tmp_path: Path) -> None:
    """Blueprint reads `container:`, AuditEngine exempts archived memory, Changelog handles monorepo & UTF-8."""
    repo = tmp_path / "mono"
    sub = repo / "services" / "api"
    ed = write_minimal_eidos(sub, system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    write_text(
        sub / "src" / "routes.py",
        "from fastapi import FastAPI\napp = FastAPI()\n@app.get('/users')\ndef get_users():\n    return []\n",
    )
    write_text(
        ed / "architecture" / "containers" / "api.md",
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\ncontainer_type: service\nruntime: Python 3.12\nsource_path: [src]\n---\n# API\n",
    )
    write_text(
        ed / "architecture" / "contracts" / "api-openapi.md",
        "---\ntype: tech/contract\nid: CTR-API\ntitle: API OpenAPI\nstatus: active\ncontract_type: openapi\ncontainer: CNT-API\n---\n# API OpenAPI\n",
    )
    blueprint = discover_repository_blueprint(sub, ed)
    proposals = blueprint.get("contract_proposals", [])
    assert not any(p.get("container_id") == "CNT-API" and p.get("contract_type") == "rest_http" for p in proposals)

    write_text(
        ed / "memory" / "archive" / "mem-old.md",
        "---\ntype: agent/memory\nid: MEM-OLD-1\ntitle: Archived Gotcha\nstatus: archived\ncategory: gotcha\n---\n"
        "# Archived Gotcha\nReference to DLT-2026-AUDIT-1 in historical note.\n",
    )
    write_text(
        ed / "deltas" / "dlt-2026-audit-1.md",
        "---\ntype: delta/mutation\nid: DLT-2026-AUDIT-1\ntitle: Audit Target\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Test archived memory exemption\n"
        "mutations:\n  - operation: modify\n    target: SYS-ACME\n---\n# Audit Target\n",
    )
    audit_report = AuditEngine(repo_root=sub, eidos_dir=ed).audit_delta("DLT-2026-AUDIT-1")
    leak_paths = [
        getattr(f, "file_path", "")
        for f in getattr(audit_report, "leaks", [])
        if getattr(f, "category", "") == "active_spec_leak"
    ]
    assert not any("mem-old.md" in str(p) for p in leak_paths)

    init_git_repo(repo)
    write_text(
        ed / "deltas" / "dlt-2026-café.md",
        "---\ntype: delta/mutation\nid: DLT-2026-CAFE\ntitle: Cafe Release Change\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Ship cafe support\n"
        "mutations:\n  - operation: modify\n    target: SYS-ACME\n---\n# Cafe\n",
    )
    commit_all(repo, "ship cafe delta")
    run_git(repo, "tag", "v1.0.0")

    changelog_md = ChangelogGenerator(repo_root=sub, eidos_dir=ed).generate_changelog()
    assert "## [1.0.0]" in changelog_md
    v1_section = changelog_md.split("## [1.0.0]", 1)[1]
    assert "DLT-2026-CAFE" in v1_section
    assert "## [Unreleased]" not in changelog_md or "DLT-2026-CAFE" not in changelog_md.split("## [1.0.0]", 1)[0]


def test_audit_custom_eidos_dir_and_repo_root_eidos_dir(tmp_path: Path) -> None:
    """Custom spec dir prefix stripping and repo_root == eidos_dir classification."""
    repo_custom = tmp_path / "repo_custom"
    ed_custom = repo_custom / "custom_specs"
    write_text(
        ed_custom / "system.md",
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n# Test System\n",
    )
    write_text(
        ed_custom / "domains" / "legacy.md",
        "---\ntype: business/domain\nid: DOM-OLD\ntitle: Old Domain\nstatus: active\n---\n# Old\n",
    )
    write_text(
        ed_custom / "deltas" / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Remove Old\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  summary: Remove old domain.\n"
        "mutations:\n  - operation: remove\n    target: custom_specs/domains/legacy.md\n"
        "---\n# Remove Old\n",
    )
    engine_custom = AuditEngine(eidos_dir=ed_custom)
    assert engine_custom._eidos_rel_prefix() == "custom_specs/"
    res_custom = engine_custom.audit_delta("DLT-2026-001")
    assert res_custom.status != "ERROR"
    assert "DOM-OLD" in res_custom.targets_audited or "domains/legacy.md" in res_custom.search_tokens

    repo_flat = tmp_path / "repo_flat"
    write_text(
        repo_flat / "system.md",
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n# Test System\n",
    )
    engine_flat = AuditEngine(repo_root=repo_flat, eidos_dir=repo_flat)
    assert engine_flat._eidos_rel_prefix() == ""
    assert engine_flat._is_under_eidos_prefix("system.md", "")
    assert not engine_flat._is_under_eidos_prefix("src/app.py", "")


def test_audit_engine_classifications_windows_targets_fts_and_archiver_rebase(tmp_path: Path) -> None:
    """AuditEngine self_delta, cleanup_routine, changelog basename, backslash/.MD, FTS hyphen fallback, and archiver rebasing."""
    repo = tmp_path / "aud_repo"
    custom_eidos = repo / "services" / "billing" / "eidos"
    write_text(
        custom_eidos / "system.md",
        "---\ntype: product/system\nid: SYS-BILL\ntitle: Billing\nstatus: active\n---\n# Billing\n",
    )
    engine = AuditEngine(repo_root=repo, eidos_dir=custom_eidos)

    f_other = engine._classify_occurrence(
        Path("packages/other/eidos/deltas/dlt-2026-001.md"),
        1,
        "Ref CMP-OLD",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.md"),
        [],
        "",
        doc_type="delta/mutation",
    )
    assert f_other.classification != "self_delta" and f_other.is_approved is False

    f_spec_cleanup = engine._classify_occurrence(
        Path("services/billing/eidos/architecture/components/sync.md"),
        5,
        "Syncs removed_files from CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.md"),
        [],
        "",
        doc_type="tech/component",
    )
    assert f_spec_cleanup.classification == "active_spec_leak" and f_spec_cleanup.is_approved is False

    f_api_cl = engine._classify_occurrence(
        Path("docs/api_changelog.md"),
        3,
        "Uses CMP-OLD directly.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.md"),
        [],
        "",
        doc_type="code/source",
    )
    assert f_api_cl.classification != "historical_ledger" and f_api_cl.is_approved is False
    f_real_cl = engine._classify_occurrence(
        Path("docs/changelog.md"),
        3,
        "Removed CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.md"),
        [],
        "",
    )
    assert f_real_cl.classification == "historical_ledger" and f_real_cl.is_approved is True

    f_hist_exp = engine._classify_occurrence(
        Path("services/billing/eidos/explorations/exp-1.md"),
        2,
        "Explored CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.md"),
        [],
        "",
    )
    assert f_hist_exp.classification == "historical_ledger" and f_hist_exp.is_approved is True

    delta_doc = SpecDocument(
        file_path=custom_eidos / "deltas" / "dlt-2026-001.md",
        doc_type="delta/mutation",
        doc_id="DLT-2026-001",
        title="Remove legacy",
        frontmatter={
            "type": "delta/mutation",
            "id": "DLT-2026-001",
            "status": "applied",
            "mutations": [
                {"operation": "remove", "target": r"eidos\architecture\components\old-auth.MD"},
                {"operation": "remove", "target": r"src\legacy\old_auth.py"},
            ],
        },
        body="# Remove",
    )
    targets, tokens, _ = engine._extract_targets_and_tokens(delta_doc)
    assert r"src\legacy\old_auth.py" not in targets
    assert r"eidos\architecture\components\old-auth.MD" not in targets
    assert "CMP-OLD-AUTH" in targets or "src/legacy/old_auth.py" in tokens

    fts_q, needs_full = AuditEngine._build_file_tokens_fts_query(["old.flag", "api/old"])
    assert needs_full is True and fts_q

    rebased = _rewrite_spec_path_ref(
        "../architecture/components/removed-legacy.md",
        source_file=custom_eidos / "deltas" / "dlt-2026-999.md",
        new_source_file=custom_eidos / "deltas" / "archive" / "dlt-2026-999.md",
        moved_map={},
        spec_root=custom_eidos,
        repo_root=repo,
    )
    assert rebased == "../../architecture/components/removed-legacy.md"


def test_changelog_refuses_symlink_write_and_tracks_reused_or_renamed_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Symlinked docs/changelog.md unlink failure, reused filename, and dirty archived rename."""
    repo = init_git_repo(tmp_path / "repo")
    ed = write_minimal_eidos(repo, system_id="SYS-TEST", title="Test System", include_arch=False)

    write_text(
        ed / "deltas" / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001-OLD\ntitle: Old Release Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  summary: Initial feature.\nmutations: []\n---\n# Old\n",
    )
    commit_all(repo, "feat: old delta")
    run_git(repo, "tag", "v1.0.0")

    (ed / "deltas" / "archive").mkdir(exist_ok=True)
    run_git(repo, "mv", "eidos/deltas/dlt-2026-001.md", "eidos/deltas/archive/dlt-2026-001-archived.md")
    gen = ChangelogGenerator(repo_root=repo, eidos_dir=ed)
    md_dirty = gen.generate_changelog(include_unreleased=True)
    assert md_dirty.index("Old Release Feature") > md_dirty.index("## [1.0.0]")

    commit_all(repo, "chore: archive old delta")
    write_text(
        ed / "deltas" / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001-NEW\ntitle: New Post-Release Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  summary: New feature.\nmutations: []\n---\n# New\n",
    )
    commit_all(repo, "feat: new reused filename delta")

    md_reused = gen.generate_changelog(include_unreleased=True)
    assert (
        md_reused.index("## [Unreleased]") < md_reused.index("New Post-Release Feature") < md_reused.index("## [1.0.0]")
    )

    outside_target = write_text(tmp_path / "outside_changelog.md", "DO NOT OVERWRITE")
    (repo / "docs").mkdir()
    docs_link = repo / "docs" / "changelog.md"
    _symlink(docs_link, outside_target)

    orig_unlink = Path.unlink

    def _fail_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == docs_link:
            raise OSError("permission denied")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _fail_unlink)
    with pytest.raises(ValueError, match="symlink"):
        gen.update_changelog_files(update_docs=True, include_unreleased=True)
    assert outside_target.read_text(encoding="utf-8") == "DO NOT OVERWRITE"

    monkeypatch.setattr(Path, "unlink", orig_unlink)
    updated = gen.update_changelog_files(update_docs=True, include_unreleased=True)
    assert updated["bytes_written"] > 0
    assert outside_target.read_text(encoding="utf-8") == "DO NOT OVERWRITE"


def test_changelog_symlinks_and_renamed_delta_tag(tmp_path: Path) -> None:
    """Changelog refuses symlinked docs/ & zensical.toml and keeps original release tag after rename/archive."""
    outside = tmp_path / "outside_docs"
    write_text(outside / "changelog.md", "precious\n")
    outside_cfg = write_text(tmp_path / "outside_zensical.toml", '{ "Contributing" = "contributing.md" },\n')

    repo = tmp_path / "cl_repo"
    init_repository(repo, title="CL Repo")
    _symlink(repo / "docs", outside, is_dir=True)
    gen = ChangelogGenerator(repo_root=repo)
    with pytest.raises(ValueError):
        gen.update_changelog_files(update_docs=True)
    assert (outside / "changelog.md").read_text(encoding="utf-8") == "precious\n"

    (repo / "docs").unlink()
    _symlink(repo / "zensical.toml", outside_cfg)
    with pytest.raises(ValueError):
        gen.update_changelog_files(update_docs=True)
    assert "changelog.md" not in outside_cfg.read_text(encoding="utf-8")

    tag_repo = init_git_repo(tmp_path / "tag_repo")
    init_repository(tag_repo, title="Tag Repo")
    deltas_dir = tag_repo / "eidos" / "deltas"
    d1 = write_text(
        deltas_dir / "dlt-2026-001.md",
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Original Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Ship v1.\nmutations:\n  - operation: add\n    target: CMP-V1\n---\n# D1\n",
    )
    commit_all(tag_repo, "feat: apply dlt 1")
    run_git(tag_repo, "tag", "v1.0.0")

    (deltas_dir / "archive").mkdir(exist_ok=True)
    d1.rename(deltas_dir / "archive" / "dlt-2026-001-1.md")
    commit_all(tag_repo, "chore: archive dlt 1 disambiguated")

    cl_md = ChangelogGenerator(repo_root=tag_repo).generate_changelog()
    v1_pos = cl_md.find("## [1.0.0]")
    dlt_pos = cl_md.find("Original Feature")
    assert v1_pos != -1 and dlt_pos > v1_pos
    assert "## [Unreleased]" not in cl_md


def test_design_engine_rejects_symlink_loops_destinations_and_leaked_systems(tmp_path: Path) -> None:
    """build_design_spec and _resolve_design_entity_ref reject symlink loops, destinations, dangling files, and leaked systems."""
    loop_a = tmp_path / "loop_a"
    loop_b = tmp_path / "loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    with pytest.raises(ValueError, match=r"cannot be resolved|symlink"):
        build_design_spec(
            "design-system",
            eidos_dir=loop_a,
            doc_id="DS-ALPHA",
            slug="ds-alpha",
            title="Alpha",
            heading="Alpha",
        )
    with pytest.raises(ValueError, match=r"cannot be resolved|symlink"):
        _resolve_design_entity_ref("systems/core/system.md", "DS-", "system.md", loop_a)

    eidos_dir = _scaffold_demo_eidos(tmp_path / "repo")
    outside = tmp_path / "outside_tokens_dir"
    outside.mkdir()
    (eidos_dir / "design" / "systems").mkdir(parents=True)
    _symlink(eidos_dir / "design" / "systems" / "alpha", outside, is_dir=True)
    with pytest.raises(ValueError):
        build_design_spec(
            "design-system",
            eidos_dir=eidos_dir,
            doc_id="DS-ALPHA",
            slug="ds-alpha",
            title="Alpha",
            heading="Alpha",
        )
    assert not (outside / "tokens.json").exists()

    beta_dir = eidos_dir / "design" / "systems" / "beta"
    beta_dir.mkdir(parents=True)
    outside_tok = write_text(tmp_path / "outside_tokens.json", '{"keep": true}')
    _symlink(beta_dir / "tokens.json", outside_tok)
    with pytest.raises(ValueError):
        build_design_spec(
            "design-system",
            eidos_dir=eidos_dir,
            doc_id="DS-BETA",
            slug="ds-beta",
            title="Beta",
            heading="Beta",
        )
    assert outside_tok.read_text(encoding="utf-8") == '{"keep": true}'

    dest_dir, dest_file, fm, _body = build_design_spec(
        "design-system",
        eidos_dir=eidos_dir,
        doc_id="DS-GAMMA",
        slug="ds-gamma",
        title="Gamma",
        heading="Gamma",
    )
    assert dest_file == dest_dir / "system.md"
    assert (dest_dir / "tokens.json").is_file()
    assert fm["id"] == "DS-GAMMA"

    # Dangling symlink system.md fails BEFORE writing tokens.json
    ds_eidos = _scaffold_demo_eidos(tmp_path / "ds_repo")
    alpha_dir = ds_eidos / "design" / "systems" / "alpha"
    alpha_dir.mkdir(parents=True)
    _symlink(alpha_dir / "system.md", tmp_path / "nonexistent_outside.md")
    with pytest.raises(ValueError, match="symlink"):
        build_design_spec(
            "design-system",
            eidos_dir=ds_eidos,
            doc_id="DS-ALPHA",
            slug="ds-alpha",
            title="Alpha",
            heading="Alpha",
            write_tokens=True,
        )
    assert not (alpha_dir / "tokens.json").exists()

    # _resolve_design_entity_ref ID/slug scan refuses symlinked design/systems/ outside eidos_dir
    ext_sys = tmp_path / "ext_sys"
    _write_spec(
        ext_sys / "evil" / "system.md",
        {"type": "design/system", "id": "DS-LEAKED", "title": "Leaked", "status": "active"},
    )
    ds_eidos2 = _scaffold_demo_eidos(tmp_path / "ds_repo2")
    (ds_eidos2 / "design" / "clients").mkdir(parents=True)
    _symlink(ds_eidos2 / "design" / "systems", ext_sys, is_dir=True)
    _dd2, _df2, fm2, _b2 = build_design_spec(
        "client",
        eidos_dir=ds_eidos2,
        doc_id="CLT-WEB",
        slug="clt-web",
        title="Web",
        heading="Web",
        design_system="evil",
    )
    assert fm2["design_system"] == "DS-EVIL"
    assert fm2["design_system"] != "DS-LEAKED"

    # Real contained design/systems/<slug>/system.md still resolves cleanly
    _write_spec(
        ds_eidos / "design" / "systems" / "brand" / "system.md",
        {"type": "design/system", "id": "DS-BRAND-MAIN", "title": "Brand", "status": "active"},
    )
    _dd3, _df3, fm_ok, _b3 = build_design_spec(
        "client",
        eidos_dir=ds_eidos,
        doc_id="CLT-APP",
        slug="clt-app",
        title="App",
        heading="App",
        design_system="brand",
    )
    assert fm_ok["design_system"] == "DS-BRAND-MAIN"


def test_plugin_claude_md_bom_skips_duplicate_import(tmp_path: Path) -> None:
    """UTF-8 BOM in CLAUDE.md with @AGENTS.md is skipped cleanly without duplicating the import block."""
    claude_ws = tmp_path / "claude_bom"
    claude_ws.mkdir()
    claude_md = claude_ws / "CLAUDE.md"
    claude_md.write_bytes("\ufeff@AGENTS.md\n\n# Project notes\n".encode())
    assert project_claude_import_block(claude_ws) is None
    assert claude_md.read_text(encoding="utf-8").count("@AGENTS.md") == 1


def test_plugin_safety_managed_block_skills_dir_discovery_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Managed block symlink guards, is_valid_skills_dir, symlinked skill discovery, HTTPException & semver."""
    outside = tmp_path / "outside_mb"
    (outside / "sub").mkdir(parents=True)
    repo = tmp_path / "repo_mb"
    (repo / ".git").mkdir(parents=True)
    _symlink(repo / "evil_link", outside, is_dir=True)
    with pytest.raises(FileExistsError):
        upsert_managed_block(repo / "evil_link" / "sub" / "AGENTS.md", "agents-md", "body\n")
    write_text(outside / "sub" / "AGENTS.md", "hi\n")
    with pytest.raises(FileExistsError):
        remove_managed_block(repo / "evil_link" / "sub" / "AGENTS.md", "agents-md")

    for bad_dir in ("../outside/skills", "..", ".", "\\Windows\\System32", "\\\\server\\share", "C:/skills", "a\x00b"):
        assert is_valid_skills_dir(bad_dir) is False
    assert is_valid_skills_dir(".agents/skills") is True

    ext_pkg = tmp_path / "ext_pkg"
    write_text(ext_pkg / "VERSION", "1.0.0\n")
    write_text(
        ext_pkg / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\ndescription: Valid test skill description.\nmetadata:\n  version: '1.0.0'\n---\n# Skill\n",
    )
    sym_agents = tmp_path / "sym_agents_ws"
    sym_agents.mkdir()
    _symlink(sym_agents / ".agents", ext_pkg, is_dir=True)
    assert find_installed_eidos_skill(sym_agents) is None

    sym_skill_md = tmp_path / "sym_skill_md"
    (sym_skill_md / ".agents" / "skills" / "eidos").mkdir(parents=True)
    _symlink(sym_skill_md / ".agents" / "skills" / "eidos" / "SKILL.md", ext_pkg / "skills" / "eidos" / "SKILL.md")
    assert find_installed_eidos_skill(sym_skill_md) is None

    res_bad_url = check_cli_update_status(
        current_version="1.0.0",
        pypi_url="https://pypi.org:notaport/json",
        allow_network=True,
    )
    assert res_bad_url["ok"] is True and res_bad_url["status"] == "offline"

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(http.client.BadStatusLine("corrupt")),
    )
    res_bad_status = check_cli_update_status(current_version="1.0.0", allow_network=True)
    assert res_bad_status["ok"] is True and res_bad_status["status"] == "offline"

    v_rc1 = _to_comparable_semver("1.0.0-RC.1")
    v_rc10 = _to_comparable_semver("1.0.0-RC.1.0")
    assert v_rc1 is not None and v_rc10 is not None
    assert compare_semver(v_rc1, v_rc10) < 0
    assert normalize_to_semver("V1.2.3.dev1") == "1.2.3"


# =============================================================================
# 6. Portal Generator, Builder, Mermaid Sanitization & Hatch Build Hook
# =============================================================================


def test_portal_orjson_keys_missing_id_decisions_and_empty_body_chunks(tmp_path: Path) -> None:
    """Int/bool YAML keys, missing domain id, decisions on design/ui-component, and empty-body chunked frontmatter."""
    ed = write_minimal_eidos(tmp_path / "repo", system_id="SYS-ACME", title="Acme System", arch_id="ARCH-ACME")

    write_text(
        ed / "domains" / "billing" / "domain.md",
        "---\ntype: product/domain\ntitle: Billing Draft\nstatus: draft\n---\n# Billing\n",
    )
    write_text(
        ed / "design" / "systems" / "core" / "design-system.md",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core DS\nstatus: active\n---\n# Core DS\n",
    )
    inv_uic = inv_id("UIC-BTN-1")
    write_text(
        ed / "design" / "systems" / "core" / "components" / "btn.md",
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
    )
    write_text(
        ed / "design" / "clients" / "web" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\ndesign_system: DS-CORE\nplatform: web\n---\n# Web\n",
    )
    write_text(
        ed / "design" / "clients" / "web" / "screens" / "home.md",
        "---\n"
        "type: design/screen\n"
        "id: SCR-HOME\n"
        "title: Home Screen\n"
        "status: active\n"
        "client: CLT-WEB\n"
        "slots:\n"
        "  responses:\n"
        "    200: UIC-BTN\n"
        "---\n# Home\n",
    )

    portal_data = get_portal_data(ed)
    assert portal_data["domains"]
    assert all(isinstance(d.get("id"), str) and d["id"] for d in portal_data["domains"])

    dec_ids = {d["id"] for d in portal_data["decisions"]}
    assert "DEC-UIC-BTN-1" in dec_ids

    chunked = _build_chunked_bootstrap_payload(portal_data, tmp_path / "chunk_out")
    uic_spec = next(s for s in chunked["specs"] if s["id"] == "UIC-BTN")
    assert uic_spec.get("body_chunk") is None
    assert uic_spec["frontmatter"].get("invariants")
    assert uic_spec["frontmatter"].get("decisions")

    built = build_static_portal(ed, tmp_path / "portal_dist")
    assert built.exists()


def test_portal_mermaid_cross_client_sequence_diagram_and_directive_sanitization() -> None:
    """Emit Mermaid numeric entities in cross-client sequenceDiagram and neutralize %% directives."""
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

    state_mmd = _generate_screen_state_mermaid(
        "SCR-1",
        ["a", "b"],
        [{"from_state": "a", "to_state": "b", "action": "%%%{init: {theme: dark}}%%"}],
    )
    assert "%%" not in state_mmd
    assert "%%" not in _escape_mermaid_html_text("Title %%%{init: {theme: dark}}%%")

    flow_mmd = _extract_or_generate_flow_mermaid(
        "FLW-1",
        "single_client",
        [],
        "```mermaid\nflowchart LR\n  SCR-1 --> SCR-2\n```\n",
        screens_by_id={"SCR-1": "Home %%{init: {theme: base}}%%", "SCR-2": "Done"},
    )
    assert "%%{" not in flow_mmd


def test_portal_generator_extends_brand_name_non_list_fields_and_missing_ds_path(tmp_path: Path) -> None:
    """generator.py resolves design extends, keeps brand_name, avoids CWD Path(), and survives non-list metadata."""
    eidos_dir = tmp_path / "eidos"
    write_text(eidos_dir / "design" / "tokens" / "base.json", '{"color": {"brand": {"value": "#112233"}}}\n')
    write_text(
        eidos_dir / "design" / "ds-base.md",
        "---\nid: DS-BASE\ntype: design/system\ntitle: Base DS\nbrand_name: AcmeBrand\n"
        "tokens:\n  manifest: tokens/base.json\n---\n# Base DS\n",
    )
    write_text(
        eidos_dir / "design" / "ds-child.md",
        "---\nid: DS-CHILD\ntype: design/system\ntitle: Child DS\nbrand_name: ChildBrand\nextends: ds-base.md\n---\n# Child DS\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "c1.md",
        "---\nid: CMP-C1\ntype: architecture/component\ntitle: C1\ndecisions: malformed-scalar\n---\n# C1\n",
    )
    write_text(
        eidos_dir / "deltas" / "dlt-bad.md",
        "---\nid: DLT-2026-001\ntype: delta/mutation\ntitle: Bad Delta\nstatus: proposed\nmutations: not-a-list\n---\n# Bad Delta\n",
    )

    data = get_portal_data(eidos_dir)
    ds_by_id = {d["id"]: d for d in data["design_systems"]}
    assert ds_by_id["DS-BASE"]["brand_name"] == "AcmeBrand"
    assert ds_by_id["DS-CHILD"]["brand_name"] == "ChildBrand"
    assert ds_by_id["DS-CHILD"]["extends"] == "DS-BASE"
    assert any(d["id"] == "DLT-2026-001" for d in data["deltas"]["proposed"])


def test_portal_build_static_rejects_symlinks_and_file_dir_collisions_atomically(tmp_path: Path) -> None:
    """build_static_portal rejects symlinks, symlink loops, and file/dir collisions with zero partial writes."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    eidos_dir = _scaffold_demo_eidos(repo)
    outside = tmp_path / "outside_dir"
    outside.mkdir()
    outside_file = write_text(tmp_path / "outside.txt", "KEEP")

    # 1. Symlinked output_dir and non-directory output_dir
    sym_out = tmp_path / "sym_out"
    _symlink(sym_out, outside, is_dir=True)
    with pytest.raises(ValueError, match="symbolic link"):
        build_static_portal(eidos_dir, sym_out)

    file_out = write_text(tmp_path / "file_out", "x")
    with pytest.raises(ValueError, match="not a directory"):
        build_static_portal(eidos_dir, file_out)

    # 2. Symlinked assets/ and index.html inside output_dir abort before writing data.json
    out_sym_assets = tmp_path / "out_sym_assets"
    out_sym_assets.mkdir()
    _symlink(out_sym_assets / "assets", outside, is_dir=True)
    with pytest.raises(ValueError):
        build_static_portal(eidos_dir, out_sym_assets, single_file=False)
    assert not (out_sym_assets / "data.json").exists()

    out_sym_idx = tmp_path / "out_sym_idx"
    out_sym_idx.mkdir()
    _symlink(out_sym_idx / "index.html", outside_file)
    with pytest.raises(ValueError):
        build_static_portal(eidos_dir, out_sym_idx, single_file=True)
    assert outside_file.read_text(encoding="utf-8") == "KEEP"
    assert not (out_sym_idx / "data.json").exists()

    # 3. Clean chunked build & `..` sibling output path succeed atomically
    out_clean = tmp_path / "out_clean"
    built = build_static_portal(eidos_dir, out_clean, single_file=False)
    assert built == out_clean.resolve()
    assert (out_clean / "index.html").is_file()
    assert (out_clean / "data.json").is_file()
    assert (out_clean / "favicon.svg").is_file()
    assert (out_clean / "assets").is_dir()
    assert (out_clean / "specs").is_dir()

    built_dotdot = build_static_portal(eidos_dir, repo / ".." / "sibling_site", single_file=True)
    assert (built_dotdot / "index.html").is_file()

    # 4. Symlinked eidos_dir, symlink loop, and in-repo symlinked ancestor fail before creating out_dir
    ext_eidos = tmp_path / "rc5_outside"
    _write_spec(
        ext_eidos / "system.md",
        {"type": "product/system", "id": "SYS-OUT", "title": "Out", "status": "active"},
    )
    sym_eidos = tmp_path / "rc5_sym_eidos"
    _symlink(sym_eidos, ext_eidos, is_dir=True)
    out_rc5 = tmp_path / "rc5_out"
    with pytest.raises(ValueError, match="symbolic link"):
        build_static_portal(sym_eidos, out_rc5)
    assert not out_rc5.exists()

    loop_a = tmp_path / "rc5_loop_a"
    loop_b = tmp_path / "rc5_loop_b"
    _symlink(loop_a, loop_b, is_dir=True)
    _symlink(loop_b, loop_a, is_dir=True)
    with pytest.raises(ValueError, match="symbolic link"):
        build_static_portal(loop_a, out_rc5)
    assert not out_rc5.exists()

    rc5_git = tmp_path / "rc5_git"
    (rc5_git / ".git").mkdir(parents=True)
    _symlink(rc5_git / "linked_sub", ext_eidos, is_dir=True)
    with pytest.raises(ValueError, match="symlink"):
        build_static_portal(rc5_git / "linked_sub" / "eidos", out_rc5)
    assert not out_rc5.exists()

    # 5. File-vs-dir collisions and pre-existing symlink inside specs/ leave zero partial writes
    out_file_assets = tmp_path / "rc6_file_assets"
    write_text(out_file_assets / "assets", "file")
    with pytest.raises(ValueError, match="not a directory"):
        build_static_portal(eidos_dir, out_file_assets, single_file=False)
    assert not (out_file_assets / "data.json").exists()

    out_dir_index = tmp_path / "rc6_dir_index"
    (out_dir_index / "index.html").mkdir(parents=True)
    with pytest.raises(ValueError, match="is a directory"):
        build_static_portal(eidos_dir, out_dir_index, single_file=True)
    assert not (out_dir_index / "data.json").exists()

    out_sym_spec = tmp_path / "rc6_sym_spec"
    (out_sym_spec / "specs").mkdir(parents=True)
    ext_target = write_text(tmp_path / "rc6_ext.json", "KEEP")
    _symlink(out_sym_spec / "specs" / "SYS-DEMO.json", ext_target)
    with pytest.raises(ValueError, match="symlink"):
        build_static_portal(eidos_dir, out_sym_spec, single_file=False)
    assert ext_target.read_text(encoding="utf-8") == "KEEP"
    assert not (out_sym_spec / "data.json").exists()
    assert not (out_sym_spec / "assets").exists()


def test_portal_hatch_build_hook_explicit_roots_pnpm_and_missing_favicon(tmp_path: Path) -> None:
    """Hatch build hook passes explicit root paths, resolves pnpm via shutil.which, and fails clearly on missing favicon."""
    hook_path = (
        Path(__file__).resolve().parents[1] / "src" / "eidos" / "portal" / "frontend" / "scripts" / "hatch_build.py"
    )
    spec = importlib.util.spec_from_file_location("test_hatch_build_mod", hook_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Case 1: dist/index.html present -> passes explicit --dist, --favicon, --assets-dir rooted in self.root
    root1 = tmp_path / "build_root_1"
    fe1 = root1 / "src" / "eidos" / "portal" / "frontend"
    write_text(fe1 / "dist" / "index.html", "<html></html>")
    write_text(fe1 / "public" / "favicon.svg", "<svg/>")
    write_text(fe1 / "scripts" / "build_assets.py", "# stub\n")
    assets1 = root1 / "assets" / "portal"

    calls1: list[tuple[list[str], str]] = []

    def _fake_run_1(cmd: list[str], *, cwd: str, check: bool) -> subprocess.CompletedProcess[str]:
        calls1.append((cmd, cwd))
        assets1.mkdir(parents=True, exist_ok=True)
        (assets1 / "bundle.html.gz").write_bytes(b"gz")
        (assets1 / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    hook1 = mod.PortalAssetsBuildHook()
    hook1.root = str(root1)
    with patch.object(mod.subprocess, "run", side_effect=_fake_run_1):
        hook1.initialize("1.0.0", {})

    assert len(calls1) == 1
    cmd1, cwd1 = calls1[0]
    assert cmd1[0] == sys.executable
    assert "--dist" in cmd1 and str(fe1 / "dist" / "index.html") in cmd1
    assert "--favicon" in cmd1 and str(fe1 / "public" / "favicon.svg") in cmd1
    assert "--assets-dir" in cmd1 and str(assets1) in cmd1
    assert cwd1 == str(root1)

    # Case 2: bundle & dist missing -> uses resolved shutil.which("pnpm") for `pnpm build`, then _sync_assets()
    root2 = tmp_path / "build_root_2"
    fe2 = root2 / "src" / "eidos" / "portal" / "frontend"
    write_text(fe2 / "public" / "favicon.svg", "<svg/>")
    write_text(fe2 / "scripts" / "build_assets.py", "# stub\n")
    assets2 = root2 / "assets" / "portal"

    calls2: list[tuple[list[str], str]] = []

    def _fake_run_2(cmd: list[str], *, cwd: str, check: bool) -> subprocess.CompletedProcess[str]:
        calls2.append((cmd, cwd))
        if cmd[0] == "C:\\tools\\pnpm.CMD":
            write_text(fe2 / "dist" / "index.html", "<html></html>")
        else:
            assets2.mkdir(parents=True, exist_ok=True)
            (assets2 / "bundle.html.gz").write_bytes(b"gz")
            (assets2 / "favicon.svg").write_text("<svg/>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0)

    hook2 = mod.PortalAssetsBuildHook()
    hook2.root = str(root2)
    with (
        patch.object(mod.shutil, "which", return_value="C:\\tools\\pnpm.CMD"),
        patch.object(mod.subprocess, "run", side_effect=_fake_run_2),
    ):
        hook2.initialize("1.0.0", {})

    assert len(calls2) == 2
    assert calls2[0][0] == ["C:\\tools\\pnpm.CMD", "build"]
    assert calls2[0][1] == str(fe2)
    assert calls2[1][0][0] == sys.executable
    assert "--assets-dir" in calls2[1][0] and str(assets2) in calls2[1][0]

    # Case 3: missing favicon everywhere raises descriptive RuntimeError
    root_nofav = tmp_path / "root_nofav"
    fe_nf = root_nofav / "src" / "eidos" / "portal" / "frontend"
    write_text(fe_nf / "dist" / "index.html", "<html></html>")
    write_text(fe_nf / "scripts" / "build_assets.py", "# stub\n")
    hook_nf = mod.PortalAssetsBuildHook()
    hook_nf.root = str(root_nofav)
    with (
        patch.object(mod.shutil, "which", return_value=None),
        pytest.raises(RuntimeError, match="Portal bundle assets missing"),
    ):
        hook_nf.initialize("1.0.0", {})


def test_ast_contract_and_portal_additional_edge_branches(tmp_path: Path) -> None:
    """Cover edge branches across schema, ast_diff, parity, test_spans, references, http, and portal generator."""
    idx = AstGrepIndexer()

    # 1. schema.py: valid Avro schema + complex strip_c_comments
    avsc = write_text(
        tmp_path / "order.avsc",
        '{"type":"record","name":"Order","namespace":"com.acme","fields":['
        '{"name":"id","type":"string"},'
        '{"name":"status","type":{"type":"enum","name":"com.acme.Status","symbols":["NEW","PAID"]}},'
        '{"name":"tags","type":{"type":"array","items":{"type":"record","name":"Tag","fields":[{"name":"k","type":"string"}]}}},'
        '{"name":"meta","type":{"type":"map","values":"string"}},'
        '{"name":"opt","type":["null","string"]}'
        "]}\n",
    )
    r_av = ValidationReport()
    verify_avro_contract(
        make_contract_doc(
            tmp_path,
            "CTR-AVRO-OK",
            "avro",
            body="## Schema\n- `Order`\n- `Status`\n- `Tag`\n- `id`\n- `status`\n- `tags`\n- `k`\n- `meta`\n- `opt`\n",
        ),
        avsc,
        r_av,
    )
    assert not r_av.broken_references, r_av.broken_references

    complex_ts = (
        '/* block\ncomment */\nconst s = `a ${fn("x\\"y", \'z\') + {k: 1} + \\n + `inner // keep`} // end`; // trailing'
    )
    stripped_ts = strip_c_comments(complex_ts)
    assert "block" not in stripped_ts
    assert "trailing" not in stripped_ts
    assert "inner // keep" in stripped_ts

    # 2. ast_diff.py: Py __init__ import + Rust nested pub use wildcard / restricted pub mod + CSS/HTML/Vue comments
    py_init = "import pkg.sub as sub_alias\nimport plain_pkg\n__all__ = ['sub_alias', 'plain_pkg']\n"
    py_bmap = boundary_symbol_map(py_init, "pkg/__init__.py")
    assert ("export", "", "sub_alias") in py_bmap
    assert ("export", "", "plain_pkg") in py_bmap

    rs_lib = "pub use crate::sub::{nested::*, self};\nmod priv_mod { pub mod hidden_mod; }\n"
    rs_bmap = boundary_symbol_map(rs_lib, "src/lib.rs")
    assert ("export", "", "crate::sub::nested::*") in rs_bmap
    assert ("export", "", "hidden_mod") not in rs_bmap

    assert (
        classify_design_changes(
            '.x { content: "a\\"b"; /* old */ --t: 1; } // tail',
            '.x { content: "a\\"b"; /* new */ --t: 1; } // tail2',
            "a.scss",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "<!-- old --><button data-testid='ok'>A</button>",
            "<!-- new --><button data-testid='ok'>A</button>",
            "page.html",
        )[0]
        == "body_only"
    )
    assert (
        classify_design_changes(
            "<template><!-- a --><div/></template><script setup lang='ts'>\nconst p = defineProps<{\n // line >\n x: string }>();\n</script>",
            "<template><!-- b --><div/></template><script setup lang='ts'>\nconst p = defineProps<{\n // line2 >\n x: string }>();\n</script>",
            "Card.vue",
        )[0]
        == "body_only"
    )

    # 3. parity.py: bare wildcards, JSON Schema dependentSchemas/if/then/else, REST HTTP inline & contrast
    validator = ContractParityValidator()
    rest_routes = validator._extract_documented_rest_http_routes(
        "## Endpoints\n"
        "| Method | Path |\n"
        "| --- | --- |\n"
        "| GET | `/assets/*/info` |\n"
        "| `GET / POST` | `/orders` |\n\n"
        "- Call `GET /health` instead of `GET /legacy`.\n"
        "- Wildcard `GET /files/...` rather than `GET /old`.\n"
    )
    assert ("GET", "/health") in rest_routes
    assert ("GET", "/legacy") not in rest_routes
    assert ("GET", "/old") not in rest_routes

    js_dep = write_text(
        tmp_path / "dep.json",
        '{"type":"object","properties":{"a":{"type":"string"}},"dependentSchemas":{"a":{"properties":{"b":{"type":"string"}}}},'
        '"if":{"properties":{"a":{"const":"x"}}},"then":{"properties":{"c":{"type":"string"}}},"else":{"properties":{"d":{"type":"string"}}}}\n',
    )
    r_js = ValidationReport()
    validator._verify_json_schema_contract(
        make_contract_doc(
            tmp_path,
            "CTR-DEP",
            "json_schema",
            body="## Schema\n| Field |\n| --- |\n| `a` |\n| `b` |\n| `c` |\n| `d` |\n",
        ),
        js_dep,
        r_js,
    )
    assert not r_js.broken_references, r_js.broken_references

    # 4. test_spans.py: _fixture_slice_blank_target edge shapes & C# class-level [Ignore]
    inv_cs_skip = inv_id("CS-SKIP")
    assert _fixture_slice_blank_target("", is_rust=False) == ""
    assert _fixture_slice_blank_target("/* line1\n * line2\n */\n\ndef test_f(): pass\n", is_rust=False).startswith(
        "def test_f"
    )
    assert _fixture_slice_blank_target("/* inline */ function f() {}\n", is_rust=False).startswith("/* inline */")
    cs_skip = (
        f"[Ignore]\npublic class IgnoredSuite {{\n  [Test]\n  public void TestSkip() {{ /* {inv_cs_skip} */ }}\n}}\n"
    )
    cs_fns, cs_toks, _, _ = extract_test_file_cache_payload("tests/SkippedTests.cs", cs_skip, ast_idx=idx)
    assert cs_fns == {}
    assert inv_cs_skip not in cs_toks

    # 5. references.py: Rust generic impl Trait for &'a mut Wrapper<T>
    rs_gen_refs = idx.extract_references("g.rs", "impl<'a, T> Trait for &'a mut Wrapper<T> { fn go(&self) {} }\n")
    assert any(r.caller_symbol == "Wrapper" and r.referenced_symbol == "Trait" for r in rs_gen_refs)

    # 6. frameworks.py & expr.py: C# AllowAnonymous MapGroup + multiline raw string + Python escaped triple quote + JS helper wildcard
    cs_anon = 'app.MapGroup("/pub").AllowAnonymous().MapGet("/health", () => "ok");\n'
    cs_anon_eps = {(e.method, e.path): e for e in extract_http_endpoints_with_metadata(idx, Path("P.cs"), cs_anon)}
    assert cs_anon_eps[("GET", "/pub/health")].auth_mode == "allow_anonymous"

    assert _unquote_str_token('"""a\\"b"""') == ('a\\"b', False)
    cs_multi_raw = 'public class M { const string R = """\n/api/multi\n"""; }\n'
    cs_m_consts, _, _ = _collect_intra_file_url_env(cs_multi_raw, ".cs")
    assert "/api/multi" in (cs_m_consts.get("R") or "")

    js_helper = "const apiUrl = (p: string) => `${baseHost}/v1/${p}`;\nfetch(apiUrl('users'));\n"
    js_calls = _extract_polyglot_http_requests(idx, Path("h.ts"), js_helper)
    assert any(c.name == "GET /v1/users" for c in js_calls)

    # 7. generator.py: non-dict entry inside decisions list
    eidos_dir = tmp_path / "eidos_dec"
    write_text(
        eidos_dir / "architecture" / "components" / "c.md",
        "---\nid: CMP-D\ntype: architecture/component\ntitle: D\ndecisions:\n  - just-a-string\n---\n# D\n",
    )
    assert get_portal_data(eidos_dir)["decisions"] == []
