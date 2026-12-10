"""Regression tests for Track D (v42) Spec Validation & Contract Parity bugs (1-17)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from eidos.core.spec.cli_contract_parity import verify_cli_contract_commands
from eidos.core.spec.contract_parity import ContractParityValidator
from eidos.core.spec.mermaid_validator import _is_quickjs_available, validate_mermaid_diagram
from eidos.core.spec.models import SpecDocument, ValidationReport, infer_entity_type_from_path
from eidos.core.spec.schema_contract_parity import (
    _parse_asciidoc_cols_count,
    check_forward_and_reverse_symbols,
    iter_asciidoc_section_rows,
    iter_section_lines_with_auth_column,
    strip_c_comments,
    verify_sql_ddl_contract,
    verify_wsdl_contract,
)
from eidos.core.spec.source_contract_parity import (
    _extract_brace_body,
    _extract_decorator_explicit_name,
    _extract_trpc_procedures_from_chunk,
    _skip_rust_raw_string,
    _strip_brace_blocks,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
    _safe_glob,
    resolve_all_source_paths,
)
from eidos.core.spec.validator import SpecValidator


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    spec_file: str,
    body: str,
) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.adoc",
        doc_id=doc_id,
        doc_type="tech/contract",
        frontmatter={
            "type": "tech/contract",
            "id": doc_id,
            "title": doc_id,
            "status": "active",
            "protocol": protocol,
            "specification_file": spec_file,
        },
        body=body,
    )


def test_bug_01_mermaid_quickjs_url_polyfill() -> None:
    """Bug 1: QuickJS Mermaid validator accepts valid click/link HTTP(S) URLs and still rejects invalid syntax."""
    assert _is_quickjs_available(), "quickjs-ng must be installed in test environment"

    flowchart = 'flowchart LR\n  A[Start] --> B[End]\n  click A "https://example.com/docs?ref=1#top"\n'
    class_diag = 'classDiagram\n  class Shape\n  link Shape "https://example.com" "Tip"\n'
    gantt_diag = (
        "gantt\n"
        "  title Release Plan\n"
        "  section Build\n"
        "  Task A :a1, 2026-01-01, 3d\n"
        '  click a1 href "https://example.com/tasks/a1"\n'
    )
    rel_click = 'flowchart TD\n  A --> B\n  click A "/docs/overview"\n'

    assert validate_mermaid_diagram(flowchart) == (True, "")
    assert validate_mermaid_diagram(class_diag) == (True, "")
    assert validate_mermaid_diagram(gantt_diag) == (True, "")
    assert validate_mermaid_diagram(rel_click) == (True, "")

    ok_bad, err_bad = validate_mermaid_diagram("flowchart LR\n  A --> --> B\n")
    assert not ok_bad and err_bad

    # Verify the URL polyfill directly inside QuickJS (parsing, relative base, invalid URL TypeError)
    import quickjs

    from eidos.core.spec.mermaid_validator import _QUICKJS_DOM_SHIM

    ctx = quickjs.Context()
    ctx.eval(_QUICKJS_DOM_SHIM)
    assert ctx.eval('new URL("https://example.com:8443/a/b/../c?k=v#h").href') == "https://example.com:8443/a/c?k=v#h"
    assert ctx.eval('new URL("https://example.com:443/x").origin') == "https://example.com"
    assert ctx.eval('new URL("sub/page.html", "https://example.com/docs/index.html").href') == (
        "https://example.com/docs/sub/page.html"
    )
    assert ctx.eval('new URL("http://example.com/p").toString()') == "http://example.com/p"
    assert (
        ctx.eval(
            '(() => { try { new URL("not a valid url"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert (
        ctx.eval(
            '(() => { try { new URL("https://"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )


def test_bug_02_source_path_traversal_and_symlink_containment(tmp_path: Path) -> None:
    """Bug 2: resolve_all_source_paths and _safe_glob reject absolute paths, '..' traversals, external symlinks, and symlink loops."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    eidos_dir.mkdir(parents=True)
    ok_file = _write(repo / "src" / "ok.py", "def run(): pass\n")
    outside_file = _write(tmp_path / "outside_secret.py", "SECRET = 1\n")

    # External symlink inside repo
    ext_link = repo / "src" / "leak.py"
    ext_link.symlink_to(outside_file)

    # Valid internal symlink inside repo
    in_link = repo / "src" / "alias.py"
    in_link.symlink_to(ok_file)

    # Symlink loop inside repo (MEM-GUARD-PYTHON-3-11-3-12-PATH-RESOLVE-F969)
    loop_a = repo / "src" / "loop_a.py"
    loop_b = repo / "src" / "loop_b.py"
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)

    # Absolute paths and traversal attempts must return []
    assert resolve_all_source_paths(repo, eidos_dir, "/etc/hosts") == []
    assert resolve_all_source_paths(repo, eidos_dir, str(outside_file)) == []
    assert resolve_all_source_paths(repo, eidos_dir, "../outside_secret.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../../etc/hosts") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../../etc/hos*") == []
    assert resolve_all_source_paths(repo, eidos_dir, "../outside_*.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "src/../outside_secret.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, r"C:\Windows\win.ini") == []
    assert resolve_all_source_paths(repo, eidos_dir, r"\\server\share\file.py") == []
    assert _safe_glob(repo, "../outside_*.py") == []
    assert _safe_glob(repo, "../../etc/hos*") == []
    assert _safe_glob(repo, "/etc/hos*") == []

    # External symlink and symlink loops must be rejected without crashing
    assert resolve_all_source_paths(repo, eidos_dir, "src/leak.py") == []
    assert resolve_all_source_paths(repo, eidos_dir, "src/loop_a.py") == []
    glob_matches = resolve_all_source_paths(repo, eidos_dir, "src/*.py")
    assert ok_file in glob_matches
    assert in_link in glob_matches
    assert ext_link not in glob_matches
    assert loop_a not in glob_matches

    # Brace glob mixing unsafe and safe items returns only the safe in-repo match
    mixed = resolve_all_source_paths(repo, eidos_dir, "{/etc/hosts,../outside_secret.py,src/ok.py}")
    assert mixed == [ok_file]


