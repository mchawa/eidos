"""Governance, analytics, semantic, and diff-scoped test selection subcommands for ``eidos index``."""

from pathlib import Path

import typer
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table

from eidos.cli._shared import (
    _safe_resolve,
    _validate_cli_env_config,
    _validate_positive_cli_int,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    is_explicit_cli_path,
    resolve_param_from_config,
    validate_git_diff_flags,
    workspace_path_option,
)
from eidos.cli._workspace import (
    ensure_single_subproject_hints,
    has_eidos_markers,
    route_git_diff_workspaces,
)
from eidos.cli.index_helpers import (
    _VALID_SEMANTIC_MODELS,
    _expand_affected_test_file_targets,
    _open_cli_index,
    _print_semantic_sync_summary,
    _resolve_facade,
    _resolve_index_workspace,
    _run_with_semantic_progress,
)
from eidos.core.index.context.globs import split_brace_aware_csv
from eidos.core.workspace.project import is_excluded_by_config, normalize_rel_path

index_analytics_app = typer.Typer()


@index_analytics_app.command("semantic")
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
    force: bool = typer.Option(
        False,
        "--force",
        "-f",
        help="Force re-download or full re-embedding of all specifications.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output semantic index telemetry as machine-readable JSON.",
    ),
):
    """Manage and inspect the optional Harrier-OSS-v1-0.6B ONNX semantic embedding index (status, setup, sync)."""
    act = ("status" if action is None else action).strip().lower()
    if act not in ("status", "setup", "sync"):
        fail_cli(f"Unknown semantic action '{action}'. Expected one of: status, setup, sync.", json_output=json_output)
    model_norm = model.strip().lower()
    if model_norm not in _VALID_SEMANTIC_MODELS:
        fail_cli(
            f"Invalid --model '{model}'. Expected one of: {', '.join(_VALID_SEMANTIC_MODELS)}.",
            json_output=json_output,
        )
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    repo_cfg = ws.config
    eff_model = str(resolve_param_from_config("model", model_norm, repo_cfg.context.semantic.variant)).strip().lower()
    if eff_model not in _VALID_SEMANTIC_MODELS:
        fail_cli(
            f"Invalid --model '{eff_model}'. Expected one of: {', '.join(_VALID_SEMANTIC_MODELS)}.",
            json_output=json_output,
        )
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)

    active_console = _resolve_facade("console", console)
    if act == "status":
        with cli_error_boundary(json_output=json_output):
            status = idx.get_semantic_status()
        if json_output:
            echo_json(status)
            return
        sem_state = str(
            status.get("state") or ("ready" if status["runtime_available"] and status["model_ready"] else "unknown")
        )
        remote_cfgd = bool(status.get("remote_embed_configured"))
        remote_docs = bool(status.get("remote_embed_docs"))
        state_style = {"ready": "bold green", "syncing": "bold cyan", "incomplete": "bold red"}.get(
            sem_state, "bold yellow" if sem_state in ("stale", "not_synced") else "dim"
        )
        state_label = escape(sem_state.upper().replace("_", " "))
        remote_display = (
            "[bold green]ENABLED (Docs + Queries)[/bold green]"
            if remote_docs
            else (
                "[bold cyan]QUERY ONLY (remote_embed_docs=false)[/bold cyan]" if remote_cfgd else "[dim]DISABLED[/dim]"
            )
        )
        rt_no = (
            "[dim]NO (Optional — remote configured)[/dim]"
            if remote_cfgd
            else "[bold yellow]NO (Install eidos-ai\\[semantic])[/bold yellow]"
        )
        mod_no = (
            "[dim]NO (Optional — remote configured)[/dim]"
            if remote_cfgd
            else "[bold yellow]NO (Run eidos index semantic setup)[/bold yellow]"
        )
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold cyan", justify="right")
        grid.add_column(style="white")
        grid.add_row("Status:", f"[{state_style}]{state_label}[/{state_style}]")
        grid.add_row("Model ID:", f"[bold white]{escape(str(status['model_id']))}[/bold white]")
        grid.add_row("Model Directory:", f"[dim]{escape(str(status['model_dir']))}[/dim]")
        grid.add_row("Remote Embed:", remote_display)
        grid.add_row("Runtime Ready:", "[bold green]YES[/bold green]" if status["runtime_available"] else rt_no)
        grid.add_row(
            "Model Provisioned:",
            f"[bold green]YES ({escape(str(status['active_variant']))})[/bold green]"
            if status["model_ready"]
            else mod_no,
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
        active_console.print(
            Panel(grid, title="[bold blue]Eidos Semantic Embedding Index (Harrier ONNX)[/bold blue]", expand=False)
        )
        return

    run_progress = _resolve_facade("_run_with_semantic_progress", _run_with_semantic_progress)
    if act == "setup":
        try:
            res = run_progress(
                "setup",
                json_output=json_output,
                fn=lambda progress_cb: idx.setup_semantic(variant=eff_model, force=force, progress_cb=progress_cb),
            )
        except Exception as exc:
            fail_cli(str(exc), json_output=json_output)
        if json_output:
            echo_json(res)
        else:
            active_console.print(
                f"[bold green]✓ Provisioned Harrier ONNX ({escape(str(res['variant']))}) in {escape(str(res['model_dir']))}.[/bold green] "
                f"[dim](Downloaded {len(res['downloaded'])}, skipped {len(res['skipped'])})[/dim]"
            )
        return

    if act == "sync":
        try:
            res = run_progress(
                "sync",
                json_output=json_output,
                fn=lambda progress_cb: idx.sync_semantic(force=force, progress_cb=progress_cb),
            )
        except Exception as exc:
            fail_cli(str(exc), json_output=json_output)
        if json_output:
            echo_json(res)
        else:
            _resolve_facade("_print_semantic_sync_summary", _print_semantic_sync_summary)(res)
        return


@index_analytics_app.command("health")
def index_health_cmd(
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output architecture governance health scorecard as machine-readable JSON.",
    ),
):
    """Display an architecture governance health scorecard across source ownership, Public Surface, contracts, invariants, warnings, and ratchet debt."""
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
        health = idx.get_governance_health()

    if json_output:
        echo_json(health)
        return

    active_console = _resolve_facade("console", console)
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
    active_console.print(table)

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
        active_console.print(hs_table)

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
        active_console.print(sb_table)

    if src["unowned_files"]:
        preview = ", ".join(src["unowned_files"][:10])
        suffix = f" (+{len(src['unowned_files']) - 10} more)" if len(src["unowned_files"]) > 10 else ""
        active_console.print(f"\n[bold yellow]Unowned Code Files:[/bold yellow] {escape(preview)}{suffix}")


