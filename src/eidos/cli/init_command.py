"""Repository bootstrapping command (`eidos init`)."""

from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from eidos.cli._shared import PANEL_SETUP, console, fail_cli, get_global_cli_path
from eidos.core.lifecycle.initializer import _is_explicit_eidos_spec_dir, init_repository


def init_cmd(
    target_path: Path | None = typer.Argument(
        None,
        help="Target project directory to initialize with Eidos (defaults to current directory).",
    ),
    title: str | None = typer.Option(
        None,
        "--title",
        "-t",
        help="Human-readable system title (e.g. 'My Application').",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force initialization even if eidos/ directory already exists.",
    ),
    ci: str | None = typer.Option(
        None,
        "--ci",
        help="Optional turnkey CI workflow template to scaffold ('github' or 'gitlab').",
    ),
):
    """Initialize a repository with an empty Eidos living specification skeleton."""
    project_dir = target_path if target_path is not None else (get_global_cli_path() or Path("."))
    if _is_explicit_eidos_spec_dir(project_dir):
        project_dir = project_dir.parent if str(project_dir.parent) != "" else Path(".")
    console.print(
        f"[bold cyan]Initializing empty Eidos skeleton in:[/bold cyan] {escape(str(project_dir.resolve()))}\n",
        soft_wrap=True,
    )

    try:
        success, msg, created_files = init_repository(
            project_dir=project_dir,
            title=title,
            force=force,
            ci=ci,
        )
    except ValueError as exc:
        fail_cli(str(exc), label="✗ Initialization Failed")

    if not success:
        fail_cli(msg, label="✗ Initialization Failed")

    from eidos.plugin.installer import refresh_agents_md_subprojects
    from eidos.plugin.managed_block import BlockStatus

    refresh_res = refresh_agents_md_subprojects(project_dir)

    table = Table(title="Scaffolded Eidos Skeleton", show_header=True)
    table.add_column("Skeleton File", style="bold cyan")
    table.add_column("Path", style="dim")

    for f in created_files:
        rel = f.relative_to(project_dir) if f.is_relative_to(project_dir) else f
        table.add_row(escape(f.name), escape(str(rel)))

    console.print(table)
    console.print(f"\n[bold green]✓[/bold green] {escape(msg)}", soft_wrap=True)
    if refresh_res is not None and refresh_res.status == BlockStatus.UPDATED:
        console.print("[dim]Refreshed monorepo sub-project list in root AGENTS.md.[/dim]")
    console.print("[dim]Next steps:[/dim]")
    console.print("  • Author your system vision in [cyan]eidos/system.adoc[/cyan].")
    console.print(
        "  • Create specifications using [cyan]eidos spec create <type> <id> --title <title>[/cyan] or AI agent skills."
    )
    console.print("  • Run [cyan]eidos validate eidos[/cyan] to verify specification compliance.")
    console.print("  • Run [cyan]eidos index sync[/cyan] to initialize the architectural knowledge graph index.")
    console.print("  • (Optional) Install agent plugins using [cyan]eidos plugin install <target>[/cyan].")


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("init", rich_help_panel=PANEL_SETUP)(init_cmd)