def test_bug_03_multiline_asciidoc_tables_across_protocols(tmp_path: Path) -> None:
    """Bug 3: Canonical multi-line AsciiDoc tables work across shared parity, OpenAPI, REST HTTP, JSON-RPC, WSDL, SQL, and WebSocket."""
    # 1. Low-level iter_asciidoc_section_rows edge cases: [cols=...], escaped \|, a| code blocks, multi-line header, headerless
    complex_tbl = (
        '[cols="1,2,1", options="header"]\n'
        "|===\n"
        "| Method | Path | Auth\n\n"
        "| `GET`\n"
        "| `/items`\n"
        "| Required\n\n"
        "| `POST`\n"
        "| `/items`\n"
        "a|\n"
        "[source,json]\n"
        "----\n"
        "| not_a_cell |\n"
        "----\n"
        "Admin \\| Owner\n"
        "|===\n"
    )
    rows = [(cells, in_d, is_first) for _, cells, in_d, is_first in iter_asciidoc_section_rows(complex_tbl) if cells]
    assert rows == [
        (["Method", "Path", "Auth"], True, True),
        (["GET", "/items", "Required"], True, False),
        (["POST", "/items", "Admin | Owner"], True, False),
    ]

    # Single-line row with inline escaped `\|` must stay 3 cells without splitting on `\|`
    escaped_single = "|===\n| Method | Path | Notes\n| `GET` | `/items` | Accepts a \\| b values |\n|===\n"
    esc_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(escaped_single) if cells]
    assert esc_rows == [["Method", "Path", "Notes"], ["GET", "/items", "Accepts a | b values"]]

    # Multi-line header row + blank line + multi-line data rows without [cols]
    ml_hdr_tbl = (
        "|===\n| Operation\n| Description\n\n| `CreateOrder`\n| Creates order\n\n| `GhostOp`\n| Removed\n|===\n"
    )
    hdr_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(ml_hdr_tbl) if cells]
    assert hdr_rows == [
        ["Operation", "Description"],
        ["CreateOrder", "Creates order"],
        ["GhostOp", "Removed"],
    ]

    # 2. check_forward_and_reverse_symbols (used by WSDL, Avro, SQL, JSON Schema, code_interface, tRPC, WS, MCP, CLI)
    wsdl = _write(
        tmp_path / "svc.wsdl",
        '<definitions xmlns="http://schemas.xmlsoap.org/wsdl/">'
        '<portType name="OrderPort"><operation name="CreateOrder"/></portType>'
        '<service name="OrderService"/>'
        "</definitions>\n",
    )
    wsdl_doc = _make_contract_doc(
        tmp_path,
        "CTR-WSDL-ML",
        "wsdl",
        "svc.wsdl",
        "= Order WSDL\n\n== Operations\n"
        '[cols="1,2"]\n'
        "|===\n"
        "| Operation | Notes\n\n"
        "| `OrderService`\n"
        "| Root SOAP service\n\n"
        "| `CreateOrder`\n"
        "| Creates an order\n\n"
        "| `PhantomSoapOp`\n"
        "| Stale entry\n"
        "|===\n",
    )
    wsdl_rep = ValidationReport()
    verify_wsdl_contract(wsdl_doc, wsdl, wsdl_rep)
    assert any("PhantomSoapOp" in e for e in wsdl_rep.broken_references)
    assert not any("CreateOrder" in e for e in wsdl_rep.broken_references)

    # SQL DDL with multi-line table (no blank lines between multi-line rows, inferred from header cols)
    sql = _write(tmp_path / "schema.sql", "CREATE TABLE orders (id INT);\n")
    sql_doc = _make_contract_doc(
        tmp_path,
        "CTR-SQL-ML",
        "sql_ddl",
        "schema.sql",
        "= DB Schema\n\n== Tables\n"
        "|===\n"
        "| Table | Purpose\n\n"
        "| `orders`\n"
        "| Stores orders\n"
        "| `ghost_table`\n"
        "| Removed table\n"
        "|===\n",
    )
    sql_rep = ValidationReport()
    verify_sql_ddl_contract(sql_doc, sql, sql_rep)
    assert any("ghost_table" in e for e in sql_rep.broken_references)
    assert not any("'orders'" in e for e in sql_rep.broken_references)

    # 3. OpenAPI multi-line table catches phantom route
    openapi = _write(
        tmp_path / "openapi.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      summary: List\n",
    )
    oas_doc = _make_contract_doc(
        tmp_path,
        "CTR-OAS-ML",
        "openapi",
        "openapi.yaml",
        "= API\n\n== Endpoints\n"
        '[cols="1,2,2"]\n'
        "|===\n"
        "| Method | Path | Summary\n\n"
        "| `GET`\n"
        "| `/users`\n"
        "| List users\n\n"
        "| `DELETE`\n"
        "| `/phantom`\n"
        "| Removed\n"
        "|===\n",
    )
    oas_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_doc, openapi, oas_rep)
    assert any("/phantom" in e for e in oas_rep.broken_references)
    assert not any("/users" in e for e in oas_rep.broken_references)

    # 4. REST HTTP multi-line table preserves auth column
    routes = ContractParityValidator()._extract_documented_rest_http_routes(
        "== Endpoints\n"
        '[cols="1,2,1"]\n'
        "|===\n"
        "| Method | Path | Auth\n\n"
        "| `GET`\n"
        "| `/orders`\n"
        '| `[Authorize(Roles = "Admin")]`\n\n'
        "| `GET`\n"
        "| `/health`\n"
        "| Public\n"
        "|===\n"
    )
    assert routes[("GET", "/orders")] == ("authorize", (), ("Admin",))
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())

    # 5. JSON-RPC multi-line table catches phantom method
    rpc_manifest = _write(tmp_path / "openrpc.json", '{"methods": [{"name": "ledger.balance"}]}\n')
    rpc_doc = _make_contract_doc(
        tmp_path,
        "CTR-RPC-ML",
        "json_rpc_stdio",
        "openrpc.json",
        "= RPC\n\n== Methods\n"
        "|===\n"
        "| Method | Description\n\n"
        "| `ledger.balance`\n"
        "| Returns balance\n\n"
        "| `ledger.ghost`\n"
        "| Stale RPC\n"
        "|===\n",
    )
    rpc_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(rpc_doc, rpc_manifest, rpc_rep)
    assert any("ledger.ghost" in e for e in rpc_rep.broken_references)
    assert not any("ledger.balance" in e for e in rpc_rep.broken_references)

    # 6. Check direct check_forward_and_reverse_symbols with clean multi-line table produces zero drift
    clean_rep = ValidationReport()
    check_forward_and_reverse_symbols(
        wsdl_doc,
        "svc.wsdl",
        "|===\n| Operation | Notes\n\n| `CreateOrder`\n| Ok\n|===\n",
        ["CreateOrder"],
        entity_label="WSDL symbol",
        table_header_re=r"\boperation\b",
        backtick_prefixes=("operation",),
        report=clean_rep,
    )
    assert clean_rep.broken_references == []


def test_bug_04_headerless_table_row1_and_auth_column_not_poisoned() -> None:
    """Bug 4: Headerless tables keep row 1 and never assign auth_col_idx from row 1 description containing auth/security/access."""
    headerless_body = (
        "|===\n| `GET` | `/api/auth/login` | User auth login |\n| `POST` | `/api/keys` | Public key rotation |\n|===\n"
    )
    rows = list(
        iter_section_lines_with_auth_column(
            headerless_body,
            lambda cells, _line: any(c.startswith("/") for c in cells),
        )
    )
    assert len(rows) == 2
    assert rows[0][1] == ["GET", "/api/auth/login", "User auth login"]
    assert rows[0][2] == ""  # auth_col_idx was NOT assigned from "User auth login"
    assert rows[1][1] == ["POST", "/api/keys", "Public key rotation"]
    assert rows[1][2] == ""  # row 2 description "Public key rotation" does NOT become auth_cell="Public..."

    routes = ContractParityValidator()._extract_documented_rest_http_routes(headerless_body)
    assert ("GET", "/api/auth/login") in routes
    assert ("POST", "/api/keys") in routes
    assert routes[("GET", "/api/auth/login")] is None
    assert routes[("POST", "/api/keys")] is None

    # Multi-line headerless table with "security" / "authorization" in row 1 description
    ml_headerless = (
        "|===\n"
        "| `GET`\n"
        "| `/api/auth/login`\n"
        "| User authorization and security flow\n\n"
        "| `POST`\n"
        "| `/api/tokens`\n"
        "| Public token exchange\n"
        "|===\n"
    )
    ml_routes = ContractParityValidator()._extract_documented_rest_http_routes(ml_headerless)
    assert ("GET", "/api/auth/login") in ml_routes and ml_routes[("GET", "/api/auth/login")] is None
    assert ("POST", "/api/tokens") in ml_routes and ml_routes[("POST", "/api/tokens")] is None


