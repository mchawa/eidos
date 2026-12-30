"""SpecDelta lifecycle commands (`eidos delta ...`)."""

from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    MAX_SAFE_CLI_INT,
    _safe_exists,
    _safe_resolve,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    is_cli_param_explicit,
    resolve_param_from_config,
    workspace_path_option,
)
from eidos.cli._workspace import resolve_cli_workspace
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.catalog import find_spec_by_id_or_path
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import (
    VALID_DELTA_STATUSES,
    apply_delta,
    archive_deltas,
    create_delta,
    delete_delta,
    detect_delta_conflicts,
    get_delta_status_summary,
    list_deltas,
    set_delta_status,
    verify_delta_mutations,
)
from eidos.core.spec.parser import parse_spec_file

delta_app = typer.Typer(
    name="delta",
    help="Manage SpecDeltas through their mutation lifecycle (list, show, create, status, verify, conflicts, audit, apply, archive, delete, changelog).",
    add_completion=False,
)


def _resolve_delta_doc_or_fail(
    eidos_dir: Path,
    delta_id: str,
    *,
    include_archived: bool = True,
    json_output: bool = False,
) -> tuple[Path, Any]:
    """Locate and parse a SpecDelta document (including archived SpecDeltas by default) or fail closed."""
    with cli_error_boundary(json_output=json_output):
        file_path = find_spec_by_id_or_path(eidos_dir / "deltas", delta_id, include_archived=include_archived) or (
            find_spec_by_id_or_path(eidos_dir, delta_id, include_archived=include_archived)
        )

    if not file_path or not _safe_exists(file_path):
        fail_cli(f"SpecDelta '{delta_id}' not found under '{eidos_dir}/deltas'.", json_output=json_output)

    with cli_error_boundary(json_output=json_output):
        doc = parse_spec_file(file_path)
    if doc.doc_type == "unknown":
        detail = "; ".join(doc.errors) if doc.errors else "missing or unrecognized specification type"
        fail_cli(
            f"Failed to read or parse SpecDelta '{file_path}': {detail}",
            json_output=json_output,
        )
    if doc.doc_type != "delta/mutation":
        living_id = doc.doc_id or delta_id
        fail_cli(
            f"'{living_id}' is a living specification ({doc.doc_type}), not a SpecDelta. "
            f"Use 'eidos spec show {living_id}' instead.",
            json_output=json_output,
        )
    return file_path, doc


@delta_app.command("list")
def delta_list_cmd(
    path: Path | None = workspace_path_option("Path to eidos directory."),
    status_filter: str | None = typer.Option(
        None,
        "--status",
        "-s",
        help="Filter deltas by status (proposed, in_review, approved, applied, rejected).",
    ),
    include_archived: bool = typer.Option(
        False,
        "--include-archived",
        help="Include historical SpecDeltas partitioned under eidos/deltas/archive/.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON delta list.",
    ),
):
    """List SpecDeltas in active/ and applied/ states."""
    if status_filter is not None:
        allowed_statuses = (*VALID_DELTA_STATUSES, "active")
        if status_filter.strip().lower() not in allowed_statuses:
            fail_cli(
                f"Invalid --status '{status_filter}'. Expected one of: {', '.join(allowed_statuses)}.",
                json_output=json_output,
            )
    ws = resolve_cli_workspace(path, strict_config=False, require_exists=True, json_output=json_output)
    eidos_dir = ws.eidos_dir
    with cli_error_boundary(json_output=json_output):
        deltas = list_deltas(eidos_dir, status_filter=status_filter, include_archived=include_archived)
    if json_output:
        echo_json({"count": len(deltas), "deltas": deltas})
        return

    if not deltas:
        console.print(f"[yellow]No SpecDeltas found under '{escape(str(eidos_dir))}/deltas'.[/yellow]")
        return

    table = Table(title=f"Eidos SpecDeltas ({len(deltas)} found)", show_header=True)
    table.add_column("Delta ID", style="bold cyan")
    table.add_column("Status", style="green")
    table.add_column("Kind", style="magenta")
    table.add_column("Title", style="white")
    table.add_column("State", style="yellow")
    table.add_column("Path", style="dim")

    for d in deltas:
        if d["is_active"]:
            state_str = "[bold green]ACTIVE[/bold green]"
        elif d.get("is_archived"):
            state_str = "[dim]ARCHIVED[/dim]"
        else:
            state_str = "[dim]APPLIED[/dim]"
        table.add_row(
            escape(str(d["id"])),
            escape(str(d["status"])),
            escape(str(d["kind"])),
            escape(str(d["title"])),
            state_str,
            escape(str(d["relative_path"])),
        )
    console.print(table)


