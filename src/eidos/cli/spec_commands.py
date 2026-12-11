"""Living specification commands: validate and spec CRUD (`eidos spec ...`)."""

import os
from pathlib import Path
from typing import Any, NoReturn

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    PANEL_GOVERNANCE,
    _is_repo_named_eidos,
    _resolve_cli_config_roots,
    console,
    discover_workspace_eidos_dirs,
    echo_json,
    fail_cli,
    format_rel_eidos_paths,
    get_global_cli_path,
    has_eidos_markers,
    is_explicit_cli_path,
    load_cli_repo_config,
    prefix_project_item,
    prefix_project_path,
    reject_symlinked_cli_eidos_dir,
    require_cli_eidos_dir,
    resolve_cli_eidos_dir,
    resolve_cli_repo_root,
    resolve_cli_spec_target_and_dir,
    resolve_param_from_config,
)
from eidos.core.lifecycle.catalog import find_spec_by_id_or_path
from eidos.core.lifecycle.scaffolder import (
    create_spec,
    delete_spec,
    discover_repository_blueprint,
    get_spec_schema_info,
    list_specs,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    _find_symlink_parent_for_config,
    load_repo_config_with_errors,
)
from eidos.core.workspace.project import (
    _has_symlink_loop,
    _infer_ambient_mount_repo_root,
    _safe_is_file,
    _safe_resolve_or_none,
    find_repo_root,
    resolve_spec_and_repo_roots,
)

spec_app = typer.Typer(
    name="spec",
    help="Manage living specifications (list, show, schema, create, delete, discover).",
    add_completion=False,
)


def _display_doc_path(file_path: Path, cwd_res: Path) -> str:
    """Format a validated specification document path relative to ``cwd_res`` when contained inside it."""
    res = file_path.resolve() if file_path.is_absolute() else (cwd_res / file_path).resolve()
    return str(res.relative_to(cwd_res)) if res.is_relative_to(cwd_res) else str(file_path)


def _build_validation_json_payload(report: Any, cwd_res: Path) -> dict[str, Any]:
    """Construct the canonical JSON validation report dictionary for a single project."""
    return {
        "is_clean": report.is_clean,
        "total_docs": report.total_docs,
        "valid_docs": report.valid_docs,
        "broken_references": report.broken_references,
        "warnings": report.warnings,
        "warning_count": len(report.warnings),
        "schema_errors": {str(k): v for k, v in report.schema_errors.items()},
        "documents": [
            {
                "id": doc.doc_id,
                "type": doc.doc_type,
                "is_valid": doc.is_valid,
                "path": _display_doc_path(doc.file_path, cwd_res),
            }
            for doc in report.documents
            if not doc.is_valid
        ],
    }


def _render_validation_report(
    report: Any,
    target_path: Path,
    cwd_res: Path,
    eff_fail_on_warnings: bool,
    *,
    show_success_banner: bool,
) -> None:
    """Render Rich validation table, advisory warnings, schema/ref errors, and optional pass banner."""
    display_target = (
        target_path
        if target_path.is_symlink() or _has_symlink_loop(target_path)
        else (_safe_resolve_or_none(target_path) or target_path)
    )
    console.print(
        f"[bold cyan]Validating specifications in:[/bold cyan] {escape(str(display_target))}\n",
        soft_wrap=True,
    )

    table = Table(title="Eidos Specification Validation", show_header=True, header_style="bold magenta")
    table.add_column("Document ID", style="bold cyan")
    table.add_column("Type", style="yellow")
    table.add_column("Status", justify="center")
    table.add_column("Path", style="dim")

    for doc in report.documents:
        status_label = "[bold green]PASS[/bold green]" if doc.is_valid else "[bold red]FAIL[/bold red]"
        table.add_row(
            escape(str(doc.doc_id)),
            escape(str(doc.doc_type)),
            status_label,
            escape(str(_display_doc_path(doc.file_path, cwd_res))),
        )

    console.print(table)

    if report.warnings:
        console.print("\n[bold yellow]Advisory Validation Warnings:[/bold yellow]")
        for warn in report.warnings:
            console.print(f"  [yellow]⚠[/yellow] {escape(str(warn))}")

    if not report.is_clean:
        console.print("\n[bold red]Validation Failures Detected:[/bold red]")
        for file_path, errors in report.schema_errors.items():
            console.print(f"\n[bold yellow]{escape(str(file_path))}:[/bold yellow]")
            for err in errors:
                console.print(f"  [red]✗[/red] {escape(str(err))}")

        if report.broken_references:
            console.print("\n[bold red]Broken Cross-References:[/bold red]")
            for ref in report.broken_references:
                console.print(f"  [red]✗[/red] {escape(str(ref))}")

        console.print(f"\n[bold red]Summary:[/bold red] {report.valid_docs}/{report.total_docs} valid documents.")
    elif eff_fail_on_warnings and report.warnings:
        console.print(
            f"\n[bold red]Failure (--fail-on-warnings):[/bold red] {len(report.warnings)} advisory validation warning(s) detected."
        )
    elif show_success_banner:
        console.print(f"\n[bold green]Success![/bold green] All {report.total_docs} specification documents are valid.")


