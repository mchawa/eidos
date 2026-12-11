"""Wave 1 regression tests hardening spec validation, contract parity, lifecycle paths, and plugin config editing."""

from __future__ import annotations

import os
import subprocess
import time
from datetime import date
from pathlib import Path

import pytest

from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.lifecycle.archiver import _resolve_safe_archive_dest, archive_deltas, archive_explorations
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import (
    _set_frontmatter_scalar,
    _split_yaml_inline_comment,
    find_spec_by_id_or_path,
)
from eidos.core.lifecycle.delta_engine import create_delta, delete_delta
from eidos.core.lifecycle.delta_verifier import (
    _evaluate_declarative_postcondition,
    _strip_spec_comments,
    verify_delta_mutations,
)
from eidos.core.lifecycle.design_engine import _validate_design_doc_id, build_design_spec
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import (
    _has_symlink_component,
    _render_memory_body_from_sections,
    _unique_archive_dest,
    add_memory,
    find_memory_by_id_or_path,
    infer_memory_entities_for_paths,
    sanitize_memory_asciidoc_body,
)
from eidos.core.lifecycle.scaffolder import (
    create_spec,
    delete_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import verify_cli_contract_commands_multi
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    iter_contract_interface_sections,
    strip_c_comments,
    strip_fenced_code_blocks,
    verify_avro_contract,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_signalr_hub_methods_ast,
    _strip_c_comments,
    extract_mcp_symbols_from_text,
    verify_code_interface_contract,
    verify_polyglot_cli_contract,
    verify_websocket_contract,
)
from eidos.core.spec.mermaid_validator import (
    _validate_mermaid_structural,
    extract_mermaid_blocks,
    resolve_adoc_line_offset,
)
from eidos.core.spec.models import SpecDocument, ValidationReport, infer_entity_type_from_path
from eidos.core.spec.parser import dump_spec_document, parse_spec_file, safe_load_yaml
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
)
from eidos.core.spec.validator import SpecValidator
from eidos.plugin.installer import (
    PluginInstallTarget,
    _update_project_aider_conf,
    install_plugin,
    locate_plugin_bundle,
    project_claude_import_block,
)
from eidos.plugin.managed_block import BlockStatus
from eidos.plugin.version import (
    _to_comparable_semver,
    compare_semver,
    get_cli_release_semver,
    normalize_to_semver,
)


def _make_contract_doc(tmp_path: Path, doc_id: str, protocol: str, spec_file_rel: str, body: str) -> SpecDocument:
    p = tmp_path / f"{doc_id.lower()}.adoc"
    fm = {
        "type": "tech/contract",
        "id": doc_id,
        "title": f"Contract {doc_id}",
        "status": "active",
        "protocol": protocol,
        "container": "CNT-API",
        "specification_file": spec_file_rel,
    }
    p.write_text(dump_spec_document(fm, body), encoding="utf-8")
    return parse_spec_file(p)


def _git_init_and_commit(repo: Path, msg: str = "init") -> str:
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", msg], cwd=repo, check=True)
    res = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True)
    return res.stdout.strip()