@delta_app.command("show")
def delta_show_cmd(
    delta_id: str = typer.Argument(
        ...,
        help="SpecDelta ID (e.g. DLT-2026-001), unambiguous prefix, or path.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON SpecDelta document.",
    ),
):
    """Display frontmatter metadata, composable mutations, and Markdown body of an active or archived SpecDelta."""
    ws = resolve_cli_workspace(
        path,
        spec_target=delta_id,
        strict_config=False,
        require_exists=True,
        json_output=json_output,
    )
    eidos_dir = ws.eidos_dir
    delta_id = ws.normalized_target or delta_id
    file_path, doc = _resolve_delta_doc_or_fail(eidos_dir, delta_id, include_archived=True, json_output=json_output)

    resolved_eidos = _safe_resolve(eidos_dir)
    resolved_root = _safe_resolve(ws.repo_root)
    resolved_fp = _safe_resolve(file_path)
    rel_to_eidos = resolved_fp.relative_to(resolved_eidos) if resolved_fp.is_relative_to(resolved_eidos) else file_path
    rel_to_repo = (
        resolved_fp.relative_to(resolved_root).as_posix()
        if resolved_fp.is_relative_to(resolved_root)
        else str(rel_to_eidos).replace("\\", "/")
    )
    is_archived = "archive" in rel_to_eidos.parts

    fm = dict(doc.frontmatter or {})
    doc_id_str = str(doc.doc_id or fm.get("id") or file_path.stem.upper())
    title_str = str(doc.title or fm.get("title") or "Untitled")
    status_str = str(fm.get("status") or "proposed").strip().lower()
    raw_intent = fm.get("intent")
    intent = raw_intent if isinstance(raw_intent, dict) else {}
    kind_str = str(intent.get("kind") or "feature")
    motivation_str = str(intent.get("motivation") or "").strip()
    raw_mutations = fm.get("mutations")
    mutations = list(raw_mutations) if isinstance(raw_mutations, list) else []
    body_str = doc.body or ""

    if json_output:
        echo_json(
            {
                "id": doc_id_str,
                "type": doc.doc_type,
                "title": title_str,
                "status": status_str,
                "kind": kind_str,
                "is_archived": is_archived,
                "path": str(resolved_fp),
                "relative_path": rel_to_repo,
                "frontmatter": fm,
                "mutations": mutations,
                "body": body_str,
            }
        )
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")
    grid.add_row("Delta ID:", f"[bold green]{escape(doc_id_str)}[/bold green]")
    grid.add_row("Title:", escape(title_str))
    grid.add_row("Status:", escape(status_str))
    grid.add_row("Kind:", escape(kind_str))
    grid.add_row("Archived:", "yes" if is_archived else "no")
    grid.add_row("Path:", escape(rel_to_repo))
    if motivation_str:
        grid.add_row("Motivation:", escape(motivation_str))

    console.print(Panel(grid, title=f"[bold blue]{escape(title_str)}[/bold blue]", expand=False))

    if mutations:
        mut_table = Table(
            title=f"Composable Mutations ({len(mutations)})",
            show_header=True,
            header_style="bold magenta",
        )
        mut_table.add_column("Operation", style="cyan")
        mut_table.add_column("Target", style="yellow")
        mut_table.add_column("Details", style="white")
        for m in mutations:
            if isinstance(m, dict):
                op = str(m.get("operation") or m.get("action") or "")
                tgt = str(m.get("target") or "")
                det = str(m.get("details") or "")
                mut_table.add_row(escape(op), escape(tgt), escape(det))
        console.print(mut_table)

    if body_str.strip():
        console.print("\n[bold cyan]Specification Body:[/bold cyan]")
        typer.echo(body_str.strip())


