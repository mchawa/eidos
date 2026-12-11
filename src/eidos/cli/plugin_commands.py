"""Agent plugin lifecycle commands (`eidos plugin ...`)."""

from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    _is_repo_named_eidos,
    console,
    echo_json,
    fail_cli,
    get_global_cli_path,
    load_cli_repo_config,
    resolve_cli_eidos_dir,
    resolve_cli_repo_root,
)
from eidos.core.workspace.config import EidosConfig
from eidos.core.workspace.project import _safe_resolve_or_none
from eidos.plugin.installer import (
    _validate_plugin_project_dir_not_symlink,
    install_plugin,
    list_supported_targets,
    locate_plugin_bundle,
    uninstall_plugin,
    update_plugin,
)
from eidos.plugin.skills_lock import normalize_plugin_target
from eidos.plugin.validator import validate_plugin_package
from eidos.plugin.version import (
    check_plugin_version_status,
    get_bundled_plugin_version,
)

plugin_app = typer.Typer(
    name="plugin",
    help="Manage, install, and validate Eidos Agent Skills (agentskills.io).",
    add_completion=False,
)


def _resolve_plugin_project_dir(project_dir: Path | None) -> Path | None:
    """Resolve effective project_dir from subcommand --project-dir or global root -p/--path (normalizing trailing eidos/)."""
    target = project_dir if project_dir is not None else get_global_cli_path()
    if target is None:
        return None
    if target.name == "eidos" and not target.is_symlink():
        resolved = _safe_resolve_or_none(target)
        if resolved is not None and not _is_repo_named_eidos(resolved):
            return target.parent if str(target.parent) != "" else Path(".")
    return target


def _load_plugin_repo_config(project_dir: Path | None) -> EidosConfig:
    if project_dir is not None:
        try:
            _validate_plugin_project_dir_not_symlink(project_dir)
        except FileExistsError as exc:
            fail_cli(str(exc), label="✗ Error")
        base = _safe_resolve_or_none(project_dir)
        if base is None:
            fail_cli(
                f"Project directory '{project_dir}' cannot be resolved safely (possible symlink loop).",
                label="✗ Error",
            )
        if base.name == "eidos" and not _is_repo_named_eidos(base):
            cfg_eidos = base
            cfg_root = base.parent
        else:
            cfg_eidos = base / "eidos"
            cfg_root = base
    else:
        raw_eidos = resolve_cli_eidos_dir(None)
        if raw_eidos.is_symlink():
            fail_cli(
                f"Specifications directory '{raw_eidos}' is a symlink; refusing to operate through symlink.",
                label="✗ Error",
            )
        cfg_eidos = _safe_resolve_or_none(raw_eidos)
        if cfg_eidos is None:
            fail_cli(
                f"Specifications directory '{raw_eidos}' cannot be resolved safely (possible symlink loop).",
                label="✗ Error",
            )
        cfg_root = resolve_cli_repo_root(cfg_eidos, fallback_start=Path.cwd())
    return load_cli_repo_config(cfg_eidos, repo_root=cfg_root)


def _resolve_plugin_bundle_dir(plugin_path: Path | None) -> Path:
    """Resolve explicit ``plugin_path`` or locate the bundled/reference Agent Skills package."""
    if plugin_path is not None:
        return plugin_path
    try:
        return locate_plugin_bundle()
    except FileNotFoundError:
        return Path("assets/plugin_reference")


def _normalize_target_list(raw_targets: list[str]) -> tuple[list[str], str]:
    """Validate and normalize one or more plugin target slugs, exiting with code 2 on invalid names."""
    normalized: list[str] = []
    for raw_t in raw_targets:
        try:
            normalized.append(normalize_plugin_target(raw_t))
        except ValueError as exc:
            fail_cli(str(exc), exit_code=2)
    return normalized, ", ".join(normalized)


def _resolve_plugin_targets(
    targets: list[str] | None,
    repo_cfg: EidosConfig,
    command_label: str,
) -> tuple[list[str], str]:
    raw_list = list(targets) if targets else list(repo_cfg.plugin.targets)
    if not raw_list:
        fail_cli(
            f"Missing argument 'TARGETS' and no 'plugin.targets' configured in eidos/eidos.yaml. "
            f"Pass one or more targets (e.g. 'eidos plugin {command_label} cursor' or 'eidos plugin {command_label} claude windsurf') "
            f"or configure plugin.targets.",
            exit_code=2,
        )
    return _normalize_target_list(raw_list)