def test_inv_spec_validation_and_parity_hardening(tmp_path: Path) -> None:
    """Verify INV-SPEC-VALIDATION-AND-PARITY-HARDENING across C1, H21, H17, H18, H19a, H20, M29, M30, and L9b."""
    # 1. C1: SignalR stacked C# attributes execute in linear time via Tree-sitter without backtracking
    stacked_attrs = "".join(f'    [CustomAttribute("arg-{i}")]\n' for i in range(30))
    non_matching_cs = f"{stacked_attrs}    private void InternalHelper()\n    {{\n    }}\n"
    t0 = time.perf_counter()
    assert _extract_signalr_hub_methods_ast(non_matching_cs) == []
    assert (time.perf_counter() - t0) < 0.2

    matching_hub_cs = (
        f"{stacked_attrs}    [Authorize]\n    public partial class BillingHub : Hub<IBillingClient>\n    {{\n"
        f"{stacked_attrs}        public async Task SendReceipt(string id) {{ }}\n    }}\n"
    )
    hub_methods = _extract_signalr_hub_methods_ast(matching_hub_cs)
    assert len(hub_methods) == 1 and hub_methods[0][0] == "SendReceipt" and hub_methods[0][1][0] == "authorize"

    # 2. H21: String-preserving C/Protobuf/C#/TS/Rust comment stripping
    tricky_src = (
        'const a = "https://api.example.com/v1 \\"q\\" // keep /* keep */"; // strip line\n'
        "const b = 'https://single.example.com/v2 // keep'; /* block\ncomment */\n"
        'string c = @"https://verbatim.example.com/v3 ""escaped"" // keep";\n'
        'string c2 = @$"https://interp-v1.example.com/v3 ""escaped"" // keep";\n'
        'string c3 = $@"https://interp-v2.example.com/v3 ""escaped"" // keep";\n'
        "const d = `https://tpl.example.com/v4 \\`tick\\` // keep`;\n"
        'let e = r#"https://raw.example.com/v5 // keep"#;\n'
    )
    stripped_src = _strip_c_comments(tricky_src)
    assert 'https://api.example.com/v1 \\"q\\" // keep /* keep */' in stripped_src
    assert strip_c_comments('let u = r#"unclosed // keep') == 'let u = r#"unclosed // keep'
    assert "https://single.example.com/v2 // keep" in stripped_src
    assert 'https://verbatim.example.com/v3 ""escaped"" // keep' in stripped_src
    assert 'https://interp-v1.example.com/v3 ""escaped"" // keep' in stripped_src
    assert 'https://interp-v2.example.com/v3 ""escaped"" // keep' in stripped_src
    assert "https://tpl.example.com/v4 \\`tick\\` // keep" in stripped_src
    assert "https://raw.example.com/v5 // keep" in stripped_src
    assert "strip line" not in stripped_src
    assert "block\ncomment" not in stripped_src
    assert stripped_src.count("\n") == tricky_src.count("\n")
    assert strip_c_comments("public/*inline*/class OrderHub : Hub {}") == "public class OrderHub : Hub {}"
    assert (
        _extract_signalr_hub_methods_ast(
            "public/*inline*/class OrderHub : Hub { public Task Ping() => Task.CompletedTask; }"
        )[0][0]
        == "Ping"
    )

    # Rust lifetimes + '\'' char literal + unclosed block comment newline preservation
    rust_src = (
        "pub trait Store<'a> { // comment\n    fn load(&'a self, ch: char) -> char { '\\'' }\n}\n/* unclosed\nend"
    )
    rust_clean = strip_c_comments(rust_src, is_rust=True)
    assert "fn load" in rust_clean and "// comment" not in rust_clean and "'\\''" in rust_clean
    assert rust_clean.count("\n") == rust_src.count("\n")

    proto_file = tmp_path / "billing.proto"
    proto_file.write_text(
        'syntax = "proto3";\n'
        'option (custom.endpoint) = "https://billing.example.com//rpc"; // real comment\n'
        "service BillingService {\n"
        "  rpc ChargeCard (ChargeReq) returns (ChargeRes);\n"
        "}\n"
        "message ChargeReq { string url = 1; }\n"
        "message ChargeRes { bool ok = 1; }\n",
        encoding="utf-8",
    )
    proto_doc = _make_contract_doc(
        tmp_path,
        "CTR-PROTO",
        "protobuf",
        "billing.proto",
        "= Proto\n\n* `service BillingService`\n* `rpc ChargeCard`\n* `message ChargeReq`\n* `message ChargeRes`\n",
    )
    proto_rep = ValidationReport()
    ContractParityValidator()._verify_grpc_proto_contract(proto_doc, proto_file, proto_rep)
    assert proto_rep.broken_references == []

    # 3. H17: Multi-file Python cli_args aggregation (directory and multi-file list)
    cli_pkg = tmp_path / "mycli"
    cli_pkg.mkdir()
    (cli_pkg / "__init__.py").write_text("", encoding="utf-8")
    (cli_pkg / "main.py").write_text(
        "import typer\n"
        "from mycli.users import users_app\n"
        "from mycli.orders import orders_app\n"
        "app = typer.Typer()\n"
        'app.add_typer(users_app, name="users")\n'
        'app.add_typer(orders_app, name="orders")\n'
        "@app.command()\n"
        "def status() -> None:\n"
        "    pass\n",
        encoding="utf-8",
    )
    (cli_pkg / "users.py").write_text(
        "import typer\nusers_app = typer.Typer()\n@users_app.command()\ndef create_user() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (cli_pkg / "orders.py").write_text(
        "import typer\norders_app = typer.Typer()\n@orders_app.command()\ndef refund() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (cli_pkg / "extra.py").write_text(
        "from mycli.main import app\n"
        "@app.command()\ndef audit_log() -> None:\n    pass\n"
        '@app.command("sync-ledger")\ndef sync_impl() -> None:\n    pass\n'
        "@app.command\ndef ping_check() -> None:\n    pass\n",
        encoding="utf-8",
    )
    (cli_pkg / "helpers.py").write_text("def internal_helper() -> int:\n    return 1\n", encoding="utf-8")

    cli_body = (
        "= CLI\n\n"
        "== Commands\n"
        "=== `status`\n"
        "=== `audit-log`\n"
        "=== `sync-ledger`\n"
        "=== `ping-check`\n"
        "=== `users`\n"
        "* **Sub-commands**:\n"
        "  - `users create-user`\n"
        "=== `orders`\n"
        "* **Sub-commands**:\n"
        "  - `orders refund`\n"
    )
    cli_doc = _make_contract_doc(tmp_path, "CTR-CLI", "cli_args", "mycli", cli_body)
    cli_rep = ValidationReport()
    verify_polyglot_cli_contract(cli_doc, cli_pkg, cli_rep)
    assert cli_rep.broken_references == []
    verify_cli_contract_commands_multi(cli_doc, [], cli_rep)
    single_cli_rep = ValidationReport()
    verify_cli_contract_commands_multi(cli_doc, [cli_pkg / "users.py"], single_cli_rep)
    assert single_cli_rep.broken_references  # users.py alone lacks status/orders commands

    # Verify phantom CLI command in multi-file mode is still caught
    cli_bad_doc = _make_contract_doc(
        tmp_path,
        "CTR-CLI-BAD",
        "cli_args",
        "mycli",
        cli_body + "=== `nonexistent-cmd`\n",
    )
    cli_bad_rep = ValidationReport()
    verify_polyglot_cli_contract(cli_bad_doc, cli_pkg, cli_bad_rep)
    assert any("nonexistent-cmd" in err for err in cli_bad_rep.broken_references)

    # 4. H18: Python PublicSurfaceValidator module-scope statement walker + version bump
    assert int(PUBLIC_SURFACE_EXTRACTOR_VERSION) >= 2
    assert PublicSurfaceValidator._PUBLIC_SURFACE_EXTRACTOR_VERSION == PUBLIC_SURFACE_EXTRACTOR_VERSION

    surf_repo = tmp_path / "surf_repo"
    (surf_repo / "src").mkdir(parents=True)
    (surf_repo / "eidos" / "architecture" / "components").mkdir(parents=True)
    (surf_repo / "src" / "billing.py").write_text(
        "import contextlib\n"
        "import os as _hidden_os\n\n"
        "if True:\n"
        "    CONDITIONAL_CONST = 10\n\n"
        "with contextlib.nullcontext():\n"
        "    WITH_SCOPED_CONST = 20\n\n"
        "match 'live':\n"
        "    case 'live':\n"
        "        MATCH_SCOPED_CONST = 30\n\n"
        "try:\n"
        "    def process_payment() -> int:\n"
        "        import json\n"
        "        leaked_local = 42\n"
        "        def nested_helper() -> int:\n"
        "            return leaked_local\n"
        "        return nested_helper()\n"
        "except RuntimeError:\n"
        "    FALLBACK_FLAG = False\n\n"
        "class _SecretEngine:\n"
        "    def secret_method(self) -> None:\n"
        "        pass\n\n"
        "class PublicGateway:\n"
        "    def charge(self) -> bool:\n"
        "        inner_tmp = 99\n"
        "        return bool(inner_tmp)\n",
        encoding="utf-8",
    )
    cmp_ok_path = surf_repo / "eidos" / "architecture" / "components" / "billing.adoc"
    cmp_ok_path.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/billing.py\n"
        "---\n"
        "= Billing\n\n"
        "== Public Surface\n"
        "* `CONDITIONAL_CONST`\n"
        "* `WITH_SCOPED_CONST`\n"
        "* `MATCH_SCOPED_CONST`\n"
        "* `FALLBACK_FLAG`\n"
        "* `process_payment()`\n"
        "* `PublicGateway.charge()`\n",
        encoding="utf-8",
    )
    psv = PublicSurfaceValidator()
    rep_surf_ok = ValidationReport()
    psv._verify_entity_public_surface(parse_spec_file(cmp_ok_path), surf_repo, surf_repo / "eidos", rep_surf_ok)
    assert rep_surf_ok.broken_references == []

    for leaked_sym in ("leaked_local", "nested_helper()", "json", "secret_method()", "inner_tmp"):
        cmp_leak = surf_repo / "eidos" / "architecture" / "components" / "leak.adoc"
        cmp_leak.write_text(
            "---\n"
            "type: tech/component\n"
            "id: CMP-LEAK\n"
            "title: Leak\n"
            "container: CNT-API\n"
            "status: active\n"
            "source_path: src/billing.py\n"
            "---\n"
            f"= Leak\n\n== Public Surface\n* `{leaked_sym}`\n",
            encoding="utf-8",
        )
        rep_leak = ValidationReport()
        psv._verify_entity_public_surface(parse_spec_file(cmp_leak), surf_repo, surf_repo / "eidos", rep_leak)
        assert rep_leak.broken_references, f"Expected '{leaked_sym}' to be rejected from Public Surface"
    cmp_leak.unlink()

    # 5. H19a: Literal [id] route files & safe rejection of absolute globs
    bracket_file = surf_repo / "src" / "app" / "users" / "[id]" / "page.tsx"
    bracket_file.parent.mkdir(parents=True)
    bracket_file.write_text("export function UserPage() { return null; }\n", encoding="utf-8")
    spec_val = SpecValidator()
    assert spec_val._resolve_source_path(surf_repo, surf_repo / "eidos", "src/app/users/[id]/page.tsx") == bracket_file
    assert spec_val._resolve_all_source_paths(surf_repo, surf_repo / "eidos", "src/app/users/[id]/*.tsx") == [
        bracket_file
    ]
    assert spec_val._resolve_all_source_paths(surf_repo, surf_repo / "eidos", "/src/*.py") == []
    assert psv._resolve_source_path(surf_repo, surf_repo / "eidos", "src/app/users/[id]/page.tsx") == bracket_file
    assert psv._resolve_entry_code_files("src/app/users/[id]/page.tsx", surf_repo, surf_repo / "eidos") == [
        bracket_file
    ]
    assert psv._resolve_entry_code_files("/src/*.py", surf_repo, surf_repo / "eidos") == []

    # 6. H20: Doc-relative .adoc paths in boundary_validator
    bnd_repo = tmp_path / "bnd_repo"
    init_repository(bnd_repo, title="Boundary Repo")
    bnd_eidos = bnd_repo / "eidos"
    (bnd_repo / "src" / "api").mkdir(parents=True)
    (bnd_repo / "src" / "worker").mkdir(parents=True)
    (bnd_repo / "src" / "api" / "handler.py").write_text("from worker.jobs import enqueue\n", encoding="utf-8")
    (bnd_repo / "src" / "worker" / "jobs.py").write_text("def enqueue() -> None:\n    pass\n", encoding="utf-8")
    cnt_api = bnd_eidos / "architecture" / "containers" / "cnt-api.adoc"
    cnt_worker = bnd_eidos / "architecture" / "containers" / "cnt-worker.adoc"
    cnt_api.parent.mkdir(parents=True, exist_ok=True)
    cnt_worker.write_text(
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Worker\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/worker\n---\n= Worker\n",
        encoding="utf-8",
    )
    cnt_api.write_text(
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n"
        "import_boundary:\n  allow: [CNT-WORKER]\n  deny: [./cnt-worker.adoc]\n---\n= API\n",
        encoding="utf-8",
    )
    rep_bnd = spec_val.validate_directory(bnd_eidos, check_import_boundaries=False)
    assert any(
        "overlapping allow and deny targets: CNT-WORKER" in e for errs in rep_bnd.schema_errors.values() for e in errs
    )

    # Fix overlap so only doc-relative deny remains, and verify evaluate_import_boundaries catches the import
    cnt_api.write_text(
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n"
        "import_boundary:\n  deny: [cnt-worker.adoc]\n---\n= API\n",
        encoding="utf-8",
    )
    cmp_api = bnd_eidos / "architecture" / "components" / "cmp-api.adoc"
    cmp_api.parent.mkdir(parents=True, exist_ok=True)
    cmp_api.write_text(
        "---\ntype: tech/component\nid: CMP-API\ntitle: API Handler\n"
        "container: ../containers/cnt-api.adoc\nstatus: active\nsource_path: src/api/handler.py\n"
        "import_boundary:\n  deny: [../containers/cnt-worker.adoc]\n---\n= API Handler\n",
        encoding="utf-8",
    )
    violations, _ = evaluate_import_boundaries(bnd_eidos, repo_root=bnd_repo)
    rules_hit = {(v["source"], v["target"], v["rule"]) for v in violations}
    assert ("CNT-API", "CNT-WORKER", "CNT-API.import_boundary.deny") in rules_hit
    assert ("CMP-API", "CNT-WORKER", "CMP-API.import_boundary.deny") in rules_hit

    # 7. M29: Mermaid line offset (BOM + block scalar --- + blank line after ---) and structural fallback
    merm_adoc = tmp_path / "bom_mermaid.adoc"
    merm_adoc.write_text(
        "\ufeff---\n"  # line 1
        "type: product/system\n"  # line 2
        "id: SYS-ACME\n"  # line 3
        "title: |\n"  # line 4
        "  Acme\n"  # line 5
        "  ---\n"  # line 6 (indented rule inside YAML block scalar!)
        "  ...\n"  # line 7
        "status: active\n"  # line 8
        "---\n"  # line 9
        "\n"  # line 10 (blank line immediately after closing ---)
        "= Acme\n"  # line 11
        "[mermaid]\n"  # line 12
        "----\n"  # line 13
        "flowchart TD\n"  # line 14 <- exact start of diagram content!
        "  A --> B\n"  # line 15
        "----\n",
        encoding="utf-8",
    )
    parsed_merm = parse_spec_file(merm_adoc)
    m_blocks = extract_mermaid_blocks(parsed_merm.body)
    assert len(m_blocks) == 1
    assert resolve_adoc_line_offset(merm_adoc, m_blocks[0].body_line) == 14

    assert _validate_mermaid_structural("---\ntitle: Order Flow\n---\nflowchart LR\n  A --> B")[0] is True
    assert _validate_mermaid_structural("---\ntitle: Header Only\n---")[0] is False
    assert (
        _validate_mermaid_structural(
            "%%{init: {'theme': \"dark\", 'label': 'it\\'s \"quoted\"', 'note': \"a\\\"b\", 'flowchart': {'curve': 'basis'},}}%%\n"
            "flowchart TD\n  subgraph G1\n    %% comment line\n    A --> B\n  end"
        )[0]
        is True
    )
    assert (
        _validate_mermaid_structural(
            "%%{init: {'theme': 'dark', 'label': 'Step 1, note: check,}', themeVariables: {primaryColor: '#fff',},}}%%\n"
            "flowchart TD\n  A --> B"
        )[0]
        is True
    )
    assert _validate_mermaid_structural("%%{init: {'unclosed: 1}}%%\nflowchart TD\n  A --> B")[0] is False
    assert _validate_mermaid_structural("%%{1, 2}%%\nflowchart TD\n  A --> B")[0] is False
    assert (
        _validate_mermaid_structural(
            "stateDiagram-v2\n  [*] --> Active\n  note right of Active\n    Running\n  end note"
        )[0]
        is True
    )

    # 8. M30(a)-(i) & L9b: GraphQL, fences, H2 sections, MCP/JSON-RPC, Avro, code_interface, SignalR auth, PHP 0-sym, entity path, CRLF dump
    gql_file = tmp_path / "schema.graphql"
    gql_file.write_text(
        '"""\nReturns: FakeDocOp \\""" still doc\n"""\n'
        "# top-level GraphQL comment\n"
        "type Query @rateLimit(max: 60) {\n"
        '  """Field docstring\n  IgnoredOp: String\n  """\n'
        '  listInvoices(filter: InvoiceFilter = { active: true, tag: "a \\" } b #\\\n c" }): [Invoice!]!\n'
        "  healthCheck: Boolean! # inline comment\n"
        "}\n"
        "extend type Mutation @auth {\n"
        "  payInvoice(id: ID!): Invoice!\n"
        "}\n",
        encoding="utf-8",
    )
    gql_doc = _make_contract_doc(
        tmp_path,
        "CTR-GQL",
        "graphql",
        "schema.graphql",
        "= GQL\n\n* `listInvoices`\n* `healthCheck`\n* `payInvoice`\n",
    )
    gql_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(gql_doc, gql_file, gql_rep)
    assert gql_rep.broken_references == []

    fenced_sample = "Keep before\n-----\ninside 5-dash\n----\nstill inside\n-----\nKeep middle\n----\n```json\n{}\n```\n----\nKeep after\n"
    stripped_fences = strip_fenced_code_blocks(fenced_sample)
    assert "Keep before" in stripped_fences and "Keep middle" in stripped_fences and "Keep after" in stripped_fences
    assert "still inside" not in stripped_fences and "{}" not in stripped_fences

    sec_chunks = iter_contract_interface_sections(
        "Preamble `record ValidRec`\n\n== Interface\n* `record ValidRec`\n\n== Non-Goals\n=== Legacy V1\n* `record PhantomLegacy`\n"
    )
    joined_secs = "\n".join(sec_chunks)
    assert "Preamble" in joined_secs and "PhantomLegacy" not in joined_secs

    mcp_py = (
        '@mcp.tool(title="Human Title", annotations=ToolAnnotations(readOnlyHint=True))\n'
        "async def search_records(q: str) -> list[str]:\n    return []\n\n"
        '@mcp.resource(mime_type="application/json", uri="res://invoices/{id}")\n'
        "def read_invoice(id: str) -> str:\n    return id\n"
    )
    tools, resources, prompts = extract_mcp_symbols_from_text(".py", mcp_py)
    assert tools == ["search_records"]
    assert resources == ["res://invoices/{id}"]
    assert prompts == []

    # Linear-time MCP & JSON-RPC decorator parsing with stacked @decorators and non-def termination
    redos_stacked_py = f'@mcp.tool("{"a" * 38}")\n@stacked_guard\ndef stacked_fn() -> None:\n    pass\n'
    t_mcp = time.perf_counter()
    assert extract_mcp_symbols_from_text(".py", redos_stacked_py) == (["a" * 38], [], [])
    assert (time.perf_counter() - t_mcp) < 0.2
    redos_non_def_py = f'@mcp.tool("{"a" * 38}")\n@stacked_guard\nNOT_A_DEF = 1\n'
    t_mcp2 = time.perf_counter()
    assert extract_mcp_symbols_from_text(".py", redos_non_def_py) == ([], [], [])
    assert (time.perf_counter() - t_mcp2) < 0.2

    rpc_file = tmp_path / "rpc_server.py"
    rpc_file.write_text(
        f'@server.method("{"b" * 38}")\n@stacked_guard\nNOT_A_DEF = -1\n'
        '@server.method(description="desc", annotations={"safe": True})\n'
        "def compute_tax() -> int:\n    return 0\n"
        '@server.method(title="Ignored", name="billing.quote")\n'
        "def quote_impl() -> int:\n    return 1\n",
        encoding="utf-8",
    )
    rpc_doc = _make_contract_doc(
        tmp_path, "CTR-RPC", "json_rpc_stdio", "rpc_server.py", "= RPC\n\n* `compute_tax`\n* `billing.quote`\n"
    )
    rpc_rep = ValidationReport()
    t_rpc = time.perf_counter()
    ContractParityValidator()._verify_json_rpc_stdio_contract(rpc_doc, rpc_file, rpc_rep)
    assert (time.perf_counter() - t_rpc) < 0.2
    assert rpc_rep.broken_references == []

    avro_file = tmp_path / "event.avsc"
    avro_file.write_text(
        '{"type": "record", "name": "InvoicePaid", "fields": [{"name": "invoice_id", "type": "string"}, {"name": "amount_cents", "type": "long"}]}',
        encoding="utf-8",
    )
    avro_doc = _make_contract_doc(
        tmp_path,
        "CTR-AVRO",
        "avro",
        "event.avsc",
        "= Avro\n\n`record InvoicePaid`\n\n|===\n| Type | Name | Description\n| string | invoice_id | ID\n| long | amount_cents | Cents\n|===\n",
    )
    avro_rep = ValidationReport()
    verify_avro_contract(avro_doc, avro_file, avro_rep)
    assert avro_rep.broken_references == []
    avro_type_col_doc = _make_contract_doc(
        tmp_path,
        "CTR-AVRO-TYPECOL",
        "avro",
        "event.avsc",
        "= Avro\n\n|===\n| Type | Description\n| InvoicePaid | Paid event\n| invoice_id | ID\n| amount_cents | Cents\n|===\n",
    )
    avro_tc_rep = ValidationReport()
    verify_avro_contract(avro_type_col_doc, avro_file, avro_tc_rep)
    assert avro_tc_rep.broken_references == []

    ts_iface = tmp_path / "api.ts"
    ts_iface.write_text(
        "export type InvoiceId = string;\n"
        "export function helperFn(x: number) { return innerCall(x); }\n"
        "export interface BillingGateway {\n  submitInvoice(id: InvoiceId): Promise<void>;\n}\n",
        encoding="utf-8",
    )
    cs_iface = tmp_path / "IBilling.cs"
    cs_iface.write_text(
        'public interface IBilling {\n    [Obsolete("Use V2")]\n    Task CaptureAsync(string id);\n}\n',
        encoding="utf-8",
    )
    java_iface = tmp_path / "LedgerApi.java"
    java_iface.write_text(
        "public interface LedgerApi {\n"
        '    @Deprecated(since = "1.0")\n'
        '    void postEntry(@NotNull("id") String id);\n'
        "}\n",
        encoding="utf-8",
    )
    iface_doc = _make_contract_doc(
        tmp_path,
        "CTR-IFACE",
        "code_interface",
        "api.ts",
        "= Interfaces\n\n* `InvoiceId`\n* `BillingGateway`\n* `submitInvoice`\n* `IBilling`\n* `CaptureAsync`\n* `LedgerApi`\n* `postEntry`\n",
    )
    iface_rep = ValidationReport()
    verify_code_interface_contract(iface_doc, [ts_iface, cs_iface, java_iface], iface_rep)
    assert iface_rep.broken_references == []

    hub_file = tmp_path / "OrderHub.cs"
    hub_file.write_text(
        "[Authorize]\npublic class OrderHub : Hub {\n    public Task BroadcastOrder(string id) => Task.CompletedTask;\n}\n",
        encoding="utf-8",
    )
    ws_doc = _make_contract_doc(
        tmp_path,
        "CTR-WS",
        "websocket",
        "OrderHub.cs",
        '= WS\n\n* `BroadcastOrder` — `[Authorize(Policy = "AdminOnly", Roles = "Admin")]`\n',
    )
    ws_rep = ValidationReport()
    verify_websocket_contract(
        ws_doc,
        hub_file,
        ws_rep,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("policy 'AdminOnly'" in e for e in ws_rep.broken_references)
    assert any("role 'Admin'" in e for e in ws_rep.broken_references)

    # PHP 0-symbol file rejects phantom namespace-qualified symbol
    (surf_repo / "src" / "EmptyBilling.php").write_text(
        "<?php\nnamespace App\\Billing;\nclass InternalOnly {\n    private function hidden() {}\n}\n",
        encoding="utf-8",
    )
    php_cmp = surf_repo / "eidos" / "architecture" / "components" / "php-billing.adoc"
    php_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-PHP-BILLING\ntitle: PHP Billing\ncontainer: CNT-API\n"
        "status: active\nsource_path: src/EmptyBilling.php\n---\n"
        "= PHP Billing\n\n== Public Surface\n* `App\\Billing\\Invoice::create()`\n",
        encoding="utf-8",
    )
    php_rep = ValidationReport()
    psv._verify_entity_public_surface(parse_spec_file(php_cmp), surf_repo, surf_repo / "eidos", php_rep)
    assert any("App\\Billing\\Invoice::create" in e for e in php_rep.broken_references)

    assert infer_entity_type_from_path("") is None
    assert infer_entity_type_from_path("./") is None
    assert infer_entity_type_from_path("./domains/clients/domain.adoc") == ("DOM-", "product/domain", "DOM-CLIENTS")
    assert infer_entity_type_from_path("domains/contracts/capabilities/cap-sign.adoc") == (
        "CAP-",
        "product/capability",
        "CAP-SIGN",
    )
    assert infer_entity_type_from_path("/workspaces/clients/myrepo/eidos/domains/auth/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/specs/domains/auth/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/specs/domains/memory/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-MEMORY",
    )
    assert infer_entity_type_from_path("domains/memory/domain.adoc") == (
        "DOM-",
        "product/domain",
        "DOM-MEMORY",
    )
    assert infer_entity_type_from_path("design/systems/brand/components/btn.adoc") == (
        "UIC-",
        "design/ui-component",
        "UIC-BTN",
    )
    assert infer_entity_type_from_path("design/clients/web/screens/home.adoc") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("design/flows/checkout.adoc") == ("FLOW-", "design/flow", "FLOW-CHECKOUT")
    assert infer_entity_type_from_path("systems/brand/components/card.adoc") == (
        "UIC-",
        "design/ui-component",
        "UIC-CARD",
    )
    assert infer_entity_type_from_path("systems/brand/system.adoc") == ("DS-", "design/system", "DS-BRAND")
    assert infer_entity_type_from_path("clients/web/client.adoc") == ("CLT-", "design/client", "CLT-WEB")
    assert infer_entity_type_from_path("components/billing.adoc") == ("CMP-", "tech/component", "CMP-BILLING")
    assert infer_entity_type_from_path("containers/api.adoc") == ("CNT-", "tech/container", "CNT-API")
    assert infer_entity_type_from_path("contracts/cli.adoc") == ("CTR-", "tech/contract", "CTR-CLI")
    assert infer_entity_type_from_path("capabilities/pay.adoc") == ("CAP-", "product/capability", "CAP-PAY")

    dumped_crlf = dump_spec_document({"type": "product/system", "id": "SYS-ACME"}, "\r\n\r\n= Acme\r\n")
    assert "---\n= Acme\r\n" in dumped_crlf


