"""Behavioral contract-parity tests covering Click/Typer sibling resolution and polyglot source parity."""

from __future__ import annotations

import ast
from pathlib import Path

from eidos.core.spec.contracts.cli import (
    _extract_dotted_module_attr,
    _extract_python_cli_model,
    verify_cli_contract_commands,
    verify_cli_contract_commands_multi,
)
from eidos.core.spec.contracts.source_parity import (
    _extract_brace_body,
    _extract_rust_clap_arg_flags,
    _extract_trpc_procedures_with_paths,
    _skip_cs_verbatim_string,
    extract_mcp_symbols_from_text,
    verify_code_interface_contract,
    verify_mcp_contract,
    verify_polyglot_cli_contract,
    verify_trpc_contract,
    verify_websocket_contract,
)
from eidos.core.spec.models import SpecDocument, ValidationReport


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.lstrip("\n"), encoding="utf-8")
    return path


def _make_contract_doc(
    tmp_path: Path,
    doc_id: str,
    protocol: str,
    spec_file: str,
    body: str,
) -> SpecDocument:
    return SpecDocument(
        file_path=tmp_path / f"{doc_id.lower()}.md",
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


# ---------------------------------------------------------------------------
# cli_contract_parity.py tests
# ---------------------------------------------------------------------------


def test_extract_dotted_module_attr_variants() -> None:
    """Resolve simple, nested dotted module attributes and reject non-module expressions."""
    assert _extract_dotted_module_attr(ast.Name(id="cmd"), {}) is None

    nested_expr = ast.parse("pkg.sub.deploy", mode="eval").body
    assert _extract_dotted_module_attr(nested_expr, {"pkg": "acme.cli"}) == ("acme.cli.sub", "deploy")

    call_attr = ast.parse("get_module().deploy", mode="eval").body
    assert _extract_dotted_module_attr(call_attr, {}) is None


def test_click_sibling_resolution_re_exports_nested_groups_and_hidden_commands(tmp_path: Path) -> None:
    """Verify Click sibling re-exports, nested add_command groups, custom constructors, cycles, and hidden commands."""
    pkg = tmp_path / "click_cli"
    _write(pkg / "__init__.py", "")

    _write(
        pkg / "roles.py",
        """
import click


@click.group(name="roles")
def roles_group():
    pass


@roles_group.command()
def assign():
    pass
""",
    )

    _write(
        pkg / "billing.py",
        """
from click import Command, Group, command, group


class CustomCommand(Command):
    pass


@group(name="billing")
def billing_group():
    pass


@billing_group.command()
def charge():
    pass


@billing_group.group()
def invoices():
    pass


@invoices.command()
def export():
    pass


@command(name="secret-op", hidden=True)
def secret_cmd():
    pass


@command(name="leaf-op")
def leaf_cmd():
    pass


custom_ping = CustomCommand(name="custom-ping")
""",
    )

    _write(
        pkg / "ops" / "__init__.py",
        "",
    )
    _write(
        pkg / "ops" / "sub.py",
        """
import click


@click.command(name="deploy")
def deploy_cmd():
    pass
""",
    )

    _write(
        pkg / "actual_admin.py",
        """
from click import Command, Group, command, group
import ops.sub
from billing import billing_group, secret_cmd
from roles import roles_group


class AdminCommand(Command):
    pass


def make_factory():
    return lambda: None


ignored_obj = make_factory()()
annotated_ignored: object = make_factory()()
admin_custom: AdminCommand = AdminCommand(name="admin-custom")


@group(name="admin")
def admin_group():
    pass


@group(name="hidden-sub", hidden=True)
def hidden_sub_group():
    pass


@command(name="hidden-leaf", hidden=True)
def hidden_leaf_cmd():
    pass


@admin_group.command(hidden=True)
def hidden_decorated():
    pass


@group(name="users")
def users_group():
    pass


@command(name="delete-user")
def delete_user_cmd():
    pass


admin_group.add_command(users_group)
users_group.add_command(delete_user_cmd)
users_group.add_command(roles_group)
admin_group.add_command(hidden_leaf_cmd)
admin_group.add_command(billing_group)
admin_group.add_command(secret_cmd)
admin_group.add_command(ops.sub.deploy_cmd)
admin_group.add_command(unresolved_external)
""",
    )

    _write(
        pkg / "facade.py",
        """
from actual_admin import admin_group
""",
    )

    _write(
        pkg / "cycle_a.py",
        """
from cycle_b import loop_group
""",
    )
    _write(
        pkg / "cycle_b.py",
        """
from cycle_a import loop_group
""",
    )

    main_py = _write(
        pkg / "main.py",
        """
import click
from click import Command, Group, command, group
from billing import billing_group, leaf_cmd, secret_cmd
from cycle_a import loop_group
from facade import admin_group
from missing_pkg import ghost_cmd


class AppGroup(Group):
    pass


class AppCommand(Command):
    pass


def get_factory():
    return lambda: None


ignored_call = get_factory()()
cli: AppGroup = AppGroup(name="cli")
hidden_root_group: AppGroup = AppGroup(name="hidden-root", hidden=True)
extra_root = click.Group(name="extra-root")
standalone_constructor = AppCommand(name="status")
annotated_cmd: AppCommand = AppCommand(name="info")
hidden_annotated_cmd: AppCommand = AppCommand(name="secret-info", hidden=True)


@cli.group()
def db():
    pass


@db.group()
def schema():
    pass


@db.group(hidden=True)
def internal_db():
    pass


@group(name="local-migration")
def local_migration():
    pass


@schema.command()
def migrate():
    pass


db.add_command(local_migration)
db.add_command(billing_group)
db.add_command(leaf_cmd)
cli.add_command(admin_group)
cli.add_command(secret_cmd)
cli.add_command(loop_group)
cli.add_command(ghost_cmd)
cli.add_command(get_factory().dynamic_cmd)
""",
    )

    clean_body = """
# Click CLI Contract

### `tool status`
Check status.

### `tool info`
Show info.

### `tool admin`
* **Sub-commands**:
  - `tool admin users`
  - `tool admin users delete-user`
  - `tool admin users roles`
  - `tool admin users roles assign`
  - `tool admin billing`
  - `tool admin billing charge`
  - `tool admin billing invoices`
  - `tool admin billing invoices export`
  - `tool admin deploy`
  - `tool admin unresolved-external`

### `tool db`
* **Sub-commands**:
  - `tool db schema`
  - `tool db schema migrate`
  - `tool db local-migration`
  - `tool db billing`
  - `tool db billing charge`
  - `tool db billing invoices`
  - `tool db billing invoices export`
  - `tool db leaf-op`

### `tool loop-group`
Fallback name for cyclic external symbol.

### `tool ghost-cmd`
Fallback name for unresolved external symbol.
"""
    doc = _make_contract_doc(tmp_path, "CTR-CLICK-FULL", "cli_args", str(main_py), clean_body)
    report = ValidationReport()
    verify_cli_contract_commands(doc, main_py, report)
    assert report.broken_references == []

    # Hidden commands must never be extracted as required commands, and 3-level grandchildren are never flattened
    commands, subs, nested, *_ = _extract_python_cli_model(main_py, clean_body)
    assert "secret-op" not in commands
    assert "secret-info" not in commands
    assert "hidden-root" not in commands
    assert "internal-db" not in subs.get("db", set())
    assert "hidden-leaf" not in subs.get("admin", set())
    assert "hidden-decorated" not in subs.get("admin", set())
    assert "delete-user" not in subs.get("admin", set())
    assert "charge" not in subs.get("db", set())
    assert "delete-user" in nested[("admin", "users")]
    assert "charge" in nested[("db", "billing")]
    assert "export" in nested[("db", "billing")]


def test_click_lazy_registry_via_referenced_dict_and_unmounted_sibling_command(tmp_path: Path) -> None:
    """Verify Click lazy subcommand registry referenced by variable name and sibling add_command without resolver."""
    pkg = tmp_path / "lazy_click"
    _write(pkg / "__init__.py", "")
    _write(
        pkg / "ops.py",
        """
import click


@click.group(name="ops")
def ops_group():
    pass


ops_group.add_command(external_helper)
""",
    )
    main_py = _write(
        pkg / "cli.py",
        """
import click


class LazyGroup(click.Group):
    pass


LAZY_SUBCOMMANDS = {
    "ops": "ops:ops_group",
}


@click.group(cls=LazyGroup, lazy_subcommands=LAZY_SUBCOMMANDS)
def cli():
    pass
""",
    )

    body_ok = """
# Lazy Click CLI

### `tool ops`
* **Sub-commands**:
  - `tool ops external-helper`
"""
    doc_ok = _make_contract_doc(tmp_path, "CTR-LAZY-CLICK", "cli_args", str(main_py), body_ok)
    rep_ok = ValidationReport()
    verify_cli_contract_commands(doc_ok, main_py, rep_ok)
    assert rep_ok.broken_references == []

    body_drift = """
# Lazy Click CLI

### `tool ops`
* **Sub-commands**:
  - `tool ops bogus-helper`
"""
    doc_drift = _make_contract_doc(tmp_path, "CTR-LAZY-CLICK-DRIFT", "cli_args", str(main_py), body_drift)
    rep_drift = ValidationReport()
    verify_cli_contract_commands(doc_drift, main_py, rep_drift)
    assert any("external-helper" in msg for msg in rep_drift.broken_references)
    assert any("bogus-helper" in msg for msg in rep_drift.broken_references)


def test_typer_nested_sub_apps_bare_decorator_context_params_and_register_hooks(tmp_path: Path) -> None:
    """Verify Typer nested sibling sub-apps, bare decorators, Context params, register hooks, lazy registrars, and drift checks."""
    pkg = tmp_path / "typer_cli"
    _write(pkg / "__init__.py", "")

    _write(
        pkg / "sibling_orders.py",
        """
import typer

orders_app: typer.Typer = typer.Typer("orders")
items_app = typer.Typer(name="items")


@items_app.command()
def inspect(item_id: str):
    pass


orders_app.add_typer(items_app, name="items")
""",
    )

    _write(
        pkg / "sibling_reports.py",
        """
import typer

reports_app = typer.Typer("reports")
daily_app = typer.Typer("daily")


@daily_app.command()
def generate():
    pass


reports_app.add_typer(daily_app, name="daily")
""",
    )

    _write(
        pkg / "empty_reg.py",
        """
def register():
    pass
""",
    )

    _write(
        pkg / "full_reg.py",
        """
import typer
from main import spec_app

extra_parent = typer.Typer(name="extra")
extra_child = typer.Typer(name="child")


@extra_child.command()
def ping():
    pass


extra_parent.add_typer(extra_child, name="child")


def register(root_app):
    root_app.add_typer(extra_parent, name="extra")

    @spec_app.command()
    def check(target: str):
        pass

    spec_nested = typer.Typer(name="nested")

    @spec_nested.command()
    def lint():
        pass

    spec_app.add_typer(spec_nested, name="nested")
""",
    )

    _write(
        pkg / "ops_reg.py",
        """
import typer


def register_ops(app):
    @app.command()
    def deploy():
        pass

    cloud_app = typer.Typer(name="cloud")
    region_app = typer.Typer(name="region")

    @region_app.command()
    def list_regions():
        pass

    cloud_app.add_typer(region_app, name="region")
    app.add_typer(cloud_app, name="cloud")
""",
    )

    main_py = _write(
        pkg / "main.py",
        """
import typer
from typer import Context, typer as typer_mod
import empty_reg
import full_reg
import sibling_reports
from sibling_orders import orders_app


class LazyTyperGroup:
    pass


LAZY_REGISTRY = {
    "ops": "ops_reg:register_ops",
}


app: typer.Typer = typer_mod.Typer("root", cls=LazyTyperGroup, lazy_subcommands=LAZY_REGISTRY)
spec_app: typer.Typer = typer.Typer("spec")
flat_app = typer.Typer()
audit_app = typer.Typer(name="audit")


@audit_app.command()
def verify():
    pass


flat_app.add_typer(audit_app, name="audit")


@app.command
def sync():
    pass


@app.command()
def run(ctx: typer.Context, ctx2: Context, raw_target, mode: str = typer.Argument(...)):
    pass


def get_handler():
    return lambda: None


app.command()(get_handler())
app.add_typer(orders_app)
app.add_typer(sibling_reports.reports_app)
app.add_typer(flat_app)
app.add_typer(spec_app)
empty_reg.register(app)
full_reg.register(app)
""",
    )

    body_with_edge_headings_and_drift = """
# Typer CLI Contract

### `   ` / `tool sync`
Synchronize workspace.

### `tool run <raw_target> <mode> --verbose --json`
Run command with flags around positional arguments.

### `tool orders`
* **Sub-commands**:
  - `--verbose`
  - `tool orders`
  - `123`
  - `tool orders items inspect <item_id>`
  - `tool orders items bogus-leaf`

### `tool reports`
* **Sub-commands**:
  - `tool reports daily generate`

### `tool audit`
* **Sub-commands**:
  - `tool audit verify`

### `tool spec`
* **Sub-commands**:
  - `tool spec check <target>`
  - `tool spec nested lint`

### `tool extra`
* **Sub-commands**:
  - `tool extra child ping`

### `tool deploy`
Deploy release.

### `tool cloud`
* **Sub-commands**:
  - `tool cloud region list-regions`
"""
    doc = _make_contract_doc(tmp_path, "CTR-TYPER-FULL", "cli_args", str(main_py), body_with_edge_headings_and_drift)
    report = ValidationReport()
    verify_cli_contract_commands(doc, main_py, report)
    # Only the fabricated nested leaf 'orders items bogus-leaf' should be flagged as drift
    assert len(report.broken_references) == 1
    assert "orders items bogus-leaf" in report.broken_references[0]


def test_cli_contract_syntax_error_and_multi_file_unreadable_entries(tmp_path: Path) -> None:
    """Gracefully skip broken or missing Python CLI modules while aggregating valid sibling decorators."""
    broken_py = _write(tmp_path / "broken.py", "def broken(:\n    pass\n")
    doc_single = _make_contract_doc(tmp_path, "CTR-BROKEN", "cli_args", str(broken_py), "### `tool run`\n")
    rep_single = ValidationReport()
    verify_cli_contract_commands(doc_single, broken_py, rep_single)
    assert rep_single.broken_references == []

    cli_dir = tmp_path / "multi_cli"
    root_py = _write(
        cli_dir / "main.py",
        """
import typer

app = typer.Typer()


@app.command()
def start():
    pass
""",
    )
    side_effect_py = _write(
        cli_dir / "extra_cmds.py",
        """
from main import app


@app.command()
def stop():
    pass
""",
    )
    bad_sibling_py = _write(cli_dir / "invalid_syntax.py", "def oops(:\n")
    missing_py = cli_dir / "does_not_exist.py"

    doc_multi = _make_contract_doc(
        tmp_path,
        "CTR-MULTI",
        "cli_args",
        str(cli_dir),
        "### `tool start`\nStart service.\n",
    )
    rep_multi = ValidationReport()
    verify_cli_contract_commands_multi(
        doc_multi,
        [missing_py, bad_sibling_py, side_effect_py, root_py],
        rep_multi,
        target_label="multi_cli/",
    )
    assert any("CLI command 'stop'" in msg for msg in rep_multi.broken_references)
    assert not any("start" in msg for msg in rep_multi.broken_references)


# ---------------------------------------------------------------------------
# source_contract_parity.py tests
# ---------------------------------------------------------------------------


def test_code_interface_polyglot_generics_annotations_raw_strings_and_edge_cases(tmp_path: Path) -> None:
    """Verify code_interface parity across TS, C#, Java, Kotlin edge syntax and scanner boundaries."""
    # Direct boundary checks for defensive helper branches
    assert _skip_cs_verbatim_string('@"unterminated', 0) == len('@"unterminated')
    assert _extract_brace_body("no brace here", 0) == ""
    assert _extract_brace_body("{ unclosed brace", 0) == ""

    # Empty directory guard
    empty_dir = tmp_path / "empty_iface"
    empty_dir.mkdir()
    doc_empty = _make_contract_doc(tmp_path, "CTR-EMPTY-IFACE", "code_interface", str(empty_dir), "# Empty\n")
    rep_empty = ValidationReport()
    verify_code_interface_contract(doc_empty, empty_dir, rep_empty)
    assert rep_empty.broken_references == []

    # File with no exported symbols guard
    no_sym_ts = _write(tmp_path / "no_sym.ts", "const internalValue = 42;\n")
    rep_no_sym = ValidationReport()
    verify_code_interface_contract(doc_empty, no_sym_ts, rep_no_sym)
    assert rep_no_sym.broken_references == []

    # Polyglot directory covering TS, C#, Java, and Kotlin edge cases
    src_dir = tmp_path / "polyglot_iface"
    _write(
        src_dir / "client.ts",
        r"""
export type AliasWithoutSemi = string
export interface ApiClient {
  request<T = "default\"val", U = 'x'>(path: string): Promise<T>;
  render(): `template \` ${string}`;
  quoteNote(): 'it\'s {not} a brace';
  broken<T(path: string): void;
}
export interface LongHeader extends VeryLongBaseInterfaceNameAlpha, VeryLongBaseInterfaceNameBeta, VeryLongBaseInterfaceNameGamma, VeryLongBaseInterfaceNameDelta {
  skippedDueToLongHeader(): void;
}
export type TrailingAlias = string
""",
    )
    _write(
        src_dir / "service.cs",
        '''
namespace Demo;
public interface IOrderService
{
    const string Banner = """hello {world}""";
    string GetOrder(int id);
}
''',
    )
    _write(
        src_dir / "Gateway.java",
        """
public interface PaymentGateway {
    String TAG = "v1"
    @Deprecated ("use chargeV2")
    void charge(int cents);
}
""",
    )
    _write(
        src_dir / "Billing.kt",
        """
package demo.billing

interface BillingStore {
    val label = buildLabel()
    fun first(items: List<String>): String = items[0]
}
""",
    )

    body_ok = """
# Polyglot Interfaces

| Interface | Method |
| --- | --- |
| `AliasWithoutSemi` | — |
| `ApiClient` | `ApiClient.request` |
| `ApiClient` | `ApiClient.render` |
| `ApiClient` | `ApiClient.quoteNote` |
| `LongHeader` | `LongHeader.skippedDueToLongHeader` |
| `TrailingAlias` | — |
| `IOrderService` | `IOrderService.GetOrder` |
| `PaymentGateway` | `PaymentGateway.charge` |
| `BillingStore` | `BillingStore.first` |
"""
    doc = _make_contract_doc(tmp_path, "CTR-POLY-IFACE", "code_interface", str(src_dir), body_ok)
    rep = ValidationReport()
    verify_code_interface_contract(doc, src_dir, rep)
    assert rep.broken_references == []


def test_trpc_nested_merge_routers_parenthesized_generics_templates_fallback_and_collisions(tmp_path: Path) -> None:
    """Verify tRPC mergeRouters, parenthesized routers, template strings, fallback chunks, and suffix collisions."""
    # Behavioral guard for malformed/unclosed parenthesized tRPC chunks
    assert _extract_trpc_procedures_with_paths("") == []
    assert _extract_trpc_procedures_with_paths("broken: (router({ unclosed") == []

    # Empty dir guard
    empty_dir = tmp_path / "empty_trpc"
    empty_dir.mkdir()
    doc_empty = _make_contract_doc(tmp_path, "CTR-EMPTY-TRPC", "trpc", str(empty_dir), "# Empty\n")
    rep_empty = ValidationReport()
    verify_trpc_contract(doc_empty, empty_dir, rep_empty)
    assert rep_empty.broken_references == []

    # Router 1: nested mergeRouters with generics, spaces, parenthesized router, arrow fns, templates & escapes
    router_ts = _write(
        tmp_path / "appRouter.ts",
        r"""
export const appRouter = router({
  users: (router({
    list: publicProcedure.query(() => []),
  })),
  v2: router({
    users: router({
      list: publicProcedure.query(() => []),
    }),
  }),
  helper: () => ({ ignored: 1 }),
  cb: (x: string) => x,
  billing: mergeRouters <AppCtx> (
    router <SubCtx> ({
      charge: publicProcedure.mutation(() => `ok \` ${fmt({ id: 1 })} done`),
      refund: publicProcedure.mutation(() => 'don\'t fail'),
    }),
    {
      audit: publicProcedure.query(() => true),
    }
  ),
  refMerge: mergeRouters,
  emptyMerge: mergeRouters(),
  badMerge: mergeRouters<Unclosed(,
  refRouter: router,
  badRouter: router<Unclosed(,
  "   ": publicProcedure.query(() => 1),
});
""",
    )
    body_trpc = """
# tRPC Contract

| Procedure | Description |
| --- | --- |
| `users.list` | List users v1 |
| `v2.users.list` | List users v2 |
| `billing.charge` | Charge customer |
| `billing.refund` | Refund payment |
| `billing.audit` | Audit billing |
"""
    doc_trpc = _make_contract_doc(tmp_path, "CTR-TRPC", "trpc", str(router_ts), body_trpc)
    rep_trpc = ValidationReport()
    verify_trpc_contract(doc_trpc, router_ts, rep_trpc)
    assert rep_trpc.broken_references == []

    # Missing `users.list` (colliding suffix with `v2.users.list`) triggers drift
    body_missing = body_trpc.replace("| `users.list` | List users v1 |\n", "")
    doc_missing = _make_contract_doc(tmp_path, "CTR-TRPC-DRIFT", "trpc", str(router_ts), body_missing)
    rep_missing = ValidationReport()
    verify_trpc_contract(doc_missing, router_ts, rep_missing)
    assert any("users.list" in msg for msg in rep_missing.broken_references)

    # Router 2: fallback object-literal router without standard router(...) helper, containing escaped strings
    fallback_ts = _write(
        tmp_path / "fallback.ts",
        r"""
const note = "ignore \"quoted\" { fake: publicProcedure.query(() => 1) }";
export default {
  ping: publicProcedure.query(() => "pong"),
  update: publicProcedure.mutation(() => true),
};
""",
    )
    doc_fallback = _make_contract_doc(
        tmp_path,
        "CTR-TRPC-FALLBACK",
        "trpc",
        str(fallback_ts),
        """
# Fallback tRPC

| Procedure | Description |
| --- | --- |
| `ping` | Health check |
| `update` | Update state |
""",
    )
    report_fallback = ValidationReport()
    verify_trpc_contract(doc_fallback, fallback_ts, report_fallback)
    assert report_fallback.broken_references == []


def test_websocket_signalr_lifecycle_type_decl_and_empty_guards(tmp_path: Path) -> None:
    """Verify SignalR lifecycle/type-declaration filtering and empty-event WebSocket guards."""
    empty_dir = tmp_path / "empty_ws"
    empty_dir.mkdir()
    doc_empty = _make_contract_doc(tmp_path, "CTR-WS-EMPTY", "websocket", str(empty_dir), "# WS\n")
    rep_empty = ValidationReport()
    verify_websocket_contract(doc_empty, empty_dir, rep_empty)
    assert rep_empty.broken_references == []

    lifecycle_js = _write(tmp_path / "lifecycle.js", 'socket.on("connection", () => {});\n')
    report_lifecycle = ValidationReport()
    verify_websocket_contract(doc_empty, lifecycle_js, report_lifecycle)
    assert report_lifecycle.broken_references == []

    hub_cs = _write(
        tmp_path / "ChatHub.cs",
        """
public class ForwardOnlyHub : Hub;

public class ChatHub : Hub
{
    public override Task OnConnectedAsync() { return Task.CompletedTask; }
    public virtual record NestedEnvelope(string Body);
    public Task SendMessage(string user, string text) { return Task.CompletedTask; }
}
""",
    )
    doc_hub = _make_contract_doc(
        tmp_path,
        "CTR-WS-HUB",
        "websocket",
        str(hub_cs),
        """
# SignalR Hub Contract

| Event | Description |
| --- | --- |
| `SendMessage` | Broadcast chat message |
""",
    )
    rep_hub = ValidationReport()
    verify_websocket_contract(doc_hub, hub_cs, rep_hub)
    assert rep_hub.broken_references == []

    # Omitting SendMessage reports drift while OnConnectedAsync and NestedEnvelope remain excluded
    doc_hub_drift = _make_contract_doc(tmp_path, "CTR-WS-DRIFT", "websocket", str(hub_cs), "# Empty\n")
    rep_hub_drift = ValidationReport()
    verify_websocket_contract(doc_hub_drift, hub_cs, rep_hub_drift)
    assert len(rep_hub_drift.broken_references) == 1
    assert "SendMessage" in rep_hub_drift.broken_references[0]


def test_mcp_python_incomplete_decorator_fallback_imperative_registration_and_edge_cases(tmp_path: Path) -> None:
    """Verify MCP Python decorator fallback splitting, imperative registration, and EOF/empty guards."""
    assert extract_mcp_symbols_from_text(".py", '@mcp.tool(name="unclosed"\ndef ignored(): pass\n') == ([], [], [])

    empty_dir = tmp_path / "empty_mcp"
    empty_dir.mkdir()
    doc_empty = _make_contract_doc(tmp_path, "CTR-MCP-EMPTY", "mcp", str(empty_dir), "# MCP\n")
    rep_empty = ValidationReport()
    verify_mcp_contract(doc_empty, empty_dir, rep_empty)
    assert rep_empty.broken_references == []

    no_tools_py = _write(tmp_path / "no_tools.py", "def helper():\n    return 1\n")
    rep_no_tools = ValidationReport()
    verify_mcp_contract(doc_empty, no_tools_py, rep_no_tools)
    assert rep_no_tools.broken_references == []

    # File with incomplete decorator args (triggering depth-0 _split_top_level_args fallback),
    # spaced decorator call, trailing garbage on decorator line, imperative add_tool, and no trailing newline.
    server_py = tmp_path / "mcp_server.py"
    server_py.write_text(
        '@mcp.tool (name="spaced_tool")\n'
        "def spaced_fn():\n"
        "    pass\n"
        "\n"
        '@mcp.tool(description="""multi\\"line, desc""", meta={"a": [1, (2, \'val\\\'x,y\')]}, name="search_docs", broken=)\n'
        "def fallback_kw_fn():\n"
        "    pass\n"
        "\n"
        '@mcp.resource("eidos://specs/{id}", broken=)\n'
        "def fallback_pos_fn():\n"
        "    pass\n"
        "\n"
        "@mcp.prompt(broken=)\n"
        "def draft_summary():\n"
        "    pass\n"
        "\n"
        "@mcp.tool() trailing_non_comment\n"
        "def skipped_fn():\n"
        "    pass\n"
        "\n"
        'server.add_tool("imperative_search", spaced_fn)\n'
        "\n"
        "@mcp.tool()\n"
        "def final_tool(): pass",
        encoding="utf-8",
    )

    body_mcp = """
# MCP Server Contract

| Capability | Description |
| --- | --- |
| `spaced_tool` | Spaced decorator |
| `search_docs` | Fallback keyword tool |
| `eidos://specs/{id}` | Fallback positional resource |
| `draft_summary` | Prompt fallback to function name |
| `imperative_search` | Imperative registration |
| `final_tool` | Last line without trailing newline |
"""
    doc_mcp = _make_contract_doc(tmp_path, "CTR-MCP-PY", "mcp", str(server_py), body_mcp)
    rep_mcp = ValidationReport()
    verify_mcp_contract(doc_mcp, server_py, rep_mcp)
    assert rep_mcp.broken_references == []

    # Trailing bare decorator and unclosed paren at EOF fail closed without crashing
    eof_py = tmp_path / "mcp_eof.py"
    eof_py.write_text('@mcp.tool(name="unclosed"\n@mcp.tool', encoding="utf-8")
    rep_eof = ValidationReport()
    verify_mcp_contract(doc_empty, eof_py, rep_eof)
    assert any("Invalid MCP specification_file" in e and "mcp_eof.py" in e for e in rep_eof.broken_references)


def test_polyglot_cli_rust_clap_escapes_char_literals_malformed_attrs_and_contrast_cues(tmp_path: Path) -> None:
    """Verify Rust Clap enum escapes, char literals, malformed attributes, and AsciiDoc contrast cues."""
    assert _extract_rust_clap_arg_flags("#[arg(long\npub broken: bool,\n") == []

    empty_dir = tmp_path / "empty_cli"
    empty_dir.mkdir()
    doc_empty = _make_contract_doc(tmp_path, "CTR-CLI-EMPTY", "cli_args", str(empty_dir), "# CLI\n")
    rep_empty = ValidationReport()
    verify_polyglot_cli_contract(doc_empty, empty_dir, rep_empty)
    assert rep_empty.broken_references == []

    rust_cli = _write(
        tmp_path / "main.rs",
        r"""
#[derive(Subcommand) extra]
enum IgnoredMalformed {}

#[derive(Subcommand)]
struct NotAnEnum {}

#[arg(long) extra]
fn ignored_attr() {}

#[derive(Subcommand) ]
pub enum Commands {
    Build {
        #[arg(long, help = "emit \"json\" output")]
        format: String,
        #[arg(long, default_value_t = ',')]
        delimiter: char,
    },
    Deploy {
        #[arg(long) ]
        target: String,
    },
}
""",
    )

    body_rs = """
# Rust CLI Contract

## Commands

| Command | Flags |
| --- | --- |
| `build` | `--format`, `--delimiter` (instead of `--legacy-flag`) |
| `deploy` | `--target` |
"""
    doc_rs = _make_contract_doc(tmp_path, "CTR-CLI-RS", "cli_args", str(rust_cli), body_rs)
    rep_rs = ValidationReport()
    verify_polyglot_cli_contract(doc_rs, rust_cli, rep_rs)
    assert rep_rs.broken_references == []

    # Fabricated non-contrasted flag still reports drift
    body_rs_drift = body_rs.replace("`--target`", "`--target`, `--bogus-flag`")
    doc_rs_drift = _make_contract_doc(tmp_path, "CTR-CLI-RS-DRIFT", "cli_args", str(rust_cli), body_rs_drift)
    rep_rs_drift = ValidationReport()
    verify_polyglot_cli_contract(doc_rs_drift, rust_cli, rep_rs_drift)
    assert any("--bogus-flag" in msg for msg in rep_rs_drift.broken_references)
