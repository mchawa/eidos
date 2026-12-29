"""Living Web Portal commands (`eidos portal ...`): interactive preview server and static site compilation."""

from pathlib import Path

import typer
from rich.markup import escape

from eidos.cli._shared import (
    cli_error_boundary,
    console,
    fail_cli,
    resolve_param_from_config,
)
from eidos.cli._workspace import resolve_cli_workspace
from eidos.core.workspace.project import _safe_resolve_or_none
from eidos.portal.builder import build_static_portal
from eidos.portal.server import run_portal_server

portal_app = typer.Typer(
    name="portal",
    help="Serve, preview, and build the interactive Eidos Living Web Portal.",
    add_completion=False,
)


def _parse_out_dir(raw: str | Path) -> Path:
    """Parse --out ensuring empty, whitespace-only, or null-byte paths fail closed via fail_cli."""
    if isinstance(raw, Path):
        return raw
    if "\x00" in raw:
        fail_cli("Invalid --out: path must not contain null bytes.")
    if not raw.strip():
        fail_cli("Invalid --out: must be a non-empty directory path.")
    return Path(raw)


@portal_app.command("serve")
def serve_cmd(
    target_path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to directory containing .md specifications (defaults to ./eidos).",
    ),
    host: str = typer.Option(
        "127.0.0.1",
        "--host",
        "-h",
        help="Host interface to bind the portal server to.",
    ),
    port: int = typer.Option(
        3000,
        "--port",
        help="Port number to serve the portal on.",
    ),
    open_browser: bool = typer.Option(
        False,
        "--open/--no-open",
        help="Automatically open the portal in your default web browser.",
    ),
):
    """Launch the interactive Eidos Living Web Portal."""
    ws = resolve_cli_workspace(target_path, allow_portal_ascent=True, strict_config=True)
    eff_host = str(resolve_param_from_config("host", host, ws.config.portal.serve.host))
    eff_port = int(resolve_param_from_config("port", port, ws.config.portal.serve.port))
    eff_open = bool(resolve_param_from_config("open_browser", open_browser, ws.config.portal.serve.open_browser))

    if not (0 <= eff_port <= 65535):
        fail_cli(f"Invalid --port '{eff_port}'. Expected an integer between 0 and 65535.")
    with cli_error_boundary():
        run_portal_server(eidos_dir=ws.eidos_dir, host=eff_host, port=eff_port, open_browser=eff_open)


@portal_app.command("build")
def build_site_cmd(
    target_path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to directory containing .md specifications (defaults to ./eidos).",
    ),
    out_dir: Path = typer.Option(
        Path("site"),
        "--out",
        "-o",
        help="Target output directory for the static site (defaults to ./site).",
        parser=_parse_out_dir,
    ),
    single_file: bool = typer.Option(
        False,
        "--single-file/--no-single-file",
        help="Inline all JS, CSS, and spec bodies into a single standalone index.html file.",
    ),
):
    """Export the Eidos Living Web Portal as a self-contained static web site."""
    ws = resolve_cli_workspace(target_path, allow_portal_ascent=True, strict_config=True)
    default_out = (
        (ws.repo_root / ws.config.portal.build.out_dir)
        if ws.config_sources.get("portal.build.out_dir") == "file"
        else out_dir
    )
    raw_eff_out = resolve_param_from_config("out_dir", out_dir, default_out)
    if isinstance(raw_eff_out, str) and not raw_eff_out.strip():
        fail_cli("Invalid --out: must be a non-empty directory path.")
    eff_out_dir = Path(raw_eff_out)
    eff_single_file = bool(resolve_param_from_config("single_file", single_file, ws.config.portal.build.single_file))

    try:
        is_symlink_out = eff_out_dir.is_symlink()
    except OSError:
        is_symlink_out = False
    if not is_symlink_out:
        resolved_out = _safe_resolve_or_none(eff_out_dir)
        resolved_repo = _safe_resolve_or_none(ws.repo_root)
        if resolved_out is not None and resolved_repo is not None and resolved_out == resolved_repo:
            fail_cli(
                f"Invalid --out '{eff_out_dir}': output directory cannot be the repository root '{resolved_repo}'. "
                "Specify a subdirectory (e.g. 'site' or 'docs/portal')."
            )

    with cli_error_boundary():
        generated_dir = build_static_portal(
            eidos_dir=ws.raw_eidos_dir if ws.eidos_dir == ws.target_dir else ws.eidos_dir,
            output_dir=eff_out_dir,
            single_file=eff_single_file,
        )
    console.print(
        f"[bold green]✓ Successfully generated static portal at:[/bold green] {escape(str(generated_dir.resolve()))}",
        soft_wrap=True,
    )
    if eff_single_file:
        console.print("  Mode: single-file standalone HTML")
    console.print(f"  Entrypoint: {escape(str(generated_dir / 'index.html'))}", soft_wrap=True)
    console.print(f"  Data payload: {escape(str(generated_dir / 'data.json'))}", soft_wrap=True)
