"""Architectural knowledge graph commands (`eidos index ...`)."""

import contextlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    _escape_glob_brackets,
    _glob_with_py312_recursive_star,
    _has_cli_glob_magic,
    _looks_like_path_hint,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    is_explicit_cli_path,
    normalize_cli_repo_paths,
    resolve_param_from_config,
    validate_git_diff_flags,
)
from eidos.cli._workspace import (
    CliWorkspace,
    ensure_single_subproject_hints,
    format_rel_eidos_paths,
    has_eidos_markers,
    resolve_cli_workspace,
    route_git_diff_workspaces,
)
from eidos.core.index.context.globs import split_brace_aware_csv
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.index.graph.storage import normalize_confidence_level, provenance_to_confidence
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _safe_is_file,
    _safe_rel_parts,
    discover_nested_subproject_roots,
    expand_brace_globs,
    is_excluded_by_config,
    normalize_rel_path,
)

_T = TypeVar("_T")
_DEFAULT_GET_ARCHITECTURAL_INDEX = get_architectural_index
_VALID_SEMANTIC_MODELS: tuple[str, ...] = ("quantized", "fp32", "fp16")
_PHP_FQCN_QUERY_RE = re.compile(
    r"^(?:\\?[A-Za-z_][A-Za-z0-9_]*(?:\\[A-Za-z_][A-Za-z0-9_]*)+(?:(?:::|->)\$?[A-Za-z_][A-Za-z0-9_]*)?|"
    r"\\[A-Za-z_][A-Za-z0-9_]*(?:::|->)\$?[A-Za-z_][A-Za-z0-9_]*)$"
)


def _is_php_fqcn_query(raw: str, repo_root: Path | None = None) -> bool:
    """Return True if ``raw`` is a PHP backslash-qualified class/member symbol rather than a filesystem path."""
    cleaned = raw.strip()
    if "\\" not in cleaned or "/" in cleaned:
        return False
    if (
        cleaned.startswith(("\\\\", ".\\", "..\\"))
        or (len(cleaned) >= 2 and cleaned[0].isalpha() and cleaned[1] == ":")
        or not _PHP_FQCN_QUERY_RE.match(cleaned)
    ):
        return False
    as_posix = cleaned.lstrip("\\").replace("\\", "/")
    if "::" not in as_posix and "->" not in as_posix:
        for base in (repo_root, Path.cwd()):
            if base is None:
                continue
            with contextlib.suppress(OSError):
                if (base / as_posix).exists():
                    return False
    return True


def _nested_subproject_hints(path: Path | None) -> list[str]:
    """Return formatted nested sub-project eidos/ paths when invoked from a monorepo root without --path."""
    if is_explicit_cli_path(path):
        return []
    nested = [sub / "eidos" for sub in discover_nested_subproject_roots(Path.cwd())]
    return format_rel_eidos_paths(nested) if nested else []


def _print_nested_subproject_tip(
    nested_hints: list[str],
    *,
    action_hint: str = "query them with '--path <subproject>/eidos'",
    leading_newline: bool = False,
) -> None:
    """Print a dim Rich tip when nested monorepo sub-projects exist alongside the queried root."""
    if not nested_hints:
        return
    prefix = "\n" if leading_newline else ""
    console.print(
        f"{prefix}[dim]Tip: Nested monorepo sub-projects also exist ({escape(', '.join(nested_hints))}) — {escape(action_hint)}.[/dim]"
    )


def _resolve_index_workspace(
    path: Path | None,
    *,
    hint_files: list[str] | None = None,
    json_output: bool = False,
) -> CliWorkspace:
    """Resolve the active workspace for index commands and fail closed when missing, symlinked, or misconfigured."""
    return resolve_cli_workspace(
        path,
        hint_files=hint_files,
        json_output=json_output,
        strict_config=True,
        require_exists=True,
    )


def _open_cli_index(ws: CliWorkspace) -> Any:
    """Open ``ArchitecturalIndex`` scoped explicitly to ``(ws.repo_root, ws.eidos_dir)``."""
    resolved_eidos = ws.eidos_dir.resolve()
    resolved_root = ws.repo_root.resolve()
    if get_architectural_index is _DEFAULT_GET_ARCHITECTURAL_INDEX:
        return get_architectural_index(repo_root=resolved_root, eidos_dir=resolved_eidos)
    try:
        return get_architectural_index(repo_root=resolved_root, eidos_dir=resolved_eidos)
    except TypeError:
        return get_architectural_index(eidos_dir=resolved_eidos)


def _run_with_semantic_progress(
    mode: str,
    *,
    json_output: bool,
    fn: Callable[[Callable[[dict[str, Any]], None] | None], _T],
) -> _T:
    """Execute ``fn(progress_cb)`` inside ``_semantic_cli_progress`` when human Rich output is enabled."""
    from eidos.core.index.semantic import _semantic_cli_progress

    with _semantic_cli_progress(console=console, mode=mode, enabled=not json_output) as prog:
        return fn(prog.callback)


def _print_semantic_sync_summary(sem_res: dict[str, Any]) -> None:
    """Render the shared Rich summary line for semantic embedding synchronization."""
    console.print(
        f"[bold green]✓ Synchronized semantic embeddings in {sem_res['duration_ms']:.2f}ms.[/bold green] "
        f"[dim](Encoded {sem_res['encoded_entities']}, reused {sem_res['reused_entities']} cached, pruned {sem_res['pruned_orphans']})[/dim]"
    )


