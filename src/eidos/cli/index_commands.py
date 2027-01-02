"""Architectural knowledge graph commands (`eidos index ...`).

Facade module owning ``index_app``, ``status``, ``sync``, and ``pull``, mounting the read-only query subcommands
(``index_query_commands``) and governance/analytics/semantic subcommands (``index_analytics_commands``),
and re-exporting all helpers and command callbacks with exact identity for backwards-compatible imports
and test monkeypatching.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    _validate_positive_cli_int,
    cli_error_boundary,
    console,
    echo_json,
    resolve_param_from_config,
    workspace_path_option,
)
from eidos.cli._workspace import (
    CliWorkspace as CliWorkspace,
)
from eidos.cli._workspace import (
    resolve_cli_workspace as resolve_cli_workspace,
)
from eidos.cli._workspace import (
    route_git_diff_workspaces as route_git_diff_workspaces,
)
from eidos.cli.index_analytics_commands import (
    index_affected_tests_cmd as index_affected_tests_cmd,
)
from eidos.cli.index_analytics_commands import (
    index_analytics_app,
)
from eidos.cli.index_analytics_commands import (
    index_eval_cmd as index_eval_cmd,
)
from eidos.cli.index_analytics_commands import (
    index_health_cmd as index_health_cmd,
)
from eidos.cli.index_analytics_commands import (
    index_semantic_cmd as index_semantic_cmd,
)
from eidos.cli.index_helpers import (
    _DEFAULT_GET_ARCHITECTURAL_INDEX as _DEFAULT_GET_ARCHITECTURAL_INDEX,
)
from eidos.cli.index_helpers import (
    _PHP_FQCN_QUERY_RE as _PHP_FQCN_QUERY_RE,
)
from eidos.cli.index_helpers import (
    _VALID_SEMANTIC_MODELS as _VALID_SEMANTIC_MODELS,
)
from eidos.cli.index_helpers import (
    _expand_affected_test_file_targets as _expand_affected_test_file_targets,
)
from eidos.cli.index_helpers import (
    _is_php_fqcn_query as _is_php_fqcn_query,
)
from eidos.cli.index_helpers import (
    _nested_subproject_hints as _nested_subproject_hints,
)
from eidos.cli.index_helpers import (
    _open_cli_index,
    _print_semantic_sync_summary,
    _resolve_index_workspace,
    _run_with_semantic_progress,
)
from eidos.cli.index_helpers import (
    _print_nested_subproject_tip as _print_nested_subproject_tip,
)
from eidos.cli.index_query_commands import (
    index_blast_radius_cmd as index_blast_radius_cmd,
)
from eidos.cli.index_query_commands import (
    index_find_references_cmd as index_find_references_cmd,
)
from eidos.cli.index_query_commands import (
    index_find_symbol_cmd as index_find_symbol_cmd,
)
from eidos.cli.index_query_commands import (
    index_query_app,
)
from eidos.cli.index_query_commands import (
    index_repo_map_cmd as index_repo_map_cmd,
)
from eidos.cli.index_query_commands import (
    index_search_cmd as index_search_cmd,
)
from eidos.core.index.graph.graph_index import get_architectural_index as get_architectural_index
from eidos.core.index.remote import pull_remote_index as pull_remote_index

index_app = typer.Typer(
    name="index",
    help="Manage and query the embedded SQLite architectural knowledge graph (eidos/.cache/index.db).",
    add_completion=False,
)


@index_app.command("status")
def index_status_cmd(
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output raw index telemetry as JSON for programmatic inspection.",
    ),
):
    """Display health, schema version, cache size, AST telemetry, and statistics of the architectural index."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        status = idx.get_index_status()

    if json_output:
        echo_json(status)
        return

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold cyan", justify="right")
    grid.add_column(style="white")

    grid.add_row("Database Path:", f"[dim]{escape(str(status['db_path']))}[/dim]")
    grid.add_row("Schema Version:", f"[green]{escape(str(status['schema_version']))}[/green]")
    grid.add_row("Cache Size:", f"[yellow]{status['db_size_bytes'] / 1024:.1f} KB[/yellow]")
    dirty_label = (
        "[bold red]DIRTY (Needs sync)[/bold red]" if status["is_dirty"] else "[bold green]SYNCED (Clean)[/bold green]"
    )
    grid.add_row("Status:", f"{dirty_label} [dim]({status['dirty_check_latency_ms']:.2f}ms check)[/dim]")
    grid.add_row("Total Entities:", f"[bold white]{status['total_entities']}[/bold white]")
    grid.add_row("Total Edges:", f"[bold white]{status['total_edges']}[/bold white]")
    grid.add_row("Indexed Files:", f"[bold white]{status['total_indexed_files']}[/bold white]")

    ast_info = status.get("ast", {})
    grid.add_row("AST Engine:", f"[magenta]{escape(str(ast_info.get('engine', 'N/A')))}[/magenta]")
    if "classes" in ast_info:
        cls_count = ast_info.get("classes", 0)
        fn_count = ast_info.get("functions", 0)
        meth_count = ast_info.get("methods", 0)
        tb_count = ast_info.get("test_bindings", 0)
        grid.add_row(
            "AST Symbols:",
            f"[bold white]{status['total_symbols']}[/bold white] "
            f"[dim]({cls_count} classes, {fn_count} funcs, {meth_count} methods, {tb_count} test bindings)[/dim]",
        )
        if "total_references" in ast_info:
            grid.add_row(
                "AST References:",
                f"[bold white]{ast_info['total_references']}[/bold white] [dim](calls, instantiations, inheritance)[/dim]",
            )
    else:
        grid.add_row("AST Symbol Mappings:", f"[bold white]{status['total_symbols']}[/bold white]")

    if "test_invariant_assertions" in ast_info:
        grid.add_row(
            "Invariant Assertions:",
            f"[green]{ast_info['test_invariant_assertions']}[/green] assertions "
            f"across [bold green]{ast_info.get('tested_invariants', 0)}[/bold green] invariants",
        )

    cochange_info = status.get("cochange")
    if isinstance(cochange_info, dict):
        cc_state = str(cochange_info.get("status") or "not_synced")
        cc_pairs = int(cochange_info.get("stored_pairs") or 0)
        cc_edges = int(cochange_info.get("projected_edges") or 0)
        cc_commits = int(cochange_info.get("commits_ingested") or 0)
        if cc_state == "ok":
            cc_display = (
                f"[bold green]READY[/bold green] "
                f"[dim]({cc_commits} commits, {cc_pairs} pairs, {cc_edges} projected edges)[/dim]"
            )
        elif cc_state == "disabled":
            cc_display = "[dim]DISABLED (context.cochange.enabled: false)[/dim]"
        elif cc_state == "shallow_or_young":
            cc_display = f"[dim]SKIPPED ({cc_commits} commits < minimum history floor)[/dim]"
        elif cc_state == "non_git":
            cc_display = "[dim]UNAVAILABLE (non-Git workspace)[/dim]"
        else:
            cc_display = f"[dim]{escape(cc_state)}[/dim]"
        grid.add_row("Co-Change Graph:", cc_display)

    sem_info = status.get("semantic")
    if isinstance(sem_info, dict):
        sem_state = str(sem_info.get("state") or "")
        fresh = int(sem_info.get("fresh_entities") or 0)
        total_emb = int(sem_info.get("total_embeddable_entities") or 0)
        stale = int(sem_info.get("stale_or_missing_entities") or 0)
        raw_max_inline = sem_info.get("max_inline_refresh")
        max_inline = int(raw_max_inline) if raw_max_inline is not None else 10
        variant = sem_info.get("active_variant") or ""
        local_doc_sync = bool(sem_info.get("runtime_available") and sem_info.get("model_ready"))
        remote_doc_sync = bool(sem_info.get("remote_embed_docs"))
        can_sync_docs = local_doc_sync or remote_doc_sync
        if sem_state == "ready":
            var_part = (
                f" · {escape(str(variant))}"
                if variant
                else (" · remote" if sem_info.get("remote_embed_configured") else "")
            )
            sem_display = f"[bold green]READY[/bold green] [dim]({fresh}/{total_emb} fresh{var_part})[/dim]"
        elif sem_state == "syncing":
            sem_display = (
                f"[bold cyan]SYNCING (Semantic sync active)[/bold cyan] "
                f"[dim]({fresh}/{total_emb} fresh, {stale} pending)[/dim]"
            )
        elif sem_state == "stale":
            if not can_sync_docs:
                hint = "run 'eidos index pull' or enable remote_embed_docs / local ONNX"
            elif max_inline > 0 and stale <= max_inline:
                hint = "refreshes inline on next semantic query"
            else:
                hint = "run 'eidos index semantic sync'"
            sem_display = (
                f"[bold yellow]STALE[/bold yellow] [dim]({fresh}/{total_emb} fresh, {stale} stale — {hint})[/dim]"
            )
        elif sem_state == "incomplete":
            inc_hint = (
                "run 'eidos index semantic sync'"
                if can_sync_docs
                else "run 'eidos index pull' or enable remote_embed_docs / local ONNX"
            )
            sem_display = (
                f"[bold red]INCOMPLETE (BM25 fallback)[/bold red] "
                f"[dim]({fresh}/{total_emb} fresh, {stale} stale/missing — {inc_hint})[/dim]"
            )
        elif sem_state == "not_synced":
            ready_label = (
                "Remote embed ready"
                if (not (sem_info.get("runtime_available", True) and sem_info.get("model_ready")) and remote_doc_sync)
                else "Model ready"
            )
            sem_display = (
                f"[yellow]NOT SYNCED ({ready_label})[/yellow] "
                f"[dim](0/{total_emb} embedded — run 'eidos index semantic sync')[/dim]"
            )
        elif sem_state == "not_provisioned":
            sem_display = "[dim]NOT PROVISIONED (Runtime installed — run 'eidos index semantic setup')[/dim]"
        elif sem_state == "not_installed":
            sem_display = "[dim]NOT INSTALLED (FTS5 BM25 only — optional 'eidos-ai\\[semantic]')[/dim]"
        else:
            sem_display = (
                "[dim]DISABLED (context.semantic.enabled: false in eidos.yaml)[/dim]"
                if sem_state == "disabled"
                else f"[dim]{escape(sem_state or 'unknown')}[/dim]"
            )
        grid.add_row("Semantic Index:", sem_display)

    console.print(Panel(grid, title="[bold blue]Eidos Architectural Knowledge Graph Index[/bold blue]", expand=False))

    if status.get("entity_counts_by_type"):
        table = Table(title="Entities by Type", show_header=True)
        table.add_column("Type", style="bold cyan")
        table.add_column("Count", justify="right", style="green")
        for etype, count in sorted(status["entity_counts_by_type"].items()):
            table.add_row(escape(str(etype)), str(count))
        console.print(table)

    if status.get("edge_counts_by_provenance"):
        prov_table = Table(title="Edges by Epistemic Provenance", show_header=True)
        prov_table.add_column("Provenance", style="bold cyan")
        prov_table.add_column("Count", justify="right", style="green")
        for prov, count in sorted(status["edge_counts_by_provenance"].items()):
            prov_table.add_row(escape(str(prov)), str(count))
        console.print(prov_table)

    if ast_info.get("symbols_by_kind"):
        ast_table = Table(title="AST Code Symbols & Traceability", show_header=True)
        ast_table.add_column("Syntax Kind", style="bold magenta")
        ast_table.add_column("Count", justify="right", style="green")
        for kind, count in sorted(ast_info["symbols_by_kind"].items()):
            ast_table.add_row(escape(str(kind)), str(count))
        console.print(ast_table)


