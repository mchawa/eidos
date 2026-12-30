"""Executable invariants and regression tests for spec validation, parity, core deduplication, and plugin onboarding.

Covers INV-SPEC-VALIDATION-AND-PARITY-HARDENING, INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING,
INV-CORE-SHARED-PRIMITIVES-DEDUP, and INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP.
"""

from __future__ import annotations

import ast
import os
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from eidos.core.lifecycle.archiver import archive_deltas, archive_explorations
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import (
    resolve_safe_archive_dest,
    unlink_spec_with_ref_check_and_prune_parent,
)
from eidos.core.lifecycle.delta_engine import create_delta, delete_delta, set_delta_status
from eidos.core.lifecycle.delta_verifier import _strip_spec_comments
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import (
    _load_normalized_spec_embeddings,
    add_memory,
    archive_memory,
    detect_memory_overlaps,
    promote_memory,
    update_memory,
    verify_memory,
)
from eidos.core.spec.boundary_validator import evaluate_import_boundaries
from eidos.core.spec.contracts.cli import verify_cli_contract_commands_multi
from eidos.core.spec.contracts.parity import ContractParityValidator
from eidos.core.spec.contracts.schema import (
    collect_protocol_source_files,
    iter_contract_interface_sections,
    iter_section_lines_with_auth_column,
    load_contract_mapping_file,
    strip_c_comments,
    strip_fenced_code_blocks,
    verify_avro_contract,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_signalr_hub_methods_ast,
    _strip_c_comments,
    extract_json_rpc_methods_from_text,
    extract_mcp_symbols_from_text,
    find_auth_contradictions,
    verify_code_interface_contract,
    verify_polyglot_cli_contract,
    verify_websocket_contract,
)
from eidos.core.spec.mermaid_validator import (
    _validate_mermaid_structural,
    extract_mermaid_blocks,
    resolve_spec_line_offset,
)
from eidos.core.spec.models import SpecDocument, ValidationReport, infer_entity_type_from_path
from eidos.core.spec.parser import (
    dump_spec_document,
    extract_frontmatter,
    extract_markdown_section_summary,
    is_root_system_spec_file,
    parse_spec_file,
    resolve_local_schema_ref,
    scan_markdown_h2_sections,
    split_yaml_inline_comment,
    strip_markdown_comments,
)
from eidos.core.spec.surface_validator import (
    PUBLIC_SURFACE_EXTRACTOR_VERSION,
    PublicSurfaceValidator,
    resolve_all_source_paths,
    resolve_source_path,
)
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import (
    EidosConfig,
    WorkspaceConfig,
    WorkspaceTestsConfig,
    expand_brace_globs,
    has_brace_glob,
    init_config_file,
    parse_first_brace_group,
)
from eidos.core.workspace.project import (
    atomic_write_bytes,
    check_not_symlink,
    discover_container_package_paths,
    discover_nested_subproject_prefixes,
    discover_polyglot_test_files,
    is_shallow_git_repository,
    is_test_binding_path_allowed,
    parse_test_binding,
    read_git_head_sha,
    resolve_git_dirs,
    resolve_spec_and_repo_roots,
    scope_git_paths_to_subproject,
)
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import BlockStatus, remove_managed_block, upsert_managed_block
from eidos.plugin.version import (
    _to_comparable_semver,
    compare_semver,
    find_installed_eidos_skill,
    get_cli_release_semver,
    normalize_to_semver,
    read_skill_version_metadata,
    resolve_plugin_root,
)
from tests._helpers import commit_all, git_stdout, init_git_repo, run_git, write_text
from tests._helpers import make_contract_doc as _make_contract_doc


