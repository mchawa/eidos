"""Eidos CLI root dispatcher (CMP-CLI-APP): lazy Typer group mounting subcommands and root commands on demand.

Command implementations live in the sibling ``*_commands.py`` / ``*_command.py`` modules (one per C4 Level 3
component) and are imported only when invoked so ``eidos --version``, ``eidos --help``, and targeted subcommands
avoid importing unrelated engines (``jsonschema``, ``ast_grep_py``, ``portal``, ``plugin``, ``vcs``).
"""

from __future__ import annotations

import contextlib
import importlib
import sys
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

import typer
from typer.core import TyperCommand, TyperGroup

import eidos

_PANEL_SETUP = "Setup & Workspace"
_PANEL_GOVERNANCE = "Governance & Verification"
_PANEL_SPECS = "Living Catalog & Mutations"
_PANEL_KNOWLEDGE = "Knowledge Graph & AI Context"
_PANEL_PORTAL = "Living Web Portal"

# Declarative lazy registries: (module_path, attr_or_register_fn, short_help, rich_help_panel)
LAZY_SUBCOMMANDS: dict[str, tuple[str, str, str, str]] = {
    "config": (
        "eidos.cli.config_commands",
        "config_app",
        "Scaffold, inspect, and view the schema for optional repository configuration (eidos/eidos.yaml).",
        _PANEL_SETUP,
    ),
    "spec": (
        "eidos.cli.spec_commands",
        "spec_app",
        "Manage living specifications (list, show, schema, create, delete, discover).",
        _PANEL_SPECS,
    ),
    "delta": (
        "eidos.cli.delta_commands",
        "delta_app",
        "Manage SpecDeltas through their mutation lifecycle (list, show, create, status, verify, conflicts, audit, apply, archive, delete, changelog).",
        _PANEL_SPECS,
    ),
    "index": (
        "eidos.cli.index_commands",
        "index_app",
        "Manage and query the embedded SQLite architectural knowledge graph (eidos/.cache/index.db).",
        _PANEL_KNOWLEDGE,
    ),
    "memory": (
        "eidos.cli.memory_commands",
        "memory_app",
        "Manage Git-native team operational memories under eidos/memory/ (add, update, list, search, show, verify, archive, audit, promote).",
        _PANEL_KNOWLEDGE,
    ),
    "portal": (
        "eidos.cli.portal_commands",
        "portal_app",
        "Serve, preview, and build the interactive Eidos Living Web Portal.",
        _PANEL_PORTAL,
    ),
}

LAZY_ROOT_COMMANDS: dict[str, tuple[str, str, str, str]] = {
    "doctor": (
        "eidos.cli.doctor_commands",
        "register",
        "Run health checks on the Eidos CLI installation, Git repository, living specs, index, and agent plugin.",
        _PANEL_SETUP,
    ),
    "init": (
        "eidos.cli.init_command",
        "register",
        "Initialize a repository with an empty Eidos living specification skeleton.",
        _PANEL_SETUP,
    ),
    "validate": (
        "eidos.cli.spec_commands",
        "register",
        "Validate all specification documents against their schemas and verify cross-references.",
        _PANEL_GOVERNANCE,
    ),
    "drift": (
        "eidos.cli.drift_commands",
        "register",
        "Detect spec-to-code drift, schema validity, and invariant test coverage.",
        _PANEL_GOVERNANCE,
    ),
    "context": (
        "eidos.cli.context_command",
        "register",
        "Extract a compact architectural subgraph slice (C4 components, contracts, capabilities, invariants, policies).",
        _PANEL_KNOWLEDGE,
    ),
}

# Canonical Click/Typer command registration order (matches pre-lazy snapshot and Rich help panels).
ROOT_COMMAND_ORDER: tuple[str, ...] = (
    "info",
    "doctor",
    "init",
    "validate",
    "drift",
    "context",
    "config",
    "spec",
    "delta",
    "index",
    "memory",
    "portal",
)

_LAZY_COMMAND_CACHE: dict[tuple[str, str, str, str, str | None], Any] = {}