def test_bug_05_json_rpc_stdio_strips_comments_from_handlers(tmp_path: Path) -> None:
    """Bug 5: _verify_json_rpc_stdio_contract strips comments from Python and JS/TS handlers before extraction."""
    py_handler = _write(
        tmp_path / "rpc_server.py",
        "# @rpc.tool()\n"
        "# def commented_out_tool():\n"
        "#     pass\n"
        '# if method == "ghost_py_rpc":\n'
        'URL = "https://example.com//rpc"\n'
        "def dispatch(method: str):\n"
        '    if method == "live_py_rpc":\n'
        "        return 1\n",
    )
    py_doc = _make_contract_doc(
        tmp_path,
        "CTR-RPC-PY",
        "json_rpc_stdio",
        "rpc_server.py",
        "= Py RPC\n\n* `method live_py_rpc`\n",
    )
    py_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(py_doc, py_handler, py_rep)
    assert py_rep.broken_references == []

    ts_handler = _write(
        tmp_path / "rpc_server.ts",
        '// server.registerTool("commented_ts_tool", () => {});\n'
        '/* case "block_commented_rpc": return; */\n'
        'const url = "https://example.com//keep";\n'
        'server.registerMethod("live_ts_rpc", () => ({}));\n',
    )
    ts_doc = _make_contract_doc(
        tmp_path,
        "CTR-RPC-TS",
        "json_rpc_stdio",
        "rpc_server.ts",
        "= TS RPC\n\n* `method live_ts_rpc`\n",
    )
    ts_rep = ValidationReport()
    ContractParityValidator()._verify_json_rpc_stdio_contract(ts_doc, ts_handler, ts_rep)
    assert ts_rep.broken_references == []


def test_bug_06_graphql_inline_descriptions_multifield_and_reverse_hygiene(tmp_path: Path) -> None:
    """Bug 6: GraphQL parity extracts inline-described & same-line root fields and avoids client-query & non-root field false positives."""
    sdl = _write(
        tmp_path / "api.graphql",
        "type Query {\n"
        '  "Fetch user by ID" user(id: ID!): User\n'
        '  """Service diagnostics""" health: String! version: String!\n'
        "}\n"
        "type Mutation {\n"
        '  "Create order" createOrder(input: OrderInput!): Order\n'
        "}\n"
        "type User {\n"
        "  id: ID!\n"
        "  posts(limit: Int): [Post!]!\n"
        "}\n"
        "interface Node {\n"
        "  nodeKey(prefix: String): ID!\n"
        "}\n"
        "input OrderInput {\n"
        "  sku: String!\n"
        "}\n",
    )

    # Clean doc with client document query examples, non-root field signatures, contrast cues, fenced block, and Out of Scope H2
    clean_doc = _make_contract_doc(
        tmp_path,
        "CTR-GQL-OK",
        "graphql",
        "api.graphql",
        "= GraphQL API\n\n"
        "== Operations\n"
        "* `user`, `health`, `version`, `createOrder`\n"
        "* Example client query: `query GetUser($id: ID!) { user(id: $id) { id } }`\n"
        "* Example header only: `query ListAll($limit: Int)` and `query QuickPing { health }`\n"
        "* Nested field on User: `posts(limit: Int): [Post!]!` and interface field `nodeKey(prefix: String): ID!`\n"
        "* Unlike `query legacyOp`, this contract only exposes v2 operations.\n\n"
        "[source,graphql]\n"
        "----\n"
        "`query FencedGhostOp`\n"
        "----\n\n"
        "== Out of Scope\n"
        "* `query billingAdminOp`\n",
    )
    clean_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(clean_doc, sdl, clean_rep)
    assert clean_rep.broken_references == []

    # Missing inline-described and same-line root operations + real phantom root op & phantom field must be caught
    drift_doc = _make_contract_doc(
        tmp_path,
        "CTR-GQL-DRIFT",
        "graphql",
        "api.graphql",
        "= GraphQL API\n\n== Operations\n* `health`\n* `query ghostRootOp`\n* `phantomField(id: ID!): String`\n",
    )
    drift_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(drift_doc, sdl, drift_rep)
    joined = "\n".join(drift_rep.broken_references)
    assert "'user'" in joined
    assert "'version'" in joined
    assert "'createOrder'" in joined
    assert "'ghostRootOp'" in joined
    assert "'phantomField'" in joined


def test_bug_07_ts_and_ruby_polyglot_base_classes(tmp_path: Path) -> None:
    """Bug 7: PublicSurfaceValidator extracts TS abstract/extends+implements and Ruby '< Super' base classes."""
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 5

    ts_src = (
        "export class BaseController { handle(): void {} }\n"
        "export interface Disposable { dispose(): void; }\n"
        "export abstract class UserCtrl extends BaseController implements Disposable {\n"
        "  abstract run(): void;\n"
        "}\n"
    )
    ts_bases = PublicSurfaceValidator._extract_polyglot_base_classes(ts_src, ".ts")
    assert ts_bases.get("UserCtrl") == {"BaseController", "Disposable"}

    rb_src = "class BaseCtrl\n  def render\n  end\nend\n\nclass UserCtrl < BaseCtrl\n  def show\n  end\nend\n"
    rb_bases = PublicSurfaceValidator._extract_polyglot_base_classes(rb_src, ".rb")
    assert rb_bases.get("UserCtrl") == {"BaseCtrl"}

    # End-to-end PublicSurfaceValidator check with Ruby inherited method
    PublicSurfaceValidator._PUBLIC_SURFACE_SYMBOL_CACHE.clear()
    repo = tmp_path / "rb_repo"
    ed = repo / "eidos"
    _write(repo / "src" / "ctrl.rb", rb_src)
    cmp_doc = SpecDocument(
        file_path=ed / "architecture" / "components" / "cmp-rb.adoc",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-RB",
            "title": "Ruby Controller",
            "container": "CNT-WEB",
            "status": "active",
            "source_path": "src/ctrl.rb",
        },
        body="= Ruby Controller\n\n== Public Surface\n* `UserCtrl.show`\n* `UserCtrl.render`\n",
        doc_type="tech/component",
        doc_id="CMP-RB",
    )
    rep = ValidationReport(documents=[cmp_doc])
    PublicSurfaceValidator()._verify_entity_public_surface(cmp_doc, repo, ed, rep)
    assert rep.broken_references == []