def _git_init_with_commit(repo_root: Path) -> str:
    init_git_repo(repo_root, user_name="Acme Dev", user_email="dev@acme.test")
    write_text(repo_root / "README.md", "# Acme\n")
    return commit_all(repo_root, "initial")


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
        "# Proto\n\n* `service BillingService`\n* `rpc ChargeCard`\n* `message ChargeReq`\n* `message ChargeRes`\n",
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
        "# CLI\n\n"
        "## Commands\n"
        "### `status`\n"
        "### `audit-log`\n"
        "### `sync-ledger`\n"
        "### `ping-check`\n"
        "### `users`\n"
        "* **Sub-commands**:\n"
        "  - `users create-user`\n"
        "### `orders`\n"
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
        cli_body + "### `nonexistent-cmd`\n",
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
    cmp_ok_path = surf_repo / "eidos" / "architecture" / "components" / "billing.md"
    cmp_ok_path.write_text(
        "---\n"
        "type: tech/component\n"
        "id: CMP-BILLING\n"
        "title: Billing\n"
        "container: CNT-API\n"
        "status: active\n"
        "source_path: src/billing.py\n"
        "---\n"
        "# Billing\n\n"
        "## Public Surface\n"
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
        cmp_leak = surf_repo / "eidos" / "architecture" / "components" / "leak.md"
        cmp_leak.write_text(
            "---\n"
            "type: tech/component\n"
            "id: CMP-LEAK\n"
            "title: Leak\n"
            "container: CNT-API\n"
            "status: active\n"
            "source_path: src/billing.py\n"
            "---\n"
            f"# Leak\n\n## Public Surface\n* `{leaked_sym}`\n",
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

    # 6. H20: Doc-relative .md paths in boundary_validator
    bnd_repo = tmp_path / "bnd_repo"
    init_repository(bnd_repo, title="Boundary Repo")
    bnd_eidos = bnd_repo / "eidos"
    (bnd_repo / "src" / "api").mkdir(parents=True)
    (bnd_repo / "src" / "worker").mkdir(parents=True)
    (bnd_repo / "src" / "api" / "handler.py").write_text("from worker.jobs import enqueue\n", encoding="utf-8")
    (bnd_repo / "src" / "worker" / "jobs.py").write_text("def enqueue() -> None:\n    pass\n", encoding="utf-8")
    cnt_api = bnd_eidos / "architecture" / "containers" / "cnt-api.md"
    cnt_worker = bnd_eidos / "architecture" / "containers" / "cnt-worker.md"
    cnt_api.parent.mkdir(parents=True, exist_ok=True)
    cnt_worker.write_text(
        "---\ntype: tech/container\nid: CNT-WORKER\ntitle: Worker\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/worker\n---\n# Worker\n",
        encoding="utf-8",
    )
    cnt_api.write_text(
        "---\ntype: tech/container\nid: CNT-API\ntitle: API\nstatus: active\n"
        "container_type: service\nruntime: Python\nsource_path: src/api\n"
        "import_boundary:\n  allow: [CNT-WORKER]\n  deny: [./cnt-worker.md]\n---\n# API\n",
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
        "import_boundary:\n  deny: [cnt-worker.md]\n---\n# API\n",
        encoding="utf-8",
    )
    cmp_api = bnd_eidos / "architecture" / "components" / "cmp-api.md"
    cmp_api.parent.mkdir(parents=True, exist_ok=True)
    cmp_api.write_text(
        "---\ntype: tech/component\nid: CMP-API\ntitle: API Handler\n"
        "container: ../containers/cnt-api.md\nstatus: active\nsource_path: src/api/handler.py\n"
        "import_boundary:\n  deny: [../containers/cnt-worker.md]\n---\n# API Handler\n",
        encoding="utf-8",
    )
    violations, _ = evaluate_import_boundaries(bnd_eidos, repo_root=bnd_repo)
    rules_hit = {(v["source"], v["target"], v["rule"]) for v in violations}
    assert ("CNT-API", "CNT-WORKER", "CNT-API.import_boundary.deny") in rules_hit
    assert ("CMP-API", "CNT-WORKER", "CMP-API.import_boundary.deny") in rules_hit

    # 7. M29: Mermaid line offset (BOM + block scalar --- + blank line after ---) and structural fallback
    merm_adoc = tmp_path / "bom_mermaid.md"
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
        "# Acme\n"  # line 11
        "```mermaid\n"  # line 12
        "flowchart TD\n"  # line 13 <- exact start of diagram content!
        "  A --> B\n"  # line 14
        "```\n",
        encoding="utf-8",
    )
    parsed_merm = parse_spec_file(merm_adoc)
    m_blocks = extract_mermaid_blocks(parsed_merm.body)
    assert len(m_blocks) == 1
    assert resolve_spec_line_offset(merm_adoc, m_blocks[0].body_line) == 13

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
        "# GQL\n\n* `listInvoices`\n* `healthCheck`\n* `payInvoice`\n",
    )
    gql_rep = ValidationReport()
    ContractParityValidator()._verify_graphql_contract(gql_doc, gql_file, gql_rep)
    assert gql_rep.broken_references == []

    fenced_sample = (
        "Keep before\n````\ninside 4-tick\n```\nstill inside\n````\n"
        "Keep middle\n~~~~\n```json\n{}\n```\n~~~~\nKeep after\n"
    )
    stripped_fences = strip_fenced_code_blocks(fenced_sample)
    assert "Keep before" in stripped_fences and "Keep middle" in stripped_fences and "Keep after" in stripped_fences
    assert "still inside" not in stripped_fences and "{}" not in stripped_fences

    sec_chunks = iter_contract_interface_sections(
        "Preamble `record ValidRec`\n\n## Interface\n* `record ValidRec`\n\n## Non-Goals\n### Legacy V1\n* `record PhantomLegacy`\n"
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
        tmp_path, "CTR-RPC", "json_rpc_stdio", "rpc_server.py", "# RPC\n\n* `compute_tax`\n* `billing.quote`\n"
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
        "# Avro\n\n`record InvoicePaid`\n\n| Type | Name | Description |\n| --- | --- | --- |\n| string | invoice_id | ID |\n| long | amount_cents | Cents |\n",
    )
    avro_rep = ValidationReport()
    verify_avro_contract(avro_doc, avro_file, avro_rep)
    assert avro_rep.broken_references == []
    avro_type_col_doc = _make_contract_doc(
        tmp_path,
        "CTR-AVRO-TYPECOL",
        "avro",
        "event.avsc",
        "# Avro\n\n| Type | Description |\n| --- | --- |\n| InvoicePaid | Paid event |\n| invoice_id | ID |\n| amount_cents | Cents |\n",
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
        "# Interfaces\n\n* `InvoiceId`\n* `BillingGateway`\n* `submitInvoice`\n* `IBilling`\n* `CaptureAsync`\n* `LedgerApi`\n* `postEntry`\n",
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
        '# WS\n\n* `BroadcastOrder` — `[Authorize(Policy = "AdminOnly", Roles = "Admin")]`\n',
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
    php_cmp = surf_repo / "eidos" / "architecture" / "components" / "php-billing.md"
    php_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-PHP-BILLING\ntitle: PHP Billing\ncontainer: CNT-API\n"
        "status: active\nsource_path: src/EmptyBilling.php\n---\n"
        "# PHP Billing\n\n## Public Surface\n* `App\\Billing\\Invoice::create()`\n",
        encoding="utf-8",
    )
    php_rep = ValidationReport()
    psv._verify_entity_public_surface(parse_spec_file(php_cmp), surf_repo, surf_repo / "eidos", php_rep)
    assert any("App\\Billing\\Invoice::create" in e for e in php_rep.broken_references)

    assert infer_entity_type_from_path("") is None
    assert infer_entity_type_from_path("./") is None
    assert infer_entity_type_from_path("./domains/clients/domain.md") == ("DOM-", "product/domain", "DOM-CLIENTS")
    assert infer_entity_type_from_path("domains/contracts/capabilities/cap-sign.md") == (
        "CAP-",
        "product/capability",
        "CAP-SIGN",
    )
    assert infer_entity_type_from_path("/workspaces/clients/myrepo/eidos/domains/auth/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/specs/domains/auth/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-AUTH",
    )
    assert infer_entity_type_from_path("/workspaces/memory/myrepo/specs/domains/memory/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-MEMORY",
    )
    assert infer_entity_type_from_path("domains/memory/domain.md") == (
        "DOM-",
        "product/domain",
        "DOM-MEMORY",
    )
    assert infer_entity_type_from_path("design/systems/brand/components/btn.md") == (
        "UIC-",
        "design/ui-component",
        "UIC-BTN",
    )
    assert infer_entity_type_from_path("design/clients/web/screens/home.md") == (
        "SCR-",
        "design/screen",
        "SCR-HOME",
    )
    assert infer_entity_type_from_path("design/flows/checkout.md") == ("FLOW-", "design/flow", "FLOW-CHECKOUT")
    assert infer_entity_type_from_path("systems/brand/components/card.md") == (
        "UIC-",
        "design/ui-component",
        "UIC-CARD",
    )
    assert infer_entity_type_from_path("systems/brand/system.md") == ("DS-", "design/system", "DS-BRAND")
    assert infer_entity_type_from_path("clients/web/client.md") == ("CLT-", "design/client", "CLT-WEB")
    assert infer_entity_type_from_path("components/billing.md") == ("CMP-", "tech/component", "CMP-BILLING")
    assert infer_entity_type_from_path("containers/api.md") == ("CNT-", "tech/container", "CNT-API")
    assert infer_entity_type_from_path("contracts/cli.md") == ("CTR-", "tech/contract", "CTR-CLI")
    assert infer_entity_type_from_path("capabilities/pay.md") == ("CAP-", "product/capability", "CAP-PAY")

    dumped_crlf = dump_spec_document({"type": "product/system", "id": "SYS-ACME"}, "\r\n\r\n# Acme\r\n")
    assert "---\n# Acme\r\n" in dumped_crlf


