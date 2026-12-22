"""Regression and architectural guardrail suite for INV-CONTRACT-AND-SURFACE-HARDENING (DLT-2026-232)."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from eidos.core.spec.contracts.cli import verify_cli_contract_commands, verify_cli_contract_commands_multi
from eidos.core.spec.contracts.dsl_parsers import (
    parse_graphql_declarations,
    parse_sql_ddl_declarations,
)
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    strip_c_comments,
    verify_sql_ddl_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.contracts.schema_ref import (
    collect_composed_object_properties,
    decode_xml_probe_without_comments,
    extract_openapi_base_prefixes,
    extract_route_path_from_token,
    has_bare_route_wildcard,
    is_multi_verb_backtick_match,
    resolve_local_json_pointer,
    resolve_schema_node,
    strip_route_query_string,
    try_scan_js_regex_literal,
)
from eidos.core.spec.contracts.source_rpc import (
    extract_mcp_symbols_from_text,
    verify_mcp_contract,
    verify_trpc_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.spec.surface_ast import extract_polyglot_reexport_names_by_scope
from eidos.core.spec.surface_validator import PUBLIC_SURFACE_EXTRACTOR_VERSION
from eidos.core.spec.validator import SpecValidator

REPO_ROOT = Path(__file__).resolve().parents[1]
CONTRACTS_DIR = REPO_ROOT / "src" / "eidos" / "core" / "spec" / "contracts"


def _make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    body: str,
    *,
    filename: str = "contract.adoc",
    spec_file: str = "spec.yaml",
) -> SpecDocument:
    p = tmp_path / filename
    return SpecDocument(
        file_path=p,
        doc_type="tech/contract",
        doc_id=doc_id,
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "container": "CNT-API",
            "specification_file": spec_file,
        },
        body=body,
    )


def _init_minimal_spec_repo(ws: Path) -> tuple[Path, Path, Path, Path]:
    eidos_dir = ws / "eidos"
    cnts = eidos_dir / "architecture" / "containers"
    cmps = eidos_dir / "architecture" / "components"
    ctrs = eidos_dir / "architecture" / "contracts"
    for d in (cnts, cmps, ctrs):
        d.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test\nstatus: active\narchetypes:\n  - api\n---\n= Test\n",
        encoding="utf-8",
    )
    return eidos_dir, cnts, cmps, ctrs


def test_inv_contract_and_surface_hardening(tmp_path: Path) -> None:
    """INV-CONTRACT-AND-SURFACE-HARDENING: Verify schema_ref leaf architecture and all 22 contract/CLI/surface fixes."""
    # 1. Architectural guardrails: schema_ref.py is pure-stdlib, acyclic, < 1,200 LOC; all decomposed modules < 1,200 LOC.
    schema_ref_path = CONTRACTS_DIR / "schema_ref.py"
    schema_ref_src = schema_ref_path.read_text(encoding="utf-8")
    assert len(schema_ref_src.splitlines()) < 1200
    tree = ast.parse(schema_ref_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for al in node.names:
                assert not al.name.startswith("eidos")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("eidos")
    for name in (
        "cli.py",
        "cli_lazy.py",
        "cli_python.py",
        "dsl_parsers.py",
        "parity.py",
        "schema.py",
        "schema_ref.py",
        "source_rpc.py",
    ):
        assert len((CONTRACTS_DIR / name).read_text(encoding="utf-8").splitlines()) < 1200
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 12

    # 2. Direct schema_ref.py helpers (JSON pointer escaping, cycle guard, composed schemas, prefixes, XML, JS regex, routes)
    root_doc = {
        "components": {
            "schemas": {
                "a~b/c": {
                    "type": "object",
                    "properties": {"escaped_key": {"type": "string"}},
                    "required": ["escaped_key"],
                },
                "CycleA": {"$ref": "#/components/schemas/CycleB"},
                "CycleB": {"$ref": "#/components/schemas/CycleA"},
                "Arr": [{"name": "item0"}],
            }
        }
    }
    assert resolve_local_json_pointer(root_doc, "#/components/schemas/a~0b~1c") is not None
    assert resolve_local_json_pointer(root_doc, "#/components/schemas/Arr/0")["name"] == "item0"
    assert resolve_local_json_pointer(root_doc, "#/components/schemas/Arr/99") is None
    assert resolve_local_json_pointer(root_doc, "#/components/schemas/Arr/notanint") is None
    assert resolve_local_json_pointer(root_doc, "https://example.com/ext.json") is None
    assert resolve_local_json_pointer(root_doc, "#") is root_doc
    assert resolve_local_json_pointer(root_doc, "#/") is None
    assert resolve_local_json_pointer(root_doc, 123) is None  # type: ignore[arg-type]
    assert resolve_local_json_pointer(root_doc, "#/components/schemas/Arr/0/name/deep") is None
    assert resolve_schema_node(root_doc, {"$ref": "#/components/schemas/CycleA"}) == {
        "$ref": "#/components/schemas/CycleA"
    }
    assert resolve_schema_node(root_doc, {"$ref": "#/components/schemas/Missing"}) == {
        "$ref": "#/components/schemas/Missing"
    }
    assert resolve_schema_node(root_doc, {"$ref": "#/components/schemas/Arr/0/name"}) == "item0"
    merged_ref = resolve_schema_node(
        root_doc,
        {
            "$ref": "#/components/schemas/a~0b~1c",
            "properties": {"extra_prop": {"type": "integer"}},
            "required": ["extra_prop"],
            "description": "merged",
        },
    )
    assert set(merged_ref["properties"]) == {"escaped_key", "extra_prop"}
    assert merged_ref["required"] == ["escaped_key", "extra_prop"]
    assert merged_ref["description"] == "merged"
    assert resolve_schema_node(root_doc, "not-a-dict") == "not-a-dict"

    composed_schema = {
        "$ref": "#/defs/Base",
        "allOf": [
            {"properties": {"a": {"type": "string"}}, "required": ["a"]},
            {"$ref": "#/defs/Extra"},
        ],
        "oneOf": [{"properties": {"b": {"type": "string"}}}],
        "anyOf": [{"properties": {"c": {"type": "string"}}}],
        "defs": {
            "Base": {"properties": {"base_id": {"type": "string"}}, "required": ["base_id"]},
            "Extra": {"properties": {"extra_id": {"type": "string"}}, "required": ["extra_id"]},
        },
    }
    props, reqs = collect_composed_object_properties(composed_schema, composed_schema)
    assert {"base_id", "a", "extra_id", "b", "c"} <= set(props)
    assert {"base_id", "a", "extra_id"} <= set(reqs)
    assert collect_composed_object_properties(composed_schema, "bad") == ({}, [])
    cyclic_self: dict[str, object] = {}
    cyclic_self["allOf"] = [cyclic_self]
    assert collect_composed_object_properties(cyclic_self, cyclic_self) == ({}, [])

    assert extract_openapi_base_prefixes({"swagger": "2.0", "basePath": "/api/v1/"}) == ["/api/v1"]
    assert extract_openapi_base_prefixes(
        {"openapi": "3.0.3", "servers": ["not-dict", {"url": ""}, {"url": "https://api.example.com/v2/"}]}
    ) == ["/v2"]
    assert extract_openapi_base_prefixes({"openapi": "3.0.3", "servers": [{"url": "/v3/{env}"}]}) == []
    assert extract_openapi_base_prefixes({"openapi": "3.0.3", "servers": [{"url": "https://api.example.com/"}]}) == []

    assert extract_route_path_from_token("/users/{id:range(1,10)}?active=true") == "/users/{id:range(1,10)}"
    assert extract_route_path_from_token("/users,/orders") is None
    assert extract_route_path_from_token("/bad^char") is None
    assert extract_route_path_from_token("not-a-path") is None
    assert strip_route_query_string("/items/<int:id>/[slug]#frag") == "/items/<int:id>/[slug]"
    assert strip_route_query_string("/items?a=1#frag") == "/items"
    assert has_bare_route_wildcard("/files/*")
    assert not has_bare_route_wildcard("/files/[...slug]/(group)")
    assert not has_bare_route_wildcard("/files/{id}")
    assert is_multi_verb_backtick_match("`GET / POST`", "/")
    assert not is_multi_verb_backtick_match("`GET /users`", "/users")

    # BOM-less UTF-16LE/BE & XML comment stripping
    xml_comment_only = b"<?xml version='1.0'?><!-- <!DOCTYPE evil> --><definitions/>"
    assert "<!DOCTYPE" not in decode_xml_probe_without_comments(xml_comment_only)
    utf16le_dtd = "<?xml version='1.0'?><!DOCTYPE foo><definitions/>".encode("utf-16-le")
    utf16be_dtd = "<?xml version='1.0'?><!DOCTYPE foo><definitions/>".encode("utf-16-be")
    utf16_bom_dtd = "<?xml version='1.0'?><!DOCTYPE foo><definitions/>".encode("utf-16")
    assert "<!DOCTYPE" in decode_xml_probe_without_comments(utf16le_dtd)
    assert "<!DOCTYPE" in decode_xml_probe_without_comments(utf16be_dtd)
    assert "<!DOCTYPE" in decode_xml_probe_without_comments(utf16_bom_dtd)

    # JS regex literal scanner
    js_src = "const re = /[//]/g; // trailing comment\nconst x = a / b / c;"
    re_pos = js_src.index("/[")
    end_idx = try_scan_js_regex_literal(js_src, re_pos, [js_src[:re_pos]])
    assert end_idx > 0 and js_src[re_pos:end_idx] == "/[//]/g"
    assert try_scan_js_regex_literal("return /foo\\/bar/gi", 7, ["return "]) == len("return /foo\\/bar/gi")
    assert try_scan_js_regex_literal("a / b", 2, ["a "]) == -1
    assert try_scan_js_regex_literal("fn() / b", 5, ["fn() "]) == -1
    assert try_scan_js_regex_literal("longidentifiername / b", 19, ["longidentifiername "]) == -1
    assert try_scan_js_regex_literal("// comment", 0, []) == -1
    assert try_scan_js_regex_literal("= /unclosed\n", 2, ["= "]) == -1
    assert try_scan_js_regex_literal("= /esc\\\n", 2, ["= "]) == -1
    assert try_scan_js_regex_literal("= /eof", 2, ["= "]) == -1
    stripped_js = strip_c_comments("const re = /[//]/g;\nconst s = `hi ${/* block */ a // line\n+ b}`;\n")
    assert "/[//]/g" in stripped_js
    assert "/* block */" not in stripped_js
    assert "// line" not in stripped_js

    # 3. OpenAPI: HTTP method parity, `.:` suffix, root `/` prose spoofing, Swagger basePath / OpenAPI servers
    validator = ContractParityValidator()
    oa_file = tmp_path / "openapi.yaml"
    oa_file.write_text(
        "swagger: '2.0'\n"
        "basePath: /api/v1\n"
        "paths:\n"
        "  /:\n"
        "    get: {}\n"
        "  /users:\n"
        "    get: {}\n"
        "    post: {}\n"
        "  /items:\n"
        "    $ref: '#/x-items'\n"
        "x-items:\n"
        "  get: {}\n",
        encoding="utf-8",
    )
    oa_bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-OA",
        "openapi",
        "= API\n\n== Endpoints\n* read / write access\n* `GET /api/v1/users`:\n* `DELETE /api/v1/users`\n* `GET /api/v1/items`.\n",
        spec_file="openapi.yaml",
    )
    rep_oa = ValidationReport()
    validator._verify_rest_openapi_contract(oa_bad_doc, oa_file, rep_oa)
    joined_oa = "\n".join(rep_oa.broken_references)
    # Phantom DELETE /api/v1/users is caught, root `/` is NOT spoofed by "read / write", and `/api/v1/users:` + `/api/v1/items.` pass!
    assert "DELETE" in joined_oa and "/users" in joined_oa
    assert "'/'" in joined_oa
    assert "OpenAPI path '/users'" not in joined_oa
    assert "OpenAPI path '/items'" not in joined_oa

    # 4. JSON Schema: root allOf/oneOf/anyOf, root $ref required props, Draft-07 dependencies
    js_file = tmp_path / "schema.json"
    js_file.write_text(
        json.dumps(
            {
                "$ref": "#/definitions/Base",
                "allOf": [{"properties": {"tenant_id": {"type": "string"}}, "required": ["tenant_id"]}],
                "dependencies": {"billing_email": ["credit_card"]},
                "definitions": {
                    "Base": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}, "billing_email": {"type": "string"}},
                        "required": ["id"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    js_doc_clean = _make_contract_doc(
        tmp_path,
        "CTR-JS",
        "json_schema",
        "= Schema\n\n== Fields\n|===\n| Field | Type\n| `id` | string\n| `tenant_id` | string\n| `billing_email` | string\n| `credit_card` | string\n|===\n",
        spec_file="schema.json",
    )
    rep_js_clean = ValidationReport()
    validator._verify_json_schema_contract(js_doc_clean, js_file, rep_js_clean)
    assert rep_js_clean.broken_references == []

    js_doc_missing = _make_contract_doc(
        tmp_path,
        "CTR-JS-MISS",
        "json_schema",
        "= Schema\n\n== Fields\n|===\n| Field | Type\n| `ghost_field` | string\n|===\n",
        spec_file="schema.json",
    )
    rep_js_miss = ValidationReport()
    validator._verify_json_schema_contract(js_doc_missing, js_file, rep_js_miss)
    joined_js = "\n".join(rep_js_miss.broken_references)
    assert "'id'" in joined_js and "'tenant_id'" in joined_js and "'ghost_field'" in joined_js

    # 5. AsyncAPI & OpenRPC local #/... $ref resolution
    aa_file = tmp_path / "asyncapi.yaml"
    aa_file.write_text(
        "asyncapi: '2.6.0'\n"
        "channels:\n"
        "  orders.created:\n"
        "    $ref: '#/components/channels/OrderCreated'\n"
        "components:\n"
        "  channels:\n"
        "    OrderCreated:\n"
        "      publish:\n"
        "        $ref: '#/components/operations/PublishOrder'\n"
        "  operations:\n"
        "    PublishOrder:\n"
        "      operationId: onOrderCreated\n",
        encoding="utf-8",
    )
    aa_doc = _make_contract_doc(
        tmp_path,
        "CTR-AA",
        "asyncapi",
        "= Events\n\n== Channels\n* `orders.created` (`onOrderCreated`)\n",
        spec_file="asyncapi.yaml",
    )
    rep_aa = ValidationReport()
    validator._verify_asyncapi_contract(aa_doc, aa_file, rep_aa)
    assert rep_aa.broken_references == []

    rpc_file = tmp_path / "openrpc.json"
    rpc_file.write_text(
        json.dumps(
            {
                "openrpc": "1.2.6",
                "methods": [{"$ref": "#/components/methods/CreateOrder"}],
                "components": {"methods": {"CreateOrder": {"name": "orders.create"}}},
            }
        ),
        encoding="utf-8",
    )
    rpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-RPC",
        "json_rpc_stdio",
        "= RPC\n\n== Methods\n|===\n| Method | Description\n| `orders.deleted` | Phantom method\n|===\n",
        spec_file="openrpc.json",
    )
    rep_rpc = ValidationReport()
    validator._verify_json_rpc_stdio_contract(rpc_doc, rpc_file, rep_rpc)
    joined_rpc = "\n".join(rep_rpc.broken_references)
    assert "orders.create" in joined_rpc and "orders.deleted" in joined_rpc

    # 6. gRPC/Protobuf dotted qualified symbols + service vs rpc separation
    proto_file = tmp_path / "orders.proto"
    proto_file.write_text(
        'syntax = "proto3";\npackage billing.v1;\nservice OrderService {\n  rpc CreateOrder (Req) returns (Resp);\n}\nmessage Req {}\nmessage Resp {}\n',
        encoding="utf-8",
    )
    proto_doc = _make_contract_doc(
        tmp_path,
        "CTR-PROTO",
        "protobuf",
        "= Orders\n\n== RPCs\n* `service billing.v1.OrderService`\n* `rpc OrderService.CreateOrder`\n* `rpc OrderService.DeletedRpc`\n",
        spec_file="orders.proto",
    )
    rep_proto = ValidationReport()
    validator._verify_grpc_proto_contract(proto_doc, proto_file, rep_proto)
    joined_proto = "\n".join(rep_proto.broken_references)
    assert "OrderService.DeletedRpc" in joined_proto
    assert "billing.v1.OrderService" not in joined_proto

    # 7. Python Protocol/ABC: skip private _InternalBase, propagate transitive subclasses
    py_proto_file = tmp_path / "iface.py"
    py_proto_file.write_text(
        "from abc import ABC, abstractmethod\n"
        "class _InternalBase(ABC):\n"
        "    @abstractmethod\n"
        "    def hidden_base(self) -> None: ...\n"
        "class PublicAdapter(_InternalBase):\n"
        "    def run_sync(self) -> None: ...\n",
        encoding="utf-8",
    )
    py_proto_doc = _make_contract_doc(
        tmp_path,
        "CTR-PYPROTO",
        "python_protocol",
        "= Adapter\n\n== Interface\n* `PublicAdapter`\n* `run_sync`\n",
        spec_file="iface.py",
    )
    rep_pyp = ValidationReport()
    validator._verify_python_protocol_contract(py_proto_doc, py_proto_file, rep_pyp)
    assert rep_pyp.broken_references == []

    # 8. REST HTTP: "no anonymous"/"not public", ASP.NET {id:range(1,10)}, path column isolation
    rest_body = (
        "= REST\n\n== Endpoints\n"
        "|===\n"
        "| Method | Path | Config | Auth\n"
        "| `GET` | `/orders/{id:range(1,10)}` | `/etc/orders.conf` | no anonymous\n"
        "| `POST` | `/admin/reset` | `/var/log/reset.log` | not public\n"
        "|===\n"
    )
    rest_routes = validator._extract_documented_rest_http_routes(rest_body)
    assert ("GET", "/orders/{*}") in rest_routes
    assert rest_routes[("GET", "/orders/{*}")] == ("authorize", (), ())
    assert rest_routes[("POST", "/admin/reset")] == ("authorize", (), ())
    assert ("GET", "/etc/orders.conf") not in rest_routes
    assert ("POST", "/var/log/reset.log") not in rest_routes

    # 9. SQL DDL & GraphQL DSL parsers + WSDL BOM-less UTF-16 & comments
    sql_text = (
        "/* outer /* nested CREATE TABLE spoof_nested (id int); */ still comment */\n"
        "CREATE TABLE app$v1$users (id INT, note VARCHAR(50) DEFAULT 'it\\'s CREATE TABLE spoof_mysql (x INT)');\n"
        "CREATE FOREIGN TABLE ext_events (id INT);\n"
        "CREATE RECURSIVE VIEW tree_view (id) AS SELECT 1;\n"
        "CREATE ALGORITHM = MERGE DEFINER = `root`@`localhost` SQL SECURITY DEFINER VIEW sec_view AS SELECT 1;\n"
        "CREATE PROC sp_sync AS BEGIN CREATE TABLE #tmp_internal (id INT); SELECT 1; END\n"
        "GRANT SELECT ON app$v1$users TO reader_role\n"
    )
    sql_decls = {".".join(parts) for _kind, parts in parse_sql_ddl_declarations(sql_text)}
    assert {"app$v1$users", "ext_events", "tree_view", "sec_view", "sp_sync"} <= sql_decls
    assert "spoof_nested" not in sql_decls
    assert "spoof_mysql" not in sql_decls
    assert "#tmp_internal" not in sql_decls
    assert "reader_role" not in sql_decls
    assert "to" not in {d.lower() for d in sql_decls}

    sql_file = tmp_path / "schema.sql"
    sql_file.write_text("CREATE TABLE app$v1$users (id INT);\n", encoding="utf-8")
    sql_doc = _make_contract_doc(
        tmp_path,
        "CTR-SQL",
        "sql_ddl",
        "= DB\n\n== Tables\n* `table app$v1$users`\n* `table app$v1$ghost`\n",
        spec_file="schema.sql",
    )
    rep_sql = ValidationReport()
    verify_sql_ddl_contract(sql_doc, sql_file, rep_sql)
    assert any("app$v1$ghost" in r for r in rep_sql.broken_references)
    assert not any("app$v1$users" in r for r in rep_sql.broken_references)

    gql_text = "interface Node { id: ID! }\ninterface Timestamped { ts: String }\ntype Query implements Node, Timestamped { getOrder(id: ID!): String }\n"
    gql_res = parse_graphql_declarations(gql_text)
    assert "getOrder" in gql_res.operations

    wsdl_utf16 = tmp_path / "evil.wsdl"
    wsdl_utf16.write_bytes("<?xml version='1.0'?><!DOCTYPE xxe><definitions/>".encode("utf-16-le"))
    rep_wsdl_evil = ValidationReport()
    verify_wsdl_contract(
        _make_contract_doc(tmp_path, "CTR-WSDL", "wsdl", "= WSDL\n", spec_file="evil.wsdl"), wsdl_utf16, rep_wsdl_evil
    )
    assert any("DTD" in r or "ENTITY" in r for r in rep_wsdl_evil.broken_references)

    wsdl_comment = tmp_path / "ok.wsdl"
    wsdl_comment.write_text(
        "<?xml version='1.0'?><!-- <!DOCTYPE ignored> --><definitions xmlns='http://schemas.xmlsoap.org/wsdl/'><portType name='Svc'><operation name='Ping'/></portType></definitions>",
        encoding="utf-8",
    )
    rep_wsdl_ok = ValidationReport()
    verify_wsdl_contract(
        _make_contract_doc(tmp_path, "CTR-WSDL-OK", "wsdl", "= WSDL\n\n== Ops\n* `Ping`\n", spec_file="ok.wsdl"),
        wsdl_comment,
        rep_wsdl_ok,
    )
    assert rep_wsdl_ok.broken_references == []

    # 10. tRPC identifier-referenced sub-routers & MCP add_tool + RFC 6570 resource templates
    trpc_file = tmp_path / "router.ts"
    trpc_file.write_text(
        "const userRouter = router({ getById: publicProcedure.query(() => {}) });\n"
        "export const appRouter = router({ user: userRouter });\n",
        encoding="utf-8",
    )
    trpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC",
        "trpc",
        "= tRPC\n\n== Procedures\n* `user.getById`\n",
        spec_file="router.ts",
    )
    rep_trpc = ValidationReport()
    verify_trpc_contract(trpc_doc, trpc_file, rep_trpc)
    assert rep_trpc.broken_references == []

    mcp_file = tmp_path / "server.py"
    mcp_file.write_text(
        "def run_search(q: str) -> str:\n    return q\n"
        "mcp.add_tool(run_search, name='search_docs')\n"
        "@mcp.resource('eidos://items{?q,limit}')\n"
        "def list_items() -> str:\n    return ''\n",
        encoding="utf-8",
    )
    mcp_tools, mcp_res, _mcp_prompts = extract_mcp_symbols_from_text(".py", mcp_file.read_text(encoding="utf-8"))
    assert "search_docs" in mcp_tools
    assert "eidos://items{?q,limit}" in mcp_res
    mcp_doc = _make_contract_doc(
        tmp_path,
        "CTR-MCP",
        "mcp",
        "= MCP\n\n== Tools\n* `search_docs`\n* `eidos://items{?q,limit}`\n",
        spec_file="server.py",
    )
    rep_mcp = ValidationReport()
    verify_mcp_contract(mcp_doc, mcp_file, rep_mcp)
    assert rep_mcp.broken_references == []

    # 11. Python CLI extractor: Typer multi-file mounted_on_imported_root, Context/Option alias/default_factory,
    #     Click LazyGroup dot-format, add_command(cmd=...), duplicate alias mount, argparse aliases & nested subparsers,
    #     [OPTIONS]/--flag headings, plural Subcommands without hyphen, 3-level hierarchy, [<src> <dst>]
    cli_pkg = tmp_path / "mycli"
    cli_pkg.mkdir()
    (cli_pkg / "__init__.py").write_text(
        "import typer\nsub_app = typer.Typer()\n@sub_app.command()\ndef ping(): pass\n", encoding="utf-8"
    )
    (cli_pkg / "root_app.py").write_text(
        "import typer\n"
        "from typer import Option as Opt, Argument as Arg\n"
        "from . import sub_app\n"
        "app = typer.Typer()\n"
        "app.add_typer(typer_instance=sub_app, name='net')\n"
        "@app.command()\n"
        "def copy(ctx: 'typer.Context', src: str, dst: str = Arg(default_factory=str), verbose: bool = Opt(False)): pass\n",
        encoding="utf-8",
    )
    (cli_pkg / "extra.py").write_text(
        "from .root_app import app\n"
        "import typer\n"
        "admin = typer.Typer()\n"
        "@admin.command()\ndef reset(): pass\n"
        "app.add_typer(typer_instance=admin, name='admin')\n",
        encoding="utf-8",
    )
    cli_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-MULTI",
        "cli_args",
        "= CLI\n\n"
        "=== `mycli [OPTIONS] copy <src> [<dst>]`\nCopies files.\n\n"
        "=== `mycli --verbose net`\n* **Subcommands**:\n- `ping`\n\n"
        "=== `mycli admin`\n* **Subcommands**:\n- `reset`\n",
        spec_file="mycli/root_app.py",
    )
    rep_cli = ValidationReport()
    verify_cli_contract_commands_multi(cli_doc, [cli_pkg / "root_app.py", cli_pkg / "extra.py"], rep_cli)
    assert rep_cli.broken_references == []

    # Click: LazyGroup dot-format + add_command(cmd=...) + duplicate alias mount + 3-level hierarchy
    click_dir = tmp_path / "click_pkg"
    click_dir.mkdir()
    (click_dir / "lazy_sub.py").write_text(
        "import click\n@click.group()\ndef cli(): pass\n@cli.command()\ndef status(): pass\n",
        encoding="utf-8",
    )
    (click_dir / "main.py").write_text(
        "import click\n"
        "class MyLazy(click.Group):\n"
        "    lazy_subcommands = {'lazy': 'lazy_sub.cli'}\n"
        "@click.group(cls=MyLazy)\ndef root(): pass\n"
        "@click.group()\ndef db(): pass\n"
        "@click.group()\ndef mig(): pass\n"
        "@mig.command()\ndef up(): pass\n"
        "db.add_command(cmd=mig, name='mig')\n"
        "root.add_command(cmd=db, name='db')\n"
        "root.add_command(cmd=db, name='database')\n",
        encoding="utf-8",
    )
    click_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLICK-HARD",
        "cli_args",
        "= Click\n\n"
        "=== `tool db`\n* **Subcommands**:\n- `mig up`\n\n"
        "=== `tool database`\n* **Subcommands**:\n- `mig up`\n\n"
        "=== `tool lazy`\n* **Subcommands**:\n- `status`\n",
        spec_file="click_pkg/main.py",
    )
    rep_click = ValidationReport()
    verify_cli_contract_commands(click_doc, click_dir / "main.py", rep_click)
    assert rep_click.broken_references == []

    # argparse: aliases + nested subparsers
    arg_file = tmp_path / "arg_cli.py"
    arg_file.write_text(
        "import argparse\n"
        "p = argparse.ArgumentParser()\n"
        "sp = p.add_subparsers()\n"
        "dep = sp.add_parser('deploy', aliases=['dep'])\n"
        "dep_sp = dep.add_subparsers()\n"
        "dep_sp.add_parser('rollback')\n",
        encoding="utf-8",
    )
    arg_doc = _make_contract_doc(
        tmp_path,
        "CTR-ARG",
        "cli_args",
        "= Arg\n\n=== `tool deploy`\n* **Subcommands**:\n- `rollback`\n\n=== `tool dep`\nAlias.\n",
        spec_file="arg_cli.py",
    )
    rep_arg = ValidationReport()
    verify_cli_contract_commands(arg_doc, arg_file, rep_arg)
    assert rep_arg.broken_references == []

    # 12. Public Surface Validator & surface_ast.py hardening
    ts_pub, ts_cmp = extract_polyglot_reexport_names_by_scope(
        "export const { alpha, beta: renamedBeta } = cfg;\nexport const [firstItem, secondItem] = arr;\n",
        ".ts",
    )
    assert {"alpha", "renamedBeta", "firstItem", "secondItem"} <= ts_pub
    assert ts_pub <= ts_cmp

    cjs_pub, _ = extract_polyglot_reexport_names_by_scope(
        'module.exports = { "strKey": fn1 };\nmodule.exports["bracketKey"] = fn2;\n'
        "(function(root){ if (typeof module === 'object') { module.exports = { umdExport: fn3 }; } })(this);\n",
        ".js",
    )
    assert {"strKey", "bracketKey", "umdExport"} <= cjs_pub

    ws = tmp_path / "surf_ws"
    eidos_dir, cnts, cmps, _ctrs = _init_minimal_spec_repo(ws)
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "parser.py").write_text(
        "from abc import ABC\n"
        "__all__: list[str] = ['parse_doc', 'Worker', 'Other']\n"
        "__all__ += ['ExtraExport']\n"
        "def parse_doc() -> None: pass\n"
        "def ExtraExport() -> None: pass\n"
        "class Worker(ABC):\n    def work(self) -> None: pass\n"
        "class Other:\n    def unrelated_secret(self) -> None: pass\n",
        encoding="utf-8",
    )
    (ws / "src" / "Engine.cs").write_text(
        "namespace MyApp.Core;\npublic class Engine { public void Start() {} }\n",
        encoding="utf-8",
    )
    (ws / "src" / "core.cpp").write_text(
        "namespace Core { void init() {} }\n",
        encoding="utf-8",
    )
    (ws / "src" / "lib.rs").write_text(
        "pub struct Cache<T>(T);\nimpl<T> Cache<T> { pub fn get(&self) {} }\n",
        encoding="utf-8",
    )

    (cnts / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Polyglot\nsource_path: src\n---\n= Core\n\n"
        "== Public Surface\n"
        "* `ExtraExport`\n",
        encoding="utf-8",
    )
    (cmps / "surface.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-SURF\ntitle: Surface\ncontainer: CNT-CORE\nstatus: active\nsource_path: src\n---\n= Surface\n\n"
        "Uses `JSON.parse()`, `HashMap::new()`, `Vec::new()`, and `Worker.unrelated_secret()`.\n\n"
        "== Public Surface\n"
        '[cols="1,2"]\n'
        "|===\n"
        "| Symbol | Notes\n\n"
        "a| `GhostTableCell`\n"
        "| Returns `str \\| int` with prose `not_a_symbol`\n"
        "|===\n\n"
        "* **Classes**: `GhostBoldList`\n"
        "`GhostDefList`:: Definition list item\n"
        "* `public void GhostMethod()`\n"
        "* `impl<T> GhostStruct<T>`\n"
        "* `Cache::get::<u8>()`\n"
        "* `parser.parse_doc()`\n"
        "* `MyApp.Core.Engine`\n"
        "* `Core::init()`\n"
        "* `Worker.unrelated_secret()`\n",
        encoding="utf-8",
    )

    sv_report = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    broken = "\n".join(sv_report.broken_references)
    warns = "\n".join(sv_report.warnings)
    # Phantoms MUST be caught:
    for phantom in (
        "GhostTableCell",
        "GhostBoldList",
        "GhostDefList",
        "GhostMethod",
        "GhostStruct",
        "Worker.unrelated_secret",
    ):
        assert phantom in broken, f"Expected phantom {phantom!r} in {broken!r}"
    # Valid qualified, turbofish, and __all__ AnnAssign/AugAssign symbols MUST pass:
    for valid_sym in (
        "ExtraExport",
        "Cache::get",
        "parser.parse_doc",
        "MyApp.Core.Engine",
        "Core::init",
        "not_a_symbol",
    ):
        assert valid_sym not in broken, f"Unexpected false positive for {valid_sym!r} in {broken!r}"
    # Prose drift: catches Worker.unrelated_secret() (ABC is neutral base!) while skipping stdlib JSON/HashMap/Vec:
    assert "Worker.unrelated_secret()" in warns
    assert "JSON.parse()" not in warns
    assert "HashMap.new()" not in warns
    assert "Vec.new()" not in warns


def test_stage2_adversarial_review_regressions(tmp_path: Path) -> None:
    """Verify all 13 Stage 2 adversarial diff review findings stay permanently fixed."""
    # Finding #1: try_scan_js_regex_literal exits outer reversed(out) loop after `return`
    js_ret_re = "function f() { return /[//]/g; }\nconst keep = 1;\n"
    stripped = strip_c_comments(js_ret_re)
    assert "/[//]/g; }" in stripped and "const keep = 1;" in stripped

    # Finding #2: tRPC referenced_vars ignores non-router wrappers like createHTTPServer({ router: appRouter })
    trpc_wrap = tmp_path / "wrapped_router.ts"
    trpc_wrap.write_text(
        "const healthRouter = router({ ping: publicProcedure.query(() => 'ok') });\n"
        "const appRouter = router({ getUser: publicProcedure.query(() => null) });\n"
        "createHTTPServer({ router: appRouter });\n",
        encoding="utf-8",
    )
    rep_trpc = ValidationReport()
    verify_trpc_contract(
        _make_contract_doc(
            tmp_path,
            "CTR-TRPC-WRAP",
            "trpc",
            "= tRPC\n\n== Procedures\n* `ping`\n* `getUser`\n",
            spec_file="wrapped_router.ts",
        ),
        trpc_wrap,
        rep_trpc,
    )
    assert rep_trpc.broken_references == []

    # Finding #3 & #4: linear return-type regex + order-independent cross-component inheritance (alpha-child before zebra-base)
    ws = tmp_path / "order_ws"
    eidos_dir, cnts, cmps, _ctrs = _init_minimal_spec_repo(ws)
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "child.py").write_text(
        "from base import SharedBase\nclass ChildWorker(SharedBase):\n    pass\n", encoding="utf-8"
    )
    (ws / "src" / "base.py").write_text(
        "class SharedBase:\n    def base_action(self) -> None: pass\n", encoding="utf-8"
    )
    (cnts / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n= Core\n",
        encoding="utf-8",
    )
    (cmps / "alpha-child.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-ALPHA-CHILD\ntitle: Child\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/child.py\n---\n= Child\n\n"
        "== Public Surface\n* `ChildWorker.base_action()`\n* `" + ("int" + "*" * 28 + "!") + "`\n",
        encoding="utf-8",
    )
    (cmps / "zebra-base.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-ZEBRA-BASE\ntitle: Base\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/base.py\n---\n= Base\n\n"
        "== Public Surface\n* `SharedBase.base_action()`\n",
        encoding="utf-8",
    )
    ord_rep = SpecValidator().validate_directory(eidos_dir, check_import_boundaries=False)
    assert ord_rep.broken_references == []

    # Finding #5 & #11: SQL END CASE, END IF, BEGIN IMMEDIATE, and PostgreSQL literal trailing backslash `DEFAULT '\'`
    sql_edge = (
        "BEGIN IMMEDIATE;\n"
        "CREATE TABLE paths (sep TEXT DEFAULT '\\', name TEXT);\n"
        "CREATE TABLE after_bs (id INT);\n"
        "CREATE PROCEDURE my_proc(x INT) BEGIN CASE x WHEN 1 THEN SELECT 1; END CASE; IF x > 0 THEN SET x = 1; END IF; CREATE TEMPORARY TABLE tmp_leak (id INT); END;\n"
        "CREATE TABLE after_case_proc (id INT);\n"
    )
    sql_edge_decls = {".".join(parts) for _k, parts in parse_sql_ddl_declarations(sql_edge)}
    assert {"paths", "after_bs", "my_proc", "after_case_proc"} <= sql_edge_decls
    assert "tmp_leak" not in sql_edge_decls

    # Finding #6 & #7: phantom CLI command with positional arg + hyphenated multi-optional [<src-file> <dst-file>]
    cli_f = tmp_path / "hyp_cli.py"
    cli_f.write_text(
        "import typer\napp = typer.Typer()\n@app.command()\ndef cp(src_file: str = typer.Argument(None), dst_file: str = typer.Argument(None)): pass\n",
        encoding="utf-8",
    )
    rep_hyp = ValidationReport()
    verify_cli_contract_commands(
        _make_contract_doc(
            tmp_path,
            "CTR-CLI-HYP",
            "cli_args",
            "= CLI\n\n=== `mycli cp [<src-file> <dst-file>]`\nCopy.\n\n=== `deleted-cmd <target>`\nPhantom.\n",
            spec_file="hyp_cli.py",
        ),
        cli_f,
        rep_hyp,
    )
    joined_hyp = "\n".join(rep_hyp.broken_references)
    assert "deleted-cmd" in joined_hyp
    assert "positional argument" not in joined_hyp

    # Finding #8: TS object_assignment_pattern + CJS exports[dynamicVar] rejection
    ts_def_pub, _ = extract_polyglot_reexport_names_by_scope("export const { a = 1, b: c = 2, d } = obj;", ".ts")
    assert {"a", "c", "d"} <= ts_def_pub
    cjs_dyn_pub, _ = extract_polyglot_reexport_names_by_scope("exports[dynamicVar] = 1;", ".js")
    assert "dynamicVar" not in cjs_dyn_pub

    # Finding #9: Duplicate Click alias mount whose primary mount is nested
    clk_alias_f = tmp_path / "clk_alias.py"
    clk_alias_f.write_text(
        "import click\n"
        "@click.group()\ndef cli(): pass\n"
        "@click.group()\ndef ops(): pass\n"
        "@click.group()\ndef sub(): pass\n"
        "@sub.command()\ndef run(): pass\n"
        "cli.add_command(ops)\n"
        "ops.add_command(sub, name='primary')\n"
        "cli.add_command(sub, name='shortcut')\n",
        encoding="utf-8",
    )
    rep_clk_al = ValidationReport()
    verify_cli_contract_commands(
        _make_contract_doc(
            tmp_path,
            "CTR-CLK-AL",
            "cli_args",
            "= CLI\n\n=== `tool ops`\n* **Subcommands**:\n- `primary run`\n\n=== `tool shortcut`\n* **Subcommands**:\n- `ghost`\n",
            spec_file="clk_alias.py",
        ),
        clk_alias_f,
        rep_clk_al,
    )
    joined_clk_al = "\n".join(rep_clk_al.broken_references)
    assert "shortcut run" in joined_clk_al and "ghost" in joined_clk_al

    # Finding #10 & #13: RFC 6901 non-ASCII digit / leading zero, invalid IPv6 servers URL, TRACE multi-verb
    assert resolve_local_json_pointer({"arr": [1, 2]}, "#/arr/\u00b2") is None
    assert resolve_local_json_pointer({"arr": [1, 2]}, "#/arr/01") is None
    assert extract_openapi_base_prefixes({"servers": [{"url": "https://[invalid/api"}]}) == []
    assert is_multi_verb_backtick_match("`GET / TRACE`", "/")

    # Finding #12: public method inherited from private _InternalBase(ABC) allowed in reverse check
    pyp_f = tmp_path / "inherited_proto.py"
    pyp_f.write_text(
        "from abc import ABC\nclass _InternalBase(ABC):\n    def shared_op(self) -> None: ...\nclass PublicSvc(_InternalBase):\n    def own_op(self) -> None: ...\n",
        encoding="utf-8",
    )
    rep_pyp2 = ValidationReport()
    ContractParityValidator()._verify_python_protocol_contract(
        _make_contract_doc(
            tmp_path,
            "CTR-PYP2",
            "python_protocol",
            "= Proto\n\n== Interface\n* `PublicSvc`\n* `def own_op(self)`\n* `def shared_op(self)`\n",
            spec_file="inherited_proto.py",
        ),
        pyp_f,
        rep_pyp2,
    )
    assert rep_pyp2.broken_references == []


def test_source_rpc_trpc_composition_and_python_fn_ref_registration() -> None:
    """Verify tRPC spread/shorthand/mergeRouters/quoted-key composition and Python fn-ref RPC registration (AST & fallback)."""
    from eidos.core.spec.contracts.source_rpc import (
        _extract_trpc_file_procedures_ast,
        extract_json_rpc_methods_from_text,
    )

    trpc_src = (
        "const sharedRouter = router({\n"
        "  'get-user': publicProcedure.query(() => ({})).meta({ auth: true }),\n"
        "});\n"
        "const billingRouter = router({\n"
        "  charge: publicProcedure.mutation(() => true),\n"
        "});\n"
        "const extraRouter = router({\n"
        "  ping: publicProcedure.query(() => 'pong'),\n"
        "});\n"
        "export const appRouter = mergeRouters(\n"
        "  extraRouter,\n"
        "  router({\n"
        "    ...sharedRouter,\n"
        "    billingRouter,\n"
        "    health: publicProcedure.query(() => 'ok'),\n"
        "  })\n"
        ");\n"
    )
    trpc_pairs = _extract_trpc_file_procedures_ast(trpc_src, ".ts")
    trpc_dotted = {dotted for _leaf, dotted in trpc_pairs}
    assert "get-user" in trpc_dotted
    assert "billingRouter.charge" in trpc_dotted
    assert "ping" in trpc_dotted
    assert "health" in trpc_dotted

    # Python AST path: register_method with bare function name and dotted attribute reference
    rpc_py_src = (
        "def handle_ping():\n"
        "    return 'pong'\n"
        "server.register_method(handle_ping)\n"
        "server.register_method(handlers.handle_pong)\n"
    )
    rpc_methods = set(extract_json_rpc_methods_from_text(".py", rpc_py_src))
    assert {"handle_ping", "handle_pong"} <= rpc_methods

    # Tree-sitter syntax-error fallback path: register_method with bare identifier and attribute reference
    rpc_broken_src = "def broken_syntax(:\n    pass\nserver.register_method(fallback_ping)\nserver.register_method(mod.fallback_pong)\n"
    fallback_methods = set(extract_json_rpc_methods_from_text(".py", rpc_broken_src))
    assert {"fallback_ping", "fallback_pong"} <= fallback_methods


def test_backticked_root_route_not_skipped_as_multi_verb(tmp_path: Path) -> None:
    """Backticked root routes like `GET /` must not be misclassified as multi-verb separators."""
    assert not is_multi_verb_backtick_match("`GET /`", "/")
    assert not is_multi_verb_backtick_match("`POST /`", "/")
    assert not is_multi_verb_backtick_match("`DELETE /`", "/")
    assert not is_multi_verb_backtick_match("`GET / (v1)`", "/")
    assert is_multi_verb_backtick_match("`GET / POST`", "/")
    assert is_multi_verb_backtick_match("`GET / POST / PUT`", "/")
    assert is_multi_verb_backtick_match("`GET / TRACE`", "/")

    validator = ContractParityValidator()
    assert validator._extract_documented_rest_http_routes("== Protocol\n* `GET /`\n") == {("GET", "/"): None}
    assert validator._extract_documented_rest_http_routes(
        "== Protocol\n|===\n| Endpoint | Notes\n| Root probe (`GET /`) | Health\n|===\n"
    ) == {("GET", "/"): None}
    assert validator._extract_documented_rest_http_routes("== Protocol\n* Supports `GET / POST` methods.\n") == {}

    # OpenAPI parity must also accept backticked root route `GET /` without false drift
    oa_file = tmp_path / "root_openapi.yaml"
    oa_file.write_text(
        "openapi: '3.0.3'\npaths:\n  '/':\n    get:\n      responses:\n        '200':\n          description: ok\n",
        encoding="utf-8",
    )
    rep = ValidationReport()
    validator._verify_rest_openapi_contract(
        _make_contract_doc(
            tmp_path,
            "CTR-ROOT-OA",
            "openapi",
            "= Root API\n\n== Endpoints\n* `GET /` returns service status.\n",
            spec_file="root_openapi.yaml",
        ),
        oa_file,
        rep,
    )
    assert rep.broken_references == []

    # And a phantom backticked `DELETE /` must be extracted and caught (not silently skipped)
    rep_bad = ValidationReport()
    validator._verify_rest_openapi_contract(
        _make_contract_doc(
            tmp_path,
            "CTR-ROOT-OA-BAD",
            "openapi",
            "= Root API\n\n== Endpoints\n* `GET /`\n* `DELETE /`\n",
            spec_file="root_openapi.yaml",
        ),
        oa_file,
        rep_bad,
    )
    assert any("'DELETE /'" in msg for msg in rep_bad.broken_references)