def _expand_affected_test_file_targets(
    split_files: list[str],
    repo_root: Path,
    ws_exclude: tuple[str, ...],
) -> list[str]:
    """Normalize and expand ``affected-tests --file`` paths and ``{a,b}`` brace globs relative to ``repo_root``."""
    norm_inputs = normalize_cli_repo_paths(split_files, repo_root, allow_cwd_glob_fallback=True)
    changed: list[str] = []
    resolved_root = repo_root.resolve()
    for item in norm_inputs:
        norm_f = normalize_rel_path(item)
        if not norm_f or norm_f == ".":
            continue
        if not _has_cli_glob_magic(norm_f) or (resolved_root / norm_f).is_file():
            if not (ws_exclude and is_excluded_by_config(norm_f, ws_exclude)) and norm_f not in changed:
                changed.append(norm_f)
            continue
        variants = expand_brace_globs(norm_f)
        matched_for_item: list[str] = []
        excluded_existing = False
        for variant in variants:
            if not any(ch in variant for ch in ("*", "?")) and _safe_is_file(resolved_root / variant):
                nv = normalize_rel_path(variant)
                if any(part in STANDARD_EXCLUDED_DIRS for part in nv.split("/")) or (
                    ws_exclude and is_excluded_by_config(nv, ws_exclude)
                ):
                    excluded_existing = True
                    continue
                if nv and nv not in matched_for_item:
                    matched_for_item.append(nv)
                continue
            candidates = _glob_with_py312_recursive_star(resolved_root, variant)
            if (
                not any(_safe_is_file(c) for c in candidates)
                and "[" in variant
                and any(ch in variant for ch in ("*", "?"))
            ):
                escaped_variant = _escape_glob_brackets(variant)
                if escaped_variant != variant:
                    candidates = _glob_with_py312_recursive_star(resolved_root, escaped_variant)
            for cand in candidates:
                if not _safe_is_file(cand):
                    continue
                rel_parts = _safe_rel_parts(cand, resolved_root)
                if rel_parts is None:
                    continue
                if any(part in STANDARD_EXCLUDED_DIRS for part in rel_parts):
                    excluded_existing = True
                    continue
                rel_posix = "/".join(rel_parts)
                if ws_exclude and is_excluded_by_config(rel_posix, ws_exclude):
                    excluded_existing = True
                    continue
                if rel_posix not in matched_for_item:
                    matched_for_item.append(rel_posix)
        if matched_for_item:
            for rel_posix in sorted(matched_for_item):
                if rel_posix not in changed:
                    changed.append(rel_posix)
        elif not excluded_existing:
            for variant in variants:
                nv = normalize_rel_path(variant)
                if (
                    nv
                    and not any(part in STANDARD_EXCLUDED_DIRS for part in nv.split("/"))
                    and not (ws_exclude and is_excluded_by_config(nv, ws_exclude))
                    and nv not in changed
                ):
                    changed.append(nv)
    return changed


index_app = typer.Typer(
    name="index",
    help="Manage and query the embedded SQLite architectural knowledge graph (eidos/.cache/index.db).",
    add_completion=False,
)