def _fail_is_spec_delta(resolved_id: str) -> NoReturn:
    """Reject SpecDelta documents in ``eidos spec show`` with actionable ``eidos delta`` subcommand hints."""
    fail_cli(
        f"'{resolved_id}' is a SpecDelta (`delta/mutation`). "
        f"Use `eidos delta show {resolved_id}`, `eidos delta status {resolved_id}`, or `eidos delta verify {resolved_id}` instead."
    )


def _load_validate_repo_config_with_errors(target_dir: Path) -> tuple[Any, Path, list[str]]:
    """Load repo config and config errors for ``validate`` without dereferencing symlinked spec directories."""
    anchored = target_dir if target_dir.is_absolute() else (Path.cwd() / target_dir)
    sym_parent = _find_symlink_parent_for_config(anchored / CONFIG_FILENAME, repo_root=None)
    ambient_root = _infer_ambient_mount_repo_root(anchored, sym_parent) if sym_parent is not None else None
    if ambient_root is not None:
        repo_root = resolve_cli_repo_root(anchored)
        repo_cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=anchored, repo_root=ambient_root)
        return repo_cfg, repo_root, cfg_errors
    if sym_parent is not None or _has_symlink_loop(anchored):
        cfg_repo_root = sym_parent.parent if sym_parent is not None else anchored.parent
        repo_root = resolve_cli_repo_root(anchored)
        repo_cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=anchored, repo_root=cfg_repo_root)
        return repo_cfg, repo_root, cfg_errors
    spec_root, repo_root = resolve_spec_and_repo_roots(anchored)
    raw_spec_root = anchored if _safe_resolve_or_none(anchored) == spec_root else spec_root
    if raw_spec_root == spec_root:
        for base_dir in dict.fromkeys((anchored, repo_root)):
            for child_name in ("eidos", ".spec", "specs"):
                child = base_dir / child_name
                if _safe_resolve_or_none(child) == spec_root:
                    raw_spec_root = child
                    break
            if raw_spec_root != spec_root:
                break
    child_sym = _find_symlink_parent_for_config(raw_spec_root / CONFIG_FILENAME, repo_root=repo_root)
    cfg_repo_root = child_sym.parent if child_sym is not None else repo_root
    repo_cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=raw_spec_root, repo_root=cfg_repo_root)
    return repo_cfg, repo_root, cfg_errors


def _load_validate_repo_config(target_dir: Path) -> tuple[Any, Path]:
    """Load repo config for ``validate`` without dereferencing symlinked spec directories."""
    repo_cfg, repo_root, _ = _load_validate_repo_config_with_errors(target_dir)
    return repo_cfg, repo_root