def test_bug_08_strip_c_comments_go_raw_text_blocks_and_rust_br_cr(tmp_path: Path) -> None:
    """Bug 8: strip_c_comments handles Go raw backticks ending in '\\', Java/Kotlin/C# triple-quoted text blocks, and Rust br#/cr#."""
    # Go raw backtick ending in backslash
    go_src = "const dir = `C:\\foo\\` // real comment\nconst url = `https://a//b`\n"
    go_clean = strip_c_comments(go_src, is_go=True)
    assert "real comment" not in go_clean
    assert "https://a//b" in go_clean
    assert r"`C:\foo\`" in go_clean

    # End-to-end Go code_interface with raw backtick ending in `\` before interface
    go_file = _write(
        tmp_path / "store.go",
        "package store\n"
        "const rootPath = `C:\\data\\`\n"
        "// type FakeIface interface { Fake() }\n"
        "type Store interface {\n"
        "    Load(id string) error\n"
        "}\n",
    )
    go_doc = _make_contract_doc(
        tmp_path,
        "CTR-GO",
        "code_interface",
        "store.go",
        "= Go Store\n\n* `interface Store`\n* `method Load`\n",
    )
    go_rep = ValidationReport()
    verify_code_interface_contract(go_doc, go_file, go_rep)
    assert go_rep.broken_references == []

    # Java/Kotlin/C# triple-quoted text blocks
    java_src = (
        'String q = """\n'
        '  "url": "https://api.example.com//v1"\n'
        '  escaped \\"\\"\\" and \\""" /* keep */\n'
        '  """; // strip this\n'
        "int ok = 1;\n"
    )
    java_clean = strip_c_comments(java_src)
    assert "https://api.example.com//v1" in java_clean
    assert "/* keep */" in java_clean
    assert "strip this" not in java_clean
    assert "int ok = 1;" in java_clean

    # Rust br# and cr# raw strings
    rust_src = (
        'let a = br#"https://bytes.example.com//keep /* keep */"#; // strip a\n'
        'let b = cr##"https://cstr.example.com//keep "# still keep"##; // strip b\n'
        'let c = br"plain//keep"; // strip c\n'
    )
    rust_clean = strip_c_comments(rust_src, is_rust=True)
    assert "bytes.example.com//keep /* keep */" in rust_clean
    assert 'cstr.example.com//keep "# still keep' in rust_clean
    assert "plain//keep" in rust_clean
    assert "strip a" not in rust_clean and "strip b" not in rust_clean and "strip c" not in rust_clean

    assert _skip_rust_raw_string('br#"abc } def"# rest', 0) == len('br#"abc } def"#')
    assert _skip_rust_raw_string('cr#"abc } def"# rest', 0) == len('cr#"abc } def"#')
    assert _extract_brace_body('{ let x = br#"}"#; let y = cr#"}"#; } tail', 0, is_rust=True) == (
        ' let x = br#"}"#; let y = cr#"}"#; '
    )


def test_bug_09_rust_clap_cli_custom_long_parens_and_intervening_attrs(tmp_path: Path) -> None:
    """Bug 9: Rust Clap CLI parity handles #[arg(long = '...')], ')' in help strings, and attributes before Subcommand enum."""
    clap_rs = _write(
        tmp_path / "cli.rs",
        "use clap::{Parser, Subcommand};\n\n"
        "#[derive(Parser)]\n"
        "pub struct Cli {\n"
        '    #[arg(long = "output-format", help = "Format (json or yaml)")]\n'
        "    pub fmt: String,\n"
        "    #[arg(short = 'v', help = \"Verbose output (debug mode)\", long)]\n"
        "    #[allow(dead_code)]\n"
        "    pub verbose_logs: bool,\n"
        '    #[arg(help = "A very long positional input (required)")]\n'
        "    pub positional_target: String,\n"
        "}\n\n"
        "#[derive(Debug, Subcommand)]\n"
        '#[command(rename_all = "kebab-case")]\n'
        "#[allow(clippy::large_enum_variant)]\n"
        "pub(crate) enum Commands {\n"
        "    DeployRelease,\n"
        "    CheckStatus,\n"
        "}\n",
    )

    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLAP-OK",
        "cli_args",
        "cli.rs",
        "= Rust CLI\n\n"
        "== Commands\n"
        "* `command deploy-release`\n"
        "* `command check-status`\n"
        "* Flags: `--output-format`, `--verbose-logs`\n",
    )
    ok_rep = ValidationReport()
    verify_polyglot_cli_contract(ok_doc, clap_rs, ok_rep)
    assert ok_rep.broken_references == []

    # Verify --fmt (the field name) is NOT accepted when long = "output-format" was specified, and --positional-target wasn't extracted
    bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLAP-BAD",
        "cli_args",
        "cli.rs",
        "= Rust CLI\n\n== Commands\n* `command deploy-release`\n* Flags: `--fmt`\n",
    )
    bad_rep = ValidationReport()
    verify_polyglot_cli_contract(bad_doc, clap_rs, bad_rep)
    joined = "\n".join(bad_rep.broken_references)
    assert "check-status" in joined
    assert "--output-format" in joined
    assert "--verbose-logs" in joined
    assert "--fmt" in joined
    assert "--positional-target" not in joined


def test_bug_10_signalr_sealed_primary_ctor_and_additive_authorize(tmp_path: Path) -> None:
    """Bug 10: SignalR supports public sealed class, C# 12 primary constructors, and additive class+method [Authorize]."""
    hub_cs = _write(
        tmp_path / "AdminHub.cs",
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n\n"
        '[Authorize(Policy = "AuthenticatedUser")]\n'
        "public sealed class AdminHub(ILogger<AdminHub> logger) : Hub<IAdminClient>\n"
        "{\n"
        '    [Authorize(Roles = "Admin")]\n'
        "    public Task BroadcastAlert(string msg) => Task.CompletedTask;\n\n"
        "    [AllowAnonymous]\n"
        "    public Task Ping() => Task.CompletedTask;\n"
        "}\n",
    )

    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-SIG-OK",
        "websocket",
        "AdminHub.cs",
        "= Admin Hub\n\n== Hub Methods\n"
        "|===\n"
        "| Method | Auth\n"
        '| `BroadcastAlert` | `[Authorize(Policy = "AuthenticatedUser", Roles = "Admin")]`\n'
        "| `Ping` | `[AllowAnonymous]`\n"
        "|===\n",
    )
    ok_rep = ValidationReport()
    verify_websocket_contract(
        ok_doc, hub_cs, ok_rep, parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation
    )
    assert ok_rep.broken_references == []

    bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-SIG-BAD",
        "websocket",
        "AdminHub.cs",
        "= Admin Hub\n\n== Hub Methods\n"
        "|===\n"
        "| Method | Auth\n"
        '| `BroadcastAlert` | `[Authorize(Policy = "WrongPolicy", Roles = "Admin")]`\n'
        "| `Ping` | `[Authorize]`\n"
        "|===\n",
    )
    bad_rep = ValidationReport()
    verify_websocket_contract(
        bad_doc, hub_cs, bad_rep, parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation
    )
    joined = "\n".join(bad_rep.broken_references)
    assert "WrongPolicy" in joined
    assert "Ping" in joined and "[AllowAnonymous]" in joined