@index_analytics_app.command("eval")
def index_eval_cmd(
    commits: int = typer.Option(
        100,
        "--commits",
        help="Maximum number of recent non-merge Git commits to replay.",
    ),
    max_files: int = typer.Option(
        15,
        "--max-files",
        help="Skip bulk commits touching more than this many files.",
    ),
    top_k: int = typer.Option(
        5,
        "--top-k",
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
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output retrieval evaluation metrics as machine-readable JSON.",
    ),
):
    """Evaluate retrieval localization quality (Recall@K, MRR, Hit@Budget, blind spots) by replaying local Git commit history."""
    _validate_positive_cli_int(commits, "--commits", json_output=json_output)
    _validate_positive_cli_int(max_files, "--max-files", json_output=json_output)
    _validate_positive_cli_int(top_k, "--top-k", json_output=json_output)
    tier_norm = tier.strip().lower()
    if tier_norm not in ("anchor", "guardrails", "deep"):
        fail_cli(
            f"Invalid --tier '{tier}'. Expected one of: anchor, guardrails, deep.",
            json_output=json_output,
        )

    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(path, json_output=json_output)
    repo_cfg = ws.config
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    with cli_error_boundary(json_output=json_output):
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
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

    active_console = _resolve_facade("console", console)
    status = str(result.get("status") or "")
    if status != "ok":
        active_console.print(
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
    active_console.print(table)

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
            active_console.print(cmp_tbl)
        else:
            active_console.print(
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
        active_console.print(bs_tbl)

    active_console.print(f"[dim]Note: {escape(str(result.get('note') or ''))}[/dim]")


@index_analytics_app.command("affected-tests")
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
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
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
    if files is not None and not split_files:
        fail_cli(
            "Invalid --file: expected at least one non-empty file path or glob pattern.",
            json_output=is_json_mode,
        )

    use_uncommitted = uncommitted or (files is None and base is None)
    effective_path = path
    active_console = _resolve_facade("console", console)

    if split_files and not is_explicit_cli_path(path):
        ensure_single_subproject_hints(split_files, json_output=is_json_mode, subject="files")

    if (use_uncommitted or base is not None) and not split_files and not is_explicit_cli_path(path):
        router = _resolve_facade("route_git_diff_workspaces", route_git_diff_workspaces)
        with cli_error_boundary(json_output=is_json_mode):
            routed_ws, ws_dirs = router(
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
            env_cfg = _validate_cli_env_config(json_output=is_json_mode)
            eff_cochange = bool(resolve_param_from_config("cochange", cochange, env_cfg.context.cochange.enabled))
            # No dirty files across any sub-project in a rootless monorepo -> clean empty result
            if eff_fmt is not None:
                out_empty = format_affected_tests([], eff_fmt, changed_files=[], include_cochange=eff_cochange)
                if out_empty:
                    typer.echo(out_empty)
            else:
                active_console.print("[dim]No changed files found; 0 affected tests.[/dim]")
            return

    hint_files = split_files if (split_files and not is_explicit_cli_path(effective_path)) else None
    ws = _resolve_facade("_resolve_index_workspace", _resolve_index_workspace)(
        effective_path, hint_files=hint_files, json_output=is_json_mode
    )
    eidos_dir = ws.eidos_dir
    repo_cfg = ws.config
    eff_cochange = bool(resolve_param_from_config("cochange", cochange, repo_cfg.context.cochange.enabled))
    ws_exclude = tuple(repo_cfg.workspace.exclude)

    resolved_eidos = _safe_resolve(eidos_dir)
    repo_root = _safe_resolve(ws.repo_root)

    expand_targets = _resolve_facade("_expand_affected_test_file_targets", _expand_affected_test_file_targets)
    changed_files: list[str] = expand_targets(split_files, repo_root, ws_exclude) if split_files else []

    if use_uncommitted or base is not None:
        with cli_error_boundary(json_output=is_json_mode):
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
        idx = _resolve_facade("_open_cli_index", _open_cli_index)(ws)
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
        active_console.print(f"[dim]No affected tests found for {len(changed_files)} changed file(s).[/dim]")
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
    active_console.print(table)
