"""Read-only architectural code/spec graph query subcommands for ``eidos index``."""

from pathlib import Path

import typer
from rich.markup import escape
from rich.table import Table

from eidos.cli._shared import (
    _looks_like_path_hint,
    _safe_resolve,
    _validate_positive_cli_int,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    is_explicit_cli_path,
    normalize_cli_repo_paths,
    resolve_param_from_config,
    workspace_path_option,
)
from eidos.cli.index_helpers import (
    _is_php_fqcn_query,
    _nested_subproject_hints,
    _open_cli_index,
    _print_nested_subproject_tip,
    _resolve_facade,
    _resolve_index_workspace,
)
from eidos.core.index.graph.storage import normalize_confidence_level, provenance_to_confidence

index_query_app = typer.Typer()


@index_query_app.command("search")
def index_search_cmd(
    query: str = typer.Argument(
        ...,
        help="Search query keywords or phrase.",
    ),
    limit: int = typer.Option(
        10,
        "--limit",
        "-l",
        help="Maximum number of matches to display.",
    ),
    semantic: bool = typer.Option(
        True,
        "--semantic/--no-semantic",
        help="Enable or disable opt-in Hybrid RRF semantic fusion when spec_embeddings are available.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output search results as machine-readable JSON.",
    ),
):
    """Execute BM25 ranked full-text search (FTS5) with optional Harrier Hybrid RRF across specifications, capabilities, and invariants."""
    _validate_positive_cli_int(limit, "--limit", json_output=json_output)
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    repo_cfg = ws.config
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
        results = idx.query_fts(query, limit=limit, use_semantic=eff_semantic)
    nested_hints = _resolve_facade("_nested_subproject_hints", _nested_subproject_hints)(path)

    if json_output:
        payload: dict[str, object] = {"query": query, "count": len(results), "results": results}
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
        return

    active_console = _resolve_facade("console", console)
    if not results:
        active_console.print(f"[yellow]No architectural specifications matched query: '{escape(query)}'[/yellow]")
        _resolve_facade("_print_nested_subproject_tip", _print_nested_subproject_tip)(nested_hints)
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

    active_console.print(table)


@index_query_app.command("blast-radius")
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
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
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

    php_fqcn_check = _resolve_facade("_is_php_fqcn_query", _is_php_fqcn_query)
    is_php_fqcn = php_fqcn_check(symbol_or_path)
    is_path_target = (not is_php_fqcn) and _looks_like_path_hint(symbol_or_path)
    path_hints = [symbol_or_path] if (is_path_target and not is_explicit_cli_path(path)) else None
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(
        path, hint_files=path_hints, json_output=json_output
    )
    effective_target = symbol_or_path
    if is_path_target or is_php_fqcn:
        repo_root = _safe_resolve(ws.repo_root)
        if not php_fqcn_check(symbol_or_path, repo_root=repo_root):
            norm_targets = normalize_cli_repo_paths([symbol_or_path], repo_root, allow_cwd_glob_fallback=True)
            if norm_targets:
                effective_target = norm_targets[0]
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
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

    active_console = _resolve_facade("console", console)
    if not neighbors:
        active_console.print(f"[yellow]Entity '{escape(symbol_or_path)}' not found in architectural graph.[/yellow]")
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

    active_console.print(table)


@index_query_app.command("repo-map")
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
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
):
    """Generate a token-budgeted structural repo map outline for AI coding agents."""
    if max_tokens < 1:
        fail_cli(f"Invalid --max-tokens '{max_tokens}'. Expected an integer >= 1.", json_output=json_output)
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    repo_cfg = ws.config
    eff_max_tokens = int(resolve_param_from_config("max_tokens", max_tokens, repo_cfg.context.repo_map_max_tokens))
    if eff_max_tokens < 1:
        fail_cli(f"Invalid --max-tokens '{eff_max_tokens}'. Expected an integer >= 1.", json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
        repo_map = idx.get_repo_map(max_tokens=eff_max_tokens)
    nested_hints = _resolve_facade("_nested_subproject_hints", _nested_subproject_hints)(path)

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
        _resolve_facade("_print_nested_subproject_tip", _print_nested_subproject_tip)(
            nested_hints,
            action_hint="run 'eidos index repo-map --path <subproject>/eidos' to inspect each",
            leading_newline=True,
        )


@index_query_app.command("find-symbol")
def index_find_symbol_cmd(
    query: str = typer.Argument(
        ...,
        help="Exact or partial symbol name (class, method, function, or route).",
    ),
    limit: int = typer.Option(
        20,
        "--limit",
        "-l",
        help="Maximum number of symbol results to return.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output results as machine-readable JSON.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
):
    """Locate symbol matches and their associated living component specifications."""
    _validate_positive_cli_int(limit, "--limit", json_output=json_output)
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
        matches = idx.find_symbol(query=query, limit=limit)
    nested_hints = _resolve_facade("_nested_subproject_hints", _nested_subproject_hints)(path)

    if json_output:
        payload: dict[str, object] = {"query": query, "count": len(matches), "matches": matches}
        if nested_hints:
            payload["nested_subprojects"] = nested_hints
        echo_json(payload)
        return

    active_console = _resolve_facade("console", console)
    if not matches:
        active_console.print(f"[yellow]No symbols found matching '{escape(query)}'.[/yellow]")
        _resolve_facade("_print_nested_subproject_tip", _print_nested_subproject_tip)(nested_hints)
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

    active_console.print(table)


@index_query_app.command("find-references")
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
        help="Maximum number of reference sites to return.",
    ),
    include_tests: bool = typer.Option(
        True,
        "--include-tests/--no-include-tests",
        help="Include or exclude test-file reference sites.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output reference sites as machine-readable JSON.",
    ),
):
    """Locate AST call, instantiation, and inheritance reference sites for a symbol across governed files."""
    _validate_positive_cli_int(limit, "--limit", json_output=json_output)
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
        refs = idx.find_references(symbol=symbol, limit=limit, include_tests=include_tests)
    nested_hints = _resolve_facade("_nested_subproject_hints", _nested_subproject_hints)(path)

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

    active_console = _resolve_facade("console", console)
    if not refs:
        active_console.print(f"[yellow]No AST references found for '{escape(symbol)}'.[/yellow]")
        _resolve_facade("_print_nested_subproject_tip", _print_nested_subproject_tip)(nested_hints)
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

    active_console.print(table)