def test_inv_plugin_installer_and_semver_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-PLUGIN-INSTALLER-AND-SEMVER-HARDENING across CMP-AGENT-ONBOARDING managed blocks, symlink containment, and PEP 440 SemVer ordering."""
    # 1. project_claude_import_block handles malformed markers cleanly and ignores fenced @AGENTS.md examples
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text("<!-- eidos:begin claude-import -->\nmissing end marker\n", encoding="utf-8")
    malformed_res = project_claude_import_block(tmp_path)
    assert malformed_res is not None and malformed_res.status is BlockStatus.MALFORMED

    claude_md.write_text("# Team Notes\n\n```markdown\n@AGENTS.md\n```\n", encoding="utf-8")
    appended_res = project_claude_import_block(tmp_path)
    assert appended_res is not None and appended_res.status is BlockStatus.APPENDED
    assert "<!-- eidos:begin claude-import" in claude_md.read_text(encoding="utf-8")

    # 2. project_agents_md_block handles malformed markers without overwriting even on force=True
    agents_md = tmp_path / "AGENTS.md"
    bad_agents = "<!-- eidos:begin agents-md -->\ndangling\n"
    agents_md.write_text(bad_agents, encoding="utf-8")
    mal_agents = project_agents_md_block(tmp_path, force=True)
    assert mal_agents is not None and mal_agents.status is BlockStatus.MALFORMED
    assert agents_md.read_text(encoding="utf-8") == bad_agents

    # 3. find_installed_eidos_skill enforces symlink containment (rejecting escaping parent/leaf symlinks)
    if os.name != "nt":
        sym_repo = tmp_path / "sym_skill_repo"
        outside_skill = tmp_path / "outside_skill" / "eidos"
        outside_skill.mkdir(parents=True)
        (outside_skill / "SKILL.md").write_text(
            '---\nname: eidos\ndescription: Outside\nmetadata:\n  version: "4.0.0"\n---\n',
            encoding="utf-8",
        )
        (sym_repo / ".agents" / "skills").mkdir(parents=True)
        (sym_repo / ".agents" / "skills" / "eidos").symlink_to(outside_skill)
        assert find_installed_eidos_skill(sym_repo) is None

    # 4. PEP 440 pre-release, dev, compound pre-release dev, and zero-padded SemVer ordering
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


def test_inv_core_shared_primitives_dedup(tmp_path: Path) -> None:
    """Verify INV-CORE-SHARED-PRIMITIVES-DEDUP across SpecParser, DomainModels, RepoConfig, ProjectResolver, PublicSurfaceValidator, and ContractParityValidator."""
    # 1. Root system.md detection excludes memory/ and nested design/systems/*/system.md
    root_sys = tmp_path / "eidos" / "system.md"
    dot_spec_sys = tmp_path / ".spec" / "system.md"
    mem_sys = tmp_path / "eidos" / "memory" / "system.md"
    mem_arch_sys = tmp_path / "eidos" / "memory" / "archive" / "system.md"
    design_sys = tmp_path / "eidos" / "design" / "systems" / "acme" / "system.md"
    design_named_eidos = tmp_path / "eidos" / "design" / "systems" / "eidos" / "system.md"

    for p in (root_sys, dot_spec_sys, mem_sys, mem_arch_sys, design_sys, design_named_eidos):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")

    assert is_root_system_spec_file(root_sys) is True
    assert is_root_system_spec_file(dot_spec_sys) is True
    assert is_root_system_spec_file(mem_sys) is False
    assert is_root_system_spec_file(mem_arch_sys) is False
    assert is_root_system_spec_file(design_sys) is False
    assert is_root_system_spec_file(design_named_eidos) is False
    assert is_root_system_spec_file(tmp_path / "eidos" / "architecture" / "arch.md") is False

    # Empty root system.md hydrates SYS-UNINITIALIZED; empty nested system.md reports missing frontmatter
    assert parse_spec_file(root_sys).doc_id == "SYS-UNINITIALIZED"
    nested_doc = parse_spec_file(mem_sys)
    assert nested_doc.doc_type == "unknown"
    assert nested_doc.errors

    # Subdir entity inference parity across spec-root-relative and nested paths
    assert (infer_entity_type_from_path("memory/mem-cache-rule-1234.md") or ())[:2] == ("MEM-", "agent/memory")
    assert (infer_entity_type_from_path("eidos/memory/mem-cache-rule-1234.md") or ())[:2] == ("MEM-", "agent/memory")
    assert (infer_entity_type_from_path("domains/memory/domain.md") or ())[:2] == ("DOM-", "product/domain")
    assert (infer_entity_type_from_path("design/clients/web/screens/orders.md") or ())[:2] == ("SCR-", "design/screen")

    # 2. Brace-glob parsing & bounded linear-time deduplicated expansion
    assert parse_first_brace_group("src/{billing,ledger}/api.py") == (4, 19, ["billing", "ledger"])
    assert parse_first_brace_group("src/{unclosed/api/{a,b}.py") == (18, 22, ["a", "b"])
    assert parse_first_brace_group("src/[id]/page.tsx") is None
    assert has_brace_glob("src/{a,b}.py") is True
    assert has_brace_glob("src/{single}.py") is False
    assert expand_brace_globs("src/{unclosed/{a,b}.py") == ["src/{unclosed/a.py", "src/{unclosed/b.py"]
    assert expand_brace_globs("{a,a}" * 30) == ["a" * 30]

    # 3. Cycle-safe local #/$defs schema reference resolution merging sibling keys
    defs = {
        "a": {"$ref": "#/$defs/b", "description": "from-a"},
        "b": {"$ref": "#/$defs/c", "type": "string"},
        "c": {"$ref": "#/$defs/a", "minLength": 1},
    }
    resolved_ref = resolve_local_schema_ref({"$ref": "#/$defs/a", "title": "Leaf"}, defs)
    assert resolved_ref["title"] == "Leaf"
    assert resolved_ref["description"] == "from-a"
    assert resolved_ref["type"] == "string"
    assert resolved_ref["minLength"] == 1

    # 4. Fence-aware Markdown comment stripping, H2 scanning, and section summary extraction
    md_body = (
        "# Spec: Billing\n\n"
        "Preamble https://acme.example/api//v1 stays intact.\n"
        "<!-- Single-line HTML comment removed -->\n"
        "<!--\n"
        "## Hidden Comment Heading\n"
        "-->\n\n"
        "## Problem Statement\n"
        "```python\n"
        "## Not A Heading Inside Listing\n"
        "x = 1\n"
        "```\n"
        "First prose line\n"
        "continues cleanly.\n\n"
        "Second paragraph.\n\n"
        "## Architectural Boundary\n"
        "Non-interface prose.\n"
    )
    stripped = strip_markdown_comments(md_body)
    assert "https://acme.example/api//v1" in stripped
    assert "Single-line HTML comment" not in stripped
    assert "Hidden Comment Heading" not in stripped

    sections, has_h2 = scan_markdown_h2_sections(stripped)
    assert has_h2 is True
    assert [h for h, _ in sections] == ["", "Problem Statement", "Architectural Boundary"]
    raw_sections, raw_has_h2 = scan_markdown_h2_sections(md_body)
    assert raw_has_h2 is True
    assert [h for h, _ in raw_sections] == ["", "Problem Statement", "Architectural Boundary"]
    assert extract_markdown_section_summary(md_body, r"problem\s+statement") == "First prose line continues cleanly."
    full_sec = extract_markdown_section_summary(md_body, r"problem\s+statement", first_paragraph_only=False)
    assert "Second paragraph." in full_sec

    bullet_only_body = (
        "# Exploration\n\n"
        "```yaml\n"
        "**Context:** ignored inside code fence\n"
        "```\n\n"
        "- **Context:** Chosen architecture summary.\n"
    )
    assert (
        extract_markdown_section_summary(bullet_only_body, r"summary", bullet_label_pattern=r"context")
        == "Chosen architecture summary."
    )

    # Fence-aware strip_markdown_comments preserves comments inside fenced/inline code and strips HTML comments outside
    verbatim_and_unclosed_md = (
        "# Spec: Verbatim & Unclosed Delimiters\n\n"
        "## Code Listing\n"
        "```csharp\n"
        "<!-- keep fenced HTML comment -->\n"
        "const int x = 1;\n"
        "```\n"
        "```ts\n"
        "// keep markdown fenced comment\n"
        "```\n"
        "<!-- strip comment outside code -->\n"
        "Visible prose example with `<!-- inline code comment -->`.\n\n"
        "## Trailing Section\n"
        "Preserved after comment stripping.\n"
    )
    stripped_verbatim = strip_markdown_comments(verbatim_and_unclosed_md)
    assert "<!-- keep fenced HTML comment -->" in stripped_verbatim
    assert "// keep markdown fenced comment" in stripped_verbatim
    assert "`<!-- inline code comment -->`" in stripped_verbatim
    assert "strip comment outside code" not in stripped_verbatim
    assert "Visible prose example" in stripped_verbatim
    assert "Preserved after comment stripping." in stripped_verbatim

    v_sections, v_has_h2 = scan_markdown_h2_sections(verbatim_and_unclosed_md)
    assert v_has_h2 is True
    assert [h for h, _ in v_sections] == ["Code Listing", "Trailing Section"]
    assert extract_markdown_section_summary(verbatim_and_unclosed_md, r"trailing\s+section") == (
        "Preserved after comment stripping."
    )

    # 5. PublicSurfaceValidator derives _PROSE_ENTITY_PREFIXES from ENTITY_ID_PREFIXES (including MEM)
    assert "MEM" in PublicSurfaceValidator._PROSE_ENTITY_PREFIXES
    src_dir = tmp_path / "src" / "ledger"
    src_dir.mkdir(parents=True)
    mod_py = src_dir / "service.py"
    mod_py.write_text("def post_entry() -> bool:\n    return True\n", encoding="utf-8")
    assert resolve_source_path(tmp_path, tmp_path / "eidos", "src/{billing,ledger}/service.py") == mod_py
    assert resolve_all_source_paths(tmp_path, tmp_path / "eidos", "src/ledger/*.py") == [mod_py]

    cmp_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "components" / "ledger.md",
        frontmatter={
            "type": "tech/component",
            "id": "CMP-LEDGER",
            "title": "Ledger",
            "container": "CNT-BILLING",
            "status": "active",
            "source_path": "src/ledger/service.py",
        },
        body=(
            "# Component: Ledger\n\n"
            "## Key Responsibilities\n"
            "Honors `MEM-CACHE-RULE-1234.guidance` without emitting false prose symbol warnings.\n\n"
            "## Public Surface\n"
            "* `post_entry() -> bool`\n"
        ),
        doc_type="tech/component",
        doc_id="CMP-LEDGER",
    )
    surf_report = ValidationReport(documents=[cmp_doc])
    psv = PublicSurfaceValidator()
    repo_acc: dict[str, object] = {
        "symbols": set(),
        "classes": set(),
        "methods": set(),
        "methods_by_class": {},
        "bases_by_class": {},
        "parsed_files": set(),
    }
    psv._verify_entity_public_surface(cmp_doc, tmp_path, tmp_path / "eidos", surf_report, repo_symbol_acc=repo_acc)
    psv._verify_prose_symbol_drift([cmp_doc], tmp_path, tmp_path / "eidos", surf_report, repo_acc)
    assert surf_report.broken_references == []
    assert surf_report.warnings == []

    # 6. Single-H2 contract section preservation vs multi-H2 non-interface filtering
    single_h2 = "# Contract\n\n## Bounded Context API\n| `/orders` | GET |\n| --- | --- |\n"
    single_chunks = iter_contract_interface_sections(single_h2)
    assert len(single_chunks) == 1
    assert "/orders" in single_chunks[0]

    multi_h2 = (
        "# Contract\n\n"
        "## Endpoints\n"
        "| `/orders` | GET |\n| --- | --- |\n\n"
        "## Architectural Context\n"
        "Mentions `/legacy-ignored` only as background prose.\n"
    )
    multi_chunks = iter_contract_interface_sections(multi_h2)
    assert len(multi_chunks) == 1
    assert "/legacy-ignored" not in multi_chunks[0]

    # 7. Test-pruned rest_http directory scanning (excluding __tests__/, *Tests.cs, singular *Test.cs, *Test.java)
    api_dir = tmp_path / "services" / "orders"
    (api_dir / "__tests__").mkdir(parents=True)
    live_route = api_dir / "routes.py"
    live_route.write_text(
        "from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.get('/orders')\ndef list_orders():\n    return []\n",
        encoding="utf-8",
    )
    (api_dir / "__tests__" / "mock_routes.ts").write_text("app.get('/mock-only', handler);\n", encoding="utf-8")
    (api_dir / "OrdersControllerTest.cs").write_text(
        '[ApiController]\n[Route("test-only")]\npublic class OrdersControllerTest { [HttpGet] public void Get() {} }\n',
        encoding="utf-8",
    )
    (api_dir / "OrdersResourceTest.java").write_text(
        '@RestController\npublic class OrdersResourceTest { @GetMapping("/java-test") public void get() {} }\n',
        encoding="utf-8",
    )

    collected_files = collect_protocol_source_files(api_dir, frozenset({".py", ".ts", ".cs", ".java"}), skip_tests=True)
    assert collected_files == [live_route]

    rest_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "orders-http.md",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-ORDERS",
            "title": "Orders API",
            "provider": "CNT-BILLING",
            "protocol": "rest_http",
            "status": "active",
            "specification_file": "services/orders",
        },
        body="# Contract: Orders API\n\n## Endpoints\n* `GET /orders`\n",
        doc_type="tech/contract",
        doc_id="CTR-ORDERS",
    )
    cpv = ContractParityValidator()
    rest_report = ValidationReport(documents=[rest_doc])
    cpv._verify_contract_protocol("rest_http", rest_doc, api_dir, rest_report)
    assert rest_report.broken_references == []

    # 8. Headerless GFM pipe table row 1 auth contradiction detection on SignalR websocket contracts
    hub_cs = tmp_path / "OrdersHub.cs"
    hub_cs.write_text(
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n"
        "[Authorize]\n"
        "public class OrdersHub : Hub {\n"
        "    [AllowAnonymous]\n"
        "    public Task BroadcastOrder(string id) => Task.CompletedTask;\n"
        "}\n",
        encoding="utf-8",
    )
    ws_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "orders-ws.md",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-ORDERS-WS",
            "title": "Orders Hub",
            "provider": "CNT-BILLING",
            "protocol": "websocket",
            "status": "active",
            "specification_file": "OrdersHub.cs",
        },
        body=(
            "# Contract: Orders Hub\n\n"
            "## Hub Methods\n"
            "| Method | Auth |\n"
            "| --- | --- |\n"
            '| `BroadcastOrder` | `[Authorize(Policy = "OrdersWrite")]` |\n'
        ),
        doc_type="tech/contract",
        doc_id="CTR-ORDERS-WS",
    )
    ws_report = ValidationReport(documents=[ws_doc])
    verify_websocket_contract(
        ws_doc,
        hub_cs,
        ws_report,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("BroadcastOrder" in err and "[AllowAnonymous]" in err for err in ws_report.broken_references)


def test_inv_lifecycle_plugin_atomic_and_archive_dedup(tmp_path: Path) -> None:
    """Verify INV-LIFECYCLE-PLUGIN-ATOMIC-AND-ARCHIVE-DEDUP across Workspace, Lifecycle, AuditEngine, and Plugin operations."""
    # 1. Zero upward CNT-EIDOS-CORE -> CNT-EIDOS-VCS imports in delta_verifier.py
    dv_src = (
        Path(__file__).resolve().parents[1] / "src" / "eidos" / "core" / "lifecycle" / "delta_verifier.py"
    ).read_text(encoding="utf-8")
    dv_tree = ast.parse(dv_src)
    vcs_imports = [
        node
        for node in ast.walk(dv_tree)
        if (isinstance(node, ast.ImportFrom) and (node.module or "").startswith("eidos.vcs"))
        or (isinstance(node, ast.Import) and any(alias.name.startswith("eidos.vcs") for alias in node.names))
    ]
    assert vcs_imports == []

    # 2. Symlink rejection (including symlinked target roots and skills-lock removal)
    real_proj = tmp_path / "real_proj"
    real_proj.mkdir()
    init_repository(real_proj, title="Acme Platform")
    head_sha = _git_init_with_commit(real_proj)

    symlink_root = tmp_path / "linked_proj"
    symlink_root.symlink_to(real_proj, target_is_directory=True)

    with pytest.raises(FileExistsError, match="symlink"):
        upsert_managed_block(
            symlink_root / "AGENTS.md",
            "agents-md",
            "managed content\n",
            keep_target=lambda _t, _d: False,
            root=symlink_root,
        )

    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(symlink_root / "eidos")
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(symlink_root / "eidos", force=True)
    assert not (real_proj / "eidos" / "eidos.yaml").exists()

    linked_eidos = tmp_path / "direct_eidos_link"
    linked_eidos.symlink_to(real_proj / "eidos", target_is_directory=True)
    with pytest.raises(FileExistsError, match="symlink"):
        init_config_file(linked_eidos, force=True)

    # 3. Mode-preserving / umask-compatible atomic writes (never clobbering to 0o600)
    cur_umask = os.umask(0o022)
    os.umask(cur_umask)
    expected_default_mode = 0o666 & ~cur_umask

    cfg_path = init_config_file(real_proj / "eidos")
    assert (cfg_path.stat().st_mode & 0o777) == expected_default_mode
    os.chmod(cfg_path, 0o640)
    init_config_file(real_proj / "eidos", force=True)
    assert (cfg_path.stat().st_mode & 0o777) == 0o640

    agents_md = real_proj / "AGENTS.md"
    res_block = upsert_managed_block(
        agents_md,
        "agents-md",
        "managed body\n",
        keep_target=lambda _t, _d: False,
        root=real_proj,
    )
    assert res_block.status == BlockStatus.CREATED
    assert (agents_md.stat().st_mode & 0o777) == expected_default_mode
    os.chmod(agents_md, 0o640)
    upsert_managed_block(
        agents_md,
        "agents-md",
        "updated managed body\n",
        keep_target=lambda _t, _d: False,
        force=True,
        root=real_proj,
    )
    assert (agents_md.stat().st_mode & 0o777) == 0o640
    assert (
        remove_managed_block(agents_md, "agents-md", unlink_if_empty=True, root=real_proj).status == BlockStatus.REMOVED
    )

    # 4. Git worktree / HEAD / shallow helpers in CNT-EIDOS-CORE (project.py)
    git_dirs = resolve_git_dirs(real_proj)
    assert git_dirs is not None
    assert read_git_head_sha(real_proj) == head_sha
    assert read_git_head_sha(real_proj, ref="--unsafe-flag") is None
    assert is_shallow_git_repository(real_proj) is False

    # Linked worktree simulation (.git file + commondir + packed-refs + shallow)
    wt_root = tmp_path / "linked_worktree"
    wt_git_dir = real_proj / ".git" / "worktrees" / "wt1"
    wt_git_dir.mkdir(parents=True)
    wt_root.mkdir()
    (wt_root / ".git").write_text(f"gitdir: {wt_git_dir}\n", encoding="utf-8")
    (wt_git_dir / "commondir").write_text("../..\n", encoding="utf-8")
    (wt_git_dir / "HEAD").write_text("ref: refs/heads/packed-branch\n", encoding="utf-8")
    (real_proj / ".git" / "packed-refs").write_text(
        f"# pack-refs with: peeled fully-peeled sorted\n{head_sha} refs/heads/packed-branch\n",
        encoding="utf-8",
    )
    assert read_git_head_sha(wt_root) == head_sha
    (real_proj / ".git" / "shallow").write_text(f"{head_sha}\n", encoding="utf-8")
    assert is_shallow_git_repository(wt_root) is True
    (real_proj / ".git" / "shallow").unlink()

    # 5. AuditEngine.audit_delta handles ambiguous SpecDelta prefixes without uncaught ValueError
    d1 = create_delta(real_proj / "eidos", raw_id="DLT-2026-001", title="Billing Cleanup", slug_suffix=True)
    d2 = create_delta(real_proj / "eidos", raw_id="DLT-2026-001", title="Orders Cleanup", slug_suffix=True)
    assert d1.exists() and d2.exists()

    auditor = AuditEngine(repo_root=real_proj, eidos_dir=real_proj / "eidos")
    ambig_res = auditor.audit_delta("DLT-2026-001")
    assert ambig_res.status == "ERROR"
    assert ambig_res.is_clean is False
    assert "Multiple specifications match" in (ambig_res.error_message or "") or "Ambiguous" in (
        ambig_res.error_message or ""
    )

    ok_del1, _, _ = delete_delta(real_proj / "eidos", d1.stem)
    ok_del2, _, _ = delete_delta(real_proj / "eidos", d2.stem)
    assert ok_del1 and ok_del2

    # 6. SKILL.md BOM + multiline '---' frontmatter validation via canonical SpecParser primitives
    plugin_pkg = tmp_path / "plugin_pkg"
    skill_sub = plugin_pkg / "skills" / "acme-helper"
    skill_sub.mkdir(parents=True)
    (plugin_pkg / "VERSION").write_text("1.2.0\n", encoding="utf-8")
    (skill_sub / "SKILL.md").write_text(
        "\ufeff---\n"
        "name: acme-helper\n"
        "description: |\n"
        "  First line of skill description\n"
        "  ---\n"
        "  Second line after embedded horizontal rule\n"
        "metadata:\n"
        '  version: "1.2.0"\n'
        "---\n"
        "# Acme Helper\n",
        encoding="utf-8",
    )
    ver, min_cli, err = read_skill_version_metadata(skill_sub / "SKILL.md")
    assert err is None and ver == "1.2.0" and min_cli is None


def test_wave1_workspace_test_discovery_and_lifecycle_helpers(tmp_path: Path) -> None:
    """Exercise polyglot test discovery, subproject path scoping, test_binding helpers, and archive/memory flows."""
    init_repository(tmp_path, title="Acme Workspace")
    eidos_dir = tmp_path / "eidos"

    cnt_file = eidos_dir / "architecture" / "containers" / "billing.md"
    cnt_file.parent.mkdir(parents=True, exist_ok=True)
    cnt_file.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-BILLING\n"
        "title: Billing Service\n"
        "container_type: service\n"
        "status: active\n"
        "source_path:\n"
        "  - services/billing/**\n"
        "---\n"
        "# Container: Billing Service\n",
        encoding="utf-8",
    )
    assert discover_container_package_paths(eidos_dir) == ["services/billing"]

    # Nested subproject discovery & Git path scoping
    sub_root = tmp_path / "packages" / "subapp"
    init_repository(sub_root, title="Sub App")
    prefixes = discover_nested_subproject_prefixes(tmp_path)
    assert prefixes == ("packages/subapp/",)

    scoped = scope_git_paths_to_subproject(
        [
            "services/billing/app.py",
            "packages/subapp/src/index.ts",
            "",
        ],
        git_root=tmp_path,
        repo_root=tmp_path,
    )
    assert scoped == ["services/billing/app.py"]
    sub_scoped = scope_git_paths_to_subproject(
        ["packages/subapp/src/index.ts", "services/billing/app.py"],
        git_root=tmp_path,
        repo_root=sub_root,
    )
    assert sub_scoped == ["src/index.ts"]

    # Non-Git polyglot test discovery + nested subproject exclusion
    py_test = tmp_path / "tests" / "test_billing.py"
    py_test.parent.mkdir(parents=True, exist_ok=True)
    py_test.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    (sub_root / "tests").mkdir(parents=True, exist_ok=True)
    (sub_root / "tests" / "test_sub.py").write_text("def test_sub():\n    assert True\n", encoding="utf-8")

    discovered_tests = discover_polyglot_test_files(tmp_path, eidos_dir=eidos_dir)
    assert list(discovered_tests.keys()) == ["tests/test_billing.py"]

    # parse_test_binding & is_test_binding_path_allowed
    assert parse_test_binding("./tests/test_billing.py::TestSuite::test_ok") == (
        "tests/test_billing.py",
        "TestSuite::test_ok",
    )
    assert parse_test_binding("tests/test_billing.py", allow_bare_file=False) is None
    assert parse_test_binding("./tests/test_billing.py", allow_bare_file=True) == ("tests/test_billing.py", "")
    assert parse_test_binding("TBD") is None
    assert parse_test_binding("tests/test_billing.py::") is None
    assert parse_test_binding(None) is None

    ok_path, abs_test = is_test_binding_path_allowed("tests/test_billing.py", tmp_path, eidos_dir=eidos_dir)
    assert ok_path is True and abs_test == py_test.resolve()
    assert is_test_binding_path_allowed("../outside.py", tmp_path, eidos_dir=eidos_dir) == (False, None)
    assert is_test_binding_path_allowed("/abs/test.py", tmp_path, eidos_dir=eidos_dir) == (False, None)

    excl_cfg = EidosConfig(workspace=WorkspaceConfig(tests=WorkspaceTestsConfig(exclude=("tests/excluded/**",))))
    assert is_test_binding_path_allowed("tests/excluded/test_skip.py", tmp_path, repo_config=excl_cfg) == (False, None)

    # YAML inline comment splitting, MCP/JSON-RPC extraction, mapping loader, and archive/memory helpers
    val_s, cmt_s = split_yaml_inline_comment("{a: 'x#1', b: [1, 2]}  # trailing")
    assert val_s == "{a: 'x#1', b: [1, 2]}"
    assert cmt_s == "  # trailing"

    tools, resources, prompts = extract_mcp_symbols_from_text(
        ".py",
        "@mcp.tool(name='query_ledger')\ndef _impl():\n    pass\n"
        "@mcp.resource('ledger://balances')\ndef _res():\n    pass\n"
        "@mcp.prompt()\ndef summarize_ledger():\n    pass\n",
    )
    assert (tools, resources, prompts) == (["query_ledger"], ["ledger://balances"], ["summarize_ledger"])
    assert "ping_rpc" in extract_json_rpc_methods_from_text(".ts", "server.registerTool('ping_rpc', handler);")
    assert find_auth_contradictions(("allow_anonymous", (), ()), "authorize", (), ()) == [
        ("expected_anonymous", "authorize")
    ]

    bad_yaml = tmp_path / "bad_openapi.yaml"
    bad_yaml.write_text("- not-a-mapping\n", encoding="utf-8")
    dummy_doc = SpecDocument(file_path=cnt_file, frontmatter={}, body="", doc_type="tech/contract", doc_id="CTR-X")
    map_rep = ValidationReport()
    assert load_contract_mapping_file(dummy_doc, bad_yaml, "OpenAPI", map_rep) is None
    assert any("root must be a mapping" in e for e in map_rep.broken_references)

    rows = list(
        iter_section_lines_with_auth_column("| Path | Auth |\n| --- | --- |\n| `/a` | `jwt` |\n", lambda _c, _l: False)
    )
    assert len(rows) == 1 and rows[0][2] == "jwt"

    # Memory add -> update -> archive + exploration/delta archive collection
    created_mem = add_memory(
        eidos_dir,
        title="Ledger Decimal Rounding",
        category="project",
        guidance="Always quantize ledger amounts with ROUND_HALF_EVEN.",
        why="Prevents penny drift.",
        use_semantic=False,
    )
    updated_mem = update_memory(
        eidos_dir,
        created_mem["id"],
        why="Prevents cumulative rounding drift across batch settlements.",
    )
    assert updated_mem["id"] == created_mem["id"]
    archived_mem = archive_memory(eidos_dir, created_mem["id"], reason="Superseded by formal policy.")
    assert archived_mem["moved"] is True

    exp_dir = eidos_dir / "explorations"
    exp_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(2):
        (exp_dir / f"exp-2026-00{idx + 1}-spike.md").write_text(
            f"---\ntype: product/exploration\nid: EXP-2026-00{idx + 1}\ntitle: Spike {idx + 1}\nstatus: adopted\n---\n"
            f"# Exploration: Spike {idx + 1}\n\n## Summary\nAdopted design {idx + 1}.\n",
            encoding="utf-8",
        )
    exp_arch = archive_explorations(eidos_dir, keep_recent=1)
    assert exp_arch["archived_count"] == 1
    assert archive_deltas(eidos_dir, keep_recent=1)["deltas"]["archived_count"] == 0

    # set_delta_status refuses to mutate archived SpecDeltas in-place
    create_delta(eidos_dir, raw_id="DLT-2026-077", title="Rejected Billing Trial")
    ok_rej, _, _, _ = set_delta_status(eidos_dir, "DLT-2026-077", "rejected")
    assert ok_rej is True
    dlt_arch_res = archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)
    assert dlt_arch_res["deltas"]["archived_count"] == 1
    archived_dlt_path = next((eidos_dir / "deltas" / "archive").glob("*dlt-2026-077*.md"))
    archived_before = archived_dlt_path.read_text(encoding="utf-8")
    ok_mut_arch, msg_mut_arch, ret_arch_path, prev_arch_status = set_delta_status(eidos_dir, "DLT-2026-077", "approved")
    assert ok_mut_arch is False
    assert "Cannot update status of archived SpecDelta" in msg_mut_arch
    assert ret_arch_path == archived_dlt_path.resolve()
    assert prev_arch_status == "rejected"
    assert archived_dlt_path.read_text(encoding="utf-8") == archived_before

    # resolve_safe_archive_dest collision fallback & atomic_write_bytes / check_not_symlink / resolve_plugin_root
    arch_dest_dir = tmp_path / "custom_archive"
    first_dest = resolve_safe_archive_dest(arch_dest_dir, "item.md", "EXP-2026-099")
    first_dest.write_text(
        "---\ntype: product/exploration\nid: EXP-2026-098\ntitle: Other\nstatus: adopted\n---\n", encoding="utf-8"
    )
    second_dest = resolve_safe_archive_dest(arch_dest_dir, "item.md", "EXP-2026-099")
    assert second_dest != first_dest

    scratch = tmp_path / "scratch" / "note.md"
    atomic_write_bytes(scratch, b"hello\n", root=tmp_path)
    check_not_symlink(scratch, root=tmp_path, stop_at=tmp_path)
    sym_parent = tmp_path / "sym_scratch"
    sym_parent.symlink_to(tmp_path / "scratch", target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        check_not_symlink(sym_parent / "note.md", root=tmp_path)

    no_git_dir = tmp_path / "plain_non_git"
    no_git_dir.mkdir()
    assert resolve_git_dirs(no_git_dir) is None
    assert is_shallow_git_repository(no_git_dir) is False
    assert read_git_head_sha(no_git_dir) is None
    assert discover_container_package_paths(tmp_path / "missing_eidos") == []
    assert discover_polyglot_test_files(tmp_path / "missing_repo") == {}

    bad_wt1 = tmp_path / "bad_wt1"
    bad_wt1.mkdir()
    (bad_wt1 / ".git").write_text("corrupt-header\n", encoding="utf-8")
    assert resolve_git_dirs(bad_wt1) is None
    (bad_wt1 / ".git").write_text("gitdir:   \n", encoding="utf-8")
    assert resolve_git_dirs(bad_wt1) is None

    git_test_repo = tmp_path / "git_test_repo"
    git_test_repo.mkdir()
    git_sha = _git_init_with_commit(git_test_repo)
    assert read_git_head_sha(git_test_repo, ref="HEAD~0") == git_sha
    head_file = git_test_repo / ".git" / "HEAD"
    orig_head = head_file.read_text(encoding="utf-8")
    head_file.write_text(f"{git_sha}\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) == git_sha
    head_file.write_text("ref: ../outside\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) is None
    head_file.write_text("malformed-head\n", encoding="utf-8")
    assert read_git_head_sha(git_test_repo) is None
    head_file.write_text(orig_head, encoding="utf-8")

    (git_test_repo / "tests").mkdir()
    (git_test_repo / "tests" / "test_unit.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    run_git(git_test_repo, "add", "tests/test_unit.py")
    git_discovered = discover_polyglot_test_files(git_test_repo)
    assert list(git_discovered.keys()) == ["tests/test_unit.py"]

    ws_excl_cfg = EidosConfig(workspace=WorkspaceConfig(exclude=("ignored_dir/**", "tests/test_skip_me.py")))
    (no_git_dir / "ignored_dir").mkdir()
    (no_git_dir / "ignored_dir" / "test_ignored.py").write_text("def test_i():\n    pass\n", encoding="utf-8")
    (no_git_dir / "tests").mkdir()
    (no_git_dir / "tests" / "test_skip_me.py").write_text("def test_s():\n    pass\n", encoding="utf-8")
    (no_git_dir / "tests" / "test_keep_me.py").write_text("def test_k():\n    pass\n", encoding="utf-8")
    assert list(discover_polyglot_test_files(no_git_dir, repo_config=ws_excl_cfg).keys()) == ["tests/test_keep_me.py"]

    assert parse_test_binding("./", allow_bare_file=True) is None
    assert parse_test_binding("tests/a.py::TBD") is None
    assert is_test_binding_path_allowed("./TBD", no_git_dir) == (False, None)
    assert is_test_binding_path_allowed("tests/test_keep_me.py", no_git_dir)[0] is True
    assert is_test_binding_path_allowed("tests/test_skip_me.py", no_git_dir, repo_config=ws_excl_cfg) == (False, None)

    ok_unl, _, _ = unlink_spec_with_ref_check_and_prune_parent(
        eidos_dir,
        cnt_file,
        "CNT-BILLING",
        entity_noun="specification",
        force=True,
    )
    assert ok_unl is True
    assert resolve_plugin_root(tmp_path) == tmp_path.resolve()
    assert resolve_spec_and_repo_roots(eidos_dir)[0] == eidos_dir.resolve()
    fm_parsed, _, fm_err = extract_frontmatter("\ufeff---\nid: SYS-ACME\n---\n# System\n")
    assert fm_err is None and fm_parsed == {"id": "SYS-ACME"}


def test_wave1_differential_review_dr01_to_dr07_regressions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression suite for Wave 1 differential review findings DR-01 through DR-07."""
    # --- DR-01: Managed block projection symlinked project_dir + permission-preserving atomic AGENTS.md/CLAUDE.md ---
    real_repo = tmp_path / "acme_real"
    real_repo.mkdir()
    init_repository(real_repo, title="Acme Real")
    _git_init_with_commit(real_repo)
    (real_repo / "sub").mkdir()

    linked_repo = tmp_path / "acme_link"
    linked_repo.symlink_to(real_repo, target_is_directory=True)

    res_sym_ag = project_agents_md_block(linked_repo, force=True)
    assert res_sym_ag is not None and res_sym_ag.status is BlockStatus.SKIPPED
    res_sym_cl = project_claude_import_block(linked_repo, force=True)
    assert res_sym_cl is not None and res_sym_cl.status is BlockStatus.SKIPPED
    with pytest.raises(FileExistsError, match="symlink"):
        upsert_managed_block(
            linked_repo / "sub" / "AGENTS.md",
            "agents-md",
            "blocked\n",
            keep_target=lambda _t, _d: False,
            root=tmp_path,
        )
    assert not (real_repo / "AGENTS.md").exists()
    assert not (real_repo / "CLAUDE.md").exists()

    claude_md = real_repo / "CLAUDE.md"
    claude_md.write_text("# Team\n", encoding="utf-8")
    os.chmod(claude_md, 0o640)
    res_cl = project_claude_import_block(real_repo)
    assert res_cl is not None and res_cl.status is BlockStatus.APPENDED
    assert (claude_md.stat().st_mode & 0o777) == 0o640

    # --- DR-02: Memory engine & archiver symlinked eidos_dir / memory dir + atomic writes ---
    eidos_dir = real_repo / "eidos"
    pol_path = eidos_dir / "policies" / "pol-rounding.md"
    pol_path.parent.mkdir(parents=True, exist_ok=True)
    pol_path.write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-ROUNDING\n"
        "title: Ledger Rounding Policy\n"
        "status: active\n"
        "---\n"
        "# Policy: Ledger Rounding Policy\n\n"
        "Quantize settlement totals with ROUND_HALF_EVEN.\n",
        encoding="utf-8",
    )
    mem_res = add_memory(
        eidos_dir,
        title="Settlement Rounding Rule",
        category="project",
        guidance="Quantize settlement totals with ROUND_HALF_EVEN.",
        why="Avoids cumulative drift.",
        use_semantic=False,
    )
    mem_file = Path(mem_res["path"])
    os.chmod(mem_file, 0o640)
    update_memory(eidos_dir, mem_res["id"], why="Avoids penny drift across batches.", use_semantic=False)
    assert (mem_file.stat().st_mode & 0o777) == 0o640

    sym_eidos = tmp_path / "sym_eidos"
    sym_eidos.symlink_to(eidos_dir, target_is_directory=True)
    for sym_ed in (sym_eidos, linked_repo / "eidos"):
        with pytest.raises(ValueError, match="symbolic link"):
            add_memory(sym_ed, title="Blocked", category="project", guidance="Rule.", use_semantic=False)
        with pytest.raises(ValueError, match="symbolic link"):
            update_memory(sym_ed, mem_res["id"], why="Blocked", use_semantic=False)
        with pytest.raises(ValueError, match="symbolic link"):
            verify_memory(sym_ed, mem_res["id"])
        with pytest.raises(ValueError, match="symbolic link"):
            archive_memory(sym_ed, mem_res["id"])
        with pytest.raises(ValueError, match="symbolic link"):
            promote_memory(sym_ed, mem_res["id"], to_kind="policy", spec_id="POL-ROUNDING")
        with pytest.raises(ValueError, match="symbolic link"):
            archive_explorations(sym_ed, keep_recent=0)
        with pytest.raises(ValueError, match="symbolic link"):
            archive_deltas(sym_ed, keep_recent=0)

    alt_repo = tmp_path / "alt_repo"
    init_repository(alt_repo, title="Alt Repo")
    outside_mem_dir = tmp_path / "outside_mem"
    outside_mem_dir.mkdir()
    if (alt_repo / "eidos" / "memory").exists():
        shutil.rmtree(alt_repo / "eidos" / "memory")
    (alt_repo / "eidos" / "memory").symlink_to(outside_mem_dir, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        add_memory(
            alt_repo / "eidos",
            title="Blocked Via Memory Symlink",
            category="project",
            guidance="Never traverse symlinked memory dir.",
            use_semantic=False,
        )
    assert list(outside_mem_dir.iterdir()) == []

    # --- DR-03: is_root_system_spec_file repo names & nested monorepo subprojects ---
    for repo_name in ("systems", "clients", "archive", "memory", "design", "domains"):
        assert is_root_system_spec_file(tmp_path / repo_name / "eidos" / "system.md") is True
        assert is_root_system_spec_file(tmp_path / repo_name / ".spec" / "system.md") is True

    assert is_root_system_spec_file(tmp_path / "design" / "systems" / "acme" / "system.md") is False
    assert is_root_system_spec_file(tmp_path / "design" / "systems" / "eidos" / "system.md") is False
    assert is_root_system_spec_file(tmp_path / "design" / "systems" / ".spec" / "system.md") is False
    assert is_root_system_spec_file(tmp_path / "eidos" / "domains" / "eidos" / "system.md") is False

    mono_named_eidos = tmp_path / "eidos"
    (mono_named_eidos / ".git").mkdir(parents=True)
    (mono_named_eidos / "eidos").mkdir(parents=True)
    nested_sub_sys = mono_named_eidos / "packages" / "clients" / "app" / "eidos" / "system.md"
    assert is_root_system_spec_file(nested_sub_sys) is True
    mono_named_spec = tmp_path / ".spec"
    (mono_named_spec / ".git").mkdir(parents=True)
    (mono_named_spec / ".spec").mkdir(parents=True)
    assert is_root_system_spec_file(mono_named_spec / "packages" / "clients" / "app" / ".spec" / "system.md") is True

    # --- DR-04: match_markdown_fence_open inline ```foo``` and unclosed ``` handling ---
    inline_and_unclosed_md = (
        "# Spec: Fence Edge Cases\n\n"
        "## Overview\n"
        "```inline_token``` introduces the primary paragraph.\n\n"
        "<!-- comment after inline backticks is stripped -->\n"
        "~~~\n\n"
        "## Followup Section\n"
        "```\n\n"
        "Summary after lone unclosed fence.\n"
    )
    cleaned_fences = strip_markdown_comments(inline_and_unclosed_md)
    assert "comment after inline backticks" not in cleaned_fences
    f_sections, f_has_h2 = scan_markdown_h2_sections(cleaned_fences)
    assert f_has_h2 is True
    assert [h for h, _ in f_sections] == ["Overview", "Followup Section"]
    assert (
        extract_markdown_section_summary(inline_and_unclosed_md, r"overview")
        == "```inline_token``` introduces the primary paragraph."
    )
    assert (
        extract_markdown_section_summary(inline_and_unclosed_md, r"followup\s+section")
        == "Summary after lone unclosed fence."
    )
    bullet_unclosed = "# Spike\n\n```inline_code``` preamble.\n\n```\n\n- **Outcome:** Validated cleanly.\n"
    assert (
        extract_markdown_section_summary(bullet_unclosed, r"missing", bullet_label_pattern=r"outcome")
        == "Validated cleanly."
    )

    # --- DR-05: iter_section_lines_with_auth_column header scan before is_first_row_data_fn ---
    hub_notes_cs = tmp_path / "NotesHub.cs"
    hub_notes_cs.write_text(
        "using Microsoft.AspNetCore.Authorization;\n"
        "using Microsoft.AspNetCore.SignalR;\n"
        "[Authorize]\n"
        "public class NotesHub : Hub {\n"
        "    [AllowAnonymous]\n"
        "    public Task Notes(string id) => Task.CompletedTask;\n"
        "    public Task Status() => Task.CompletedTask;\n"
        "}\n",
        encoding="utf-8",
    )
    ws_notes_doc = SpecDocument(
        file_path=tmp_path / "eidos" / "architecture" / "contracts" / "notes-ws.md",
        frontmatter={
            "type": "tech/contract",
            "id": "CTR-NOTES-WS",
            "title": "Notes Hub",
            "provider": "CNT-BILLING",
            "protocol": "websocket",
            "status": "active",
            "specification_file": "NotesHub.cs",
        },
        body=(
            "# Contract: Notes Hub\n\n"
            "## Hub Methods\n"
            "| Method | Auth | Notes |\n"
            "| --- | --- | --- |\n"
            "| `Notes` | `Required` | Publicly callable note sync |\n"
            "| `Status` | `Required` | Authenticated status check |\n"
        ),
        doc_type="tech/contract",
        doc_id="CTR-NOTES-WS",
    )
    ws_notes_rep = ValidationReport(documents=[ws_notes_doc])
    verify_websocket_contract(
        ws_notes_doc,
        hub_notes_cs,
        ws_notes_rep,
        parse_doc_auth=ContractParityValidator._parse_doc_auth_expectation,
    )
    assert any("Notes" in err and "[AllowAnonymous]" in err for err in ws_notes_rep.broken_references)

    headerless_auth_path_rows = list(
        iter_section_lines_with_auth_column(
            "| `GET` | `/auth/login` | `[AllowAnonymous]` |\n| --- | --- | --- |\n",
            lambda _c, _l: True,
        )
    )
    assert len(headerless_auth_path_rows) == 1

    # --- DR-06: check_not_symlink breaks at OS root /tmp, /var, /etc when unbounded ---
    orig_is_symlink = Path.is_symlink

    def _fake_macos_tmp_is_symlink(self: Path) -> bool:
        if self == Path("/tmp"):
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", _fake_macos_tmp_is_symlink)
    check_not_symlink(Path("/tmp/acme_unbounded_dir/file.txt"))
    monkeypatch.setattr(Path, "is_symlink", orig_is_symlink)

    # --- DR-07: _strip_spec_comments, read_git_head_sha, brace pkg paths, broken test symlink,
    #            Jest/Vitest parse_test_binding, zero-norm embeddings, and Windows init_config_file ---
    bom_block_spec = (
        "\ufeff---\n"
        "# strip top-level yaml comment\n"
        "id: CMP-LEDGER\n"
        "summary: |\n"
        "  First scalar line\n"
        "  ---\n"
        "  https://acme.test//keep-in-yaml\n"
        "---\n"
        "<!-- strip body comment -->\n"
        "Body prose.\n"
    )
    stripped_bom_spec = _strip_spec_comments(bom_block_spec)
    assert "# strip top-level yaml comment" not in stripped_bom_spec
    assert "  ---" in stripped_bom_spec
    assert "https://acme.test//keep-in-yaml" in stripped_bom_spec
    assert "strip body comment" not in stripped_bom_spec
    assert "Body prose." in stripped_bom_spec

    # Corrupt .git file inside an outer Git repo returns None for any ref without escaping to parent repo
    corrupt_nested = real_repo / "corrupt_nested_worktree"
    corrupt_nested.mkdir()
    (corrupt_nested / ".git").write_text("corrupt-gitdir-header\n", encoding="utf-8")
    assert read_git_head_sha(corrupt_nested, ref="HEAD") is None
    assert read_git_head_sha(corrupt_nested, ref="HEAD~0") is None
    shutil_rm = corrupt_nested / ".git"
    shutil_rm.unlink()
    corrupt_nested.rmdir()

    # Annotated tag peels to commit SHA; blob OID returns None; non-refs/ symref is rejected
    run_git(real_repo, "tag", "-a", "v1.0.0", "-m", "Annotated release")
    commit_sha = read_git_head_sha(real_repo)
    assert commit_sha is not None
    assert read_git_head_sha(real_repo, ref="v1.0.0") == commit_sha
    blob_sha = git_stdout(real_repo, "rev-parse", "HEAD:README.md")
    assert read_git_head_sha(real_repo, ref=blob_sha) is None

    head_p = real_repo / ".git" / "HEAD"
    saved_head = head_p.read_text(encoding="utf-8")
    head_p.write_text("ref: config\n", encoding="utf-8")
    assert read_git_head_sha(real_repo) is None
    head_p.write_text("ref: refs\\heads\\main\n", encoding="utf-8")
    assert read_git_head_sha(real_repo) is None
    head_p.write_text(saved_head, encoding="utf-8")

    # Brace-expanded container source_path discovery & broken-symlink skip in os.walk test discovery
    brace_ws = tmp_path / "brace_ws"
    init_repository(brace_ws, title="Brace Workspace")
    brace_cnt = brace_ws / "eidos" / "architecture" / "containers" / "multi.md"
    brace_cnt.parent.mkdir(parents=True, exist_ok=True)
    brace_cnt.write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-MULTI\n"
        "title: Multi Service\n"
        "container_type: service\n"
        "status: active\n"
        "source_path:\n"
        '  - "services/{billing,ledger}/**"\n'
        "---\n"
        "# Container: Multi Service\n",
        encoding="utf-8",
    )
    assert discover_container_package_paths(brace_ws / "eidos") == ["services/billing", "services/ledger"]

    (brace_ws / "tests").mkdir(parents=True, exist_ok=True)
    (brace_ws / "tests" / "test_valid.py").write_text("def test_v():\n    assert True\n", encoding="utf-8")
    (brace_ws / "tests" / "test_broken.py").symlink_to(brace_ws / "tests" / "does_not_exist.py")
    assert list(discover_polyglot_test_files(brace_ws, eidos_dir=brace_ws / "eidos").keys()) == ["tests/test_valid.py"]

    # Jest/Vitest prose test_binding with spaces around '::' and '::::'
    assert parse_test_binding("src/ledger.test.ts::Suite::handles a :: b") == (
        "src/ledger.test.ts",
        "Suite::handles a :: b",
    )
    assert parse_test_binding("src/ledger.test.ts::Suite::handles :::: case") == (
        "src/ledger.test.ts",
        "Suite::handles :::: case",
    )
    assert parse_test_binding("tests/test_ledger.py::::test_bad") is None
    assert parse_test_binding("src/ledger.test.ts::::handles case") is None

    # Zero-norm spec embedding returns None so overlap detection falls back to BM25
    import sqlite3
    import struct

    from eidos.core.index.graph.graph_index import get_architectural_index

    idx_mem = get_architectural_index(repo_root=real_repo, eidos_dir=eidos_dir)
    idx_mem.sync(force=True)
    conn_mem: sqlite3.Connection = idx_mem._get_connection()
    conn_mem.execute("INSERT OR REPLACE INTO metadata (key, value) VALUES ('semantic_status', 'complete');")
    zero_blob = struct.pack("<4f", 0.0, 0.0, 0.0, 0.0)
    for row_id, _etype in conn_mem.execute(
        "SELECT id, type FROM entities WHERE type IN ('agent/memory', 'product/policy', 'invariant');"
    ).fetchall():
        conn_mem.execute(
            "INSERT OR REPLACE INTO spec_embeddings (entity_id, content_sha256, model_id, embedding) VALUES (?, 'h', 'm', ?);",
            (row_id, zero_blob),
        )
    conn_mem.commit()
    monkeypatch.setattr("eidos.core.index.semantic.is_semantic_index_complete", lambda _conn: True)
    assert _load_normalized_spec_embeddings(conn_mem) is None
    bm25_fallback = detect_memory_overlaps(
        eidos_dir,
        "Ledger Rounding Policy",
        "Quantize settlement totals with ROUND_HALF_EVEN.",
        exclude_id=mem_res["id"],
        use_semantic=True,
    )
    assert isinstance(bm25_fallback["spec_overlaps"], list)

    # Windows-parity symlink guard before os.open in init_config_file(force=False)
    broken_cfg_ws = tmp_path / "broken_cfg_ws"
    init_repository(broken_cfg_ws, title="Broken Cfg")
    (broken_cfg_ws / "eidos" / "eidos.yaml").symlink_to(tmp_path / "missing_target_cfg.yaml")
    called_os_open = False
    orig_os_open = os.open

    def _spy_os_open(*args: Any, **kwargs: Any) -> int:
        nonlocal called_os_open
        called_os_open = True
        return orig_os_open(*args, **kwargs)

    monkeypatch.setattr(os, "open", _spy_os_open)
    with pytest.raises(FileExistsError, match="already exists"):
        init_config_file(broken_cfg_ws / "eidos", force=False)
    assert called_os_open is False
    monkeypatch.setattr(os, "open", orig_os_open)
