"""Tree-sitter (SgRoot) HTTP & contract-parity extractor invariant tests (INV-TREESITTER-HTTP-AND-CONTRACT-EXTRACTORS)."""

from __future__ import annotations

import time
from pathlib import Path

from eidos.core.index.ast.indexer import AstGrepIndexer
from eidos.core.index.ast.preprocess import CodeSymbol
from eidos.core.index.ast.visibility import (
    _is_component_surface_symbol,
    classify_rust_visibility,
)
from eidos.core.index.http.ast_http import (
    _extract_polyglot_http_endpoints,
    _extract_polyglot_http_requests,
    extract_http_endpoints_with_metadata,
)
from eidos.core.index.http.expr import (
    _eval_url_expr,
    _extract_balanced_token_snippets,
    _extract_js_object_prop_value,
    _extract_ts_http_method,
    _normalize_cs_empty_raw_strings,
    _parse_sg_root,
    _skip_cs_verbatim_string,
    _unquote_str_token,
    normalize_http_route_path,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_code_interface_symbols_ast,
    _extract_signalr_hub_methods_ast,
    verify_code_interface_contract,
    verify_websocket_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_contract_doc(tmp_path: Path, cid: str, protocol: str, spec_file: str, body: str) -> SpecDocument:
    p = tmp_path / f"{cid.lower()}.md"
    p.write_text(body, encoding="utf-8")
    return SpecDocument(
        file_path=p,
        doc_type="tech/contract",
        doc_id=cid,
        frontmatter={
            "type": "tech/contract",
            "id": cid,
            "title": cid,
            "status": "active",
            "protocol": protocol,
            "specification_file": spec_file,
        },
        body=body,
    )


def test_inv_treesitter_http_and_contract_extractors(tmp_path: Path) -> None:
    """Verify INV-TREESITTER-HTTP-AND-CONTRACT-EXTRACTORS: SgRoot usage, <1200 LOC, spoofing immunity, and polyglot parity."""
    # 1. Structural proof: all HTTP extractor modules and source_contract_parity.py use SgRoot and respect LOC cap
    http_expr_src = (REPO_ROOT / "src/eidos/core/index/http/expr.py").read_text(encoding="utf-8")
    http_fw_src = (REPO_ROOT / "src/eidos/core/index/http/frameworks.py").read_text(encoding="utf-8")
    http_main_src = (REPO_ROOT / "src/eidos/core/index/http/ast_http.py").read_text(encoding="utf-8")
    scp_src = (REPO_ROOT / "src/eidos/core/spec/contracts/source_parity.py").read_text(encoding="utf-8")

    assert "from ast_grep_py import SgRoot" in http_expr_src or "parse_sg_root" in http_expr_src
    assert "_parse_sg_root" in http_fw_src
    assert "_parse_sg_root" in http_main_src
    assert "from ast_grep_py import SgRoot" in scp_src or "parse_sg_root" in scp_src
    for src_text in (http_expr_src, http_fw_src, http_main_src):
        assert len(src_text.splitlines()) < 1200

    idx = AstGrepIndexer()

    # 2. String-literal & comment decorator spoofing immunity across NestJS, Spring, FastAPI, ASP.NET Core
    nest_spoof = (
        '@Controller("secure")\n'
        "@UseGuards(JwtGuard)\n"
        "export class SecureController {\n"
        "  // @Public()\n"
        '  @Get("secret")\n'
        '  secret() { return "@Public() fake"; }\n'
        "}\n"
    )
    nest_eps = extract_http_endpoints_with_metadata(idx, Path("secure.controller.ts"), nest_spoof)
    assert len(nest_eps) == 1
    assert nest_eps[0].path == "/secure/secret"
    assert nest_eps[0].auth_mode == "authorize"
    assert nest_eps[0].auth_policies == ("JwtGuard",)

    spring_spoof = (
        "@RestController\n"
        '@RequestMapping("/api/v1")\n'
        "@PreAuthorize(\"hasRole('ADMIN')\")\n"
        "public class VaultController {\n"
        '    @GetMapping("/keys")\n'
        '    public String keys() { return "@PermitAll"; }\n'
        "}\n"
    )
    spring_eps = extract_http_endpoints_with_metadata(idx, Path("VaultController.java"), spring_spoof)
    assert len(spring_eps) == 1
    assert spring_eps[0].path == "/api/v1/keys"
    assert spring_eps[0].auth_mode == "authorize"
    assert "ADMIN" in spring_eps[0].auth_roles

    py_spoof = (
        "from fastapi import FastAPI\n"
        "app = FastAPI()\n"
        'DOC_EXAMPLE = """@app.get("/spoofed")"""\n'
        '@app.post("/real")\n'
        "def create_real():\n"
        '    """@app.delete("/docstring-spoof")"""\n'
        "    return \"@app.put('/literal-spoof')\"\n"
    )
    py_eps = _extract_polyglot_http_endpoints(idx, Path("app.py"), py_spoof)
    assert [e.name for e in py_eps] == ["POST /real"]

    cs_spoof = (
        '[Route("api/[controller]")]\n'
        "[Authorize]\n"
        "public class BillingController : ControllerBase\n"
        "{\n"
        "    // [AllowAnonymous]\n"
        '    [HttpGet("charge")]\n'
        '    public string Charge() => "[AllowAnonymous] [HttpPost(\\"fake\\")]";\n'
        "}\n"
    )
    cs_eps = extract_http_endpoints_with_metadata(idx, Path("BillingController.cs"), cs_spoof)
    assert len(cs_eps) == 1
    assert (cs_eps[0].method, cs_eps[0].path, cs_eps[0].auth_mode) == ("GET", "/api/billing/charge", "authorize")

    # 3. Polyglot code_interface AST extraction across TS, C#, Go, Rust, Java, Kotlin
    ts_entries = _extract_code_interface_symbols_ast(
        Path("api.ts"),
        "export declare interface Ledger { post<T>(x: T): void; }\nexport type Alias = string;\n",
    )
    assert ts_entries == [("Ledger", ["post"]), ("Alias", [])]

    go_entries = _extract_code_interface_symbols_ast(
        Path("store.go"),
        "package p\ntype Store[T any] interface { Load(id string) T; privateHelper(); io.Closer }\n",
    )
    assert go_entries == [("Store", ["Load"])]

    rs_entries = _extract_code_interface_symbols_ast(
        Path("repo.rs"),
        "pub trait Engine { fn run(&self); }\ntrait PrivateTrait { fn nope(&self); }\n",
    )
    assert rs_entries == [("Engine", ["run"])]

    cs_entries = _extract_code_interface_symbols_ast(
        Path("ISvc.cs"),
        "public interface ISvc { Task RunAsync(); private void Hidden() {} }\n",
    )
    assert cs_entries == [("ISvc", ["RunAsync"])]

    java_entries = _extract_code_interface_symbols_ast(
        Path("Api.java"),
        "public @interface Marker { String value(); }\npublic interface Api { void exec(); private void inner() {} }\n",
    )
    assert java_entries == [("Api", ["exec"])]

    kt_entries = _extract_code_interface_symbols_ast(
        Path("Repo.kt"),
        "internal interface Hidden { fun a() }\ninterface Repo { val x = helper(); fun fetch(): Int }\n",
    )
    assert kt_entries == [("Repo", ["fetch"])]

    # 4. SignalR Hub AST extraction: linear time on stacked attributes & zero nested-type false positives
    stacked = "".join(f'[CustomAttr("v{i}")]\n' for i in range(40))
    hub_cs = (
        f'{stacked}[Authorize(Policy = "ChatPolicy")]\n'
        "public sealed partial class ChatHub(ISvc svc) : Microsoft.AspNetCore.SignalR.Hub<IChat>\n"
        "{\n"
        "    public record NestedEvent(string Text);\n"
        "    public delegate void Callback(string msg);\n"
        '    [Authorize(Roles = "Admin")]\n'
        "    public Task Broadcast(string msg) => Task.CompletedTask;\n"
        "    [AllowAnonymous]\n"
        "    public Task Ping() => Task.CompletedTask;\n"
        "    public override Task OnConnectedAsync() => Task.CompletedTask;\n"
        "}\n"
    )
    t0 = time.perf_counter()
    hub_methods = _extract_signalr_hub_methods_ast(hub_cs)
    assert (time.perf_counter() - t0) < 0.25
    assert hub_methods == [
        ("Broadcast", ("authorize", ("ChatPolicy",), ("Admin",))),
        ("Ping", ("allow_anonymous", (), ())),
    ]

    # End-to-end verify_code_interface_contract and verify_websocket_contract
    hub_path = tmp_path / "ChatHub.cs"
    hub_path.write_text(hub_cs, encoding="utf-8")
    ws_doc = _make_contract_doc(
        tmp_path,
        "CTR-WS-HUB",
        "websocket",
        str(hub_path),
        '# Chat Hub\n\n| Event | Auth |\n| --- | --- |\n| `Broadcast` | Authorize(Policy="ChatPolicy", Roles="Admin") |\n| `Ping` | AllowAnonymous |\n',
    )
    ws_rep = ValidationReport()
    verify_websocket_contract(ws_doc, hub_path, ws_rep)
    assert ws_rep.broken_references == []

    ts_iface_path = tmp_path / "ledger.ts"
    ts_iface_path.write_text("export interface Ledger { post(id: string): void; }\n", encoding="utf-8")
    ci_doc = _make_contract_doc(
        tmp_path,
        "CTR-CI-LEDGER",
        "code_interface",
        str(ts_iface_path),
        "# Ledger\n\n* `Ledger.post`\n",
    )
    ci_rep = ValidationReport()
    verify_code_interface_contract(ci_doc, ts_iface_path, ci_rep)
    assert ci_rep.broken_references == []


def test_ast_http_expr_edge_cases_and_literal_unquoting() -> None:
    """Exercise Tree-sitter URL expression, literal unquoting, template expansion, and client request edge cases."""
    assert _parse_sg_root("", ".ts") is None
    assert _parse_sg_root("x", "nonexistent_lang_xyz") is None
    assert normalize_http_route_path("") == ""
    assert normalize_http_route_path("http://api.example.com") == "/"
    assert _skip_cs_verbatim_string("", 0) == -1
    assert _skip_cs_verbatim_string('@"unterminated', 0) == -1
    assert _skip_cs_verbatim_string('"""unterminated', 0) == -1
    assert _skip_cs_verbatim_string('"""hello"""', 0) == 11
    assert _skip_cs_verbatim_string('""""a """ b""""', 0) == 15

    # Literal unquoting across raw/triple/f-string/template forms
    assert _unquote_str_token("") == (None, False)
    assert _unquote_str_token('r"/api/raw"') == ("/api/raw", False)
    assert _unquote_str_token('r"""\n/api/raw-ml\n"""') == ("/api/raw-ml", False)
    assert _unquote_str_token('rf"/api/{id}"') == ("/api/{id}", True)
    assert _unquote_str_token('f"""\n/api/{id}\n"""') == ("/api/{id}", True)
    assert _unquote_str_token("f'''unterminated") == (None, False)
    assert _unquote_str_token("'''unterminated") == (None, False)
    assert _unquote_str_token('"""unterminated') == (None, False)
    assert _unquote_str_token('$"""unterminated') == (None, False)
    assert _unquote_str_token("`unterminated") == (None, False)
    assert _unquote_str_token('`/api/${fn("a", `b`)}`') == ('/api/${fn("a", `b`)}', True)
    assert _unquote_str_token("`nested ${unclosed`") == (None, False)

    # TS method unwrapping (including angle-bracket type assertion and non-null assertion)
    assert _extract_ts_http_method("") == ""
    assert _extract_ts_http_method('"POST"!') == "POST"
    assert _extract_ts_http_method('<const>"DELETE"') == "DELETE"
    assert _extract_ts_http_method("123") == ""
    assert _extract_ts_http_method("unclosed(") == ""

    # JS object property extraction edge cases
    assert _extract_js_object_prop_value("", "url") == ""
    assert _extract_js_object_prop_value('url: "/api/bare", method: "POST"', "url") == '"/api/bare"'
    assert _extract_js_object_prop_value('{ "url": "/api/quoted" }', "url") == '"/api/quoted"'

    # URL expression evaluation with helpers, dynamic args, empty template tails
    helpers = {"apiPath": ("slug", "/api/${slug}")}
    assert _eval_url_expr("", {}, helpers) == ""
    assert _eval_url_expr("apiPath()", {}, helpers) == ""
    assert _eval_url_expr("apiPath(dynamicVar)", {}, helpers) == "/api/{*}"
    assert _eval_url_expr('apiPath("users")', {}, helpers, base_prefix="/v1") == "/v1/api/users"
    assert _eval_url_expr("`${BASE}/${id}`", {}, {}) == ""
    assert _eval_url_expr("`/${id}`", {}, {}) == "/{*}"
    assert _eval_url_expr("`${id}`", {}, {}) == ""
    assert _eval_url_expr("unknownVar + otherVar", {}, {}) == ""

    # C# empty raw string pre-parse normalizer and balanced snippet extractor
    assert _normalize_cs_empty_raw_strings('var a = """""";\nvar b = "ok";\n') == 'var a = ""    ;\nvar b = "ok";\n'
    assert _normalize_cs_empty_raw_strings('var s = """"""raw"""""";\n') == 'var s = """"""raw"""""";\n'
    import re as _re

    snips = _extract_balanced_token_snippets(
        '| GET | `/x` | `@PreAuthorize("hasRole(\'A\')")` and `@PermitAll` and `@Broken("unclosed` |',
        _re.compile(r"@(?:PreAuthorize|PermitAll|Broken)\b"),
    )
    assert "@PreAuthorize(\"hasRole('A')\")" in snips and "@PermitAll" in snips

    # Visibility edge cases for ast_visibility coverage
    assert classify_rust_visibility("crate") == "none"
    assert (
        _is_component_surface_symbol(CodeSymbol("helper", "function", "a.py", 1, 1, signature="def helper():")) is True
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("_priv", "function", "a.py", 1, 1, signature="def _priv():")) is False
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("foo", "method", "A.java", 1, 1, signature="private void foo()"))
        is False
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("bar", "method", "A.java", 1, 1, signature="protected void bar()"))
        is True
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("baz", "method", "A.kt", 1, 1, signature="internal fun baz()")) is True
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("qux", "method", "A.cs", 1, 1, signature="internal void qux()")) is True
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("hid", "method", "A.cs", 1, 1, signature="private void hid()")) is False
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("pubFn", "function", "a.rs", 1, 1, signature="pub(crate) fn pubFn()"))
        is True
    )
    assert _is_component_surface_symbol(CodeSymbol("privFn", "function", "a.rs", 1, 1, signature="fn privFn()")) is True
    assert (
        _is_component_surface_symbol(CodeSymbol("goPriv", "function", "a.go", 1, 1, signature="func goPriv()")) is True
    )
    assert (
        _is_component_surface_symbol(CodeSymbol("tsPriv", "function", "a.ts", 1, 1, signature="function tsPriv()"))
        is True
    )

    # JS class field + constructor assignment client factories
    idx = AstGrepIndexer()
    js_src = (
        'const BASE = "/api";\n'
        "const makeUrl = (p) => { return `${BASE}/${p}`; };\n"
        "class Api {\n"
        '  client = axios.create({ baseURL: "/v1" });\n'
        "  constructor() {\n"
        '    this.other = ky.extend({ prefixUrl: "/v2" });\n'
        "  }\n"
        "  run() {\n"
        '    this.client.get("items");\n'
        '    this.other.post("orders");\n'
        '    fetch(makeUrl("ping"));\n'
        "  }\n"
        "}\n"
    )
    js_reqs = {s.name for s in _extract_polyglot_http_requests(idx, Path("api.js"), js_src)}
    assert {"GET /v1/items", "POST /v2/orders", "GET /api/ping"} <= js_reqs