@delta_app.command("create")
def delta_create_cmd(
    delta_id: str = typer.Argument(
        "auto",
        help="Unique delta identifier (e.g. DLT-2026-002), or 'auto' (default) for automatic collision-free numbering.",
    ),
    title: str = typer.Option(
        ...,
        "--title",
        "-t",
        help="Title of the proposed change.",
    ),
    kind: str = typer.Option(
        "feature",
        "--kind",
        "-k",
        help="Mutation kind: feature, enabler, bug.",
    ),
    slug: bool = typer.Option(
        False,
        "--slug",
        "-s",
        help="Append a deterministic title-derived slug suffix to prevent branch collisions.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
):
    """Create a new SpecDelta blueprint in flat storage (eidos/deltas/<id>.md)."""
    ws = resolve_cli_workspace(path, strict_config=False)
    eidos_dir = ws.eidos_dir
    try:
        dest_file = create_delta(
            eidos_dir=eidos_dir,
            raw_id=delta_id,
            title=title,
            kind=kind,
            slug_suffix=slug,
        )
        rel = dest_file.relative_to(eidos_dir) if dest_file.is_relative_to(eidos_dir) else dest_file
        console.print(f"[bold green]✓ Created SpecDelta:[/bold green] [bold]{escape(dest_file.name)}[/bold]")
        console.print(f"  [dim]Location: {escape(str(rel))}[/dim]")
        console.print("  [dim]Status: proposed[/dim]")
        console.print(f"  [dim]Next step: Edit mutations in {escape(str(rel))} and update living specs.[/dim]")
    except Exception as e:
        fail_cli(str(e), label="Failed to create SpecDelta")


@delta_app.command("verify")
def delta_verify_cmd(
    target: str = typer.Argument(
        ...,
        help="Delta ID, path, or filename of the SpecDelta to verify.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON verification result.",
    ),
):
    """Verify that all semantic mutations declared in a SpecDelta exist in the living specifications."""
    ws = resolve_cli_workspace(
        path,
        spec_target=target,
        strict_config=False,
        require_exists=True,
        json_output=json_output,
    )
    eidos_dir = ws.eidos_dir
    target = ws.normalized_target or target
    with cli_error_boundary(json_output=json_output):
        is_verified, msg, report = verify_delta_mutations(eidos_dir, target)
    if not report:
        fail_cli(
            msg,
            json_output=json_output,
            label="✗ Verification Failed",
            extra_json={"is_verified": False},
        )
    if json_output:
        echo_json(report.to_dict())
        if not is_verified:
            raise typer.Exit(code=1)
        return

    table = Table(
        title=f"SpecDelta Mutation Verification: {escape(str(report.delta_id))}",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Action", style="cyan")
    table.add_column("Target", style="yellow")
    table.add_column("Status", justify="center")
    table.add_column("Verified", justify="center")
    table.add_column("Details", style="dim")

    for m in report.mutations:
        escaped_status = escape(str(m.status))
        status_label = (
            f"[bold green]{escaped_status}[/bold green]" if m.verified else f"[bold red]{escaped_status}[/bold red]"
        )
        ver_label = "[bold green]PASS[/bold green]" if m.verified else "[bold red]FAIL[/bold red]"
        truncated_details = m.details[:50] + ("..." if len(m.details) > 50 else "")
        detail_label = (
            f"[red]{escape(str(m.failure_reason))}[/red]"
            if (not m.verified and m.failure_reason)
            else escape(truncated_details)
        )
        table.add_row(
            escape(str(m.action)),
            escape(str(m.target)),
            status_label,
            ver_label,
            detail_label,
        )

    console.print(table)
    if not is_verified:
        console.print(f"\n[bold red]✗ Verification Incomplete:[/bold red] {escape(msg)}")
        raise typer.Exit(code=1)

    console.print(f"\n[bold green]✓ Verification Passed:[/bold green] {escape(msg)}")


@delta_app.command("audit")
def delta_audit_cmd(
    target: str = typer.Argument(
        ...,
        help="Delta ID, path, or filename of the SpecDelta to audit.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    strict: bool = typer.Option(
        False,
        "--strict",
        "-s",
        help="Exit with code 1 if any unacknowledged active leaks or graph violations exist.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON audit result.",
    ),
):
    """Audit entities removed or deprecated by a SpecDelta for dangling references and active leaks."""
    ws = resolve_cli_workspace(
        path,
        spec_target=target,
        strict_config=True,
        require_exists=True,
        json_output=json_output,
    )
    eidos_dir = ws.eidos_dir
    target = ws.normalized_target or target
    with cli_error_boundary(json_output=json_output):
        engine = AuditEngine(repo_root=ws.repo_root, eidos_dir=eidos_dir)
        result = engine.audit_delta(target)

    if json_output:
        typer.echo(result.to_json(indent=2))
        if strict and not result.is_clean:
            raise typer.Exit(code=1)
        if result.status == "ERROR":
            raise typer.Exit(code=1)
        return

    if result.status == "ERROR":
        fail_cli(str(result.error_message or ""), label="✗ Audit Error")

    targets_display = escape(", ".join(result.targets_audited)) if result.targets_audited else "None"
    header_text = f"[bold]Target Entities Audited:[/bold] {targets_display}"
    if result.search_tokens:
        header_text += f"\n[dim]Additional Search Tokens: {escape(', '.join(result.search_tokens))}[/dim]"

    console.print(
        Panel(
            header_text,
            title=f"[bold blue]Eidos SpecDelta Deletion Audit: {escape(str(result.delta_id))}[/bold blue]",
            expand=False,
        )
    )

    if result.status == "NO_DELETIONS":
        console.print("\n[dim]No deletion or deprecation mutations found in this SpecDelta. Nothing to audit.[/dim]")
        return

    # Graph violations table
    if result.graph_violations:
        console.print(f"\n[bold red]Graph-Level Foreign Key Violations ({len(result.graph_violations)}):[/bold red]")
        g_table = Table(show_header=True, header_style="bold red")
        g_table.add_column("Source ID", style="cyan")
        g_table.add_column("Relationship", style="magenta")
        g_table.add_column("Target ID", style="yellow")
        g_table.add_column("Source Spec Path", style="dim")
        for g in result.graph_violations:
            g_table.add_row(escape(g.source_id), escape(g.rel_type), escape(g.target_id), escape(g.source_file))
        console.print(g_table)

    # Unacknowledged active leaks table
    if result.unacknowledged_findings:
        console.print(f"\n[bold red]Unacknowledged Active Leaks ({len(result.unacknowledged_findings)}):[/bold red]")
        u_table = Table(show_header=True, header_style="bold red")
        u_table.add_column("Location", style="cyan")
        u_table.add_column("Term", style="yellow")
        u_table.add_column("Classification", style="magenta")
        u_table.add_column("Code Snippet", style="dim")
        u_table.add_column("Risk", justify="center")

        for u in result.unacknowledged_findings:
            risk_style = (
                "[bold red]CRITICAL[/bold red]"
                if u.risk_level == "critical"
                else ("[bold yellow]HIGH[/bold yellow]" if u.risk_level == "high" else "[dim]MEDIUM[/dim]")
            )
            u_table.add_row(
                escape(f"{u.file_path}:{u.line_number}"),
                escape(u.matched_term),
                escape(u.classification),
                escape(u.line_snippet[:55]),
                risk_style,
            )
        console.print(u_table)

    # Approved / Exempt references breakdown
    if result.approved_findings:
        console.print(f"\n[bold green]✓ Approved References ({len(result.approved_findings)}):[/bold green]")
        breakdown_parts = []
        if result.summary.get("historical_ledgers", 0) > 0:
            breakdown_parts.append(f"{result.summary['historical_ledgers']} historical deltas")
        if result.summary.get("negative_tests", 0) > 0:
            breakdown_parts.append(f"{result.summary['negative_tests']} negative regression tests")
        if result.summary.get("cleanup_routines", 0) > 0:
            breakdown_parts.append(f"{result.summary['cleanup_routines']} cleanup/uninstaller routines")
        if result.summary.get("tombstone_exemptions", 0) > 0:
            breakdown_parts.append(f"{result.summary['tombstone_exemptions']} declared tombstones")
        if result.summary.get("documentation_rationales", 0) > 0:
            breakdown_parts.append(f"{result.summary['documentation_rationales']} documentation rationales")
        if breakdown_parts:
            console.print(f"  [dim]• Classified as: {', '.join(breakdown_parts)}[/dim]")

    if result.is_clean:
        console.print(
            "\n[bold green]✓ Audit Passed:[/bold green] Zero unacknowledged active leaks or graph violations detected."
        )
    else:
        console.print(
            f"\n[bold red]✗ Audit Found Leaks:[/bold red] Detected {len(result.unacknowledged_findings)} unacknowledged references and {len(result.graph_violations)} graph violations."
        )
        console.print(
            "  [dim]Action: Clean up the files listed above or declare intentional tombstones in the SpecDelta.[/dim]"
        )
        if strict:
            raise typer.Exit(code=1)


@delta_app.command("apply")
def delta_apply_cmd(
    target: str = typer.Argument(
        ...,
        help="Delta ID, path, or filename of the SpecDelta to apply.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    verify: bool = typer.Option(
        True,
        "--verify/--no-verify",
        "-v",
        help="Verify all mutations are satisfied in the living spec catalog before applying (enabled by default).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output raw JSON application result.",
    ),
):
    """Reconcile a SpecDelta in-place, updating status to 'applied'."""
    ws = resolve_cli_workspace(
        path,
        spec_target=target,
        strict_config=False,
        require_exists=True,
        json_output=json_output,
    )
    eidos_dir = ws.eidos_dir
    target = ws.normalized_target or target
    with cli_error_boundary(json_output=json_output):
        success, msg, applied_file = apply_delta(eidos_dir, target, verify=verify)
    if json_output:
        echo_json(
            {
                "success": success,
                "message": msg,
                "target": target,
                "applied_file": str(applied_file) if applied_file else None,
            }
        )
        if not success:
            raise typer.Exit(code=1)
        return

    if not success:
        fail_cli(msg, label="✗ Failed to apply SpecDelta")

    console.print(f"[bold green]✓[/bold green] {escape(msg)}")
    if applied_file:
        rel = applied_file.relative_to(eidos_dir) if applied_file.is_relative_to(eidos_dir) else applied_file
        console.print(f"  [dim]Updated in-place: {escape(str(rel))}[/dim]")


@delta_app.command("status")
def delta_status_cmd(
    delta_id: str | None = typer.Argument(
        None,
        help="Optional Delta ID or path to inspect or transition status (e.g. DLT-2026-015).",
    ),
    new_status: str | None = typer.Argument(
        None,
        help="Optional target lifecycle status when delta_id is given (proposed, in_review, approved, applied, rejected).",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON status summary or transition result.",
    ),
):
    """Display a status summary of all SpecDeltas or transition a specific SpecDelta's lifecycle status."""
    ws = resolve_cli_workspace(
        path,
        spec_target=delta_id,
        strict_config=False,
        require_exists=True,
        json_output=json_output,
    )
    eidos_dir = ws.eidos_dir
    if delta_id is not None and ws.normalized_target is not None:
        delta_id = ws.normalized_target
    if delta_id is not None and new_status is not None:
        with cli_error_boundary(json_output=json_output):
            ok, msg, file_path, old_status = set_delta_status(eidos_dir, delta_id, new_status)
        requested_status = new_status.strip().lower()
        if json_output:
            payload: dict[str, Any] = {
                "success": ok,
                "message": msg,
                "delta_id": delta_id,
                "previous_status": old_status,
                "status": requested_status if ok else old_status,
                "path": str(file_path) if file_path else None,
            }
            if not ok:
                payload["requested_status"] = requested_status
            echo_json(payload)
            if not ok:
                raise typer.Exit(code=1)
            return
        if not ok:
            fail_cli(msg, label="✗ Failed to update SpecDelta status")
        console.print(f"[bold green]✓[/bold green] {escape(msg)}")
        return

    if delta_id is not None:
        file_path, doc = _resolve_delta_doc_or_fail(
            eidos_dir,
            delta_id,
            include_archived=True,
            json_output=json_output,
        )
        current_status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
        if json_output:
            echo_json(
                {
                    "id": doc.doc_id,
                    "title": doc.title or "Untitled",
                    "status": current_status,
                    "path": str(file_path),
                }
            )
            return
        console.print(
            f"[bold cyan]{escape(str(doc.doc_id))}[/bold cyan]: "
            f"[bold yellow]{escape(current_status)}[/bold yellow] — {escape(str(doc.title or 'Untitled'))}"
        )
        return

    with cli_error_boundary(json_output=json_output):
        summary = get_delta_status_summary(eidos_dir)
    total = summary["total"]
    active_count = summary["active_count"]
    archived_count = summary.get("archived_count", 0)
    by_status = summary["by_status"]

    if json_output:
        serializable_by_status = {
            st: [
                {
                    "id": d["id"],
                    "title": d["title"],
                    "status": d["status"],
                    "kind": d["kind"],
                    "is_active": d["is_active"],
                    "path": d["path"],
                    "relative_path": d["relative_path"],
                }
                for d in items
            ]
            for st, items in by_status.items()
        }
        echo_json(
            {
                "total": total,
                "active_count": active_count,
                "archived_count": archived_count,
                "by_status": serializable_by_status,
            }
        )
        return

    console.print(f"[bold cyan]SpecDelta Lifecycle Status Dashboard[/bold cyan] ({total} total)\n")

    summary_table = Table(title="SpecDelta Lifecycle Summary", show_header=True)
    summary_table.add_column("Lifecycle State", style="bold cyan")
    summary_table.add_column("Count", style="bold white", justify="right")
    summary_table.add_column("Description", style="dim")

    summary_table.add_row("Proposed", str(len(by_status.get("proposed", []))), "Draft mutations awaiting review")
    summary_table.add_row("In Review", str(len(by_status.get("in_review", []))), "Under review by team or agents")
    summary_table.add_row(
        "Approved", str(len(by_status.get("approved", []))), "Approved, awaiting implementation/merge"
    )
    summary_table.add_row("Applied", str(len(by_status.get("applied", []))), "Reconciled into living specifications")
    summary_table.add_row("Rejected", str(len(by_status.get("rejected", []))), "Abandoned or rejected proposals")
    if archived_count > 0:
        summary_table.add_row(
            "Archived", f"[dim]{archived_count}[/dim]", "Partitioned in eidos/deltas/archive/ (--include-archived)"
        )
    summary_table.add_row(
        "In-Flight (Active)", f"[bold yellow]{active_count}[/bold yellow]", "Total active/unmerged deltas"
    )

    console.print(summary_table)

    active_deltas = by_status.get("proposed", []) + by_status.get("in_review", []) + by_status.get("approved", [])
    if active_deltas:
        console.print("\n[bold yellow]In-Flight SpecDeltas:[/bold yellow]")
        active_table = Table(show_header=True)
        active_table.add_column("Delta ID", style="bold cyan")
        active_table.add_column("Status", style="yellow")
        active_table.add_column("Kind", style="dim")
        active_table.add_column("Title", style="white")
        for d in active_deltas:
            active_table.add_row(
                escape(str(d["id"])),
                escape(str(d["status"])),
                escape(str(d["kind"])),
                escape(str(d["title"])),
            )
        console.print(active_table)
    else:
        console.print("\n[dim]No in-flight SpecDeltas. Living specifications are up to date.[/dim]")


@delta_app.command("conflicts")
def delta_conflicts_cmd(
    path: Path | None = workspace_path_option("Path to eidos directory."),
    blast_radius: bool = typer.Option(
        True,
        "--blast-radius/--no-blast-radius",
        help="Include 1-hop architectural blast-radius overlaps across open SpecDeltas.",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Exit with code 1 if any direct mutation target conflicts exist.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON conflict matrix.",
    ),
):
    """Detect direct mutation target collisions and 1-hop blast-radius overlaps across open SpecDeltas."""
    ws = resolve_cli_workspace(path, strict_config=True, require_exists=True, json_output=json_output)
    eidos_dir = ws.eidos_dir
    with cli_error_boundary(json_output=json_output):
        result = detect_delta_conflicts(eidos_dir, include_blast_radius=blast_radius)

    if json_output:
        echo_json(result)
        if strict and result["has_direct_conflicts"]:
            raise typer.Exit(code=1)
        return

    direct = result["direct_target_conflicts"]
    overlaps = result["blast_radius_overlaps"]
    scanned = result["active_deltas_scanned"]

    if not direct and not overlaps:
        console.print(
            f"[bold green]✓[/bold green] No parallel SpecDelta conflicts detected across {scanned} open delta(s)."
        )
        return

    if direct:
        table = Table(title=f"Direct SpecDelta Target Conflicts ({len(direct)})", show_header=True)
        table.add_column("Severity", justify="center")
        table.add_column("Target", style="bold cyan")
        table.add_column("Delta A", style="white")
        table.add_column("Delta B", style="white")
        table.add_column("Reason", style="dim")
        for c in direct:
            sev_badge = "[bold red]HIGH[/bold red]" if c["severity"] == "high" else "[bold yellow]MEDIUM[/bold yellow]"
            table.add_row(
                sev_badge,
                escape(str(c["target"])),
                escape(str(c["delta_a"])),
                escape(str(c["delta_b"])),
                escape(str(c["reason"])),
            )
        console.print(table)

    if overlaps:
        otable = Table(title=f"1-Hop Blast-Radius Overlaps ({len(overlaps)})", show_header=True)
        otable.add_column("Delta A", style="cyan")
        otable.add_column("Delta B", style="cyan")
        otable.add_column("Shared Neighbors", style="dim")
        for ov in overlaps:
            otable.add_row(
                escape(str(ov["delta_a"])),
                escape(str(ov["delta_b"])),
                escape(", ".join(ov["shared_entities"])),
            )
        console.print(otable)

    if strict and result["has_direct_conflicts"]:
        raise typer.Exit(code=1)


@delta_app.command("delete")
def delta_delete_cmd(
    target: str = typer.Argument(
        ...,
        help="Delta ID, path, or filename to delete.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force deletion.",
    ),
):
    """Delete a SpecDelta file."""
    ws = resolve_cli_workspace(path, spec_target=target, strict_config=False, require_exists=True)
    eidos_dir = ws.eidos_dir
    target = ws.normalized_target or target
    with cli_error_boundary(label="✗ Failed to delete SpecDelta"):
        success, msg, _ = delete_delta(eidos_dir, target, force=force)
    if not success:
        fail_cli(msg, label="✗ Failed to delete SpecDelta")
    console.print(f"[bold green]✓[/bold green] {escape(msg)}")


def _parse_changelog_output(raw: str | Path) -> Path:
    """Parse --output ensuring empty, whitespace-only, or null-byte paths fail closed via fail_cli."""
    raw_str = str(raw) if isinstance(raw, Path) else raw
    if "\x00" in raw_str:
        fail_cli("Invalid --output: path must not contain null bytes.")
    if not raw_str.strip():
        fail_cli("Invalid --output: must be a non-empty file path.")
    return raw if isinstance(raw, Path) else Path(raw)


@delta_app.command("changelog")
def delta_changelog_cmd(
    output: Path | None = typer.Option(
        None,
        "--output",
        "-o",
        help="Target changelog file path (defaults to ./CHANGELOG.md).",
        parser=_parse_changelog_output,
    ),
    unreleased: bool = typer.Option(
        True,
        "--unreleased/--no-unreleased",
        help="Include unreleased changes section.",
    ),
    docs: bool = typer.Option(
        True,
        "--docs/--no-docs",
        help="Automatically synchronize docs/changelog.md and register in zensical.toml.",
    ),
    stdout: bool = typer.Option(
        False,
        "--stdout",
        help="Print changelog directly to stdout instead of writing to disk.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
):
    """Generate an auditable, SpecDelta-backed changelog partitioned by Git release tags."""
    if stdout:
        if output is not None:
            fail_cli("Cannot combine --stdout with --output; omit --stdout to write to a file.")
        if is_cli_param_explicit("docs"):
            fail_cli("Cannot combine --stdout with --docs/--no-docs; --stdout writes only to stdout.")
    ws = resolve_cli_workspace(path, strict_config=False, require_exists=True)
    eidos_dir = ws.eidos_dir
    repo_root = ws.repo_root

    if stdout:
        with cli_error_boundary():
            gen = ChangelogGenerator(repo_root=repo_root, eidos_dir=eidos_dir)
            typer.echo(gen.generate_changelog(include_unreleased=unreleased))
        return

    with cli_error_boundary():
        gen = ChangelogGenerator(repo_root=repo_root, eidos_dir=eidos_dir)
        res = gen.update_changelog_files(
            output_file=output,
            update_docs=docs,
            include_unreleased=unreleased,
        )

    console.print(
        f"[bold green]✓ Changelog generated:[/bold green] {escape(str(res['output_file']))} ({res['bytes_written']} bytes)"
    )
    if res.get("docs_file"):
        link_mode = "symlinked" if res.get("symlink_created") else "mirrored"
        console.print(f"  [dim]Documentation {link_mode}: {escape(str(res['docs_file']))}[/dim]")


@delta_app.command("archive")
def delta_archive_cmd(
    keep_recent: int = typer.Option(
        15,
        "--keep-recent",
        "-k",
        help="Number of most recent terminal SpecDeltas and Explorations to retain in hot working directories.",
    ),
    explorations: bool = typer.Option(
        True,
        "--explorations/--no-explorations",
        help="Also archive terminal Explorations (adopted/discarded) into eidos/explorations/archive/.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Preview candidate SpecDeltas and Explorations to archive without modifying files on disk.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON archive summary.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory."),
):
    """Partition and slim older terminal SpecDeltas and Explorations into archive/ subdirectories."""
    if keep_recent < 0:
        fail_cli("keep_recent must be >= 0.", json_output=json_output)
    if keep_recent > MAX_SAFE_CLI_INT:
        fail_cli(f"keep_recent must be <= {MAX_SAFE_CLI_INT}.", json_output=json_output)
    ws = resolve_cli_workspace(path, strict_config=True, require_exists=True, json_output=json_output)
    eidos_dir = ws.eidos_dir
    repo_cfg = ws.config
    eff_keep_recent = int(resolve_param_from_config("keep_recent", keep_recent, repo_cfg.lifecycle.archive.keep_recent))
    if eff_keep_recent < 0:
        fail_cli("keep_recent must be >= 0.", json_output=json_output)
    if eff_keep_recent > MAX_SAFE_CLI_INT:
        fail_cli(f"keep_recent must be <= {MAX_SAFE_CLI_INT}.", json_output=json_output)
    eff_explorations = bool(
        resolve_param_from_config("explorations", explorations, repo_cfg.lifecycle.archive.include_explorations)
    )
    with cli_error_boundary(json_output=json_output):
        res = archive_deltas(
            eidos_dir=eidos_dir,
            keep_recent=eff_keep_recent,
            include_explorations=eff_explorations,
            dry_run=dry_run,
        )
    if json_output:
        echo_json(res)
        return

    mode_label = "[bold yellow](DRY RUN)[/bold yellow] " if dry_run else ""
    d_rep = res["deltas"]
    e_rep = res["explorations"]
    d_count = d_rep["archived_count"]
    e_count = e_rep["archived_count"]
    console.print(
        f"{mode_label}[bold green]✓ Archive Lifecycle Complete:[/bold green] "
        f"{d_count} SpecDelta(s) and {e_count} Exploration(s) {'selected for archiving' if dry_run else 'archived'} "
        f"(keep_recent={res['keep_recent']}, saved {res['total_bytes_saved']} bytes)."
    )
    if d_rep["archived_ids"]:
        console.print(f"  [cyan]Archived SpecDeltas:[/cyan] {escape(', '.join(str(i) for i in d_rep['archived_ids']))}")
    if e_rep["archived_ids"]:
        console.print(
            f"  [cyan]Archived Explorations:[/cyan] {escape(', '.join(str(i) for i in e_rep['archived_ids']))}"
        )