@plugin_app.command("install")
def plugin_install(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help="One or more agent targets in project scope (run 'eidos plugin info' to list all 24 native targets; other skills.sh slugs require npx-skills/npx; defaults to plugin.targets in eidos/eidos.yaml)."
        ),
    ] = None,
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        "-p",
        help="Root directory of the project (defaults to current working directory).",
    ),
    force: bool = typer.Option(
        False,
        "--force/--no-force",
        help="Overwrite existing files at destination.",
    ),
    copy: bool = typer.Option(
        False,
        "--copy/--no-copy",
        help="Copy skill files instead of creating internal symlinks for custom-directory clients (also forwarded to npx skills).",
    ),
):
    """Install Eidos Agent Skills and canonical root AGENTS.md in project scope."""
    eff_project_dir = _resolve_plugin_project_dir(project_dir)
    repo_cfg = _load_plugin_repo_config(eff_project_dir)
    resolved_targets, target_label = _resolve_plugin_targets(targets, repo_cfg, "install")
    console.print(
        f"[bold cyan]Installing Eidos Agent Plugin[/bold cyan] (scope: [bold green]project[/bold green], target: [bold green]{target_label}[/bold green])...\n"
    )

    try:
        results = install_plugin(
            target=resolved_targets,
            project_dir=eff_project_dir,
            force=force,
            copy=copy,
        )
        for res in results:
            if res.success:
                console.print(
                    f"[bold green]✓[/bold green] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
                )
                console.print(f"  [dim]Destination: {escape(str(res.destination))}[/dim]")
            else:
                console.print(
                    f"[bold red]✗[/bold red] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
                )

        console.print("\n[bold green]Success![/bold green] The Eidos Agent Plugin is installed and ready.")
        console.print("AI agents can now discover Eidos living specifications, C4 architectures, and Agent Skills.\n")
    except FileExistsError as e:
        fail_cli(str(e), label="✗ Error")
    except Exception as e:
        fail_cli(str(e), label="Installation Failed")


@plugin_app.command("uninstall")
def plugin_uninstall(
    targets: Annotated[
        list[str],
        typer.Argument(
            help="One or more agent targets to remove in project scope (run 'eidos plugin info' to list all 24 native targets; external skills.sh slugs are also supported)."
        ),
    ],
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        "-p",
        help="Root directory of the project (defaults to current working directory).",
    ),
):
    """Uninstall / remove the Eidos agent plugin from project scope."""
    eff_project_dir = _resolve_plugin_project_dir(project_dir)
    normalized, target_label = _normalize_target_list(list(targets))
    console.print(
        f"[bold cyan]Uninstalling Eidos Agent Plugin[/bold cyan] (scope: [bold green]project[/bold green], target: [bold green]{target_label}[/bold green])...\n"
    )

    try:
        results = uninstall_plugin(target=normalized, project_dir=eff_project_dir)
    except Exception as e:
        fail_cli(str(e), label="Uninstall Failed")

    failed = False
    for res in results:
        if not res.success:
            failed = True
            console.print(
                f"[bold red]✗[/bold red] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
            )
        elif res.removed:
            console.print(
                f"[bold green]✓[/bold green] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
            )
        else:
            console.print(
                f"[bold yellow]•[/bold yellow] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
            )

    if failed:
        console.print("\n[bold red]Uninstall Failed:[/bold red] One or more plugin targets could not be removed.")
        raise typer.Exit(code=1)

    console.print("\n[bold green]Success![/bold green] Plugin cleanup complete.")