def test_bug_11_trpc_v11_nested_plain_object_routers(tmp_path: Path) -> None:
    """Bug 11: tRPC v11 plain-object nested routers extract nested procedures recursively (accepting leaf or dotted docs)."""
    router_ts = _write(
        tmp_path / "appRouter.ts",
        "export const appRouter = router({\n"
        '  health: publicProcedure.query(() => "ok"),\n'
        "  user: {\n"
        "    getById: publicProcedure\n"
        "      .input(z.object({ id: z.string() }))\n"
        "      .query(({ input }) => input),\n"
        "    update: protectedProcedure.mutation(() => true),\n"
        "    profile: {\n"
        '      getAvatar: publicProcedure.query(() => "url"),\n'
        "    },\n"
        "  },\n"
        "});\n",
    )
    raw_body = _extract_brace_body(
        router_ts.read_text(encoding="utf-8"), router_ts.read_text(encoding="utf-8").find("{")
    )
    assert _extract_trpc_procedures_from_chunk(raw_body) == ["health", "getById", "update", "getAvatar"]

    # Leaf names documented -> clean
    leaf_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-LEAF",
        "trpc",
        "appRouter.ts",
        "= App tRPC\n\n* `query health`\n* `query getById`\n* `mutation update`\n* `query getAvatar`\n",
    )
    leaf_rep = ValidationReport()
    verify_trpc_contract(leaf_doc, router_ts, leaf_rep)
    assert leaf_rep.broken_references == []

    # Dotted paths documented -> also clean
    dotted_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-DOTTED",
        "trpc",
        "appRouter.ts",
        "= App tRPC\n\n"
        "|===\n| Procedure | Kind\n"
        "| `health` | query\n"
        "| `user.getById` | query\n"
        "| `user.update` | mutation\n"
        "| `user.profile.getAvatar` | query\n"
        "|===\n",
    )
    dotted_rep = ValidationReport()
    verify_trpc_contract(dotted_doc, router_ts, dotted_rep)
    assert dotted_rep.broken_references == []

    # Missing nested procedure + phantom -> caught
    drift_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-DRIFT",
        "trpc",
        "appRouter.ts",
        "= App tRPC\n\n* `query health`\n* `query user.nonExistent`\n",
    )
    drift_rep = ValidationReport()
    verify_trpc_contract(drift_doc, router_ts, drift_rep)
    joined = "\n".join(drift_rep.broken_references)
    assert "getById" in joined and "update" in joined and "getAvatar" in joined and "user.nonExistent" in joined


def test_bug_12_code_interface_cs_verbatim_strings_and_ts_nested_generics(tmp_path: Path) -> None:
    """Bug 12: verify_code_interface_contract handles C# verbatim strings in default bodies and TS nested generic methods."""
    cs_iface = _write(
        tmp_path / "IFileStore.cs",
        "public interface IFileStore\n"
        "{\n"
        "    string Read(string path);\n"
        "    string DefaultRoot()\n"
        "    {\n"
        '        var dir = @"C:\\data\\";\n'
        '        var q = @"say ""{"" hi";\n'
        "        return Path.Combine(dir, q);\n"
        "    }\n"
        "    void Write(string path, string data);\n"
        "}\n",
    )
    cs_doc = _make_contract_doc(
        tmp_path,
        "CTR-CS-OK",
        "code_interface",
        "IFileStore.cs",
        "= File Store\n\n* `interface IFileStore`\n* `method Read`\n* `method DefaultRoot`\n* `method Write`\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_doc, cs_iface, cs_rep)
    assert cs_rep.broken_references == []

    # Verify Write is genuinely required (not silently dropped!)
    cs_miss_doc = _make_contract_doc(
        tmp_path,
        "CTR-CS-MISS",
        "code_interface",
        "IFileStore.cs",
        "= File Store\n\n* `interface IFileStore`\n* `method Read`\n* `method DefaultRoot`\n",
    )
    cs_miss_rep = ValidationReport()
    verify_code_interface_contract(cs_miss_doc, cs_iface, cs_miss_rep)
    assert any("Write" in e for e in cs_miss_rep.broken_references)

    ts_iface = _write(
        tmp_path / "CacheStore.ts",
        "export interface CacheStore {\n"
        "  get<T extends Record<string, unknown>>(key: string): Promise<T | null>;\n"
        "  transform<T extends (x: Map<string, number>) => Array<string>>(fn: T): void;\n"
        "}\n",
    )
    ts_miss_doc = _make_contract_doc(
        tmp_path,
        "CTR-TS-MISS",
        "code_interface",
        "CacheStore.ts",
        "= Cache Store\n\n* `interface CacheStore`\n",
    )
    ts_miss_rep = ValidationReport()
    verify_code_interface_contract(ts_miss_doc, ts_iface, ts_miss_rep)
    joined_ts = "\n".join(ts_miss_rep.broken_references)
    assert "'get'" in joined_ts and "'transform'" in joined_ts

    ts_ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-TS-OK",
        "code_interface",
        "CacheStore.ts",
        "= Cache Store\n\n* `interface CacheStore`\n* `method get`\n* `method transform`\n",
    )
    ts_ok_rep = ValidationReport()
    verify_code_interface_contract(ts_ok_doc, ts_iface, ts_ok_rep)
    assert ts_ok_rep.broken_references == []


def test_bug_13_python_cli_options_placeholder_and_posonly_args(tmp_path: Path) -> None:
    """Bug 13: Python CLI parity ignores [OPTIONS]/[FLAGS]/[OPTS] placeholders and handles positional-only '/' arguments."""
    cli_py = _write(
        tmp_path / "app.py",
        "import typer\n\n"
        "app = typer.Typer()\n\n"
        "@app.command()\n"
        "def status(verbose: bool = False) -> None:\n"
        "    pass\n\n"
        "@app.command()\n"
        'def deploy(env: str, region: str = typer.Argument("us-east-1"), /, force: bool = False) -> None:\n'
        "    pass\n",
    )

    ok_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-OK",
        "cli_args",
        "app.py",
        "= My CLI\n\n"
        "=== `mycli status [OPTIONS]`\n"
        "Check status.\n\n"
        "=== `mycli deploy [FLAGS] <ENV> [REGION]`\n"
        "Deploy release.\n",
    )
    ok_rep = ValidationReport()
    verify_cli_contract_commands(ok_doc, cli_py, ok_rep)
    assert ok_rep.broken_references == []

    # Missing required positional-only <ENV> must still fail parity
    bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-BAD",
        "cli_args",
        "app.py",
        "= My CLI\n\n=== `mycli status [OPTS]`\nCheck status.\n\n=== `mycli deploy [OPTIONS]`\nDeploy release.\n",
    )
    bad_rep = ValidationReport()
    verify_cli_contract_commands(bad_doc, cli_py, bad_rep)
    assert any("deploy" in e and "positional" in e for e in bad_rep.broken_references)
    assert not any("status" in e for e in bad_rep.broken_references)


