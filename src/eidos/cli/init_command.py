"""Repository bootstrapping command (`eidos init`)."""

from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from eidos.cli._shared import (
    PANEL_SETUP,
    _safe_is_symlink,
    _safe_resolve,
    cli_error_boundary,
    console,
    fail_cli,
    get_global_cli_path,
)
from eidos.cli._workspace import resolve_cli_workspace
from eidos.core.lifecycle.initializer import _is_explicit_eidos_spec_dir, init_repository
from eidos.core.workspace.project import _has_symlink_loop


def init_cmd(
    target_path: Path | None = typer.Argument(
        None,
        help="Target project directory to initialize with Eidos (defaults to current directory).",
        readable=False,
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
    agents_md: bool = typer.Option(
        True,
        "--agents-md/--no-agents-md",
        help="Project or refresh the canonical Eidos managed block in root AGENTS.md (and CLAUDE.md if present).",
    ),
):
    """Initialize a repository with an empty Eidos living specification skeleton."""
    raw_target = target_path if target_path is not None else (get_global_cli_path() or Path("."))
    is_explicit_eidos = _is_explicit_eidos_spec_dir(raw_target)
    ws_check_target = (
        raw_target
        if (is_explicit_eidos or _safe_is_symlink(raw_target) or _has_symlink_loop(raw_target))
        else (raw_target / "eidos")
    )
    resolve_cli_workspace(
        ws_check_target,
        param_name="target_path",
        explicit_target=True,
        require_eidos=False,
        strict_config=False,
        error_label="✗ Initialization Failed",
    )
    project_dir = (
        (raw_target.parent if str(raw_target.parent) != "" else Path(".")) if is_explicit_eidos else raw_target
    )
    display_target = _safe_resolve(project_dir)
    console.print(
        f"[bold cyan]Initializing empty Eidos skeleton in:[/bold cyan] {escape(str(display_target))}\n",
        soft_wrap=True,
    )

    with cli_error_boundary(label="✗ Initialization Failed"):
        success, msg, created_files = init_repository(
            project_dir=raw_target,
            title=title,
            force=force,
            ci=ci,
        )

    if not success:
        fail_cli(msg, label="✗ Initialization Failed")

    agents_res = None
    claude_res = None
    if agents_md:
        from eidos.plugin.agents_md import (
            project_agents_md_block,
            project_claude_import_block,
            resolve_plugin_root,
            should_project_claude_import,
        )
        from eidos.plugin.managed_block import BlockStatus

        try:
            plugin_root = resolve_plugin_root(project_dir)
            agents_res = project_agents_md_block(plugin_root, force=force)
            if should_project_claude_import(plugin_root):
                claude_res = project_claude_import_block(plugin_root, force=force)
        except (ValueError, OSError, RuntimeError) as exc:
            fail_cli(f"Failed to update root AGENTS.md / CLAUDE.md: {exc}", label="✗ Initialization Failed")
    else:
        BlockStatus = None  # type: ignore[assignment]

    table = Table(title="Scaffolded Eidos Skeleton", show_header=True)
    table.add_column("Skeleton File", style="bold cyan")
    table.add_column("Path", style="dim")

    for f in created_files:
        rel = f.relative_to(project_dir) if f.is_relative_to(project_dir) else f
        table.add_row(escape(f.name), escape(str(rel)))

    console.print(table)
    console.print(f"\n[bold green]✓[/bold green] {escape(msg)}", soft_wrap=True)
    if agents_res is not None and BlockStatus is not None:
        if agents_res.status in (BlockStatus.CREATED, BlockStatus.APPENDED):
            console.print(f"[dim]Projected Eidos managed block into {escape(str(agents_res.path))}.[/dim]")
        elif agents_res.status == BlockStatus.UPDATED:
            console.print(f"[dim]Refreshed Eidos managed block in {escape(str(agents_res.path))}.[/dim]")
        elif not agents_res.status.written and agents_res.status != BlockStatus.OPTED_OUT:
            console.print(
                f"[bold yellow]Warning:[/bold yellow] AGENTS.md block not updated "
                f"({escape(agents_res.status.value)}: {escape(agents_res.detail)}).",
                soft_wrap=True,
            )
    if (
        claude_res is not None
        and BlockStatus is not None
        and not claude_res.status.written
        and claude_res.status != BlockStatus.OPTED_OUT
    ):
        console.print(
            f"[bold yellow]Warning:[/bold yellow] CLAUDE.md block not updated "
            f"({escape(claude_res.status.value)}: {escape(claude_res.detail)}).",
            soft_wrap=True,
        )
    console.print("[dim]Next steps:[/dim]")
    console.print("  • Author your system vision in [cyan]eidos/system.md[/cyan].")
    console.print("  • Define your operating envelope and trust boundaries in [cyan]eidos/security.md[/cyan].")
    console.print(
        "  • Create specifications using [cyan]eidos spec create <type> <id> --title <title>[/cyan] or AI agent skills."
    )
    console.print("  • Run [cyan]eidos validate eidos[/cyan] to verify specification compliance.")
    console.print("  • Run [cyan]eidos index sync[/cyan] to initialize the architectural knowledge graph index.")
    console.print(
        "  • (Optional) Install the Eidos Agent Skill via [cyan]npx skills add mchawa/eidos[/cyan] "
        "(or [cyan]uvx npx-skills add mchawa/eidos[/cyan] without Node)."
    )


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("init", rich_help_panel=PANEL_SETUP)(init_cmd)