@plugin_app.command("version")
def plugin_version(
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        "-p",
        help="Root directory of the project (defaults to current working directory).",
    ),
):
    """Display and compare bundled vs installed Agent Plugin version."""
    eff_project_dir = _resolve_plugin_project_dir(project_dir)
    status_info = check_plugin_version_status(project_dir=eff_project_dir)

    table = Table(title="Eidos Agent Plugin Version Status", show_header=True)
    table.add_column("Property", style="bold cyan")
    table.add_column("Value", style="white")

    table.add_row(
        "Bundled Version",
        f"[bold green]{escape(str(status_info['bundled_version']))}[/bold green] (bundled plugin)",
    )

    inst_ver = status_info["installed_version"]
    if inst_ver:
        table.add_row("Installed Version", f"[bold cyan]{escape(str(inst_ver))}[/bold cyan]")
    else:
        table.add_row("Installed Version", "[dim]Not installed[/dim]")

    table.add_row("Plugin Location", escape(str(status_info["plugin_dir"])))

    status = status_info["status"]
    if status == "up_to_date":
        status_badge = "[bold green]✓ Up to date[/bold green]"
    elif status == "modified":
        status_badge = f"[bold yellow]✎ Modified ({escape(str(status_info['status_text']))})[/bold yellow]"
    elif status == "outdated":
        status_badge = f"[bold yellow]▲ Outdated ({escape(str(status_info['status_text']))})[/bold yellow]"
    elif status == "newer":
        status_badge = (
            f"[bold blue]◆ Newer ({escape(str(inst_ver))} > {escape(str(status_info['bundled_version']))})[/bold blue]"
        )
    elif status == "invalid":
        status_badge = f"[bold red]✗ Invalid SemVer ({escape(str(inst_ver))})[/bold red]"
    else:
        status_badge = "[dim]○ Not installed in project scope[/dim]"

    table.add_row("Sync Status", status_badge)

    console.print(table)

    if status == "outdated":
        console.print(
            "\n[bold yellow]Update Available:[/bold yellow] Run [bold green]eidos plugin update <target>[/bold green] to upgrade to the latest bundled version.\n"
        )
    elif status == "modified":
        console.print(
            "\n[bold yellow]Local Modifications Detected:[/bold yellow] Run [bold green]eidos plugin install <target> --force[/bold green] to reconcile skipped skill files with the bundled version.\n"
        )
    elif status == "not_installed":
        console.print(
            "\n[dim]Note:[/dim] Run [bold green]eidos plugin install <target>[/bold green] to install the plugin into this project.\n"
        )


@plugin_app.command("update")
def plugin_update(
    targets: Annotated[
        list[str] | None,
        typer.Argument(
            help="One or more agent targets to update in project scope (run 'eidos plugin info' to list all 24 native targets; other skills.sh slugs require npx-skills/npx; defaults to plugin.targets in eidos/eidos.yaml)."
        ),
    ] = None,
    project_dir: Path | None = typer.Option(
        None,
        "--project-dir",
        "-p",
        help="Root directory of the project (defaults to current working directory).",
    ),
):
    """Update project-scoped Agent Plugin to the latest bundled version."""
    eff_project_dir = _resolve_plugin_project_dir(project_dir)
    repo_cfg = _load_plugin_repo_config(eff_project_dir)
    resolved_targets, target_label = _resolve_plugin_targets(targets, repo_cfg, "update")
    console.print(
        f"[bold cyan]Updating Eidos Agent Plugin[/bold cyan] (scope: [bold green]project[/bold green], target: [bold green]{target_label}[/bold green])...\n"
    )

    try:
        prev_ver, current_ver, results = update_plugin(
            target=resolved_targets,
            project_dir=eff_project_dir,
        )
        for res in results:
            if res.success:
                console.print(
                    f"[bold green]✓[/bold green] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
                )
            else:
                console.print(
                    f"[bold red]✗[/bold red] [bold]{escape(str(res.target).upper())}:[/bold] {escape(str(res.message))}"
                )

        if prev_ver is None:
            console.print(
                f"\n[bold green]Success![/bold green] Installed Eidos Agent Plugin at [bold cyan]v{escape(str(current_ver))}[/bold cyan].\n"
            )
        elif prev_ver == current_ver:
            console.print(
                f"\n[bold green]Success![/bold green] Plugin is already at latest version [bold cyan]v{escape(str(current_ver))}[/bold cyan] (files refreshed).\n"
            )
        else:
            console.print(
                f"\n[bold green]Success![/bold green] Upgraded Eidos Agent Plugin from [bold yellow]v{escape(str(prev_ver))}[/bold yellow] to [bold cyan]v{escape(str(current_ver))}[/bold cyan]!\n"
            )
    except FileExistsError as e:
        fail_cli(str(e), label="✗ Error")
    except Exception as e:
        fail_cli(str(e), label="Update Failed")