def test_bug_14_test_symbol_exists_dotted_class_method_parity(tmp_path: Path) -> None:
    """Bug 14: SpecValidator._test_symbol_exists supports non-PHP dotted Class.Method and nested Outer.Inner.method bindings."""
    cs_test = _write(
        tmp_path / "AuthTests.cs",
        "namespace Acme.Tests;\npublic class AuthTests {\n    [Fact]\n    public void VerifyToken() {}\n}\n",
    )
    java_test = _write(
        tmp_path / "OrderTests.java",
        "public class OrderTests {\n"
        "    @Nested\n"
        "    class RefundTests {\n"
        "        @Test\n"
        "        void shouldRefund() {}\n"
        "    }\n"
        "}\n",
    )
    py_test = _write(
        tmp_path / "test_auth.py",
        "class TestAuth:\n    def test_verify(self):\n        assert True\n",
    )
    php_test = _write(
        tmp_path / "AuthTest.php",
        "<?php\nclass AuthTest {\n    public function testVerify() {}\n}\n",
    )

    assert SpecValidator._test_symbol_exists(cs_test, ["AuthTests.VerifyToken"]) is True
    assert SpecValidator._test_symbol_exists(cs_test, ["AuthTests", "VerifyToken"]) is True
    assert SpecValidator._test_symbol_exists(cs_test, ["WrongTests.VerifyToken"]) is False

    assert SpecValidator._test_symbol_exists(java_test, ["OrderTests.RefundTests.shouldRefund"]) is True
    assert SpecValidator._test_symbol_exists(java_test, ["OrderTests", "RefundTests.shouldRefund"]) is True
    assert SpecValidator._test_symbol_exists(java_test, ["WrongTests.RefundTests.shouldRefund"]) is False

    assert SpecValidator._test_symbol_exists(py_test, ["TestAuth.test_verify"]) is True
    assert SpecValidator._test_symbol_exists(py_test, ["WrongClass.test_verify"]) is False

    # PHP remains strict :: only
    assert SpecValidator._test_symbol_exists(php_test, ["AuthTest.testVerify"]) is False


def test_bug_15_decorator_explicit_name_ignores_nested_description_strings(tmp_path: Path) -> None:
    """Bug 15: _extract_decorator_explicit_name parses top-level kwargs and ignores name=/uri= inside description literals."""
    tok = r"[A-Za-z0-9_./:{}-]+"
    assert (
        _extract_decorator_explicit_name(
            "description='Search items where name=\"foo\" matches'", allow_uri=True, token_re=tok
        )
        is None
    )
    assert (
        _extract_decorator_explicit_name(
            'description="Lookup uri=\'bad://x\'", uri="eidos://good"', allow_uri=True, token_re=tok
        )
        == "eidos://good"
    )
    assert (
        _extract_decorator_explicit_name(
            'description=\'name="wrong"\', name="real_tool"', allow_uri=False, token_re=tok
        )
        == "real_tool"
    )
    assert (
        _extract_decorator_explicit_name('"pos_tool", description=\'name="wrong"\'', allow_uri=False, token_re=tok)
        == "pos_tool"
    )
    assert _extract_decorator_explicit_name('meta={"name": "nested"}', allow_uri=False, token_re=tok) is None

    mcp_py = _write(
        tmp_path / "server.py",
        "@mcp.tool(description='Search items where name=\"foo\" matches')\n"
        "def search_items(q: str) -> list[str]:\n"
        "    return []\n",
    )
    mcp_doc = _make_contract_doc(
        tmp_path,
        "CTR-MCP-DESC",
        "mcp",
        "server.py",
        "= MCP\n\n* `tool search_items`\n",
    )
    mcp_rep = ValidationReport()
    verify_mcp_contract(mcp_doc, mcp_py, mcp_rep)
    assert mcp_rep.broken_references == []


def test_bug_16_rest_http_table_backtick_routes_with_qualifiers_and_multiple_routes() -> None:
    """Bug 16: _extract_documented_rest_http_routes extracts backticked routes in table rows with qualifiers or multiple routes."""
    body = (
        "== Endpoints\n"
        "|===\n"
        "| Route | Description | Auth\n"
        '| `GET /users` (paginated) | Unlike `GET /legacy`, lists users | `[Authorize(Roles = "Reader")]`\n'
        "| `GET /items`, `POST /items` | Manage items | Required\n"
        "| `GET /health?full=true` | Health probe | Public\n"
        "|===\n"
    )
    routes = ContractParityValidator()._extract_documented_rest_http_routes(body)
    assert routes[("GET", "/users")] == ("authorize", (), ("Reader",))
    assert ("GET", "/legacy") not in routes
    assert routes[("GET", "/items")] == ("authorize", (), ())
    assert routes[("POST", "/items")] == ("authorize", (), ())
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())


def test_bug_17_infer_entity_type_from_path_subdir_precedence() -> None:
    """Bug 17: infer_entity_type_from_path anchors on top-level Eidos directory and first child subdir."""
    assert infer_entity_type_from_path("eidos/architecture/components/flows/worker.adoc") == (
        "CMP-",
        "tech/component",
        "CMP-WORKER",
    )
    assert infer_entity_type_from_path("eidos/architecture/components/systems/foo.adoc") == (
        "CMP-",
        "tech/component",
        "CMP-FOO",
    )
    assert infer_entity_type_from_path("eidos/design/clients/systems/client.adoc") == (
        "CLT-",
        "design/client",
        "CLT-SYSTEMS",
    )
    assert infer_entity_type_from_path("eidos/design/clients/systems/screens/home.adoc") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("eidos/design/systems/flows/system.adoc") == (
        "DS-",
        "design/system",
        "DS-FLOWS",
    )
    assert infer_entity_type_from_path("eidos/design/systems/flows/components/card.adoc") == (
        "UIC-",
        "design/ui-component",
        "UIC-CARD",
    )
    assert infer_entity_type_from_path("eidos/design/flows/systems/checkout.adoc") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )
    assert infer_entity_type_from_path("eidos/design/clients/screens/client.adoc") == (
        "CLT-",
        "design/client",
        "CLT-SCREENS",
    )
    assert infer_entity_type_from_path("eidos/architecture/containers/flows/api.adoc") == (
        "CNT-",
        "tech/container",
        "CNT-API",
    )
    assert infer_entity_type_from_path("eidos/architecture/contracts/clients/v1.adoc") == (
        "CTR-",
        "tech/contract",
        "CTR-V1",
    )
    assert infer_entity_type_from_path("/workspaces/myrepo/specs/architecture/components/memory/worker.adoc") == (
        "CMP-",
        "tech/component",
        "CMP-WORKER",
    )


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_bug_02_resolve_all_source_paths_nonexistent_roots(tmp_path: Path) -> None:
    """Bug 2 defensive edge case: nonexistent roots do not crash."""
    missing = tmp_path / "does_not_exist"
    assert resolve_all_source_paths(missing, missing / "eidos", "src/a.py") == []