def test_inv_lifecycle_and_delta_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-LIFECYCLE-AND-DELTA-HARDENING across C3, C4, C5, H22, M28b, M31(a)-(e), and L10."""
    # 1. C3: _set_frontmatter_scalar preserves keys when plain scalars contain apostrophes, quotes, or brackets
    raw_spec = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-USER-LOGIN-A1B2\n"
        'title: Fix user\'s "fast" [v2] login flow # keep comment\n'
        "status: proposed\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Restore user's session handling.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-BILLING\n"
        "---\n"
        "= Body\n"
    )
    updated_status = _set_frontmatter_scalar(raw_spec, "status", "approved")
    fm_after_status, _ = updated_status.split("\n---\n", 1)
    parsed_status = safe_load_yaml(fm_after_status.removeprefix("---\n"))
    assert parsed_status["status"] == "approved"
    assert parsed_status["intent"]["kind"] == "bug"
    assert len(parsed_status["mutations"]) == 1
    assert "# keep comment" in updated_status

    updated_title = _set_frontmatter_scalar(updated_status, "title", "Updated user's flow")
    fm_after_title, _ = updated_title.split("\n---\n", 1)
    parsed_title = safe_load_yaml(fm_after_title.removeprefix("---\n"))
    assert parsed_title["title"] == "Updated user's flow"
    assert parsed_title["status"] == "approved"
    assert parsed_title["intent"]["kind"] == "bug"
    assert len(parsed_title["mutations"]) == 1
    assert "# keep comment" in updated_title
    val_part, cmt_part = _split_yaml_inline_comment("  &anc [1, {'k': 'user''s', \"x\": [2, 3]}] # trailing")
    assert cmt_part == " # trailing" and "'user''s'" in val_part

    flow_spec = (
        "---\n"
        "type: product/policy\n"
        "id: POL-FLOW\n"
        "meta: &m {tags: [a, 'b''c', \"d\\\"e\"], nested: {k: 1}}\n"
        "status: draft\n"
        "---\n"
        "= Flow\n"
    )
    flow_updated = _set_frontmatter_scalar(flow_spec, "status", "active")
    assert "status: active" in flow_updated and "meta: &m" in flow_updated

    # Multiline plain-scalar continuation with leading apostrophe + quoted top-level key must never duplicate status:
    cont_quote_spec = (
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-002-CONT\n"
        "title: Fix login for\n"
        "  'tis a bug\n"
        "status: proposed\n"
        "---\n"
        "= Body\n"
    )
    cont_updated = _set_frontmatter_scalar(cont_quote_spec, "status", "approved")
    assert cont_updated.count("status:") == 1
    assert safe_load_yaml(cont_updated.split("\n---\n", 1)[0].removeprefix("---\n"))["status"] == "approved"

    quoted_key_spec = '---\ntype: product/policy\nid: POL-QUOTED\n"status": draft\n---\n= Quoted\n'
    quoted_updated = _set_frontmatter_scalar(quoted_key_spec, "status", "active")
    assert '"status"' not in quoted_updated and quoted_updated.count("status:") == 1
    assert safe_load_yaml(quoted_updated.split("\n---\n", 1)[0].removeprefix("---\n"))["status"] == "active"

    # 2. C4: create_spec & build_design_spec reject empty post-prefix slugs, traversal, and invalid inputs before touching disk
    archive_parent = tmp_path / "archive" / "acme_repo"
    init_repository(archive_parent, title="Acme Platform")
    eidos_dir = archive_parent / "eidos"
    systems_dir = eidos_dir / "design" / "systems"
    systems_dir.mkdir(parents=True, exist_ok=True)

    for bad_type, bad_id in (
        ("design-system", "DS-"),
        ("domain", "DOM-"),
        ("component", "CMP---"),
        ("container", "CNT-../escape"),
        ("policy", "POL-a/b"),
        ("persona", "PER-bad\x00id"),
    ):
        with pytest.raises(ValueError):
            create_spec(eidos_dir, bad_type, bad_id, "Valid Title")
    assert systems_dir.is_dir()
    assert not (systems_dir / "tokens.json").exists()

    with pytest.raises(ValueError):
        create_spec(eidos_dir, "design-system", "DS-BRAND", "")
    assert not (systems_dir / "brand").exists()

    with pytest.raises(ValueError):
        build_design_spec(
            "screen",
            eidos_dir=eidos_dir,
            doc_id="SCR-LOGIN",
            slug="scr-login",
            title="Login",
            heading="Login",
            client="../outside",
        )
    for bad_ds_id in ("", "DS-", "DS---", "DS-../bad"):
        with pytest.raises(ValueError):
            _validate_design_doc_id(bad_ds_id)
    ds_dir, ds_file, _, _ = build_design_spec(
        "design-system",
        eidos_dir=eidos_dir,
        doc_id="DS-PORTAL",
        slug="ds-portal",
        title="Portal Tokens",
        heading="Portal Tokens",
        write_tokens=True,
    )
    assert (ds_dir / "tokens.json").is_file() and not ds_file.exists()
    (ds_dir / "tokens.json").unlink()
    ds_dir.rmdir()

    # Pre-planted symlinked tokens.json during create_spec("design-system") cleans up and raises ValueError
    pre_sym_dir = systems_dir / "symbrand"
    pre_sym_dir.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path / "outside_tokens.json", pre_sym_dir / "tokens.json")
    with pytest.raises(ValueError, match="symbolic link"):
        create_spec(eidos_dir, "design-system", "DS-SYMBRAND", "Sym Brand")
    (pre_sym_dir / "tokens.json").unlink()
    pre_sym_dir.rmdir()

    # Symlinked destination file is rejected before write (both outside-escaping and intra-eidos symlinks)
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True, exist_ok=True)
    sym_pol = pol_dir / "sym-pol.adoc"
    os.symlink(tmp_path / "outside_pol.adoc", sym_pol)
    with pytest.raises(ValueError, match="escapes"):
        create_spec(eidos_dir, "policy", "POL-SYM-POL", "Sym Policy")
    sym_pol.unlink()
    os.symlink(eidos_dir / "system.adoc", sym_pol)
    with pytest.raises(ValueError, match="symbolic link"):
        create_spec(eidos_dir, "policy", "POL-SYM-POL", "Sym Policy")
    sym_pol.unlink()

    # Write failure during design-system creation cleans up newly written tokens.json and directories
    import eidos.core.lifecycle.scaffolder as scaffolder_mod

    orig_safe_write_text = scaffolder_mod.safe_write_text

    def _fail_system_adoc_write(path: Path, text: str, *args: object, **kwargs: object) -> Path:
        if path.name == "system.adoc" and "rollbackbrand" in path.as_posix():
            raise OSError("simulated disk full")
        return orig_safe_write_text(path, text, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as mp:
        mp.setattr(scaffolder_mod, "safe_write_text", _fail_system_adoc_write)
        with pytest.raises(OSError, match="simulated disk full"):
            create_spec(eidos_dir, "design-system", "DS-ROLLBACKBRAND", "Rollback Brand")
    assert not (systems_dir / "rollbackbrand").exists()

    # 3. C5: _unique_archive_dest refuses symlinked arch_dir and dangling symlink destinations
    mem_arch = eidos_dir / "memory" / "archive"
    mem_arch.mkdir(parents=True, exist_ok=True)
    outside_target = tmp_path / "outside_victim.adoc"
    dangling_link = mem_arch / "mem-note-1234.adoc"
    os.symlink(outside_target, dangling_link)
    src_mem = eidos_dir / "memory" / "mem-note-1234.adoc"
    src_mem.parent.mkdir(parents=True, exist_ok=True)
    src_mem.write_text("placeholder", encoding="utf-8")

    safe_dest = _unique_archive_dest(mem_arch, src_mem)
    assert safe_dest.is_relative_to(mem_arch.resolve())
    assert safe_dest != outside_target.resolve()
    assert not outside_target.exists()
    dangling_link.unlink()
    src_mem.unlink()

    sym_arch = eidos_dir / "memory" / "sym_archive"
    os.symlink(tmp_path, sym_arch)
    with pytest.raises(ValueError, match="symlink"):
        _unique_archive_dest(sym_arch, eidos_dir / "memory" / "mem-a.adoc")
    assert _has_symlink_component(sym_arch / "mem-a.adoc", sym_arch) is True
    sym_arch.unlink()
    with pytest.raises(ValueError, match="Invalid memory filename"):
        _unique_archive_dest(mem_arch, Path("."))
    existing_in_arch = mem_arch / "mem-same-1111.adoc"
    existing_in_arch.write_text("same", encoding="utf-8")
    assert _unique_archive_dest(mem_arch, existing_in_arch) == existing_in_arch.resolve()
    existing_in_arch.unlink()

    # 4. M31(c): _has_symlink_component stops at eidos/memory even when repo sits under a symlinked parent dir
    symlink_ws = tmp_path / "symlink_ws"
    os.symlink(archive_parent, symlink_ws)
    monkeypatch.chdir(symlink_ws)
    (eidos_dir / "src_mod.py").unlink(missing_ok=True)
    _git_init_and_commit(archive_parent, "initial commit")
    added_mem = add_memory(
        Path("eidos"),
        title="Always validate webhook signatures",
        category="feedback",
        guidance="Verify HMAC headers before JSON body parsing.",
        use_semantic=False,
        today=date(2026, 12, 1),
    )
    mem_fname = Path(str(added_mem.get("path") or added_mem["relative_path"])).name
    resolved_mem = find_memory_by_id_or_path(Path("eidos"), str(symlink_ws / "eidos" / "memory" / mem_fname))
    assert resolved_mem.is_file()
    assert _has_symlink_component(resolved_mem, Path("eidos/memory")) is False

    # Exercise sanitize_memory_asciidoc_body, extra_sections, and infer_memory_entities_for_paths (>200 files & brace fallback)
    sanitized_md = sanitize_memory_asciidoc_body(
        "Intro line\n----\nBody\n# Section One\nText\n== Section Two\nMore\n1. Step one\n"
    )
    assert "*Section One*" in sanitized_md and "*Section Two*" in sanitized_md and ". Step one" in sanitized_md
    rendered_extra = _render_memory_body_from_sections(
        "Title",
        "Guidance body",
        "Why body",
        extra_sections=[("References", "See CMP-BILLING.")],
    )
    assert "== References" in rendered_extra and "See CMP-BILLING." in rendered_extra

    bulk_dir = archive_parent / "src" / "bulk_comp"
    bulk_dir.mkdir(parents=True, exist_ok=True)
    for idx_b in range(205):
        (bulk_dir / f"mod_{idx_b:03d}.py").write_text(f"VAL_{idx_b} = {idx_b}\n", encoding="utf-8")
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "bulk-comp.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-BULK-COMP\ntitle: BulkComp\ncontainer: CNT-ACME\n"
        "status: active\nsource_path: src/bulk_comp\n---\n= BulkComp\n",
        encoding="utf-8",
    )
    inferred_bulk = infer_memory_entities_for_paths(
        eidos_dir,
        ["   ", "src/{bulk_comp,missing}/*.no_such_ext", "src/bulk_comp/*.py"],
    )
    assert "CMP-BULK-COMP" in inferred_bulk
    get_architectural_index(eidos_dir=eidos_dir, repo_root=archive_parent).close()

    # 5. M28b: find_spec_by_id_or_path inside a parent path containing 'archive' prefers active over archived specs
    arch_deltas = eidos_dir / "deltas" / "archive"
    arch_deltas.mkdir(parents=True, exist_ok=True)
    archived_dlt = arch_deltas / "dlt-2026-050-billing-aaaa.adoc"
    archived_dlt.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-050-BILLING-AAAA\ntitle: Old\nstatus: applied\n"
        "intent:\n  kind: bug\n  motivation: Old\nmutations:\n  - operation: modify\n    target: CMP-BILLING\n---\n= Old\n",
        encoding="utf-8",
    )
    active_dlt = eidos_dir / "deltas" / "dlt-2026-050-billing-bbbb.adoc"
    active_dlt.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-050-BILLING-BBBB\ntitle: Active\nstatus: proposed\n"
        "intent:\n  kind: bug\n  motivation: Active\nmutations:\n  - operation: modify\n    target: CMP-BILLING\n---\n= Active\n",
        encoding="utf-8",
    )
    assert find_spec_by_id_or_path(eidos_dir, "DLT-2026-050") == active_dlt.resolve()
    archived_dlt.unlink()
    active_dlt.unlink()

    # 6. H22 & M31(a),(b): Baseline INV-* block-scalar normalization, 0-byte Git blobs, empty expect, and pure /{4,} comments
    assert "Visible line" in _strip_spec_comments("//// single-line banner comment\nVisible line\n////\nhidden\n////\n")
    assert "hidden" not in _strip_spec_comments("////\nhidden\n////\n")
    assert (
        _evaluate_declarative_postcondition(
            {"expect": {"frontmatter": {}, "body": {"contains": []}}},
            "CMP-BILLING",
            {},
            {},
        )
        is None
    )

    zero_repo = tmp_path / "zero_blob_repo"
    zero_repo.mkdir()
    (zero_repo / "eidos" / "policies").mkdir(parents=True)
    (zero_repo / "eidos" / "deltas").mkdir(parents=True)
    (zero_repo / "tests").mkdir(parents=True)
    (zero_repo / "tests" / "test_pay.py").write_text("def test_rule() -> None:\n    assert True\n", encoding="utf-8")
    (zero_repo / "eidos" / "system.adoc").write_bytes(b"")  # 0-byte Git blob!
    (zero_repo / "eidos" / "policies" / "pol-pay.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-PAY\n"
        "title: Payment Policy\n"
        "status: active\n"
        "category: security\n"
        "invariants:\n"
        "  - id: INV-PAY-GUARD\n"  # eidos:fixture
        "    rule: >\n"
        "      Enforce idempotent payment capture.\n"
        "    test_binding: tests/test_pay.py::test_rule\n"
        "---\n"
        "= Payment Policy\n",
        encoding="utf-8",
    )
    base_sha = _git_init_and_commit(zero_repo, "zero blob and folded invariant")

    # Create delta modifying SYS-ACME (currently 0-byte!) and INV-PAY-GUARD with an empty expect sub-dict  # eidos:fixture
    dlt_zero = zero_repo / "eidos" / "deltas" / "dlt-2026-001-verify-1111.adoc"
    dlt_zero.write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001-VERIFY-1111\n"
        "title: Verify Baseline\n"
        "status: approved\n"
        "intent:\n"
        "  kind: bug\n"
        "  motivation: Test 0-byte and folded INV baseline.\n"
        "mutations:\n"
        "  - operation: modify\n"
        "    target: eidos/system.adoc\n"
        "  - operation: modify\n"
        "    target: INV-PAY-GUARD\n"  # eidos:fixture
        "    expect:\n"
        "      frontmatter: {}\n"
        "vcs:\n"
        "  branch: main\n"
        f"  base_commit: {base_sha}\n"
        "---\n"
        "= Delta\n",
        encoding="utf-8",
    )
    # Neither 0-byte system.adoc nor folded INV-PAY-GUARD was modified yet -> BOTH must fail UNMODIFIED!  # eidos:fixture
    ok_before, _, rep_before = verify_delta_mutations(zero_repo / "eidos", "DLT-2026-001")
    assert ok_before is False and rep_before is not None
    assert [m.status for m in rep_before.mutations] == ["UNMODIFIED", "UNMODIFIED"]

    # Now populate system.adoc and update INV-PAY-GUARD -> BOTH must pass MODIFIED!  # eidos:fixture
    (zero_repo / "eidos" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-PAY\ntitle: Pay\nstatus: active\narchetypes: [service]\n---\n= Pay\n",
        encoding="utf-8",
    )
    (zero_repo / "eidos" / "policies" / "pol-pay.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-PAY\n"
        "title: Payment Policy\n"
        "status: active\n"
        "category: security\n"
        "invariants:\n"
        "  - id: INV-PAY-GUARD\n"  # eidos:fixture
        "    rule: Enforce strict idempotent payment capture with replay tokens.\n"
        "    test_binding: tests/test_pay.py::test_rule\n"
        "---\n"
        "= Payment Policy\n",
        encoding="utf-8",
    )
    idx_zero = get_architectural_index(eidos_dir=zero_repo / "eidos", repo_root=zero_repo)
    try:
        idx_zero.get_spec_catalog(eidos_dir=zero_repo / "eidos", bypass_debounce=True)
        # Colliding working-tree filename + unsafe flag-like base_commit must never break or inject git options
        decoy_path = zero_repo / f"{base_sha}:eidos" / "system.adoc"
        decoy_path.parent.mkdir(parents=True, exist_ok=True)
        decoy_path.write_text("decoy\n", encoding="utf-8")
        ok_after, _, rep_after = verify_delta_mutations(zero_repo / "eidos", "DLT-2026-001")
        decoy_path.unlink()
        decoy_path.parent.rmdir()
        assert ok_after is True and rep_after is not None
        assert [m.status for m in rep_after.mutations] == ["MODIFIED", "MODIFIED"]

        pwn_delta_out = tmp_path / "pwn_delta_out.txt"
        dlt_unsafe = zero_repo / "eidos" / "deltas" / "dlt-2026-002-unsafe-2222.adoc"
        dlt_unsafe.write_text(
            dlt_zero.read_text(encoding="utf-8")
            .replace("DLT-2026-001-VERIFY-1111", "DLT-2026-002-UNSAFE-2222")
            .replace(f"base_commit: {base_sha}", f"base_commit: --output={pwn_delta_out}"),
            encoding="utf-8",
        )
        verify_delta_mutations(zero_repo / "eidos", "DLT-2026-002")
        assert not pwn_delta_out.exists()
        dlt_unsafe.unlink()
    finally:
        idx_zero.close()

    # 7. M31(d): archive_explorations & archive_deltas refuse symlinks and disambiguate colliding filenames
    exp_dir = zero_repo / "eidos" / "explorations"
    exp_arch = exp_dir / "archive"
    exp_arch.mkdir(parents=True, exist_ok=True)
    (exp_arch / "spike.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: First Spike\nstatus: adopted\n---\n= Exploration: First Spike\n",
        encoding="utf-8",
    )
    (exp_dir / "spike.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-002\ntitle: Second Spike\nstatus: adopted\n---\n= Exploration: Second Spike\n",
        encoding="utf-8",
    )
    arch_res = archive_explorations(zero_repo / "eidos", keep_recent=0)
    assert arch_res["archived_ids"] == ["EXP-2026-002"]
    assert parse_spec_file(exp_arch / "spike.adoc").doc_id == "EXP-2026-001"
    assert any(parse_spec_file(p).doc_id == "EXP-2026-002" for p in exp_arch.glob("*.adoc") if p.name != "spike.adoc")

    sym_dlt_arch = zero_repo / "eidos" / "deltas" / "archive"
    os.symlink(tmp_path, sym_dlt_arch)
    with pytest.raises(ValueError, match="symbolic link"):
        _resolve_safe_archive_dest(sym_dlt_arch, "d.adoc", "DLT-2026-001", create_dir=False)
    with pytest.raises(ValueError, match="symbolic link"):
        archive_deltas(zero_repo / "eidos", keep_recent=0, include_explorations=False)
    sym_dlt_arch.unlink()
    sym_fallback = exp_arch / "exp-2026-099.adoc"
    os.symlink(tmp_path / "outside_fb.adoc", sym_fallback)
    alt_resolved = _resolve_safe_archive_dest(exp_arch, "spike.adoc", "EXP-2026-099", create_dir=False)
    assert alt_resolved != sym_fallback and alt_resolved.parent == exp_arch
    sym_fallback.unlink()
    with pytest.raises(ValueError, match="Invalid archive filename"):
        _resolve_safe_archive_dest(exp_arch, "../escape.adoc", "EXP-2026-009", create_dir=False)
    assert (
        _resolve_safe_archive_dest(exp_arch, "spike.adoc", "EXP-2026-001", create_dir=False) == exp_arch / "spike.adoc"
    )
    sym_spike = exp_arch / "sym-spike.adoc"
    os.symlink(tmp_path / "outside_exp.adoc", sym_spike)
    with pytest.raises(ValueError, match="symbolic link"):
        _resolve_safe_archive_dest(exp_arch, "sym-spike.adoc", "EXP-2026-010", create_dir=False)
    sym_spike.unlink()

    # Parent symlink rejection on eidos/explorations and eidos/deltas
    sym_parent_eidos = tmp_path / "sym_parent_eidos"
    sym_parent_eidos.mkdir(parents=True, exist_ok=True)
    os.symlink(tmp_path, sym_parent_eidos / "explorations")
    with pytest.raises(ValueError, match="symbolic link"):
        archive_explorations(sym_parent_eidos, keep_recent=0)
    (sym_parent_eidos / "explorations").unlink()
    os.symlink(tmp_path, sym_parent_eidos / "deltas")
    with pytest.raises(ValueError, match="symbolic link"):
        archive_deltas(sym_parent_eidos, keep_recent=0, include_explorations=False)
    (sym_parent_eidos / "deltas").unlink()

    # 8. M31(e): AuditEngine._classify_occurrence anchored path matching & dot-directory preservation
    auditor = AuditEngine(zero_repo / "eidos")
    allowed = [
        {"path": "./.github/workflows/", "reason": "CI workflow reference"},
        {"path": "api", "reason": "Top-level api dir only"},
    ]
    f_ci = auditor._classify_occurrence(
        rel_path=Path(".github/workflows/ci.yml"),
        line_number=3,
        line_text="uses CMP-OLD",
        matched_term="CMP-OLD",
        delta_rel=Path("eidos/deltas/dlt-2026-099.adoc"),
        allowed_reasons=allowed,
        prev_line="",
    )
    assert f_ci.is_approved is True

    f_unanchored = auditor._classify_occurrence(
        rel_path=Path("src/capital/billing.py"),
        line_number=5,
        line_text="CMP-OLD",
        matched_term="CMP-OLD",
        delta_rel=Path("eidos/deltas/dlt-2026-099.adoc"),
        allowed_reasons=allowed,
        prev_line="",
    )
    assert f_unanchored.is_approved is False

    # 9. L10: delete_spec & delete_delta protect relative Path("eidos") root; discover_repository_blueprint skips broken symlinks
    del_repo = tmp_path / "del_repo"
    (del_repo / "eidos").mkdir(parents=True)
    (del_repo / "eidos" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DEL\ntitle: Del\nstatus: draft\narchetypes: [cli]\n---\n= Del\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(del_repo)
    ok_del, _, _ = delete_spec(Path("eidos"), "SYS-DEL", force=True)
    assert ok_del is True
    assert (del_repo / "eidos").is_dir()

    dlt_created = create_delta(Path("eidos"), title="Temp Delta", kind="bug", slug_suffix=True)
    ok_dlt_del, _, _ = delete_delta(Path("eidos"), dlt_created.stem, force=True)
    assert ok_dlt_del is True
    assert (del_repo / "eidos").is_dir()

    for broken_manifest in ("package.json", "pyproject.toml", "Cargo.toml", "go.mod", "pom.xml", "Billing.csproj"):
        os.symlink(del_repo / "missing_target", del_repo / broken_manifest)
    blueprint = discover_repository_blueprint(del_repo, del_repo / "eidos")
    assert blueprint["containers"] == []


def test_inv_plugin_installer_and_semver_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING across H23c and M32(a)-(c)."""
    # 1. H23c: _update_project_aider_conf preserves 0-indented items and missing trailing newline
    aider_conf = tmp_path / ".aider.conf.yml"
    aider_conf.write_text("read:\n- CONVENTIONS.md", encoding="utf-8")
    _update_project_aider_conf(aider_conf, "AGENTS.md")
    raw_aider = aider_conf.read_text(encoding="utf-8")
    assert raw_aider == "read:\n- CONVENTIONS.md\n- AGENTS.md\n"
    assert safe_load_yaml(raw_aider) == {"read": ["CONVENTIONS.md", "AGENTS.md"]}

    # 2. M32(a): project_claude_import_block handles malformed markers cleanly and ignores fenced @AGENTS.md examples
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text("<!-- eidos:begin claude-import -->\nmissing end marker\n", encoding="utf-8")
    malformed_res = project_claude_import_block(tmp_path)
    assert malformed_res is not None and malformed_res.status is BlockStatus.MALFORMED

    claude_md.write_text("# Team Notes\n\n```markdown\n@AGENTS.md\n```\n", encoding="utf-8")
    appended_res = project_claude_import_block(tmp_path)
    assert appended_res is not None and appended_res.status is BlockStatus.APPENDED
    assert "<!-- eidos:begin claude-import" in claude_md.read_text(encoding="utf-8")

    # 3. M32(b): Custom-target local-edit/symlink guards and --copy reconciliation around external skills install
    ext_repo = tmp_path / "ext_repo"
    ext_repo.mkdir()
    bundle_dir = locate_plugin_bundle()
    bundled_skill_md = (bundle_dir / "skills" / "eidos" / "SKILL.md").read_text(encoding="utf-8")

    # (i) Local modification in custom target (.claude/skills/eidos/SKILL.md) skips run_external_skills_add when force=False
    custom_claude_skill = ext_repo / ".claude" / "skills" / "eidos"
    custom_claude_skill.mkdir(parents=True)
    (custom_claude_skill / "SKILL.md").write_text("# Locally customized skill\n", encoding="utf-8")
    ext_called = False

    def _forbid_ext_call(*_a: object, **_kw: object) -> bool:
        nonlocal ext_called
        ext_called = True
        return True

    monkeypatch.setattr("eidos.plugin.installer.run_external_skills_add", _forbid_ext_call)
    res_preserved = install_plugin(
        target=PluginInstallTarget.CLAUDE,
        project_dir=ext_repo,
        force=False,
        copy=True,
        allow_external_cli=True,
    )
    assert ext_called is False
    assert "locally modified" in res_preserved[0].message

    # (ii) Fresh --copy install where external npx skills writes outdated SKILL.md + stale file into both .agents and .claude
    fresh_repo = tmp_path / "fresh_copy_repo"
    fresh_repo.mkdir()

    def _fake_external_copy(root: Path, _targets: object, *, copy: bool, allow_external_cli: bool) -> bool:
        assert copy is True and allow_external_cli is True
        for rel_dir in (".agents/skills/eidos", ".claude/skills/eidos"):
            d = root / rel_dir
            d.mkdir(parents=True, exist_ok=True)
            (d / "SKILL.md").write_text(
                '---\nname: eidos\ndescription: "Old"\nmetadata:\n  version: "0.0.1"\n---\n# Old\n',
                encoding="utf-8",
            )
            (d / "stale_upstream_only.md").write_text("stale\n", encoding="utf-8")
            (d / "stale_subdir").mkdir(exist_ok=True)
            (d / "stale_subdir" / "extra.md").write_text("stale\n", encoding="utf-8")
            sym_stale = d / "stale_link.md"
            if not sym_stale.exists() and not sym_stale.is_symlink():
                os.symlink(root / "nonexistent_target.md", sym_stale)
        return True

    monkeypatch.setattr("eidos.plugin.installer.run_external_skills_add", _fake_external_copy)
    res_copy = install_plugin(
        target=PluginInstallTarget.CLAUDE,
        project_dir=fresh_repo,
        force=False,
        copy=True,
        allow_external_cli=True,
    )
    assert "locally modified" not in res_copy[0].message
    assert (fresh_repo / ".claude" / "skills" / "eidos" / "SKILL.md").read_text(encoding="utf-8") == bundled_skill_md
    assert not (fresh_repo / ".claude" / "skills" / "eidos" / "stale_upstream_only.md").exists()
    assert not (fresh_repo / ".agents" / "skills" / "eidos" / "stale_upstream_only.md").exists()

    # 4. M32(c): PEP 440 pre-release, dev, compound pre-release dev, and zero-padded SemVer ordering
    ordered_pep440 = [
        "1.0.0.dev0",
        "1.0.0.dev1",
        "1.0.0.dev02",
        "1.0.0.dev5",
        "1.0.0.dev10",
        "1.0.0a0.dev1",
        "1.0.0a0",
        "1.0.0a1.dev1",
        "1.0.0a1.dev3",
        "1.0.0-alpha.1",
        "1.0.0a2",
        "1.0.0b0.dev1",
        "1.0.0b0",
        "1.0.0b1.dev1",
        "1.0.0-beta.1",
        "1.0.0beta2",
        "1.0.0rc0.dev1",
        "1.0.0rc0",
        "1.0.0rc1.dev2",
        "1.0.0rc1",
        "1.0.0rc2",
        "1.0.0",
    ]
    comparable = [_to_comparable_semver(v) for v in ordered_pep440]
    assert all(c is not None for c in comparable)
    for idx in range(len(comparable) - 1):
        left = comparable[idx]
        right = comparable[idx + 1]
        assert left is not None and right is not None
        assert compare_semver(left, right) == -1, (
            f"Expected {ordered_pep440[idx]} ({left}) < {ordered_pep440[idx + 1]} ({right})"
        )

    assert _to_comparable_semver("1.0.0-alpha.1") == _to_comparable_semver("1.0.0-a1")
    assert _to_comparable_semver("1.0.0-a1") == _to_comparable_semver("1.0.0a01")
    assert _to_comparable_semver("1.0.0c1") == _to_comparable_semver("1.0.0rc1")
    assert _to_comparable_semver("0.29.1.dev1+g1234") == "0.29.1-dev.1"
    assert normalize_to_semver("01.1.0") is None
    t_semver = time.perf_counter()
    assert normalize_to_semver("1.0.0" + "rc" * 40 + "!") is None
    assert (time.perf_counter() - t_semver) < 0.1

    import eidos

    for raw_pkg_ver, expected_rel_ver in (
        ("0.29.0a1", "0.29.0-a.1"),
        ("0.29.0a1.dev2", "0.29.0-a.1"),
        ("0.29.1.dev3", "0.29.0"),
        ("0.29.0.dev3", "0.29.0-dev.3"),
    ):
        monkeypatch.setattr(eidos, "__version__", raw_pkg_ver)
        assert get_cli_release_semver() == expected_rel_ver
