"""Living Web Portal commands (`eidos portal ...`): interactive preview server and static site compilation."""

from pathlib import Path

import typer
from rich.markup import escape

from eidos.cli._shared import (
    _resolve_cli_config_roots,
    console,
    fail_cli,
    has_eidos_markers,
    load_cli_repo_config,
    load_cli_repo_config_with_sources,
    reject_symlinked_cli_eidos_dir,
    resolve_cli_eidos_dir,
    resolve_cli_repo_root,
    resolve_param_from_config,
)
from eidos.core.workspace.project import _has_symlink_loop, _safe_resolve_or_none
from eidos.portal.builder import build_static_portal
from eidos.portal.generator import _resolve_portal_roots
from eidos.portal.server import run_portal_server


def _validate_portal_target(target: Path) -> None:
    """Fail closed if ``target`` is missing, non-directory, a symlink, under a symlinked parent, or a symlink loop."""
    reject_symlinked_cli_eidos_dir(target)
    if _safe_resolve_or_none(target) is None:
        fail_cli(f"Specifications directory '{target}' cannot be resolved safely (possible symlink loop).")
    if not target.exists():
        fail_cli(f"Specifications directory '{target}' not found.")
    if not target.is_dir():
        fail_cli(f"Specifications path '{target}' is not a directory.")


def _resolve_safe_portal_roots(target: Path) -> tuple[Path, Path, Path, Path]:
    """Validate ``target`` and any discovered ancestor ``eidos/`` directory before dereferencing portal roots."""
    _validate_portal_target(target)
    anchored = target if target.is_absolute() else (Path.cwd() / target)
    anchored_res = _safe_resolve_or_none(anchored)
    discovered_eidos: Path | None = anchored if has_eidos_markers(anchored) else None
    if discovered_eidos is None:
        raw_repo = resolve_cli_repo_root(anchored)
        raw_repo_res = _safe_resolve_or_none(raw_repo)
        stop_repo_res = raw_repo_res if raw_repo_res != anchored_res else None
        for cand_parent in (anchored, *anchored.parents):
            if cand_parent != anchored and has_eidos_markers(cand_parent):
                reject_symlinked_cli_eidos_dir(cand_parent)
                discovered_eidos = cand_parent
                break
            cand_eidos = cand_parent / "eidos"
            if cand_eidos.is_symlink() or _has_symlink_loop(cand_eidos):
                reject_symlinked_cli_eidos_dir(cand_eidos)
            if has_eidos_markers(cand_eidos):
                discovered_eidos = cand_eidos
                break
            cand_res = _safe_resolve_or_none(cand_parent)
            if (stop_repo_res is not None and cand_res == stop_repo_res) or (cand_parent / ".git").exists():
                break
    spec_root, repo_root = _resolve_portal_roots(target)
    raw_spec, config_repo_root, _, _ = _resolve_cli_config_roots(discovered_eidos or target)
    return spec_root, repo_root, raw_spec, config_repo_root


portal_app = typer.Typer(
    name="portal",
    help="Serve, preview, and build the interactive Eidos Living Web Portal.",
    add_completion=False,
)


@portal_app.command("serve")
def serve_cmd(
    target_path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to directory containing .adoc specifications (defaults to ./eidos).",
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
    target = resolve_cli_eidos_dir(target_path)
    spec_root, _repo_root, raw_spec, config_repo_root = _resolve_safe_portal_roots(target)
    repo_cfg = load_cli_repo_config(raw_spec, repo_root=config_repo_root)
    eff_host = str(resolve_param_from_config("host", host, repo_cfg.portal.serve.host))
    eff_port = int(resolve_param_from_config("port", port, repo_cfg.portal.serve.port))
    eff_open = bool(resolve_param_from_config("open_browser", open_browser, repo_cfg.portal.serve.open_browser))

    run_portal_server(eidos_dir=spec_root, host=eff_host, port=eff_port, open_browser=eff_open)


@portal_app.command("build")
def build_site_cmd(
    target_path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to directory containing .adoc specifications (defaults to ./eidos).",
    ),
    out_dir: Path = typer.Option(
        Path("site"),
        "--out",
        "-o",
        help="Target output directory for the static site (defaults to ./site).",
    ),
    single_file: bool = typer.Option(
        False,
        "--single-file/--no-single-file",
        help="Inline all JS, CSS, and spec bodies into a single standalone index.html file.",
    ),
):
    """Export the Eidos Living Web Portal as a self-contained static web site."""
    target = resolve_cli_eidos_dir(target_path)
    spec_root, repo_root, raw_spec, config_repo_root = _resolve_safe_portal_roots(target)
    repo_cfg, _cfg_path, cfg_sources = load_cli_repo_config_with_sources(raw_spec, repo_root=config_repo_root)
    default_out = (
        (repo_root / repo_cfg.portal.build.out_dir) if cfg_sources.get("portal.build.out_dir") == "file" else out_dir
    )
    eff_out_dir = Path(resolve_param_from_config("out_dir", out_dir, default_out))
    eff_single_file = bool(resolve_param_from_config("single_file", single_file, repo_cfg.portal.build.single_file))

    try:
        generated_dir = build_static_portal(eidos_dir=spec_root, output_dir=eff_out_dir, single_file=eff_single_file)
    except (ValueError, OSError) as exc:
        fail_cli(str(exc))
    console.print(
        f"[bold green]✓ Successfully generated static portal at:[/bold green] {escape(str(generated_dir.resolve()))}",
        soft_wrap=True,
    )
    if eff_single_file:
        console.print("  Mode: single-file standalone HTML")
    console.print(f"  Entrypoint: {escape(str(generated_dir / 'index.html'))}", soft_wrap=True)
    console.print(f"  Data payload: {escape(str(generated_dir / 'data.json'))}", soft_wrap=True)