@index_app.command("sync")
def index_sync_cmd(
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force complete rebuild of the index from scratch.",
    ),
    semantic: bool = typer.Option(
        True,
        "--semantic/--no-semantic",
        help="Enable or disable Harrier ONNX semantic embedding synchronization when provisioned.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output index synchronization telemetry as machine-readable JSON.",
    ),
):
    """Synchronize the architectural index with specifications on disk."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    repo_cfg = ws.config
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)

        def _sync_action(progress_cb: Callable[[dict[str, Any]], None] | None) -> None:
            stats = idx.sync(force=force)

            if not json_output:
                if stats.was_clean and not force:
                    console.print(
                        f"[bold green]✓ Index is up to date.[/bold green] Verified in [dim]{stats.duration_ms:.2f}ms[/dim]."
                    )
                else:
                    mode = "Rebuilt" if force else "Synchronized"
                    console.print(
                        f"[bold green]✓ {mode} index in {stats.duration_ms:.2f}ms.[/bold green] "
                        f"[dim](Indexed {stats.indexed_new} new, updated {stats.updated_modified} modified, pruned {stats.pruned_deleted} deleted)[/dim]"
                    )

            sem_payload: dict[str, object]
            if not eff_semantic:
                sem_payload = {"status": "skipped", "reason": "disabled_by_flag"}
            else:
                sem_payload = {"status": "skipped", "reason": "not_ready_or_up_to_date"}
                try:
                    sem_status = idx.get_semantic_status()
                    if (
                        (sem_status.get("runtime_available") and sem_status.get("model_ready"))
                        or sem_status.get("remote_embed_docs")
                    ) and int(sem_status.get("stale_or_missing_embeddings") or 0) > 0:
                        sem_res = idx.sync_semantic(force=False, progress_cb=progress_cb)
                        sem_payload = {"status": "synchronized", **sem_res}
                        if not json_output:
                            _print_semantic_sync_summary(sem_res)
                except Exception as exc:
                    sem_payload = {"status": "error", "error": str(exc)}
                    if not json_output:
                        console.print(f"[bold yellow]⚠ Semantic sync failed:[/bold yellow] {escape(str(exc))}")

            if json_output:
                sync_status = "clean" if (stats.was_clean and not force) else ("rebuilt" if force else "synchronized")
                echo_json(
                    {
                        "status": sync_status,
                        "was_clean": stats.was_clean,
                        "forced": force,
                        "duration_ms": round(stats.duration_ms, 2),
                        "indexed_new": stats.indexed_new,
                        "updated_modified": stats.updated_modified,
                        "pruned_deleted": stats.pruned_deleted,
                        "total_specs_scanned": stats.total_specs_scanned,
                        "duplicate_id_collisions": list(stats.duplicate_id_collisions),
                        "semantic_enabled": eff_semantic,
                        "semantic": sem_payload,
                    }
                )

        _run_with_semantic_progress("sync", json_output=json_output, fn=_sync_action)


@index_app.command("pull")
def index_pull_cmd(
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    url: str | None = typer.Option(
        None,
        "--url",
        help="Remote snapshot server base URL (overrides EIDOS_INDEX_REMOTE_URL and context.index.remote_url).",
    ),
    repo_id: int | None = typer.Option(
        None,
        "--repo-id",
        help="Numeric repository ID on the remote snapshot server (overrides EIDOS_INDEX_REMOTE_REPO_ID and context.index.repo_id).",
    ),
    branch: str | None = typer.Option(
        None,
        "--branch",
        help="Target Git branch for snapshot resolution (defaults to repository default branch).",
    ),
    sha: str | None = typer.Option(
        None,
        "--sha",
        help="Explicit Git commit SHA or 'latest' to pull (defaults to local merge-base with closest ancestor fallback).",
    ),
    encoding: str | None = typer.Option(
        None,
        "--encoding",
        help="Wire compression encoding ('zstd' or 'gzip'; falls back cleanly to 'gzip' when zstd is unavailable).",
    ),
    token_env: str | None = typer.Option(
        None,
        "--token-env",
        help="Environment variable holding the read-only Bearer token (defaults to context.index.token_env or EIDOS_INDEX_REMOTE_TOKEN).",
    ),
    no_sync: bool = typer.Option(
        False,
        "--no-sync",
        help="Skip post-pull incremental local index synchronization.",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force snapshot download even if local ETag matches remote (skips If-None-Match).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output remote snapshot pull telemetry as machine-readable JSON.",
    ),
):
    """Pull a verified prebuilt SQLite index snapshot from a remote Eidos snapshot server."""
    if repo_id is not None:
        _validate_positive_cli_int(repo_id, "--repo-id", json_output=json_output)
    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        result = pull_remote_index(
            repo_root=ws.repo_root,
            eidos_dir=ws.eidos_dir,
            repo_config=ws.config,
            url=url,
            repo_id=repo_id,
            branch=branch,
            sha=sha,
            encoding=encoding,
            token_env=token_env,
            force=force,
            no_sync=no_sync,
            open_index_fn=lambda: _open_cli_index(ws),
        )

    if json_output:
        echo_json(result.to_dict())
        return

    if result.encoding_fallback_reason:
        console.print(f"[bold yellow]⚠[/bold yellow] {escape(result.encoding_fallback_reason)}")

    short_sha = (result.commit_sha or result.selected_sha or "n/a")[:12]
    if result.status == "pulled":
        wire_kb = (result.wire_bytes or 0) / 1024.0
        raw_kb = (result.uncompressed_bytes or 0) / 1024.0
        via_redirect = " via presigned redirect" if result.redirected else ""
        console.print(
            f"[bold green]✓ Pulled remote index snapshot[/bold green] "
            f"[cyan]{escape(short_sha)}[/cyan] "
            f"[dim]({escape(result.encoding)}, {wire_kb:.1f} KB -> {raw_kb:.1f} KB{via_redirect}, "
            f"strategy={escape(result.selection_strategy)}, {result.duration_ms:.1f}ms)[/dim]"
        )
    elif result.status == "not_modified":
        console.print(
            f"[bold green]✓ Remote index snapshot is up to date (304 Not Modified).[/bold green] "
            f"[dim](commit={escape(short_sha)}, {result.duration_ms:.1f}ms)[/dim]"
        )
    else:
        reason = result.skipped_reason or "no compatible remote snapshot available"
        console.print(f"[bold yellow]⚠ Skipped remote snapshot pull:[/bold yellow] {escape(reason)}")

    if result.synced and result.sync_stats is not None:
        sync_s = result.sync_stats
        if sync_s.get("was_clean"):
            console.print(f"[dim]Local index verified clean in {sync_s['duration_ms']:.2f}ms.[/dim]")
        else:
            console.print(
                f"[dim]Incremental local sync applied in {sync_s['duration_ms']:.2f}ms "
                f"(+{sync_s['indexed_new']} new, ~{sync_s['updated_modified']} modified, -{sync_s['pruned_deleted']} pruned).[/dim]"
            )


index_app.add_typer(index_query_app)
index_app.add_typer(index_analytics_app)