def test_websocket_nestjs_socketio_python_ast_string_and_comment_immunity(tmp_path: Path) -> None:
    """NestJS @SubscribeMessage and JS/TS/Python Socket.IO/WS extractors use AST/SgRoot and resist string/comment spoofing."""
    from eidos.core.spec.contracts import source_parity

    assert not hasattr(source_parity, "_NEST_SUB_MSG_RE")
    assert not hasattr(source_parity, "_SOCKET_IO_EVENT_RE")

    ts_ws = tmp_path / "gateway.ts"
    ts_ws.write_text(
        "@WebSocketGateway()\n"
        "class ChatGateway {\n"
        '  @SubscribeMessage("join_room" as const)\n'
        "  handleJoin() {\n"
        '    this.server.emit("room_joined", { ok: true });\n'
        '    this.server.join("room_ignored");\n'
        '    logger.emit("not_a_ws_receiver");\n'
        "    socket.on(`typing_start`, () => {});\n"
        "    socket.on(`dynamic_${id}`, () => {});\n"
        '    socket.on("disconnect", () => {});\n'
        "    const doc = \"@SubscribeMessage('fake_sub') socket.emit('fake_emit')\";\n"
        '    // socket.on("commented_event", () => {});\n'
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    empty_ts = tmp_path / "empty.ts"
    empty_ts.write_text("", encoding="utf-8")
    py_ws = tmp_path / "ws_handlers.py"
    py_ws.write_text(
        "def register(self, socket):\n"
        '    self.socket.emit("order_created")\n'
        "    socket.close()\n"
        '    other.emit("ignored_receiver")\n'
        '    ws.on("channel#1", lambda: None)\n'
        '    ws.emit(f"dyn_{1}")\n'
        '    socket.on("disconnect")\n'
        "    fake = 'socket.emit(\"fake_in_string\")'\n"
        '    # socket.emit("fake_in_comment")\n',
        encoding="utf-8",
    )
    py_broken = tmp_path / "ws_partial.py"
    py_broken.write_text(
        "def broken(:\n"
        "    plain_call()\n"
        '    socket.join("ignored_method")\n'
        '    other.emit("ignored_recv")\n'
        "    socket.emit()\n"
        '    self.server.emit("recovered_event")\n'
        '    socket.emit(f"ignored_{x}")\n'
        '    # socket.emit("commented_broken")\n',
        encoding="utf-8",
    )

    doc = _make_contract_doc(
        tmp_path,
        "CTR-WS-AST",
        "websocket",
        str(tmp_path),
        "# WebSocket Events\n\n## Events\n"
        "* `join_room`\n"
        "* `room_joined`\n"
        "* `typing_start`\n"
        "* `order_created`\n"
        "* `channel#1`\n"
        "* `recovered_event`\n",
    )
    rep = ValidationReport()
    verify_websocket_contract(doc, [ts_ws, empty_ts, py_ws, py_broken], rep)
    assert rep.broken_references == [], f"Unexpected WebSocket AST drift: {rep.broken_references}"
