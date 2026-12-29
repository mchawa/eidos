"""Repository configuration CLI commands (`eidos config ...`, CMP-CLI-CONFIG-COMMANDS)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import orjson
import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    _safe_exists,
    _safe_is_symlink,
    console,
    echo_json,
    fail_cli,
    get_global_cli_path,
)
from eidos.cli._workspace import (
    _is_repo_named_eidos,
    has_eidos_markers,
    resolve_cli_workspace,
)
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    ConfigValidationError,
    get_config_schema_info,
    init_config_file,
)
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
)

config_app = typer.Typer(
    name="config",
    help="Scaffold, inspect, and view the schema for optional repository configuration (eidos/eidos.yaml).",
    add_completion=False,
)


def _flatten_config_dict(data: dict[str, Any], prefix: str = "") -> list[tuple[str, Any]]:
    rows: list[tuple[str, Any]] = []
    for key, value in data.items():
        dotted = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            rows.extend(_flatten_config_dict(value, dotted))
        else:
            rows.append((dotted, value))
    return rows


def _format_config_value(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return orjson.dumps(value).decode("utf-8")
    return str(value)


def _resolve_repo_root_for_eidos(eidos_dir: Path) -> Path:
    return resolve_cli_workspace(eidos_dir, require_eidos=False, strict_config=False, reject_symlinks=False).repo_root


@config_app.command("init")
def config_init_cmd(
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite an existing eidos/eidos.yaml file.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos specifications directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output scaffolded configuration file path as machine-readable JSON.",
    ),
) -> None:
    """Scaffold a commented, schema-validated starter eidos/eidos.yaml file."""
    effective_path = path if path is not None else get_global_cli_path()
    ws_target: Path | None = effective_path
    if effective_path is not None:
        dot_spec_child = effective_path / ".spec"
        has_dot_spec = _safe_is_dir(dot_spec_child) and (
            has_eidos_markers(dot_spec_child) or _safe_is_file(dot_spec_child / CONFIG_FILENAME)
        )
        specs_child = effective_path / "specs"
        has_specs = _safe_is_dir(specs_child) and has_eidos_markers(specs_child)
        resolved_eff = _safe_resolve_or_none(effective_path)
        eff_name = resolved_eff.name if resolved_eff is not None else effective_path.name
        is_named_repo = _is_repo_named_eidos(resolved_eff or effective_path) or (
            eff_name in ("specs", "spec") and _safe_exists(effective_path / ".git")
        )
        if (
            not _safe_is_symlink(effective_path)
            and not _has_symlink_loop(effective_path)
            and _safe_exists(effective_path)
            and _safe_is_dir(effective_path)
            and not has_eidos_markers(effective_path)
            and not _safe_is_file(effective_path / CONFIG_FILENAME)
            and (eff_name not in ("eidos", ".spec", "specs") or is_named_repo)
            and not _safe_is_symlink(effective_path / "eidos")
            and not _has_symlink_loop(effective_path / "eidos")
            and not has_dot_spec
            and not has_specs
        ):
            ws_target = effective_path / "eidos"

    ws = resolve_cli_workspace(
        ws_target,
        explicit_target=(ws_target is not None),
        require_eidos=False,
        strict_config=False,
        json_output=json_output,
    )
    try:
        cfg_path = init_config_file(ws.eidos_dir, force=force)
    except (FileNotFoundError, FileExistsError, ConfigValidationError, OSError) as exc:
        extra = {"errors": list(exc.errors)} if isinstance(exc, ConfigValidationError) else None
        fail_cli(str(exc), json_output=json_output, extra_json=extra)

    if json_output:
        echo_json({"path": str(cfg_path), "created": True, "forced": force})
        return

    console.print(
        f"[bold green]✓ Created repository configuration:[/bold green] {escape(str(cfg_path))}",
        soft_wrap=True,
    )
    console.print(
        "[dim]Inspect effective values with [bold cyan]eidos config show[/bold cyan] or view all keys via "
        "[bold cyan]eidos config schema[/bold cyan].[/dim]"
    )


@config_app.command("show")
def config_show_cmd(
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos specifications directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output resolved configuration and per-key source attribution as machine-readable JSON.",
    ),
) -> None:
    """Display the active config file, effective resolved settings, and per-key source attribution."""
    ws = resolve_cli_workspace(path, require_eidos=False, strict_config=True, json_output=json_output)
    explicit_raw = path if path is not None else get_global_cli_path()
    if explicit_raw is not None:
        if not _safe_exists(explicit_raw):
            fail_cli(f"Directory '{explicit_raw}' not found.", json_output=json_output)
        if not _safe_is_dir(explicit_raw):
            fail_cli(f"Path '{explicit_raw}' is not a directory.", json_output=json_output)
    cfg, cfg_path, sources = ws.config, ws.config_path, ws.config_sources

    cfg_dict = cfg.to_dict()
    if json_output:
        echo_json(
            {
                "config_file": str(cfg_path) if cfg_path is not None else None,
                "status": "loaded" if cfg_path is not None else "absent",
                "config": cfg_dict,
                "sources": sources,
            }
        )
        return

    file_label = escape(str(cfg_path)) if cfg_path is not None else "absent (using built-in defaults)"
    console.print(
        Panel(
            f"[bold cyan]Config File:[/bold cyan] {file_label}\n"
            f"[bold cyan]Precedence:[/bold cyan] CLI flags > EIDOS_* env vars > eidos/eidos.yaml > built-in defaults",
            title="[bold blue]Eidos Effective Repository Configuration[/bold blue]",
            expand=False,
        )
    )

    table = Table(show_header=True, header_style="bold cyan")
    table.add_column("Setting", style="bold white")
    table.add_column("Effective Value", style="white")
    table.add_column("Source", justify="center")

    source_styles = {
        "env": "[bold magenta]env[/bold magenta]",
        "file": "[bold green]file[/bold green]",
        "default": "[dim]default[/dim]",
    }
    for key, val in _flatten_config_dict(cfg_dict):
        src = sources.get(key, "default")
        table.add_row(escape(key), escape(_format_config_value(val)), source_styles.get(src, escape(src)))

    console.print(table)


@config_app.command("schema")
def config_schema_cmd(
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output the offline eidos/eidos.yaml configuration schema and EIDOS_* env vars as JSON.",
    ),
) -> None:
    """Inspect the bundled eidos/eidos.yaml v1 schema, allowed keys, defaults, and EIDOS_* env vars offline."""
    info = get_config_schema_info()
    if json_output:
        echo_json(info)
        return

    precedence_raw = info.get("precedence")
    precedence_text = (
        " > ".join(str(p) for p in precedence_raw)
        if isinstance(precedence_raw, (list, tuple))
        else str(precedence_raw or "")
    )
    console.print(
        Panel(
            f"[bold cyan]Schema Version:[/bold cyan] v{info['schema_version']}\n"
            f"[bold cyan]Canonical Path:[/bold cyan] {info['canonical_path']}\n"
            f"[bold cyan]Precedence:[/bold cyan] {precedence_text}",
            title="[bold blue]Eidos Repository Configuration Schema[/bold blue]",
            expand=False,
        )
    )

    keys_table = Table(title="Configuration Keys (eidos/eidos.yaml)", show_header=True, header_style="bold cyan")
    keys_table.add_column("Key", style="bold white")
    keys_table.add_column("Type / Allowed", style="yellow")
    keys_table.add_column("Default", style="green")
    keys_table.add_column("Description", style="dim")

    for k_info in info["keys"]:
        type_label = str(k_info.get("type") or "any")
        enum_vals = k_info.get("enum")
        if enum_vals and not type_label.startswith("enum("):
            type_label = f"{type_label} ({', '.join(str(e) for e in enum_vals)})"
        keys_table.add_row(
            escape(str(k_info["key"])),
            escape(type_label),
            escape(_format_config_value(k_info.get("default"))),
            escape(str(k_info.get("description") or "")),
        )
    console.print(keys_table)

    env_table = Table(title="Supported EIDOS_* Environment Variables", show_header=True, header_style="bold magenta")
    env_table.add_column("Environment Variable", style="bold cyan")
    env_table.add_column("Config Key", style="white")
    env_table.add_column("Type", style="yellow")
    env_table.add_column("Description", style="dim")
    for env_entry in info["env_vars"]:
        env_table.add_row(
            escape(str(env_entry["env_var"])),
            escape(str(env_entry["config_key"])),
            escape(str(env_entry["type"])),
            escape(str(env_entry["description"])),
        )
    console.print(env_table)