class _LazyCommandsMapping(MutableMapping[str, Any]):
    """Ordered mapping backing ``LazyTyperGroup.commands`` that resolves lazy commands on access."""

    def __init__(self, group: LazyTyperGroup, initial: dict[str, Any] | None = None) -> None:
        self._group = group
        self._eager: dict[str, Any] = dict(initial or {})
        self._deleted: set[str] = set()

    def _ordered_keys(self) -> list[str]:
        available = (set(self._eager) | set(LAZY_SUBCOMMANDS) | set(LAZY_ROOT_COMMANDS)) - self._deleted
        ordered = [name for name in ROOT_COMMAND_ORDER if name in available]
        extras = sorted(available - set(ordered))
        return ordered + extras

    def __getitem__(self, key: str) -> Any:
        if key in self._deleted:
            raise KeyError(key)
        if key in self._eager:
            return self._eager[key]
        if self._group._rendering_help:
            stub = self._group._get_help_stub(key)
            if stub is not None:
                return stub
        resolved = self._group._resolve_lazy_command(key)
        if resolved is None:
            raise KeyError(key)
        return resolved

    def __setitem__(self, key: str, value: Any) -> None:
        self._deleted.discard(key)
        self._eager[key] = value

    def __delitem__(self, key: str) -> None:
        if key in self._deleted:
            raise KeyError(key)
        if key in self._eager or key in LAZY_SUBCOMMANDS or key in LAZY_ROOT_COMMANDS:
            self._eager.pop(key, None)
            self._deleted.add(key)
            return
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(self._ordered_keys())

    def __len__(self) -> int:
        return len(self._ordered_keys())

    def __contains__(self, key: object) -> bool:
        return (
            isinstance(key, str)
            and key not in self._deleted
            and (key in self._eager or key in LAZY_SUBCOMMANDS or key in LAZY_ROOT_COMMANDS)
        )