def test_review_finding_01_client_scoped_flows_entity_inference() -> None:
    """Finding 1: design/clients/<slug>/flows/*.adoc resolves to FLOW-* while clients/flows/client.adoc stays CLT-FLOWS."""
    assert infer_entity_type_from_path("eidos/design/clients/web-portal/flows/spec-exploration.adoc") == (
        "FLOW-",
        "design/flow",
        "FLOW-SPEC-EXPLORATION",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/client.adoc") == (
        "CLT-",
        "design/client",
        "CLT-FLOWS",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/checkout.adoc") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )
    assert infer_entity_type_from_path("eidos/design/clients/systems/screens/home.adoc") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("eidos/design/clients/flows/screens/home.adoc") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("eidos/design/clients/screens/flows/checkout.adoc") == (
        "FLOW-",
        "design/flow",
        "FLOW-CHECKOUT",
    )


def test_review_finding_02_asciidoc_empty_trailing_cells_and_semicolon_cols(tmp_path: Path) -> None:
    """Finding 2: Empty trailing AsciiDoc cells stay separate rows (never merged) and [cols='1;2;3'] parses semicolon specs."""
    assert _parse_asciidoc_cols_count('[cols="1;2;3"]') == 3
    assert _parse_asciidoc_cols_count("[cols=1;2;3]") == 3
    assert _parse_asciidoc_cols_count('[cols="2*1;1"]') == 3

    # Standard 2-column AsciiDoc table where rows have empty 2nd cell (trailing `|`) must NOT merge rows
    empty_trailing_tbl = "|===\n| Method | Description\n| `realMethod` |\n| `phantomMethod` |\n|===\n"
    parsed_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(empty_trailing_tbl) if cells]
    assert parsed_rows == [
        ["Method", "Description"],
        ["realMethod", ""],
        ["phantomMethod", ""],
    ]

    # Same with explicit semicolon [cols="1;2"]
    semicolon_tbl = '[cols="1;2"]\n|===\n| `realMethod` |\n| `phantomMethod` |\n|===\n'
    semi_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(semicolon_tbl) if cells]
    assert semi_rows == [["realMethod", ""], ["phantomMethod", ""]]

    # End-to-end check_forward_and_reverse_symbols catches phantomMethod instead of merging it into Description
    doc = _make_contract_doc(tmp_path, "CTR-EMPTY-CELL", "wsdl", "svc.wsdl", empty_trailing_tbl)
    rep = ValidationReport()
    check_forward_and_reverse_symbols(
        doc,
        "svc.wsdl",
        empty_trailing_tbl,
        ["realMethod"],
        entity_label="WSDL symbol",
        table_header_re=r"\bmethod\b",
        backtick_prefixes=("method",),
        report=rep,
    )
    assert any("phantomMethod" in e for e in rep.broken_references)

    # Markdown-style closing pipes on all rows still strip the single closing pipe cleanly
    md_pipe_tbl = "|===\n| Method | Path | Notes |\n| `GET` | `/items` | Lists items |\n| `POST` | `/items` | |\n|===\n"
    md_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(md_pipe_tbl) if cells]
    assert md_rows == [
        ["Method", "Path", "Notes"],
        ["GET", "/items", "Lists items"],
        ["POST", "/items", ""],
    ]

    # Headerless 3-column AsciiDoc where row 1 has empty 3rd cell and row 2 has filled 3rd cell
    hdrless_3col = "|===\n| `GET` | `/a` |\n| `POST` | `/b` | Required\n|===\n"
    hdrless_rows = [cells for _, cells, _, _ in iter_asciidoc_section_rows(hdrless_3col) if cells]
    assert hdrless_rows == [["GET", "/a", ""], ["POST", "/b", "Required"]]


def test_review_finding_03_query_string_route_cells_in_rest_and_openapi(tmp_path: Path) -> None:
    """Finding 3: Cell-level query-string routes are captured (path before '?') in both REST HTTP and OpenAPI parity."""
    body = (
        "== Endpoints\n"
        "|===\n"
        "| Method | Path | Auth\n"
        "| `GET` | `/items?page=1&limit=20` | Required\n"
        "| GET | /health?full=true | Public\n"
        "| POST /search?q=abc | Search items | Public\n"
        "|===\n"
    )
    routes = ContractParityValidator()._extract_documented_rest_http_routes(body)
    assert routes[("GET", "/items")] == ("authorize", (), ())
    assert routes[("GET", "/health")] == ("allow_anonymous", (), ())
    assert routes[("POST", "/search")] == ("allow_anonymous", (), ())

    openapi = _write(
        tmp_path / "openapi.yaml",
        "openapi: 3.0.0\ninfo:\n  title: API\n  version: 1.0.0\npaths:\n  /users:\n    get:\n      summary: List\n",
    )
    oas_doc = _make_contract_doc(
        tmp_path,
        "CTR-OAS-QS",
        "openapi",
        "openapi.yaml",
        "= API\n\n== Endpoints\n"
        "|===\n"
        "| Method | Path | Summary\n"
        "| `GET` | `/users?active=true` | Active users\n"
        "| `GET` | `/phantom?page=1` | Stale route\n"
        "| GET /ghost?v=2 | Removed route | Old\n"
        "|===\n",
    )
    oas_rep = ValidationReport()
    ContractParityValidator()._verify_rest_openapi_contract(oas_doc, openapi, oas_rep)
    joined = "\n".join(oas_rep.broken_references)
    assert "/phantom" in joined
    assert "/ghost" in joined
    assert "/users" not in joined


