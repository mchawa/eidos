"""Eidos CLI root dispatcher (CMP-CLI-APP): builds the Typer app, mounts command modules, and fixes help ordering.

Command implementations live in the sibling ``*_commands.py`` / ``*_command.py`` modules (one per C4 Level 3
component).
"""

from pathlib import Path

import typer
from rich.panel import Panel
from rich.table import Table

import eidos
from eidos.cli import (
    context_command,
    doctor_hook_commands,
    drift_commands,
    init_command,
    spec_commands,
)
from eidos.cli._shared import (
    PANEL_KNOWLEDGE,
    PANEL_PLUGINS,
    PANEL_PORTAL,
    PANEL_SETUP,
    PANEL_SPECS,
    console,
)
from eidos.cli.config_commands import config_app
from eidos.cli.delta_commands import delta_app
from eidos.cli.index_commands import index_app
from eidos.cli.memory_commands import memory_app
from eidos.cli.plugin_commands import plugin_app
from eidos.cli.portal_commands import portal_app
from eidos.cli.spec_commands import spec_app

app = typer.Typer(
    name="eidos",
    help="Eidos: Git-Native, Agent-Agnostic Development AI Ecosystem & Lifecycle Orchestrator.",
    add_completion=False,
)

app.add_typer(config_app, name="config", rich_help_panel=PANEL_SETUP)
app.add_typer(spec_app, name="spec", rich_help_panel=PANEL_SPECS)
app.add_typer(delta_app, name="delta", rich_help_panel=PANEL_SPECS)
app.add_typer(index_app, name="index", rich_help_panel=PANEL_KNOWLEDGE)
app.add_typer(memory_app, name="memory", rich_help_panel=PANEL_KNOWLEDGE)
app.add_typer(portal_app, name="portal", rich_help_panel=PANEL_PORTAL)
app.add_typer(plugin_app, name="plugin", rich_help_panel=PANEL_PLUGINS)


def version_callback(value: bool):
    if value:
        typer.echo(f"eidos {eidos.__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: bool | None = typer.Option(
        None,
        "--version",
        "-V",
        help="Show Eidos engine version and exit.",
        callback=version_callback,
        is_eager=True,
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Global path to target project or eidos specifications directory (overridden by subcommand --path).",
    ),
):
    """Eidos: Git-Native, Agent-Agnostic Development AI Ecosystem & Lifecycle Orchestrator."""
    if not isinstance(ctx.obj, dict):
        ctx.obj = {}
    ctx.obj["global_path"] = path


def info():
    """Display Eidos engine version, bundled schemas, and platform status."""
    from eidos.core.spec.validator import SpecValidator

    validator = SpecValidator()
    schemas = sorted(
        {
            s.removeprefix("schemas/v1/")
            for s in validator._schema_cache
            if s.startswith("schemas/v1/") and "/" in s.removeprefix("schemas/v1/")
        }
    )

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")

    grid.add_row("Eidos Engine Version:", f"[bold green]v{eidos.__version__}[/bold green]")
    grid.add_row("Bundled v1 Schemas:", f"[bold yellow]{len(schemas)} loaded[/bold yellow]")
    for s in schemas:
        grid.add_row("", f"• {s}")
    grid.add_row("Supported VCS:", "Git (local repository)")
    grid.add_row(
        "Supported Agents:",
        "Antigravity (agy), Claude Code, Cursor, Aider, Cline, Kilo Code, OpenCode, Codex, Copilot",
    )
    grid.add_row("Plugin Standard:", "agentskills.io (Agent Skills)")

    console.print(Panel(grid, title="[bold blue]Eidos AI Ecosystem[/bold blue]", expand=False))


app.command(rich_help_panel=PANEL_SETUP)(info)

# Mount the root-level commands owned by each command module.
doctor_hook_commands.register(app)
init_command.register(app)
spec_commands.register(app)
drift_commands.register(app)
context_command.register(app)


# Canonical root command order. Command modules register in module order, so the dispatcher pins the
# help layout explicitly instead of relying on import/registration side effects.
ROOT_COMMAND_ORDER = (
    "info",
    "doctor",
    "init",
    "validate",
    "drift",
    "context",
    "hook",
)


def _command_name(command_info: typer.models.CommandInfo) -> str:
    return command_info.name or str(getattr(command_info.callback, "__name__", "")).lower().replace("_", "-")


app.registered_commands.sort(key=lambda c: ROOT_COMMAND_ORDER.index(_command_name(c)))


if __name__ == "__main__":
    app()