class LazyTyperGroup(TyperGroup):
    """Typer/Click command group that imports subcommand and root command modules strictly on demand."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._rendering_help = False
        self._lazy_commands = _LazyCommandsMapping(self, dict(self.commands))
        self.commands = self._lazy_commands  # type: ignore[assignment]

    def format_help(self, ctx: Any, formatter: Any) -> None:
        prev = self._rendering_help
        self._rendering_help = True
        try:
            super().format_help(ctx, formatter)
        finally:
            self._rendering_help = prev

    def format_commands(self, ctx: Any, formatter: Any) -> None:
        prev = self._rendering_help
        self._rendering_help = True
        try:
            super().format_commands(ctx, formatter)
        finally:
            self._rendering_help = prev

    def list_commands(self, ctx: Any) -> list[str]:
        return self._lazy_commands._ordered_keys()

    def _make_help_stub(self, cmd_name: str, help_text: str, panel: str) -> TyperCommand:
        return TyperCommand(
            name=cmd_name,
            help=help_text,
            rich_help_panel=panel,
            rich_markup_mode=self.rich_markup_mode,
        )

    def _get_help_stub(self, cmd_name: str) -> TyperCommand | None:
        if cmd_name in LAZY_SUBCOMMANDS:
            _, _, help_text, panel = LAZY_SUBCOMMANDS[cmd_name]
            return self._make_help_stub(cmd_name, help_text, panel)
        if cmd_name in LAZY_ROOT_COMMANDS:
            _, _, help_text, panel = LAZY_ROOT_COMMANDS[cmd_name]
            return self._make_help_stub(cmd_name, help_text, panel)
        return None

    def _load_lazy_subcommand(self, cmd_name: str) -> Any:
        mod_path, attr_name, _help_text, panel = LAZY_SUBCOMMANDS[cmd_name]
        cache_key = (cmd_name, mod_path, attr_name, panel, self.rich_markup_mode)
        cached = _LAZY_COMMAND_CACHE.get(cache_key)
        if cached is not None:
            self._lazy_commands._eager[cmd_name] = cached
            return cached
        mod = importlib.import_module(mod_path)
        sub_typer = getattr(mod, attr_name)
        cmd: Any = typer.main.get_command(sub_typer)
        cmd.name = cmd_name
        cmd.rich_help_panel = panel
        _LAZY_COMMAND_CACHE[cache_key] = cmd
        self._lazy_commands._eager[cmd_name] = cmd
        return cmd

    def _load_lazy_root_command(self, cmd_name: str) -> Any:
        mod_path, reg_name, _help_text, panel = LAZY_ROOT_COMMANDS[cmd_name]
        cache_key = (cmd_name, mod_path, reg_name, panel, self.rich_markup_mode)
        cached = _LAZY_COMMAND_CACHE.get(cache_key)
        if cached is not None:
            self._lazy_commands._eager[cmd_name] = cached
            return cached
        mod = importlib.import_module(mod_path)
        typer_cls = typer.Typer
        scratch = typer_cls(
            add_completion=False,
            rich_markup_mode=self.rich_markup_mode,
        )
        getattr(mod, reg_name)(scratch)
        built: Any = typer.main.get_command(scratch)
        if hasattr(built, "commands"):
            resolved: Any = built.commands.get(cmd_name)
        else:
            resolved = built if getattr(built, "name", None) == cmd_name else None
        if resolved is None:
            return None
        resolved.name = cmd_name
        resolved.rich_help_panel = panel
        _LAZY_COMMAND_CACHE[cache_key] = resolved
        self._lazy_commands._eager[cmd_name] = resolved
        return resolved

    def _resolve_lazy_command(self, cmd_name: str) -> Any:
        if cmd_name in self._lazy_commands._deleted:
            return None
        if cmd_name in LAZY_SUBCOMMANDS:
            return self._load_lazy_subcommand(cmd_name)
        if cmd_name in LAZY_ROOT_COMMANDS:
            return self._load_lazy_root_command(cmd_name)
        return None

    def get_command(self, ctx: Any, cmd_name: str) -> Any:
        if cmd_name in self._lazy_commands._deleted:
            return None
        if cmd_name in self._lazy_commands._eager:
            return self._lazy_commands._eager[cmd_name]
        if self._rendering_help:
            return self._get_help_stub(cmd_name)
        return self._resolve_lazy_command(cmd_name)


app = typer.Typer(
    name="eidos",
    help="Eidos: Git-Native, Agent-Agnostic Development AI Ecosystem & Lifecycle Orchestrator.",
    cls=LazyTyperGroup,
    add_completion=False,
)


def version_callback(value: bool) -> None:
    if value:
        typer.echo(f"eidos {eidos.__version__}")
        raise typer.Exit()


def _configure_windows_utf8_stdio() -> None:
    """Reconfigure non-UTF-8 Windows stdio streams to UTF-8 with replacement to prevent cp1252 crashes."""
    if sys.platform != "win32":
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = getattr(stream, "encoding", None)
        if (
            callable(reconfigure)
            and isinstance(encoding, str)
            and encoding.lower().replace("_", "-") not in {"utf-8", "utf8"}
        ):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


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
        readable=False,
    ),
) -> None:
    """Eidos: Git-Native, Agent-Agnostic Development AI Ecosystem & Lifecycle Orchestrator."""
    _configure_windows_utf8_stdio()
    if not isinstance(ctx.obj, dict):
        ctx.obj = {}
    ctx.obj["global_path"] = path


def info() -> None:
    """Display Eidos engine version, bundled schemas, and platform status."""
    from rich.panel import Panel
    from rich.table import Table

    from eidos.cli._shared import console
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
        "Agent Skills:",
        "agentskills.io — install via 'npx skills add mchawa/eidos' (or 'uvx npx-skills add mchawa/eidos')",
    )

    console.print(Panel(grid, title="[bold blue]Eidos AI Ecosystem[/bold blue]", expand=False))


app.command(rich_help_panel=_PANEL_SETUP)(info)


if __name__ == "__main__":
    _configure_windows_utf8_stdio()
    app()