@plugin_app.command("validate")
def plugin_validate(
    plugin_path: Path | None = typer.Argument(
        None,
        help="Path to plugin directory (defaults to assets/plugin_reference or bundled).",
    ),
):
    """Validate bundled or project Agent Skills package (agentskills.io)."""
    target_dir = _resolve_plugin_bundle_dir(plugin_path)

    console.print(
        f"[bold cyan]Validating Agent Skills package at:[/bold cyan] {escape(str(target_dir.resolve()))}\n",
        soft_wrap=True,
    )
    report = validate_plugin_package(target_dir)

    table = Table(title="Agent Skills Package Conformance (agentskills.io)", show_header=True)
    table.add_column("Property", style="bold cyan")
    table.add_column("Value", style="white")

    table.add_row("Package Name", escape(str(report.plugin_name or "N/A")))
    table.add_row("Package Version", escape(str(report.plugin_version or "N/A")))
    table.add_row(
        "Overall Status",
        "[bold green]CONFORMANT[/bold green]" if report.is_valid else "[bold red]NON-CONFORMANT[/bold red]",
    )
    table.add_row("Discovered Skills", escape(", ".join(report.skills)) if report.skills else "None")

    console.print(table)

    if report.warnings:
        console.print("\n[bold yellow]Warnings:[/bold yellow]")
        for w in report.warnings:
            console.print(f"  [yellow]![/yellow] {escape(str(w))}", soft_wrap=True)

    if not report.is_valid:
        console.print("\n[bold red]Validation Errors:[/bold red]")
        for err in report.errors:
            console.print(f"  [red]✗[/red] {escape(str(err))}", soft_wrap=True)
        raise typer.Exit(code=1)

    console.print("\n[bold green]Success![/bold green] Agent Skills package strictly satisfies agentskills.io.")


@plugin_app.command("info")
def plugin_info(
    plugin_path: Path | None = typer.Argument(
        None,
        help="Path to plugin directory (defaults to assets/plugin_reference or bundled).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output package metadata and supported native targets as JSON.",
    ),
):
    """Display metadata, skills, and supported native targets for the Eidos Agent Skills package."""
    target_dir = _resolve_plugin_bundle_dir(plugin_path)

    report = validate_plugin_package(target_dir)
    native_targets = list_supported_targets()
    ext_note = "Other lowercase skills.sh slugs are also supported when 'npx-skills' or 'npx' is on PATH."

    if json_output:
        echo_json(
            {
                "package_name": report.plugin_name or "eidos",
                "version": str(report.plugin_version or get_bundled_plugin_version()),
                "specification": "agentskills.io",
                "skills": list(report.skills),
                "native_targets": native_targets,
                "external_targets_note": ext_note,
            }
        )
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")

    grid.add_row("Package Identifier:", f"[bold green]{escape(str(report.plugin_name or 'eidos'))}[/bold green]")
    grid.add_row("Version:", escape(str(report.plugin_version or get_bundled_plugin_version())))
    grid.add_row("Specification:", "agentskills.io")
    grid.add_row("Skills:", escape(", ".join(report.skills) or "None"))

    console.print(Panel(grid, title="[bold blue]Eidos Agent Skills Package[/bold blue]", expand=False))

    targets_table = Table(title=f"Supported Native Targets ({len(native_targets)})", show_header=True)
    targets_table.add_column("Target", style="bold green")
    targets_table.add_column("Skills Directory", style="cyan")
    targets_table.add_column("Layout", style="white")
    targets_table.add_column("Bridges", style="dim")

    for row in native_targets:
        skills_dir = str(row["skills_dir"])
        layout = "symlink -> .agents/skills/eidos" if row["layout"] == "symlink" else "canonical"
        bridges = ", ".join(str(b) for b in row["bridges"]) if isinstance(row["bridges"], list) else ""
        targets_table.add_row(str(row["target"]), skills_dir, layout, bridges)

    console.print()
    console.print(targets_table)
    console.print(f"[dim]{ext_note}[/dim]")