def validate(
    target_path: Path | None = typer.Argument(
        None,
        help="Path to the directory containing .adoc specifications (defaults to ./eidos).",
    ),
    fail_on_warnings: bool = typer.Option(
        False,
        "--fail-on-warnings/--no-fail-on-warnings",
        help="Exit with code 1 when advisory validation warnings are present.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output raw JSON validation report.",
    ),
):
    """Validate all specification documents against their schemas and verify cross-references."""
    cwd_res = Path.cwd().resolve()
    if not is_explicit_cli_path(target_path, param_name="target_path"):
        all_projects = discover_workspace_eidos_dirs(cwd_res)
        root_eidos = cwd_res / "eidos"
        nested_projects = [p for p in all_projects if p != root_eidos]
        if nested_projects:
            if len(all_projects) > 1:
                validator = SpecValidator()
                project_payloads: list[dict[str, Any]] = []
                any_failed = False
                for proj_eidos in all_projects:
                    raw_proj_ed, cfg_proj_root, display_proj_ed, _ = _resolve_cli_config_roots(proj_eidos)
                    proj_sym = _find_symlink_parent_for_config(raw_proj_ed / CONFIG_FILENAME, repo_root=cfg_proj_root)
                    repo_cfg, repo_root, proj_cfg_errors = _load_validate_repo_config_with_errors(proj_eidos)
                    eff_fail_warn = bool(
                        resolve_param_from_config("fail_on_warnings", fail_on_warnings, repo_cfg.drift.fail_on_warnings)
                    )
                    if proj_sym is not None or _has_symlink_loop(raw_proj_ed):
                        from eidos.core.spec.models import ValidationReport

                        report = ValidationReport()
                        proj_root_res = _safe_resolve_or_none(repo_root) or repo_root
                        if raw_proj_ed.is_relative_to(proj_root_res):
                            rel_ed_key = raw_proj_ed.relative_to(proj_root_res).as_posix()
                        elif proj_eidos.is_relative_to(proj_root_res):
                            rel_ed_key = proj_eidos.relative_to(proj_root_res).as_posix()
                        else:
                            rel_ed_key = proj_eidos.name or "eidos"
                        report.schema_errors[rel_ed_key] = [
                            f"Specifications directory '{proj_eidos}' traverses a symbolic link ('{proj_sym or raw_proj_ed}')."
                        ]
                    else:
                        from eidos.core.workspace.project import resolve_workspace_context

                        proj_ws = resolve_workspace_context(
                            eidos_dir=raw_proj_ed,
                            repo_root=cfg_proj_root,
                            repo_config=repo_cfg,
                            config_errors=proj_cfg_errors,
                            compute_nested_prefixes=False,
                        )
                        report = validator.validate_directory(display_proj_ed, workspace=proj_ws)
                    rel_ed = format_rel_eidos_paths([proj_eidos], cwd_res)[0]
                    try:
                        proj_rel = repo_root.resolve().relative_to(cwd_res).as_posix()
                    except ValueError:
                        proj_rel = str(repo_root.resolve())
                    if not report.is_clean or (eff_fail_warn and report.warnings):
                        any_failed = True
                    proj_payload = {
                        "project_root": proj_rel,
                        "eidos_dir": rel_ed,
                        **_build_validation_json_payload(report, cwd_res),
                    }
                    project_payloads.append(proj_payload)
                    if not json_output:
                        console.print(
                            f"[bold magenta]=== Project: {escape(proj_rel)} ({escape(rel_ed)}) ===[/bold magenta]"
                        )
                        _render_validation_report(
                            report,
                            proj_eidos,
                            cwd_res,
                            eff_fail_warn,
                            show_success_banner=False,
                        )
                if json_output:
                    agg_payload = {
                        "is_clean": all(bool(p["is_clean"]) for p in project_payloads),
                        "total_docs": sum(int(p["total_docs"]) for p in project_payloads),
                        "valid_docs": sum(int(p["valid_docs"]) for p in project_payloads),
                        "broken_references": [
                            prefix_project_item(p["project_root"], ref)
                            for p in project_payloads
                            for ref in p["broken_references"]
                        ],
                        "warnings": [
                            prefix_project_item(p["project_root"], w) for p in project_payloads for w in p["warnings"]
                        ],
                        "warning_count": sum(int(p["warning_count"]) for p in project_payloads),
                        "schema_errors": {
                            prefix_project_path(p["project_root"], k): v
                            for p in project_payloads
                            for k, v in p["schema_errors"].items()
                        },
                        "documents": [doc for p in project_payloads for doc in p["documents"]],
                        "monorepo_projects": project_payloads,
                    }
                    echo_json(agg_payload)
                elif any_failed:
                    failed_projects = [str(p["eidos_dir"]) for p in project_payloads if not p["is_clean"]]
                    if failed_projects:
                        console.print(
                            f"\n[bold red]Validation Failed[/bold red] in monorepo project(s): {escape(', '.join(failed_projects))}."
                        )
                    else:
                        console.print(
                            "\n[bold red]Validation Failed (--fail-on-warnings)[/bold red] across monorepo projects."
                        )
                else:
                    total_all = sum(int(p["total_docs"]) for p in project_payloads)
                    console.print(
                        f"\n[bold green]Success![/bold green] All {total_all} specification documents across {len(project_payloads)} monorepo projects are valid."
                    )
                if any_failed:
                    raise typer.Exit(code=1)
                return
            target_path = all_projects[0]
        else:
            target_path = resolve_cli_eidos_dir(target_path)
    else:
        target_path = resolve_cli_eidos_dir(target_path)

    if _has_symlink_loop(target_path):
        fail_cli(
            f"Path '{target_path}' traverses a symbolic link loop.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )
    if not target_path.exists():
        fail_cli(
            f"Directory '{target_path}' not found.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )
    if not target_path.is_dir():
        fail_cli(
            f"Path '{target_path}' is not a directory.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )

    raw_eidos, config_repo_root, display_eidos, _ = _resolve_cli_config_roots(target_path)
    sym_parent = _find_symlink_parent_for_config(raw_eidos / CONFIG_FILENAME, repo_root=config_repo_root)
    if sym_parent is not None or _has_symlink_loop(raw_eidos):
        fail_cli(
            f"Specifications directory '{target_path}' traverses a symbolic link ('{sym_parent or raw_eidos}').",
            json_output=json_output,
            extra_json={"is_clean": False},
        )

    repo_cfg, _, val_cfg_errors = _load_validate_repo_config_with_errors(target_path)
    effective_fail_on_warnings = bool(
        resolve_param_from_config("fail_on_warnings", fail_on_warnings, repo_cfg.drift.fail_on_warnings)
    )

    from eidos.core.workspace.project import resolve_workspace_context

    val_ws = resolve_workspace_context(
        eidos_dir=raw_eidos,
        repo_root=config_repo_root,
        repo_config=repo_cfg,
        config_errors=val_cfg_errors,
        compute_nested_prefixes=False,
    )
    validator = SpecValidator()
    report = validator.validate_directory(display_eidos, workspace=val_ws)

    if json_output:
        echo_json(_build_validation_json_payload(report, cwd_res))
        if not report.is_clean or (effective_fail_on_warnings and report.warnings):
            raise typer.Exit(code=1)
        return

    _render_validation_report(
        report,
        target_path,
        cwd_res,
        effective_fail_on_warnings,
        show_success_banner=True,
    )
    if not report.is_clean or (effective_fail_on_warnings and report.warnings):
        raise typer.Exit(code=1)


@spec_app.command("list")
def spec_list_cmd(
    path: Path = typer.Option(
        Path("eidos"),
        "--path",
        "-p",
        help="Path to eidos specifications directory.",
    ),
    type_filter: str | None = typer.Option(
        None,
        "--type",
        "-t",
        help=(
            "Filter by living spec type (system, architecture, domain, capability, policy, persona, exploration, "
            "container, component, contract, design-system, ui-component, screen, client, flow)."
        ),
    ),
    status_filter: str | None = typer.Option(
        None,
        "--status",
        "-s",
        help="Filter by status (draft, active, deprecated, retired, proposed, in_progress, adopted, discarded).",
    ),
    include_archived: bool = typer.Option(
        False,
        "--include-archived",
        help="Include archived specifications partitioned under archive/ subdirectories (e.g. eidos/explorations/archive/).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON specification list.",
    ),
):
    """List living specifications in the repository (excludes SpecDeltas; use `eidos delta list`)."""
    eidos_dir = require_cli_eidos_dir(path, json_output=json_output)
    reject_symlinked_cli_eidos_dir(eidos_dir, json_output=json_output)
    try:
        specs = list_specs(
            eidos_dir,
            type_filter=type_filter,
            status_filter=status_filter,
            include_archived=include_archived,
        )
    except ValueError as e:
        fail_cli(str(e), json_output=json_output)

    if json_output:
        echo_json({"count": len(specs), "specs": specs})
        return

    if not specs:
        console.print(f"[yellow]No specifications found under '{escape(str(eidos_dir))}'.[/yellow]")
        return

    table = Table(title=f"Eidos Living Specifications ({len(specs)} found)", show_header=True)
    table.add_column("Document ID", style="bold cyan")
    table.add_column("Type", style="magenta")
    table.add_column("Status", style="green")
    table.add_column("Title", style="white")
    table.add_column("Relative Path", style="dim")

    for s in specs:
        table.add_row(
            escape(str(s["id"])),
            escape(str(s["type"])),
            escape(str(s["status"])),
            escape(str(s["title"])),
            escape(str(s["relative_path"])),
        )
    console.print(table)


@spec_app.command("show")
def spec_show_cmd(
    target: str = typer.Argument(
        ...,
        help="Document ID, relative path, or filename of the living specification.",
    ),
    path: Path = typer.Option(
        Path("eidos"),
        "--path",
        "-p",
        help="Path to eidos specifications directory.",
    ),
):
    """Display frontmatter metadata and preview of a living specification document."""
    eidos_dir, target = resolve_cli_spec_target_and_dir(target, path)
    reject_symlinked_cli_eidos_dir(eidos_dir)
    target_clean = target.strip()
    if target_clean.upper().startswith("DLT-"):
        try:
            dlt_path = find_spec_by_id_or_path(eidos_dir / "deltas", target_clean, include_archived=True) or (
                find_spec_by_id_or_path(eidos_dir, target_clean, include_archived=True)
            )
        except ValueError as exc:
            fail_cli(f"{exc} Use `eidos delta show <ID>` with a specific SpecDelta ID.")
        resolved_id = (parse_spec_file(dlt_path).doc_id if dlt_path else None) or target_clean
        _fail_is_spec_delta(resolved_id)

    try:
        file_path = find_spec_by_id_or_path(eidos_dir, target)
    except ValueError as exc:
        fail_cli(str(exc))
    if not file_path:
        fail_cli(f"Specification '{target}' not found under '{eidos_dir}'.")

    doc = parse_spec_file(file_path)
    if doc.doc_type == "delta/mutation":
        _fail_is_spec_delta(doc.doc_id or target_clean)

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")

    grid.add_row("Document ID:", f"[bold green]{escape(str(doc.doc_id))}[/bold green]")
    grid.add_row("Type:", escape(str(doc.doc_type)))
    grid.add_row("Title:", escape(str(doc.title or "N/A")))
    grid.add_row("Status:", escape(str(doc.frontmatter.get("status", "N/A"))))
    grid.add_row("Path:", escape(str(file_path)))

    console.print(Panel(grid, title=f"[bold blue]{escape(str(doc.title or doc.doc_id))}[/bold blue]", expand=False))


@spec_app.command("create")
def spec_create_cmd(
    doc_type: str = typer.Argument(
        ...,
        help=(
            "Living specification type: system, architecture, domain, capability, policy, persona, exploration, "
            "container, component, contract, design-system, ui-component, screen, client, flow."
        ),
    ),
    doc_id: str = typer.Argument(
        ...,
        help="Unique specification identifier (e.g. CAP-USER-AUTH, POL-ZERO-AI, CTR-PAYMENT-API, EXP-2026-001).",
    ),
    title: str = typer.Option(
        ...,
        "--title",
        "-t",
        help="Human-readable title for the specification blueprint.",
    ),
    client: str | None = typer.Option(
        None,
        "--client",
        "-c",
        help="Owning client ID (CLT-*), path, or slug (required when creating a 'screen' specification).",
    ),
    design_system: str | None = typer.Option(
        None,
        "--design-system",
        "-d",
        help="Owning design system ID (DS-*), path, or slug (optional for 'ui-component' and 'client'; auto-resolves first DS-* when omitted).",
    ),
    path: Path = typer.Option(
        Path("eidos"),
        "--path",
        "-p",
        help="Path to eidos specifications directory.",
    ),
):
    """Scaffold a minimal, schema-valid draft blueprint (`status: draft`) for any living specification type."""
    eidos_dir = require_cli_eidos_dir(path)
    reject_symlinked_cli_eidos_dir(eidos_dir)
    try:
        dest_file = create_spec(
            eidos_dir=eidos_dir,
            doc_type_key=doc_type,
            raw_id=doc_id,
            title=title,
            client=client,
            design_system=design_system,
        )
        rel = dest_file.relative_to(eidos_dir) if dest_file.is_relative_to(eidos_dir) else dest_file
        parsed_doc = parse_spec_file(dest_file)
        display_id = parsed_doc.doc_id or doc_id
        console.print(
            f"[bold green]✓ Created and validated specification ({escape(str(display_id))}):[/bold green] [bold]{escape(dest_file.name)}[/bold]"
        )
        console.print(f"  [dim]Location: {escape(str(rel))}[/dim]")
    except Exception as e:
        fail_cli(str(e), label="Failed to create specification")


@spec_app.command("delete")
def spec_delete_cmd(
    target: str = typer.Argument(
        ...,
        help="Document ID, path, or filename of the specification to delete.",
    ),
    path: Path = typer.Option(
        Path("eidos"),
        "--path",
        "-p",
        help="Path to eidos specifications directory.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force deletion even if other specifications reference this document.",
    ),
):
    """Safely delete a living specification with reference checks."""
    eidos_dir, target = resolve_cli_spec_target_and_dir(target, path)
    reject_symlinked_cli_eidos_dir(eidos_dir)
    success, msg, refs = delete_spec(eidos_dir, target, force=force)
    if not success:
        console.print(f"[bold red]✗ Deletion Blocked:[/bold red] {escape(msg)}", soft_wrap=True)
        if refs:
            console.print("\n[yellow]Referencing specifications:[/yellow]")
            for r in refs:
                rel = r.relative_to(eidos_dir) if r.is_relative_to(eidos_dir) else r
                console.print(f"  • {escape(str(rel))}")
        raise typer.Exit(code=1)

    console.print(f"[bold green]✓[/bold green] {escape(msg)}")
    if refs:
        console.print(f"[yellow]Warning:[/yellow] Deleted despite {len(refs)} reference(s) (--force used).")


@spec_app.command("schema")
def spec_schema_cmd(
    doc_type: str | None = typer.Argument(
        None,
        help=(
            "Specification type to inspect (e.g. capability, container, "
            "component, contract, policy, exploration, delta). Omit to list all 16 schemas."
        ),
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON schema specification and example YAML frontmatter.",
    ),
):
    """Inspect bundled v1 YAML frontmatter schema constraints, required/optional keys, and valid templates."""
    try:
        info = get_spec_schema_info(doc_type)
    except ValueError as e:
        fail_cli(str(e), json_output=json_output)

    if isinstance(info, list):
        if json_output:
            summary_list = [
                {
                    "type": s["type"],
                    "short_type": s["short_type"],
                    "id_prefix": s["id_prefix"],
                    "schema_path": s["schema_path"],
                    "status_values": s["status_values"],
                    "required": s["required"],
                    "optional": s["optional"],
                    "additional_properties": s["additional_properties"],
                }
                for s in info
            ]
            echo_json({"count": len(summary_list), "schemas": summary_list})
            return

        table = Table(
            title=f"Eidos v1 Specification Schemas ({len(info)} types)",
            show_header=True,
            header_style="bold magenta",
        )
        table.add_column("Short Alias", style="bold cyan")
        table.add_column("Canonical Type", style="yellow")
        table.add_column("Prefix", style="green")
        table.add_column("Required Keys", style="white")
        table.add_column("Optional Keys", style="dim")

        for s in info:
            table.add_row(
                s["short_type"],
                s["type"],
                f"{s['id_prefix']}*",
                ", ".join(s["required"]),
                ", ".join(s["optional"]) or "—",
            )
        console.print(table)
        console.print("\n[dim]Tip: Run `eidos spec schema <type> [--json]` for nested keys and YAML templates.[/dim]")
        return

    if json_output:
        echo_json(info)
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")
    grid.add_row("Canonical Type:", f"[bold yellow]{info['type']}[/bold yellow] (alias: `{info['short_type']}`)")
    grid.add_row("ID Pattern:", f"`{info['id_pattern']}`")
    grid.add_row("Schema File:", f"`{info['schema_path']}`")
    grid.add_row("Status Values:", ", ".join(info["status_values"]) if info["status_values"] else "N/A")
    grid.add_row("Required Keys:", ", ".join(info["required"]))
    grid.add_row("Optional Keys:", ", ".join(info["optional"]) or "None")
    grid.add_row("Strict Schema:", "additionalProperties: false (unknown keys rejected)")
    console.print(Panel(grid, title=f"[bold blue]Schema: {info['type']}[/bold blue]", expand=False))

    prop_table = Table(title="Frontmatter Properties", show_header=True, header_style="bold magenta")
    prop_table.add_column("Property", style="bold cyan")
    prop_table.add_column("Req", justify="center")
    prop_table.add_column("Type / Constraints", style="yellow")
    prop_table.add_column("Nested Keys / Description", style="white")

    for prop_name, pdesc in info["properties"].items():
        req_badge = "[bold green]yes[/bold green]" if pdesc.get("required") else "[dim]no[/dim]"
        t_str = str(pdesc.get("type", "any"))
        if pdesc.get("items_type"):
            t_str = f"array<{pdesc['items_type']}>"
        if pdesc.get("const"):
            t_str += f" = '{pdesc['const']}'"
        elif pdesc.get("enum"):
            t_str += f" ({' | '.join(str(x) for x in pdesc['enum'])})"
        elif pdesc.get("ref_prefixes"):
            t_str += f" ({', '.join(p + '*' for p in pdesc['ref_prefixes'])})"

        nested_parts: list[str] = []
        if pdesc.get("allowed_keys"):
            req_sub = set(pdesc.get("required_keys") or [])
            sub_fmt = [f"{k}*" if k in req_sub else k for k in pdesc["allowed_keys"]]
            nested_parts.append(f"[bold]Keys:[/bold] {', '.join(sub_fmt)}")
        elif pdesc.get("item_allowed_keys"):
            req_sub = set(pdesc.get("item_required_keys") or [])
            sub_fmt = [f"{k}*" if k in req_sub else k for k in pdesc["item_allowed_keys"]]
            nested_parts.append(f"[bold]Item keys:[/bold] {', '.join(sub_fmt)}")
        if pdesc.get("description"):
            nested_parts.append(pdesc["description"])

        prop_table.add_row(prop_name, req_badge, t_str, " — ".join(nested_parts))

    console.print(prop_table)
    console.print("\n[bold cyan]Example Schema-Valid YAML Frontmatter:[/bold cyan]")
    typer.echo(info["example_frontmatter"])


@spec_app.command("discover")
def spec_discover_cmd(
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to the repository root or eidos specifications directory (defaults to current repository).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON brownfield discovery blueprint.",
    ),
):
    """Deterministically scan a polyglot repository to propose CNT-* containers, CTR-* contracts, and unmapped source_path gaps."""
    effective_path = path if path is not None else get_global_cli_path()
    if effective_path is None:
        repo_root = find_repo_root(None)
        dot_spec = repo_root / ".spec"
        specs_dir = repo_root / "specs"
        if (
            not (repo_root / "eidos").is_dir()
            and dot_spec.is_dir()
            and (has_eidos_markers(dot_spec) or _safe_is_file(dot_spec / CONFIG_FILENAME))
        ):
            raw_eidos_dir = dot_spec
        elif not (repo_root / "eidos").is_dir() and specs_dir.is_dir() and has_eidos_markers(specs_dir):
            raw_eidos_dir = specs_dir
        else:
            raw_eidos_dir = repo_root / "eidos"
        config_repo_root = repo_root
        eidos_dir = raw_eidos_dir
    else:
        raw_eff = effective_path if effective_path.is_absolute() else (Path.cwd() / effective_path)
        if _has_symlink_loop(raw_eff):
            fail_cli(f"Path '{effective_path}' traverses a symbolic link loop.", json_output=json_output)
        norm_eff = Path(os.path.normpath(str(raw_eff)))
        sym_on_eff = _find_symlink_parent_for_config(raw_eff / CONFIG_FILENAME, repo_root=None)
        if (norm_eff.name in ("eidos", ".spec", "specs") and not _is_repo_named_eidos(raw_eff)) or has_eidos_markers(
            raw_eff
        ):
            raw_eidos_dir = raw_eff
            _, config_repo_root, eidos_dir, repo_root = _resolve_cli_config_roots(raw_eidos_dir)
        else:
            dot_spec = raw_eff / ".spec"
            specs_dir = raw_eff / "specs"
            if (
                not (raw_eff / "eidos").is_dir()
                and dot_spec.is_dir()
                and (has_eidos_markers(dot_spec) or _safe_is_file(dot_spec / CONFIG_FILENAME))
            ):
                raw_eidos_dir = dot_spec
            elif not (raw_eff / "eidos").is_dir() and specs_dir.is_dir() and has_eidos_markers(specs_dir):
                raw_eidos_dir = specs_dir
            else:
                raw_eidos_dir = raw_eff / "eidos"
            ambient_root = _infer_ambient_mount_repo_root(raw_eidos_dir, sym_on_eff) if sym_on_eff is not None else None
            if ambient_root is not None:
                repo_root = _safe_resolve_or_none(raw_eff) or norm_eff
                config_repo_root = ambient_root
                eidos_dir = (
                    Path(os.path.normpath(str(raw_eidos_dir)))
                    if raw_eidos_dir.is_symlink() or _has_symlink_loop(raw_eidos_dir)
                    else (_safe_resolve_or_none(raw_eidos_dir) or Path(os.path.normpath(str(raw_eidos_dir))))
                )
            elif sym_on_eff is not None:
                config_repo_root = sym_on_eff.parent
                repo_root = resolve_cli_repo_root(raw_eidos_dir)
                eidos_dir = Path(os.path.normpath(str(raw_eidos_dir)))
            else:
                repo_root = _safe_resolve_or_none(raw_eff) or norm_eff
                config_repo_root = repo_root
                eidos_dir = (
                    Path(os.path.normpath(str(raw_eidos_dir)))
                    if raw_eidos_dir.is_symlink() or _has_symlink_loop(raw_eidos_dir)
                    else (_safe_resolve_or_none(raw_eidos_dir) or Path(os.path.normpath(str(raw_eidos_dir))))
                )

    if _has_symlink_loop(raw_eidos_dir):
        fail_cli(f"Specifications directory '{raw_eidos_dir}' traverses a symbolic link loop.", json_output=json_output)
    sym_parent = _find_symlink_parent_for_config(raw_eidos_dir / CONFIG_FILENAME, repo_root=config_repo_root)
    if sym_parent is not None:
        fail_cli(
            f"Specifications directory '{raw_eidos_dir}' traverses a symbolic link ('{sym_parent}').",
            json_output=json_output,
        )

    load_cli_repo_config(raw_eidos_dir, repo_root=config_repo_root, json_output=json_output)
    try:
        blueprint = discover_repository_blueprint(repo_root=repo_root, eidos_dir=eidos_dir)
    except FileNotFoundError as exc:
        fail_cli(str(exc), json_output=json_output)

    if json_output:
        echo_json(blueprint)
        return

    summary = blueprint["summary"]
    console.print(
        Panel(
            f"[bold]Repository:[/bold] {escape(str(blueprint['repo_root']))}\n"
            f"[bold]Containers:[/bold] {summary['containers_found']} ({summary['containers_unmapped']} unmapped)  "
            f"[bold]Contracts:[/bold] {summary['contracts_found']} ({summary['contracts_unmapped']} unmapped)  "
            f"[bold]Test Roots:[/bold] {summary['test_roots_found']}  "
            f"[bold]Unmapped Code Roots:[/bold] {summary['unmapped_code_roots_found']}",
            title="[bold blue]Eidos Brownfield Repository Discovery[/bold blue]",
            expand=False,
        )
    )

    if blueprint["containers"]:
        c_table = Table(title="Candidate Containers (CNT-*)", show_header=True, header_style="bold magenta")
        c_table.add_column("Suggested ID", style="bold cyan")
        c_table.add_column("Type", style="yellow")
        c_table.add_column("Runtime", style="white")
        c_table.add_column("source_path", style="green")
        c_table.add_column("Mapped", justify="center")
        for cnt in blueprint["containers"]:
            mapped_lbl = "[green]yes[/green]" if cnt["already_mapped"] else "[yellow]no[/yellow]"
            c_table.add_row(
                escape(str(cnt["suggested_id"])),
                escape(str(cnt["container_type"])),
                escape(str(cnt["runtime"])),
                escape(str(cnt["source_path"])),
                mapped_lbl,
            )
        console.print(c_table)

    if blueprint["contracts"]:
        k_table = Table(title="Candidate Contracts (CTR-*)", show_header=True, header_style="bold magenta")
        k_table.add_column("Suggested ID", style="bold cyan")
        k_table.add_column("Protocol", style="yellow")
        k_table.add_column("specification_file", style="green")
        k_table.add_column("Mapped", justify="center")
        for ctr in blueprint["contracts"]:
            mapped_lbl = "[green]yes[/green]" if ctr["already_mapped"] else "[yellow]no[/yellow]"
            k_table.add_row(
                escape(str(ctr["suggested_id"])),
                escape(str(ctr["protocol"])),
                escape(str(ctr["specification_file"])),
                mapped_lbl,
            )
        console.print(k_table)

    if blueprint["test_roots"]:
        console.print(f"\n[bold cyan]Test Roots:[/bold cyan] {escape(', '.join(blueprint['test_roots']))}")
    if blueprint["unmapped_code_roots"]:
        console.print(
            f"[bold yellow]Unmapped Code Roots:[/bold yellow] {escape(', '.join(blueprint['unmapped_code_roots']))}"
        )


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("validate", rich_help_panel=PANEL_GOVERNANCE)(validate)
