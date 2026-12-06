"""Tests for lazy CLI subcommand dispatch, PEP 562 deferred imports, and lazy Click/Typer AST contract parity."""

from __future__ import annotations

import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

import eidos
import eidos.core
from eidos.cli.main import (
    LAZY_ROOT_COMMANDS,
    LAZY_SUBCOMMANDS,
    ROOT_COMMAND_ORDER,
    LazyTyperGroup,
    app,
)
from eidos.core.spec.cli_contract_parity import verify_cli_contract_commands, verify_cli_contract_commands_multi
from eidos.core.spec.models import SpecDocument, ValidationReport

runner = CliRunner()


def _probe_import_modules(statement: str) -> list[str]:
    """Run an isolated Python interpreter executing ``statement`` and return sorted loaded ``sys.modules`` keys."""
    code = f"import json, sys; {statement}; print(json.dumps(sorted(sys.modules)))"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def test_cli_lazy_subcommand_dispatch_and_deferred_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-CLI-LAZY-SUBCOMMAND-STARTUP: lazy CLI startup, deferred __version__/core exports, help ordering, and generic lazy-CLI parity."""
    # 1. Importing eidos must not eagerly import importlib.metadata, subprocess, or eidos.core submodules.
    mods_after_eidos = set(_probe_import_modules("import eidos"))
    assert "importlib.metadata" not in mods_after_eidos
    assert "subprocess" not in mods_after_eidos
    assert "eidos.core" not in mods_after_eidos
    assert "eidos.cli" not in mods_after_eidos

    # 2. Importing eidos.core must not eagerly load context, validator, jsonschema, or ast_grep_py.
    mods_after_core = set(_probe_import_modules("import eidos.core"))
    assert "eidos.core.index.context" not in mods_after_core
    assert "eidos.core.spec.validator" not in mods_after_core
    assert "jsonschema" not in mods_after_core
    assert "ast_grep_py" not in mods_after_core

    # PEP 562 __getattr__, __dir__, `from eidos.core import ...`, and reload cleanup.
    assert "__version__" in dir(eidos)
    assert isinstance(eidos.__version__, str) and eidos.__version__
    with pytest.raises(AttributeError):
        _ = eidos.NON_EXISTENT_ATTR_XYZ  # type: ignore[attr-defined]
    assert "SpecValidator" in dir(eidos.core)
    from eidos.core import SpecValidator as ImportedSpecValidator

    assert ImportedSpecValidator.__name__ == "SpecValidator"
    assert eidos.core.parse_spec_file.__name__ == "parse_spec_file"
    importlib.reload(eidos.core)
    assert "SpecValidator" not in eidos.core.__dict__
    assert eidos.core.SpecValidator.__name__ == "SpecValidator"
    with pytest.raises(AttributeError):
        _ = eidos.core.NON_EXISTENT_EXPORT_XYZ  # type: ignore[attr-defined]

    # 3. Importing eidos.cli.main or running --version / --help / typo suggestion must NOT import unselected command modules.
    unselected_heavy = {
        "eidos.cli._shared",
        "eidos.cli.portal_commands",
        "eidos.cli.plugin_commands",
        "eidos.cli.delta_commands",
        "eidos.cli.index_commands",
        "eidos.cli.drift_commands",
        "eidos.cli.context_command",
        "eidos.cli.spec_commands",
        "eidos.cli.memory_commands",
        "eidos.cli.doctor_commands",
        "eidos.cli.init_command",
        "eidos.cli.config_commands",
        "jsonschema",
        "ast_grep_py",
    }
    mods_after_main = set(_probe_import_modules("import eidos.cli.main"))
    assert unselected_heavy.isdisjoint(mods_after_main), f"Eagerly loaded: {unselected_heavy & mods_after_main}"

    mods_after_help = set(
        _probe_import_modules(
            "from typer.testing import CliRunner; from eidos.cli.main import app; CliRunner().invoke(app, ['--help'])"
        )
    )
    assert unselected_heavy.isdisjoint(mods_after_help), f"Loaded on --help: {unselected_heavy & mods_after_help}"

    mods_after_version = set(
        _probe_import_modules(
            "from typer.testing import CliRunner; from eidos.cli.main import app; CliRunner().invoke(app, ['--version'])"
        )
    )
    assert unselected_heavy.isdisjoint(mods_after_version), (
        f"Loaded on --version: {unselected_heavy & mods_after_version}"
    )

    mods_after_typo = set(
        _probe_import_modules(
            "from typer.testing import CliRunner; from eidos.cli.main import app; CliRunner().invoke(app, ['drft'])"
        )
    )
    assert unselected_heavy.isdisjoint(mods_after_typo), (
        f"Loaded on typo suggestion: {unselected_heavy & mods_after_typo}"
    )

    # 4. Invoking a single subcommand (`config schema --json`) loads only that command module.
    mods_after_config = set(
        _probe_import_modules(
            "from typer.testing import CliRunner; from eidos.cli.main import app; CliRunner().invoke(app, ['config', 'schema', '--json'])"
        )
    )
    assert "eidos.cli.config_commands" in mods_after_config
    for forbidden in (
        "eidos.cli.portal_commands",
        "eidos.cli.plugin_commands",
        "eidos.cli.delta_commands",
        "eidos.cli.index_commands",
        "eidos.cli.drift_commands",
        "eidos.vcs",
        "eidos.portal",
    ):
        assert forbidden not in mods_after_config, f"Unrelated module imported on config schema: {forbidden}"

    # 5. Root --help preserves exact visual panel ordering, global -p propagation, and stub/real help parity.
    help_res = runner.invoke(app, ["--help"])
    assert help_res.exit_code == 0
    plain_help = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", help_res.output)
    for panel_title in (
        "Setup & Workspace",
        "Governance & Verification",
        "Knowledge Graph & AI Context",
        "Living Catalog & Mutations",
        "Living Web Portal",
        "Agent Ecosystem & Plugins",
    ):
        assert panel_title in plain_help
    expected_help_order = (
        "info",
        "doctor",
        "init",
        "config",
        "validate",
        "drift",
        "context",
        "index",
        "memory",
        "spec",
        "delta",
        "portal",
        "plugin",
    )
    positions = []
    for cmd_name in expected_help_order:
        m = re.search(rf"│\s+{re.escape(cmd_name)}\s+", plain_help)
        assert m is not None, f"Command {cmd_name!r} missing from --help panels"
        positions.append(m.start())
    assert positions == sorted(positions), (
        f"Root help order drifted: {list(zip(expected_help_order, positions, strict=True))}"
    )

    # Verify global -p/--path propagation through lazy subcommand dispatch (`eidos -p <dir> config show --json`).
    ws_dir = tmp_path / "global_path_ws"
    (ws_dir / "eidos").mkdir(parents=True)
    res_global = runner.invoke(app, ["-p", str(ws_dir / "eidos"), "config", "show", "--json"])
    assert res_global.exit_code == 0

    # Verify typo suggestion without loading unselected modules.
    typo_res = runner.invoke(app, ["drft"])
    assert typo_res.exit_code != 0

    # Verify stub help_text & panel stay synchronized with real loaded Typer commands/sub-apps.
    rich_root = typer.main.get_command(app)
    for name, (_, _, stub_help, stub_panel) in LAZY_SUBCOMMANDS.items():
        real_cmd = rich_root.get_command(None, name)  # type: ignore[union-attr]
        assert real_cmd is not None
        assert getattr(real_cmd, "rich_help_panel", None) == stub_panel
        assert (real_cmd.help or "").strip() == stub_help.strip()
    for name, (_, _, stub_help, stub_panel) in LAZY_ROOT_COMMANDS.items():
        real_cmd = rich_root.get_command(None, name)  # type: ignore[union-attr]
        assert real_cmd is not None
        assert getattr(real_cmd, "rich_help_panel", None) == stub_panel
        assert (real_cmd.help or "").strip() == stub_help.strip()

    # Verify rich_markup_mode isolation across LazyTyperGroup instances and _LazyCommandsMapping semantics.
    plain_group = LazyTyperGroup(name="eidos", rich_markup_mode=None)
    assert plain_group.list_commands(None) == [c for c in ROOT_COMMAND_ORDER if c != "info"]
    plain_val = plain_group.get_command(None, "validate")
    rich_val = typer.main.get_command(app).get_command(None, "validate")  # type: ignore[union-attr]
    assert plain_val is not None and rich_val is not None
    assert getattr(plain_val, "rich_markup_mode", None) is None
    assert getattr(rich_val, "rich_markup_mode", None) == "rich"

    assert "config" in plain_group.commands
    assert len(plain_group.commands) == len(ROOT_COMMAND_ORDER) - 1
    with pytest.raises(KeyError):
        _ = plain_group.commands["nonexistent-cmd"]
    with pytest.raises(KeyError):
        del plain_group.commands["nonexistent-cmd"]
    # Deleting a lazy command removes it cleanly without resurrecting it.
    del plain_group.commands["config"]
    assert "config" not in plain_group.commands
    assert plain_group.get_command(None, "config") is None
    with pytest.raises(KeyError):
        _ = plain_group.commands["config"]
    with pytest.raises(KeyError):
        del plain_group.commands["config"]

    plain_group.commands["tmp"] = plain_group._make_help_stub("tmp", "Temp", "Setup")
    assert "tmp" in plain_group.commands
    del plain_group.commands["tmp"]
    assert plain_group.get_command(None, "nonexistent-cmd") is None

    # Mismatched single-command registrar returns None instead of silently hijacking the command name.
    monkeypatch.setitem(
        LAZY_ROOT_COMMANDS,
        "wrong-alias",
        ("eidos.cli.init_command", "register", "Mismatch", "Setup & Workspace"),
    )
    assert plain_group.get_command(None, "wrong-alias") is None

    import typer._click as click_mod

    ctx = click_mod.Context(plain_group)
    formatter = ctx.make_formatter()
    plain_group.format_commands(ctx, formatter)
    plain_text = formatter.getvalue()
    assert "drift" in plain_text
    # Direct indexing during _rendering_help returns a stub without importing.
    plain_group._rendering_help = True
    try:
        stub = plain_group.commands["drift"]
        assert stub.name == "drift"
    finally:
        plain_group._rendering_help = False

    # 6. Generic static AST CLI contract parity: lazy Typer (nested sub-apps, non-`register` registrar, direct fn)
    #    + lazy Click (`@click.group(cls=..., lazy_subcommands=...)`, `from click import Group`, `add_command`, nested groups)
    #    + false-positive resistance against unrelated `cls=` calls (`json.dumps(..., cls=...)`).
    cli_dir = tmp_path / "demo_cli"
    cli_dir.mkdir()
    (cli_dir / "billing_cmds.py").write_text(
        "import typer\n"
        "billing_app = typer.Typer()\n"
        "invoice_app = typer.Typer(name='invoice')\n"
        "billing_app.add_typer(invoice_app, name='invoice')\n"
        "@billing_app.command('charge')\n"
        "def charge(account_id: str = typer.Argument(...)):\n"
        "    pass\n"
        "@invoice_app.command('send')\n"
        "def send(invoice_id: str = typer.Argument(...)):\n"
        "    pass\n",
        encoding="utf-8",
    )
    (cli_dir / "health_cmd.py").write_text(
        "import typer\n"
        "def health(verbose: bool = False):\n"
        "    pass\n"
        "def extra_hidden_root():\n"
        "    pass\n"
        "def register_health(app: typer.Typer) -> None:\n"
        "    app.command('health')(health)\n"
        "    app.command('extra-hidden-root')(extra_hidden_root)\n",
        encoding="utf-8",
    )
    (cli_dir / "ping_cmd.py").write_text(
        "import typer\ndef ping(host: str = typer.Argument(...)):\n    pass\n",
        encoding="utf-8",
    )
    (cli_dir / "admin_reg.py").write_text(
        "import typer\n"
        "audit_app = typer.Typer(name='audit')\n"
        "@audit_app.command('export')\n"
        "def export():\n"
        "    pass\n"
        "def register_admin(app: typer.Typer) -> None:\n"
        "    app.add_typer(audit_app, name='audit')\n",
        encoding="utf-8",
    )
    typer_main = cli_dir / "entry.py"
    typer_main.write_text(
        "import typer\n"
        "from typer.core import TyperGroup\n"
        "LAZY_GROUPS = {'billing': 'billing_cmds:billing_app', 42: 'bad:key', 'Bad Slug!': 'bad:slug', 'missing': 'no_such_mod:x'}\n"
        "LAZY_ROOTS = {'health': ('health_cmd', 'register_health', 'Check health'), 'ping': ('ping_cmd', 'ping', 'Ping host'), 'audit': ('admin_reg', 'register_admin', 'Audit')}\n"
        "UNRELATED = {'phantom': ('ping_cmd', 'ping')}\n"
        "class DemoLazyGroup(TyperGroup):\n"
        "    def get_command(self, ctx, name):\n"
        "        return LAZY_GROUPS.get(name) or LAZY_ROOTS.get(name)\n"
        "app = typer.Typer(cls=DemoLazyGroup)\n",
        encoding="utf-8",
    )
    ctr_doc = SpecDocument(
        file_path=tmp_path / "ctr-demo-cli.adoc",
        doc_type="tech/contract",
        doc_id="CTR-DEMO-CLI",
        frontmatter={"type": "tech/contract", "id": "CTR-DEMO-CLI", "protocol": "cli_args"},
        body=(
            "=== `demo billing`\n"
            "* **Sub-commands**:\n"
            "  - `charge <account_id>`\n"
            "  - `invoice send <invoice_id>`\n\n"
            "=== `demo health`\n"
            "Checks service health.\n\n"
            "=== `demo ping <host>`\n"
            "Pings target host.\n\n"
            "=== `demo audit`\n"
            "* **Sub-commands**:\n"
            "  - `export`\n"
        ),
    )
    rep = ValidationReport(documents=[ctr_doc])
    verify_cli_contract_commands(ctr_doc, typer_main, rep)
    assert rep.broken_references == []

    # Multi-file discovery prioritizes lazy entrypoints ahead of sibling sub-apps.
    rep_multi = ValidationReport(documents=[ctr_doc])
    verify_cli_contract_commands_multi(
        ctr_doc,
        [
            cli_dir / "billing_cmds.py",
            typer_main,
            cli_dir / "health_cmd.py",
            cli_dir / "ping_cmd.py",
            cli_dir / "admin_reg.py",
        ],
        rep_multi,
    )
    assert rep_multi.broken_references == []

    # Missing documented subcommand under `Sub-commands` triggers real subcommand parity failure.
    ctr_bad_sub = SpecDocument(
        file_path=tmp_path / "ctr-demo-cli-bad.adoc",
        doc_type="tech/contract",
        doc_id="CTR-DEMO-CLI",
        frontmatter={"type": "tech/contract", "id": "CTR-DEMO-CLI", "protocol": "cli_args"},
        body=(
            "=== `demo billing`\n"
            "* **Sub-commands**:\n"
            "  - `invoice send <invoice_id>`\n\n"
            "=== `demo health`\n"
            "=== `demo ping <host>`\n"
            "=== `demo audit`\n"
            "* **Sub-commands**:\n"
            "  - `export`\n"
        ),
    )
    rep_bad = ValidationReport(documents=[ctr_bad_sub])
    verify_cli_contract_commands(ctr_bad_sub, typer_main, rep_bad)
    assert any("charge" in err for err in rep_bad.broken_references)

    # Click documented pattern: `@click.group(cls=LazyGroup, lazy_subcommands=...)` + `from click import Group`
    # + `add_command` + nested sub-group + missing sibling guard.
    click_dir = tmp_path / "click_demo"
    click_dir.mkdir()
    (click_dir / "ops_mod.py").write_text(
        "import click\n"
        "@click.group()\n"
        "def ops():\n"
        "    pass\n"
        "@click.command('deploy')\n"
        "def deploy():\n"
        "    pass\n"
        "ops.add_command(deploy)\n"
        "@ops.group('db')\n"
        "def db():\n"
        "    pass\n"
        "@db.command('migrate')\n"
        "def migrate():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (click_dir / "status_mod.py").write_text(
        "import click\n@click.command('status')\ndef status():\n    pass\ndef helper_not_click():\n    pass\n",
        encoding="utf-8",
    )
    click_main = click_dir / "cli.py"
    click_main.write_text(
        "from click import Group, group\n"
        "class LazyClickGroup(Group):\n"
        "    pass\n"
        "@group(cls=LazyClickGroup, lazy_subcommands={'ops': 'ops_mod:ops', 'status': 'status_mod:status', 'notcmd': 'status_mod:helper_not_click', 'missing': 'no_mod:x'})\n"
        "def cli():\n"
        "    pass\n",
        encoding="utf-8",
    )
    ctr_click = SpecDocument(
        file_path=tmp_path / "ctr-click-cli.adoc",
        doc_type="tech/contract",
        doc_id="CTR-CLICK-CLI",
        frontmatter={"type": "tech/contract", "id": "CTR-CLICK-CLI", "protocol": "cli_args"},
        body=(
            "=== `tool ops`\n* **Sub-commands**:\n  - `deploy`\n  - `db migrate`\n\n=== `tool status`\nShow status.\n"
        ),
    )
    rep_click = ValidationReport(documents=[ctr_click])
    verify_cli_contract_commands(ctr_click, click_main, rep_click)
    assert rep_click.broken_references == []

    # False-positive resistance: unrelated `json.dumps(..., cls=CustomEncoder)` + non-CLI dicts must NOT inject commands.
    fp_dir = tmp_path / "fp_demo"
    fp_dir.mkdir()
    (fp_dir / "utils.py").write_text("def format_xml(data: str) -> str:\n    return data\n", encoding="utf-8")
    fp_main = fp_dir / "app.py"
    fp_main.write_text(
        "import json\n"
        "import typer\n"
        "class CustomEnc(json.JSONEncoder):\n"
        "    pass\n"
        "FORMATTERS = {'xml': ('utils', 'format_xml')}\n"
        "app = typer.Typer()\n"
        "@app.command('run')\n"
        "def run():\n"
        "    return json.dumps({}, cls=CustomEnc)\n",
        encoding="utf-8",
    )
    ctr_fp = SpecDocument(
        file_path=tmp_path / "ctr-fp.adoc",
        doc_type="tech/contract",
        doc_id="CTR-FP",
        frontmatter={"type": "tech/contract", "id": "CTR-FP", "protocol": "cli_args"},
        body="=== `fp run`\nRun command.\n",
    )
    rep_fp = ValidationReport(documents=[ctr_fp])
    verify_cli_contract_commands(ctr_fp, fp_main, rep_fp)
    assert rep_fp.broken_references == []


def test_lazy_cli_info_and_shared_compat() -> None:
    """Verify info command, root command loading cache, and deferred _shared compatibility."""
    from eidos.cli import _shared

    res_info = runner.invoke(app, ["info"])
    assert res_info.exit_code == 0
    assert "Eidos Engine Version:" in re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", res_info.output)

    res_cfg_1 = runner.invoke(app, ["config", "schema", "--json"])
    res_cfg_2 = runner.invoke(app, ["config", "schema", "--json"])
    assert res_cfg_1.exit_code == 0 and res_cfg_2.exit_code == 0

    assert callable(_shared._glob_with_py312_recursive_star)
    with pytest.raises(AttributeError):
        _ = _shared.NO_SUCH_SHARED_HELPER_XYZ  # type: ignore[attr-defined]