def test_review_finding_04_triple_quoted_and_cs_raw_string_scanning(tmp_path: Path) -> None:
    """Finding 4: Language-aware triple-quoted & C# 4+-quote raw strings work in strip_c_comments and _strip_brace_blocks."""
    # Kotlin: 3-quote raw strings (`\` never escapes `"`) and `""""hello"""` starts with 3 quotes + literal `"`
    kt_src = 'val p = """C:\\dir\\""" // strip kt1\nval q = """"hello""" // strip kt2\n'
    kt_clean = strip_c_comments(kt_src, is_raw_triple=True)
    assert "strip kt1" not in kt_clean
    assert "strip kt2" not in kt_clean
    assert r'"""C:\dir\"""' in kt_clean
    assert '""""hello"""' in kt_clean

    # Java: `""""hello"""` opens 3 quotes + literal `"`, and `\"""` escapes closing quotes
    java_src = 'String a = """"hello""" // strip j1\nString b = """escaped \\""" /* keep */"""; // strip j2\n'
    java_clean = strip_c_comments(java_src)
    assert "strip j1" not in java_clean
    assert "strip j2" not in java_clean
    assert "/* keep */" in java_clean

    # C#: 3-quote raw strings (`\` does not escape `"`) AND 4-quote raw strings (`""""...""""`)
    cs_src = (
        'var a = """C:\\dir\\"""; // strip cs1\n'
        'var b = """"\n'
        '  """ // keep inside 4-quote raw\n'
        "  \\\n"
        '  """"; // strip cs2\n'
    )
    cs_clean = strip_c_comments(cs_src, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "strip cs1" not in cs_clean
    assert "strip cs2" not in cs_clean
    assert "keep inside 4-quote raw" in cs_clean

    # _strip_brace_blocks handles C# 4-quote raw strings and Kotlin trailing backslash without swallowing methods
    cs_chunk = 'void A() { var x = """" } """ } """"; var y = """C:\\}"""; } void B();'
    stripped_cs = _strip_brace_blocks(cs_chunk, is_raw_triple=True, allow_multi_quote_raw=True)
    assert "void A()" in stripped_cs and "void B();" in stripped_cs

    kt_chunk = 'fun a() { val x = """C:\\}"""; val y = """"hello}""" } fun b()'
    stripped_kt = _strip_brace_blocks(kt_chunk, is_raw_triple=True, allow_multi_quote_raw=False)
    assert "fun a()" in stripped_kt and "fun b()" in stripped_kt

    # End-to-end C# code_interface with 4-quote raw string containing `}` and `"""`
    cs_iface = _write(
        tmp_path / "ITemplateStore.cs",
        "public interface ITemplateStore\n"
        "{\n"
        "    string Render()\n"
        "    {\n"
        '        var raw = """"\n'
        '            """ { "k": "}" } """\n'
        "            // not a comment\n"
        '            """";\n'
        '        var path = """C:\\templates\\""";\n'
        "        return raw + path;\n"
        "    }\n"
        "    void Save(string id);\n"
        "}\n",
    )
    cs_miss = _make_contract_doc(
        tmp_path,
        "CTR-CS-RAW",
        "code_interface",
        "ITemplateStore.cs",
        "= Template Store\n\n* `interface ITemplateStore`\n* `method Render`\n",
    )
    cs_rep = ValidationReport()
    verify_code_interface_contract(cs_miss, cs_iface, cs_rep)
    assert any("Save" in e for e in cs_rep.broken_references)

    # End-to-end Kotlin code_interface with raw triple-quoted string ending in `\` and `""""hello"""`
    kt_iface = _write(
        tmp_path / "PathProvider.kt",
        "interface PathProvider {\n"
        '    fun defaultDir(): String { val d = """C:\\work\\"""; val q = """"quoted}"""; return d + q }\n'
        "    fun resolve(name: String): String\n"
        "}\n",
    )
    kt_miss = _make_contract_doc(
        tmp_path,
        "CTR-KT-RAW",
        "code_interface",
        "PathProvider.kt",
        "= Path Provider\n\n* `interface PathProvider`\n* `method defaultDir`\n",
    )
    kt_rep = ValidationReport()
    verify_code_interface_contract(kt_miss, kt_iface, kt_rep)
    assert any("resolve" in e for e in kt_rep.broken_references)


def test_review_finding_05_trpc_colliding_leaf_names_preserve_forward_drift(tmp_path: Path) -> None:
    """Finding 5: Documenting users.list must NOT suppress forward drift for orders.list."""
    router_ts = _write(
        tmp_path / "collidingRouter.ts",
        "export const appRouter = router({\n"
        "  users: {\n"
        "    list: publicProcedure.query(() => []),\n"
        "  },\n"
        "  orders: {\n"
        "    list: publicProcedure.query(() => []),\n"
        "  },\n"
        "});\n",
    )

    partial_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-PARTIAL",
        "trpc",
        "collidingRouter.ts",
        "= App tRPC\n\n* `query users.list`\n",
    )
    partial_rep = ValidationReport()
    verify_trpc_contract(partial_doc, router_ts, partial_rep)
    joined = "\n".join(partial_rep.broken_references)
    assert "orders.list" in joined
    assert "users.list" not in joined

    both_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-BOTH",
        "trpc",
        "collidingRouter.ts",
        "= App tRPC\n\n* `query users.list`\n* `query orders.list`\n",
    )
    both_rep = ValidationReport()
    verify_trpc_contract(both_doc, router_ts, both_rep)
    assert both_rep.broken_references == []

    # Bare ambiguous `list` does not satisfy colliding `users.list` and `orders.list`
    bare_doc = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-BARE",
        "trpc",
        "collidingRouter.ts",
        "= App tRPC\n\n* `query list`\n",
    )
    bare_rep = ValidationReport()
    verify_trpc_contract(bare_doc, router_ts, bare_rep)
    bare_joined = "\n".join(bare_rep.broken_references)
    assert "users.list" in bare_joined and "orders.list" in bare_joined


def test_review_finding_06_whatwg_url_shim_edge_cases() -> None:
    """Finding 6: QuickJS URL polyfill handles empty/same-scheme relative inputs, empty path segments, opaque bases, unbracketed colons, and password-only authorities."""
    import quickjs

    from eidos.core.spec.mermaid_validator import _QUICKJS_DOM_SHIM

    ctx = quickjs.Context()
    ctx.eval(_QUICKJS_DOM_SHIM)

    # Empty input & same-scheme empty rest with base
    assert ctx.eval('new URL("", "https://example.com/a/b").href') == "https://example.com/a/b"
    assert ctx.eval('new URL("https:", "https://example.com/a/b").href') == "https://example.com/a/b"
    assert (
        ctx.eval('(() => { try { new URL(""); return false; } catch (e) { return e instanceof TypeError; } })()')
        is True
    )

    # Preserve empty internal path segments during dot-segment normalization
    assert ctx.eval('new URL("https://example.com/a//b").href') == "https://example.com/a//b"
    assert ctx.eval('new URL("https://example.com/a//").href') == "https://example.com/a//"
    assert ctx.eval('new URL("https://example.com/a//../b").href') == "https://example.com/a/b"

    # Relative resolution against opaque non-hierarchical base throws TypeError (except #fragment)
    assert (
        ctx.eval(
            '(() => { try { new URL("foo", "mailto:user@example.com"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert (
        ctx.eval(
            '(() => { try { new URL("", "mailto:user@example.com"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert ctx.eval('new URL("#frag", "mailto:user@example.com").href') == "mailto:user@example.com#frag"

    # Reject unbracketed colons in hostnames; preserve IPv6 and empty-username password authorities
    assert (
        ctx.eval(
            '(() => { try { new URL("http://a:b:80/"); return false; } catch (e) { return e instanceof TypeError; } })()'
        )
        is True
    )
    assert ctx.eval('new URL("http://[::1]:8080/a").href') == "http://[::1]:8080/a"
    assert ctx.eval('new URL("http://:secret@example.com/").href') == "http://:secret@example.com/"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_review_finding_10_safe_glob_repo_internal_symlink_consistency(tmp_path: Path) -> None:
    """Finding 10: Repo-internal symlinks inside eidos/ pointing into repo_root match consistently for both literal and glob patterns."""
    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    linked_dir = eidos_dir / "linked"
    linked_dir.mkdir(parents=True)

    ok_file = _write(repo / "src" / "ok.py", "def run(): pass\n")
    outside_file = _write(tmp_path / "outside.py", "SECRET = 1\n")

    internal_link = linked_dir / "ok.py"
    internal_link.symlink_to(ok_file)
    external_link = linked_dir / "leak.py"
    external_link.symlink_to(outside_file)

    assert resolve_all_source_paths(repo, eidos_dir, "linked/ok.py") == [internal_link]
    assert resolve_all_source_paths(repo, eidos_dir, "linked/*.py") == [internal_link]
    assert resolve_all_source_paths(repo, eidos_dir, "linked/leak.py") == []
    assert _safe_glob(eidos_dir, "linked/*.py") == []
    assert _safe_glob(eidos_dir, "linked/*.py", allowed_roots=(repo,)) == [internal_link]