@index_app.command("status")
def index_status_cmd(
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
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
        if sem_state == "ready":
            var_part = f" · {escape(str(variant))}" if variant else ""
            sem_display = f"[bold green]READY[/bold green] [dim]({fresh}/{total_emb} fresh{var_part})[/dim]"
        elif sem_state == "syncing":
            sem_display = (
                f"[bold cyan]SYNCING (Semantic sync active)[/bold cyan] "
                f"[dim]({fresh}/{total_emb} fresh, {stale} pending)[/dim]"
            )
        elif sem_state == "stale":
            hint = (
                "refreshes inline on next semantic query"
                if max_inline > 0 and stale <= max_inline
                else "run 'eidos index semantic sync'"
            )
            sem_display = (
                f"[bold yellow]STALE[/bold yellow] [dim]({fresh}/{total_emb} fresh, {stale} stale — {hint})[/dim]"
            )
        elif sem_state == "incomplete":
            sem_display = (
                f"[bold red]INCOMPLETE (BM25 fallback)[/bold red] "
                f"[dim]({fresh}/{total_emb} fresh, {stale} stale/missing — run 'eidos index semantic sync')[/dim]"
            )
        elif sem_state == "not_synced":
            sem_display = (
                f"[yellow]NOT SYNCED (Model ready)[/yellow] "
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
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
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
                        sem_status.get("runtime_available")
                        and sem_status.get("model_ready")
                        and int(sem_status.get("stale_or_missing_embeddings") or 0) > 0
                    ):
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


@index_app.command("search")
def index_search_cmd(
    query: str = typer.Argument(
        ...,
        help="Search query keywords or phrase.",
    ),
    limit: int = typer.Option(
        10,
        "--limit",
        "-l",
        min=1,
        help="Maximum number of matches to display.",
    ),
    semantic: bool = typer.Option(
        True,
        "--semantic/--no-semantic",
        help="Enable or disable opt-in Hybrid RRF semantic fusion when spec_embeddings are available.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output search results as machine-readable JSON.",
    ),
):
    """Execute BM25 ranked full-text search (FTS5) with optional Harrier Hybrid RRF across specifications, capabilities, and invariants."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    repo_cfg = ws.config
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        results = idx.query_fts(query, limit=limit, use_semantic=eff_semantic)
    nested_hints = _nested_subproject_hints(path)

    if json_output:
        payload: dict[str, object] = {"query": query, "count": len(results), "results": results}
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
        return

    if not results:
        console.print(f"[yellow]No architectural specifications matched query: '{escape(query)}'[/yellow]")
        _print_nested_subproject_tip(nested_hints)
        return

    table = Table(
        title=f"Architectural Search Results for '{escape(query)}' ({len(results)} matches)", show_header=True
    )
    table.add_column("Rank", justify="right", style="dim")
    table.add_column("Entity ID", style="bold cyan", no_wrap=True)
    table.add_column("Type", style="yellow")
    table.add_column("Title", style="white")
    table.add_column("Domain", style="dim")
    table.add_column("Provenance", style="dim")

    for r in results:
        prov = str(r.get("provenance") or "fts_bm25")
        conf = str(r.get("confidence") or provenance_to_confidence(prov))
        prov_label = f"{prov} ({conf})"
        table.add_row(
            f"{r['rank']:.2f}",
            escape(str(r["id"])),
            escape(str(r["type"])),
            escape(str(r["title"])),
            escape(str(r.get("domain", "") or "—")),
            escape(prov_label),
        )

    console.print(table)


@index_app.command("blast-radius")
def index_blast_radius_cmd(
    symbol_or_path: str = typer.Argument(
        ...,
        metavar="SYMBOL_OR_PATH",
        help="Target architectural entity ID, AST symbol, or file path (e.g. 'CNT-CORE', 'detect_drift', 'src/vcs/drift.py').",
    ),
    depth: int = typer.Option(
        2,
        "--depth",
        "-d",
        help="Maximum graph walk hop distance (defaults to 2).",
    ),
    min_confidence: str = typer.Option(
        "inferred",
        "--min-confidence",
        help="Minimum epistemic edge confidence threshold: 'inferred', 'derived', or 'observed'.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output results as machine-readable JSON.",
    ),
):
    """Display recursive CTE graph walk / blast radius for an architectural entity, symbol, or file path."""
    if depth < 1:
        fail_cli(f"Invalid --depth '{depth}'. Expected an integer >= 1.", json_output=json_output)
    try:
        norm_confidence = normalize_confidence_level(min_confidence)
    except ValueError as exc:
        fail_cli(str(exc), json_output=json_output)

    is_php_fqcn = _is_php_fqcn_query(symbol_or_path)
    is_path_target = (not is_php_fqcn) and _looks_like_path_hint(symbol_or_path)
    path_hints = [symbol_or_path] if (is_path_target and not is_explicit_cli_path(path)) else None
    ws = _resolve_index_workspace(path, hint_files=path_hints, json_output=json_output)
    effective_target = symbol_or_path
    if is_path_target or is_php_fqcn:
        repo_root = ws.repo_root.resolve()
        if not _is_php_fqcn_query(symbol_or_path, repo_root=repo_root):
            norm_targets = normalize_cli_repo_paths([symbol_or_path], repo_root, allow_cwd_glob_fallback=True)
            if norm_targets:
                effective_target = norm_targets[0]
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        resolved_ids = idx.resolve_blast_radius_targets(effective_target)
        neighbors = (
            idx.get_k_hop_neighborhood(effective_target, max_depth=depth, min_confidence=norm_confidence)
            if resolved_ids
            else []
        )
    primary_entity_id = resolved_ids[0] if resolved_ids else symbol_or_path

    if json_output:
        echo_json(
            {
                "entity_id": primary_entity_id,
                "query": symbol_or_path,
                "resolved_entities": resolved_ids,
                "depth": depth,
                "min_confidence": norm_confidence,
                "count": len(neighbors),
                "neighbors": neighbors,
            }
        )
        return

    if not neighbors:
        console.print(f"[yellow]Entity '{escape(symbol_or_path)}' not found in architectural graph.[/yellow]")
        return

    resolved_str = ", ".join(resolved_ids)
    title_target = (
        f"'{escape(symbol_or_path)}' -> {escape(resolved_str)}"
        if resolved_ids and symbol_or_path.upper() != resolved_str.upper()
        else f"'{escape(primary_entity_id)}'"
    )
    table = Table(
        title=f"Blast Radius for {title_target} (Depth: {depth}, Min Confidence: {escape(norm_confidence)})",
        show_header=True,
    )
    table.add_column("Hop", justify="center", style="bold magenta")
    table.add_column("Entity ID", style="bold cyan", no_wrap=True)
    table.add_column("Type", style="yellow")
    table.add_column("Title", style="white")
    table.add_column("Provenance", style="dim")

    for n in neighbors:
        prov_label = f"{n.get('provenance', 'declared_spec')} ({n.get('confidence', 'observed')})"
        ev = n.get("evidence", "")
        if ev:
            prov_label = f"{prov_label} [{ev}]"
        table.add_row(
            str(n["depth"]),
            escape(str(n["id"])),
            escape(str(n["type"])),
            escape(str(n["title"])),
            escape(prov_label),
        )

    console.print(table)


@index_app.command("repo-map")
def index_repo_map_cmd(
    max_tokens: int = typer.Option(
        1500,
        "--max-tokens",
        "-t",
        help="Maximum context tokens allocated for structural repo map outline.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output structural repo map as machine-readable JSON instead of Markdown.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
):
    """Generate a token-budgeted structural repo map outline for AI coding agents."""
    if max_tokens < 1:
        fail_cli(f"Invalid --max-tokens '{max_tokens}'. Expected an integer >= 1.", json_output=json_output)
    ws = _resolve_index_workspace(path, json_output=json_output)
    repo_cfg = ws.config
    eff_max_tokens = int(resolve_param_from_config("max_tokens", max_tokens, repo_cfg.context.repo_map_max_tokens))
    if eff_max_tokens < 1:
        fail_cli(f"Invalid --max-tokens '{eff_max_tokens}'. Expected an integer >= 1.", json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        repo_map = idx.get_repo_map(max_tokens=eff_max_tokens)
    nested_hints = _nested_subproject_hints(path)

    if json_output:
        payload: dict[str, object] = {
            "repo_map": repo_map,
            "max_tokens": eff_max_tokens,
            "estimated_tokens": len(repo_map) // 4,
        }
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
    else:
        typer.echo(repo_map)
        _print_nested_subproject_tip(
            nested_hints,
            action_hint="run 'eidos index repo-map --path <subproject>/eidos' to inspect each",
            leading_newline=True,
        )


@index_app.command("find-symbol")
def index_find_symbol_cmd(
    query: str = typer.Argument(
        ...,
        help="Exact or partial symbol name (class, method, function, or route).",
    ),
    limit: int = typer.Option(
        20,
        "--limit",
        "-l",
        min=1,
        help="Maximum number of symbol results to return.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output results as machine-readable JSON.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
):
    """Locate symbol matches and their associated living component specifications."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        matches = idx.find_symbol(query=query, limit=limit)
    nested_hints = _nested_subproject_hints(path)

    if json_output:
        payload: dict[str, object] = {"query": query, "count": len(matches), "matches": matches}
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
        return

    if not matches:
        console.print(f"[yellow]No symbols found matching '{escape(query)}'.[/yellow]")
        _print_nested_subproject_tip(nested_hints)
        return

    table = Table(title=f"Code Symbols matching '{escape(query)}' ({len(matches)} matches)", show_header=True)
    table.add_column("Symbol", style="bold cyan")
    table.add_column("Kind", style="yellow")
    table.add_column("Owning Entity", style="bold white", no_wrap=True)
    table.add_column("Location", style="green")
    table.add_column("Provenance", style="dim")

    for m in matches:
        loc = m.get("location")
        location = f"{loc['file']}:{loc['line_start']}" if loc else "—"
        prov = str(m.get("provenance") or "ast_symbol")
        conf = str(m.get("confidence") or provenance_to_confidence(prov))
        prov_label = f"{prov} ({conf})"
        table.add_row(
            escape(str(m["symbol"])),
            escape(str(m["kind"])),
            escape(str(m["entity_id"])),
            escape(location),
            escape(prov_label),
        )

    console.print(table)


@index_app.command("find-references")
def index_find_references_cmd(
    symbol: str = typer.Argument(
        ...,
        metavar="SYMBOL",
        help="Symbol name (e.g. 'verify_hmac_signature' or 'Class.method') to find AST call/reference sites for.",
    ),
    limit: int = typer.Option(
        50,
        "--limit",
        "-l",
        min=1,
        help="Maximum number of reference sites to return.",
    ),
    include_tests: bool = typer.Option(
        True,
        "--include-tests/--no-include-tests",
        help="Include or exclude test-file reference sites.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output reference sites as machine-readable JSON.",
    ),
):
    """Locate AST call, instantiation, and inheritance reference sites for a symbol across governed files."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        refs = idx.find_references(symbol=symbol, limit=limit, include_tests=include_tests)
    nested_hints = _nested_subproject_hints(path)

    if json_output:
        payload: dict[str, object] = {
            "symbol": symbol,
            "count": len(refs),
            "include_tests": include_tests,
            "references": refs,
        }
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
        return

    if not refs:
        console.print(f"[yellow]No AST references found for '{escape(symbol)}'.[/yellow]")
        _print_nested_subproject_tip(nested_hints)
        return

    table = Table(title=f"AST References to '{escape(symbol)}' ({len(refs)} sites)", show_header=True)
    table.add_column("Location", style="green")
    table.add_column("Caller", style="bold cyan")
    table.add_column("Kind", style="yellow")
    table.add_column("Owning Entity", style="bold white", no_wrap=True)
    table.add_column("Scope", style="dim")

    for r in refs:
        scope = "test" if r["is_test"] else "source"
        table.add_row(
            f"{escape(str(r['file']))}:{r['line_num']}",
            escape(str(r["caller_symbol"] or "<module>")),
            escape(str(r["ref_kind"])),
            escape(str(r["entity_id"])),
            scope,
        )

    console.print(table)


@index_app.command("semantic")
def index_semantic_cmd(
    action: str = typer.Argument(
        "status",
        metavar="ACTION",
        help="Semantic index action: 'status', 'setup', or 'sync'.",
    ),
    model: str = typer.Option(
        "quantized",
        "--model",
        "-m",
        help="Harrier ONNX model variant to provision ('quantized', 'fp32', or 'fp16').",
    ),
    model_dir: Path | None = typer.Option(
        None,
        "--model-dir",
        help="Override directory for Harrier ONNX model artifacts (overrides EIDOS_SEMANTIC_MODEL_DIR and repo cache).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force re-download or full re-embedding of all specifications.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output semantic index telemetry as machine-readable JSON.",
    ),
):
    """Manage and inspect the optional Harrier-OSS-v1-0.6B ONNX semantic embedding index (status, setup, sync)."""
    act = (action or "status").strip().lower()
    if act not in ("status", "setup", "sync"):
        fail_cli(f"Unknown semantic action '{action}'. Expected one of: status, setup, sync.", json_output=json_output)
    model_norm = model.strip().lower()
    if model_norm not in _VALID_SEMANTIC_MODELS:
        fail_cli(
            f"Invalid --model '{model}'. Expected one of: {', '.join(_VALID_SEMANTIC_MODELS)}.",
            json_output=json_output,
        )
    ws = _resolve_index_workspace(path, json_output=json_output)
    repo_cfg = ws.config
    eff_model = str(resolve_param_from_config("model", model_norm, repo_cfg.context.semantic.variant)).strip().lower()
    if eff_model not in _VALID_SEMANTIC_MODELS:
        fail_cli(
            f"Invalid --model '{eff_model}'. Expected one of: {', '.join(_VALID_SEMANTIC_MODELS)}.",
            json_output=json_output,
        )
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)

    if act == "status":
        with cli_error_boundary(json_output=json_output):
            status = (
                idx.get_semantic_status(model_dir=model_dir) if model_dir is not None else idx.get_semantic_status()
            )
        if json_output:
            echo_json(status)
            return
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column(style="white")
        grid.add_row("Model ID:", f"[bold white]{escape(str(status['model_id']))}[/bold white]")
        grid.add_row("Model Directory:", f"[dim]{escape(str(status['model_dir']))}[/dim]")
        grid.add_row(
            "Runtime Ready:",
            "[bold green]YES[/bold green]"
            if status["runtime_available"]
            else "[bold yellow]NO (Install eidos-ai\\[semantic])[/bold yellow]",
        )
        grid.add_row(
            "Model Provisioned:",
            f"[bold green]YES ({escape(str(status['active_variant']))})[/bold green]"
            if status["model_ready"]
            else "[bold yellow]NO (Run eidos index semantic setup)[/bold yellow]",
        )
        if status.get("remote_embed_url"):
            grid.add_row(
                "Remote Embed URL:",
                f"[cyan]{escape(str(status['remote_embed_url']))}[/cyan] "
                f"[dim](docs={'enabled' if status.get('remote_embed_docs') else 'query-only'})[/dim]",
            )
        grid.add_row(
            "Cached Embeddings:",
            f"[bold white]{status['embedded_entities']}[/bold white] / {status['total_sliceable_entities']} "
            f"[dim]({status['fresh_embeddings']} fresh, {status['stale_or_missing_embeddings']} pending)[/dim]",
        )
        grid.add_row(
            "Inline Refresh Cap:",
            f"[bold white]{status['max_inline_refresh']}[/bold white] [dim](context.semantic.max_inline_refresh)[/dim]",
        )
        console.print(
            Panel(grid, title="[bold blue]Eidos Semantic Embedding Index (Harrier ONNX)[/bold blue]", expand=False)
        )
        return

    if act == "setup":
        try:
            res = _run_with_semantic_progress(
                "setup",
                json_output=json_output,
                fn=lambda progress_cb: (
                    idx.setup_semantic(variant=eff_model, force=force, model_dir=model_dir, progress_cb=progress_cb)
                    if model_dir is not None
                    else idx.setup_semantic(variant=eff_model, force=force, progress_cb=progress_cb)
                ),
            )
        except Exception as exc:
            fail_cli(str(exc), json_output=json_output)
        if json_output:
            echo_json(res)
        else:
            console.print(
                f"[bold green]✓ Provisioned Harrier ONNX ({escape(str(res['variant']))}) in {escape(str(res['model_dir']))}.[/bold green] "
                f"[dim](Downloaded {len(res['downloaded'])}, skipped {len(res['skipped'])})[/dim]"
            )
        return

    if act == "sync":
        try:
            res = _run_with_semantic_progress(
                "sync",
                json_output=json_output,
                fn=lambda progress_cb: (
                    idx.sync_semantic(force=force, model_dir=model_dir, progress_cb=progress_cb)
                    if model_dir is not None
                    else idx.sync_semantic(force=force, progress_cb=progress_cb)
                ),
            )
        except Exception as exc:
            fail_cli(str(exc), json_output=json_output)
        if json_output:
            echo_json(res)
        else:
            _print_semantic_sync_summary(res)
        return


@index_app.command("pull")
def index_pull_cmd(
    sha: str = typer.Option(
        "latest",
        "--sha",
        help="Commit SHA to fetch or 'latest' for the repository default branch snapshot.",
    ),
    remote_url: str | None = typer.Option(
        None,
        "--remote-url",
        help="Override remote index snapshot server base URL (defaults to context.index.remote_url / EIDOS_FACTORY_URL).",
    ),
    repo_id: int | None = typer.Option(
        None,
        "--repo-id",
        help="Override remote repository integer ID (defaults to context.index.repo_id or GET /v1/repos origin match).",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Overwrite local eidos/.cache/index.db even if its SHA-256 matches the remote snapshot.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output pull telemetry as machine-readable JSON.",
    ),
):
    """Pull a pre-built, SHA-256-verified remote Eidos index snapshot into eidos/.cache/index.db."""
    from eidos.core.index.remote import RemoteIndexError, pull_remote_index_snapshot

    if repo_id is not None and repo_id < 1:
        fail_cli(f"Invalid --repo-id '{repo_id}'. Expected an integer >= 1.", json_output=json_output)

    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        try:
            result = pull_remote_index_snapshot(
                ws.eidos_dir,
                repo_root=ws.repo_root,
                remote_url=remote_url,
                repo_id=repo_id,
                sha=sha,
                force=force,
            )
        except RemoteIndexError as exc:
            fail_cli(str(exc), json_output=json_output)

    if json_output:
        echo_json(result)
        return

    if result.get("up_to_date"):
        console.print(
            f"[bold green]✓ Local index is already up to date[/bold green] "
            f"[dim](commit {escape(str(result['commit_sha']))}, sha256 {escape(str(result['sha256'])[:12])}…)[/dim]"
        )
    else:
        console.print(
            f"[bold green]✓ Pulled remote index snapshot[/bold green] "
            f"[dim](repo {result['repo_id']}, commit {escape(str(result['commit_sha']))}, "
            f"{result['wire_bytes'] / 1024:.1f} KB {escape(str(result['encoding']))} -> "
            f"{result['uncompressed_bytes'] / 1024:.1f} KB SQLite, schema {escape(str(result['schema_version']))})[/dim]"
        )


@index_app.command("embed-worker")
def index_embed_worker_cmd(
    model_dir: Path | None = typer.Option(
        None,
        "--model-dir",
        help="Directory containing Harrier ONNX artifacts (overrides EIDOS_SEMANTIC_MODEL_DIR and repo cache).",
    ),
    model: str | None = typer.Option(
        None,
        "--model",
        "-m",
        help="Preferred Harrier ONNX variant ('quantized', 'fp32', or 'fp16').",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Optional eidos directory used only when --model-dir and EIDOS_SEMANTIC_MODEL_DIR are unset.",
    ),
):
    """Run a persistent stdio JSON-lines Harrier ONNX embedding worker for centralized index servers."""
    import io as _io
    import sys as _sys

    import orjson as _orjson

    from eidos.core.index.semantic.worker import run_embed_worker_stdio

    resolved_eidos: Path | None = None
    if path is not None:
        buf = _io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ws = _resolve_index_workspace(path, json_output=True)
            resolved_eidos = ws.eidos_dir
        except typer.Exit as exc:
            err_msg = "Failed to resolve eidos workspace."
            raw = buf.getvalue().strip()
            if raw:
                try:
                    parsed = _orjson.loads(raw)
                    if isinstance(parsed, dict) and parsed.get("error"):
                        err_msg = str(parsed["error"])
                except _orjson.JSONDecodeError:
                    err_msg = raw.splitlines()[0]
            _sys.stdout.write(_orjson.dumps({"ready": False, "error": err_msg}).decode("utf-8") + "\n")
            _sys.stdout.flush()
            raise typer.Exit(code=exc.exit_code or 1) from None

    exit_code = run_embed_worker_stdio(
        model_dir=model_dir,
        variant=model,
        eidos_dir=resolved_eidos,
    )
    if exit_code != 0:
        raise typer.Exit(code=exit_code)


@index_app.command("health")
def index_health_cmd(
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output architecture governance health scorecard as machine-readable JSON.",
    ),
):
    """Display an architecture governance health scorecard across source ownership, Public Surface, contracts, invariants, warnings, and ratchet debt."""
    ws = _resolve_index_workspace(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        health = idx.get_governance_health()

    if json_output:
        echo_json(health)
        return

    src = health["source_ownership"]
    surf = health["public_surface"]
    ctrs = health["contracts"]
    caps = health["capabilities"]
    val = health["validation"]
    ratchet = health["ratchet_debt"]

    table = Table(title="Eidos Architecture Governance Health Scorecard", show_header=True, header_style="bold magenta")
    table.add_column("Governance Dimension", style="bold cyan")
    table.add_column("Score / Count", justify="right", style="bold white")
    table.add_column("Details", style="dim")

    table.add_row(
        "Source File Ownership",
        f"{src['coverage_pct']:.1f}%",
        f"{src['owned_code_files']}/{src['total_code_files']} code files owned ({len(src['unowned_files'])} unowned)",
    )
    comp_total = int(surf.get("total_components") or 0)
    comp_doc = int(surf.get("documented_components") or 0)
    cnt_total = int(surf.get("total_containers") or 0)
    cnt_doc = int(surf.get("documented_containers") or 0)
    surface_details = (
        f"{comp_doc}/{comp_total} active components with == Public Surface ({cnt_doc}/{cnt_total} containers)"
        if comp_total > 0
        else f"{surf['documented_entities']}/{surf['total_entities']} active containers/components with == Public Surface"
    )
    table.add_row(
        "Public Surface Coverage",
        f"{surf['coverage_pct']:.1f}%",
        surface_details,
    )
    table.add_row(
        "Contract Verification",
        f"{ctrs['coverage_pct']:.1f}%",
        f"{ctrs['verified_with_spec_file']}/{ctrs['total_active']} active contracts with specification_file",
    )
    table.add_row(
        "Capability Invariant Coverage",
        f"{caps['coverage_pct']:.1f}%",
        f"{caps['with_bound_invariants']}/{caps['total_active']} active capabilities ({caps['bound_invariants']}/{caps['total_invariants']} bound invariants)",
    )
    val_badge = "[bold green]CLEAN[/bold green]" if val["is_clean"] else "[bold red]ERRORS[/bold red]"
    table.add_row(
        "Validation Health",
        val_badge,
        f"{val['error_count']} error(s), {val['warning_count']} advisory warning(s)",
    )
    table.add_row(
        "Import Ratchet Debt",
        f"{ratchet['total_max_imports']}",
        f"{ratchet['entry_count']} ratchet_baseline entry(ies)",
    )
    hotspots = health.get("hotspots") or []
    shadow_violations = health.get("shadow_boundary_violations") or []
    high_hotspots = sum(1 for h in hotspots if h.get("risk_level") == "high")
    table.add_row(
        "Governance Hotspots (Advisory)",
        f"{len(hotspots)}",
        f"{high_hotspots} high-risk component(s) ranked by churn, fan-in, invariant gap, and debt",
    )
    table.add_row(
        "Shadow Boundaries (Advisory)",
        f"{len(shadow_violations)}",
        "Mutually isolated code containers with strong historical co-change coupling",
    )
    console.print(table)

    if hotspots:
        hs_table = Table(
            title="Top Architectural Hotspots (Advisory)",
            show_header=True,
            header_style="bold yellow",
        )
        hs_table.add_column("Component", style="bold cyan", no_wrap=True)
        hs_table.add_column("Title", style="white")
        hs_table.add_column("Risk", justify="right", style="bold")
        hs_table.add_column("Churn", justify="right", style="dim")
        hs_table.add_column("Fan-In", justify="right", style="dim")
        hs_table.add_column("Invariants", justify="right", style="dim")
        hs_table.add_column("Debt", justify="right", style="dim")
        for h in hotspots[:10]:
            lvl = str(h.get("risk_level") or "low").lower()
            color = "red" if lvl == "high" else ("yellow" if lvl == "medium" else "green")
            hs_table.add_row(
                escape(str(h.get("entity_id") or "")),
                escape(str(h.get("title") or "")),
                f"[{color}]{float(h.get('risk_score') or 0.0):.1f} ({escape(lvl)})[/{color}]",
                f"{int(h.get('commit_count') or 0)}",
                f"{int(h.get('incoming_fan_in') or 0)} ({int(h.get('incoming_ref_count') or 0)} refs)",
                f"{int(h.get('invariant_count') or 0)}",
                f"{int(h.get('ratchet_debt_count') or 0)}",
            )
        console.print(hs_table)

    if shadow_violations:
        sb_table = Table(
            title="Shadow Boundary Violations (Advisory)",
            show_header=True,
            header_style="bold magenta",
        )
        sb_table.add_column("Container Pair", style="bold cyan")
        sb_table.add_column("Support", justify="right", style="white")
        sb_table.add_column("Confidence", justify="right", style="yellow")
        sb_table.add_column("Lift", justify="right", style="dim")
        sb_table.add_column("Mutually Forbidden Rules", style="dim")
        for sv in shadow_violations:
            pair_label = f"{sv.get('container_a')} <-> {sv.get('container_b')}"
            rules_label = f"{sv.get('rule_a_to_b')} | {sv.get('rule_b_to_a')}"
            sb_table.add_row(
                escape(pair_label),
                str(int(sv.get("support") or 0)),
                f"{float(sv.get('confidence') or 0.0):.2f}",
                f"{float(sv.get('lift') or 0.0):.1f}x",
                escape(rules_label),
            )
        console.print(sb_table)

    if src["unowned_files"]:
        preview = ", ".join(src["unowned_files"][:10])
        suffix = f" (+{len(src['unowned_files']) - 10} more)" if len(src["unowned_files"]) > 10 else ""
        console.print(f"\n[bold yellow]Unowned Code Files:[/bold yellow] {escape(preview)}{suffix}")


@index_app.command("eval")
def index_eval_cmd(
    commits: int = typer.Option(
        100,
        "--commits",
        min=1,
        help="Maximum number of recent non-merge Git commits to replay.",
    ),
    max_files: int = typer.Option(
        15,
        "--max-files",
        min=1,
        help="Skip bulk commits touching more than this many files.",
    ),
    top_k: int = typer.Option(
        5,
        "--top-k",
        min=1,
        help="Rank cutoff K for search Recall@K and MRR evaluation.",
    ),
    tier: str = typer.Option(
        "guardrails",
        "--tier",
        help="Context slicing tier to evaluate: anchor, guardrails, or deep.",
    ),
    semantic: bool = typer.Option(
        True,
        "--semantic/--no-semantic",
        help="Enable or disable Harrier ONNX Hybrid RRF during retrieval evaluation when provisioned.",
    ),
    compare_semantic: bool = typer.Option(
        False,
        "--compare-semantic",
        help="Run both lexical BM25 and Harrier Hybrid RRF passes side-by-side when embeddings are ready.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output retrieval evaluation metrics as machine-readable JSON.",
    ),
):
    """Evaluate retrieval localization quality (Recall@K, MRR, Hit@Budget, blind spots) by replaying local Git commit history."""
    tier_norm = tier.strip().lower()
    if tier_norm not in ("anchor", "guardrails", "deep"):
        fail_cli(
            f"Invalid --tier '{tier}'. Expected one of: anchor, guardrails, deep.",
            json_output=json_output,
        )

    ws = _resolve_index_workspace(path, json_output=json_output)
    repo_cfg = ws.config
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    with cli_error_boundary(json_output=json_output):
        idx = _open_cli_index(ws)
        result = idx.evaluate_retrieval(
            window_commits=commits,
            max_files_per_commit=max_files,
            top_k=top_k,
            tier=tier_norm,
            use_semantic=eff_semantic,
            compare_semantic=compare_semantic,
        )

    if json_output:
        echo_json(result)
        return

    status = str(result.get("status") or "")
    if status != "ok":
        console.print(
            f"[bold yellow]Retrieval eval skipped ({escape(status)}):[/bold yellow] "
            f"scanned {result.get('commits_scanned', 0)} commit(s)."
        )
        return

    table = Table(
        title=f"Eidos Git-History Retrieval Evaluation ({result['mode']}, tier={result['tier']})",
        show_header=True,
        header_style="bold magenta",
    )
    table.add_column("Metric", style="bold cyan")
    table.add_column("Value", justify="right", style="bold white")
    table.add_row("Commits Evaluated", f"{result['commits_evaluated']} / {result['commits_scanned']} scanned")
    table.add_row(f"Search Recall@{result['top_k']}", f"{result['search_recall_at_k'] * 100:.1f}%")
    table.add_row(f"Search MRR@{result['top_k']}", f"{result['search_mrr']:.3f}")
    table.add_row("Context Hit@Budget", f"{result['context_hit_rate'] * 100:.1f}%")
    table.add_row("Context Component Recall", f"{result['context_component_recall'] * 100:.1f}%")
    table.add_row("Context File Recall", f"{result['context_file_recall'] * 100:.1f}%")
    table.add_row("Mean Context Tokens", f"{result['mean_context_tokens']:.1f}")
    table.add_row("Elapsed", f"{result['duration_ms']:.1f} ms")
    console.print(table)

    sem_cmp = result.get("semantic_comparison")
    if isinstance(sem_cmp, dict):
        if sem_cmp.get("status") == "ok":
            cmp_tbl = Table(title="Lexical BM25 vs. Hybrid RRF Comparison", show_header=True)
            cmp_tbl.add_column("Metric", style="bold cyan")
            cmp_tbl.add_column("Lexical", justify="right")
            cmp_tbl.add_column("Hybrid RRF", justify="right")
            cmp_tbl.add_column("Delta", justify="right")
            for key, label in (
                ("search_recall_at_k", f"Search Recall@{result['top_k']}"),
                ("search_mrr", f"Search MRR@{result['top_k']}"),
                ("context_hit_rate", "Context Hit@Budget"),
                ("context_component_recall", "Context Component Recall"),
            ):
                lv = float(sem_cmp["lexical"][key])
                hv = float(sem_cmp["hybrid_rrf"][key])
                dv = float(sem_cmp["delta"][key])
                delta_style = "bold green" if dv > 0 else ("bold red" if dv < 0 else "dim")
                cmp_tbl.add_row(label, f"{lv:.3f}", f"{hv:.3f}", f"[{delta_style}]{dv:+.3f}[/{delta_style}]")
            console.print(cmp_tbl)
        else:
            console.print(
                f"[dim]Semantic comparison unavailable: {escape(str(sem_cmp.get('reason') or sem_cmp.get('status')))}[/dim]"
            )

    blind_spots = result.get("blind_spot_components") or []
    if blind_spots:
        bs_tbl = Table(title="Blind-Spot Components (Lowest Context Recall)", show_header=True)
        bs_tbl.add_column("Component", style="bold yellow")
        bs_tbl.add_column("Commits", justify="right")
        bs_tbl.add_column("Recall", justify="right")
        bs_tbl.add_column("Sample Missed Subject", style="dim")
        for bs in blind_spots[:8]:
            sample = (bs.get("sample_missed_subjects") or [""])[0]
            bs_tbl.add_row(
                f"{escape(str(bs['component_id']))} ({escape(str(bs['title']))})",
                str(bs["commits"]),
                f"{float(bs['context_recall']) * 100:.1f}%",
                escape(str(sample)[:72]),
            )
        console.print(bs_tbl)

    console.print(f"[dim]Note: {escape(str(result.get('note') or ''))}[/dim]")


@index_app.command("affected-tests")
def index_affected_tests_cmd(
    files: list[str] | None = typer.Option(
        None,
        "--file",
        "-f",
        help="Target changed file path(s) or comma-separated paths.",
    ),
    uncommitted: bool = typer.Option(
        False,
        "--uncommitted",
        "-u",
        help="Select affected tests for uncommitted working-tree and staged Git changes (default when no selector is passed).",
    ),
    base: str | None = typer.Option(
        None,
        "--base",
        "-b",
        help="Select affected tests for files changed relative to a base Git reference (e.g. 'origin/main').",
    ),
    head: str = typer.Option(
        "HEAD",
        "--head",
        help="Head Git reference when selecting with --base (defaults to 'HEAD').",
    ),
    fmt: str | None = typer.Option(
        None,
        "--format",
        help="Output format: json, paths, pytest, vitest, or go (defaults to Rich table; overridden by --json).",
    ),
    cochange: bool = typer.Option(
        True,
        "--cochange/--no-cochange",
        help="Enable or disable Tier 4 Git co-change sibling test suggestions.",
    ),
    path: Path | None = typer.Option(
        None,
        "--path",
        "-p",
        help="Path to eidos directory (defaults to ./eidos).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output affected tests as machine-readable JSON (takes precedence over --format).",
    ),
):
    """Select deterministic diff-scoped affected tests across invariant bindings, AST test imports, downstream dependents, and co-change siblings."""
    from eidos.core.index.graph.affected_tests import SUPPORTED_AFFECTED_TEST_FORMATS, format_affected_tests
    from eidos.vcs.diff import GitResolutionError, get_git_diff_files

    if fmt is not None and fmt.strip().lower() not in SUPPORTED_AFFECTED_TEST_FORMATS:
        valid_str = ", ".join(sorted(SUPPORTED_AFFECTED_TEST_FORMATS))
        fail_cli(f"Invalid --format '{fmt}'. Expected one of: {valid_str}.", json_output=json_output)

    eff_fmt = "json" if json_output else (fmt.strip().lower() if fmt is not None else None)
    is_json_mode = eff_fmt == "json"

    validate_git_diff_flags(
        uncommitted=uncommitted,
        base=base,
        head=head,
        allow_standalone_head=False,
        json_output=is_json_mode,
    )

    split_files = [part for raw_f in (files or ()) for part in split_brace_aware_csv(str(raw_f)) if part]

    use_uncommitted = uncommitted or (not split_files and base is None)
    effective_path = path

    if split_files and not is_explicit_cli_path(path):
        ensure_single_subproject_hints(split_files, json_output=is_json_mode, subject="files")

    if (use_uncommitted or base is not None) and not split_files and not is_explicit_cli_path(path):
        routed_ws, ws_dirs = route_git_diff_workspaces(
            path,
            base_ref=base,
            head_ref=head,
            uncommitted=use_uncommitted,
            json_output=is_json_mode,
            strict_config=False,
            reject_symlinks=True,
        )
        if routed_ws:
            effective_path = routed_ws[0].raw_eidos_dir
        elif ws_dirs and not has_eidos_markers(Path("eidos")):
            # No dirty files across any sub-project in a rootless monorepo -> clean empty result
            if eff_fmt is not None:
                out_empty = format_affected_tests([], eff_fmt, changed_files=[], include_cochange=cochange)
                if out_empty:
                    typer.echo(out_empty)
            else:
                console.print("[dim]No changed files found; 0 affected tests.[/dim]")
            return

    hint_files = split_files if (split_files and not is_explicit_cli_path(effective_path)) else None
    ws = _resolve_index_workspace(effective_path, hint_files=hint_files, json_output=is_json_mode)
    eidos_dir = ws.eidos_dir
    repo_cfg = ws.config
    eff_cochange = bool(resolve_param_from_config("cochange", cochange, repo_cfg.context.cochange.enabled))
    ws_exclude = tuple(repo_cfg.workspace.exclude)

    resolved_eidos = eidos_dir.resolve()
    repo_root = ws.repo_root.resolve()

    changed_files: list[str] = (
        _expand_affected_test_file_targets(split_files, repo_root, ws_exclude) if split_files else []
    )

    if use_uncommitted or base is not None:
        try:
            diff_files = get_git_diff_files(
                repo_root=repo_root,
                base_ref=base,
                head_ref=head,
                uncommitted=use_uncommitted,
                repo_config=repo_cfg,
                eidos_dir=resolved_eidos,
            )
        except GitResolutionError as exc:
            fail_cli(str(exc), json_output=is_json_mode)
        for df in diff_files:
            norm_df = normalize_rel_path(df)
            if (
                norm_df
                and norm_df not in changed_files
                and not (ws_exclude and is_excluded_by_config(norm_df, ws_exclude))
            ):
                changed_files.append(norm_df)

    with cli_error_boundary(json_output=is_json_mode):
        idx = _open_cli_index(ws)
        affected = idx.get_affected_tests(changed_files, include_cochange=eff_cochange)

    if eff_fmt is not None:
        formatted = format_affected_tests(
            affected,
            eff_fmt,
            changed_files=changed_files,
            include_cochange=eff_cochange,
        )
        if formatted:
            typer.echo(formatted)
        return

    if not affected:
        console.print(f"[dim]No affected tests found for {len(changed_files)} changed file(s).[/dim]")
        return

    table = Table(
        title=f"Diff-Scoped Affected Tests ({len(affected)} target(s) from {len(changed_files)} changed file(s))",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Tier", style="bold magenta", no_wrap=True)
    table.add_column("Test Target", style="bold white")
    table.add_column("Reason", style="dim")
    for item in affected:
        reasons = item.get("reasons") or []
        reason_text = str(reasons[0]) if reasons else ""
        if len(reasons) > 1:
            reason_text = f"{reason_text} (+{len(reasons) - 1})"
        table.add_row(
            escape(str(item.get("tier") or "")),
            escape(str(item.get("target") or item.get("file") or "")),
            escape(reason_text),
        )
    console.print(table)
