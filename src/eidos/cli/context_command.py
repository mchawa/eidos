"""Token-budgeted architectural context slicing command (`eidos context`)."""

from pathlib import Path

import typer

from eidos.cli._shared import (
    PANEL_KNOWLEDGE,
    _safe_resolve,
    _validate_cli_env_config,
    cli_error_boundary,
    fail_cli,
    is_explicit_cli_path,
    normalize_cli_repo_paths,
    resolve_param_from_config,
    validate_git_diff_flags,
    workspace_path_option,
)
from eidos.cli._workspace import (
    ensure_single_subproject_hints,
    has_eidos_markers,
    resolve_cli_workspace,
    route_git_diff_workspaces,
)
from eidos.core.index.context.globs import split_brace_aware_csv
from eidos.core.index.graph.graph_index import get_architectural_index

_VALID_CONTEXT_TIERS: tuple[str, ...] = ("anchor", "guardrails", "deep")


def resolve_cli_target_files_and_workspace(
    files: list[str] | None,
    path: Path | None,
    *,
    json_output: bool = False,
) -> tuple[Path, Path, list[str] | None]:
    """Resolve ``(eidos_dir, repo_root, normalized_files)`` with brace-aware comma splitting."""
    split_files: list[str] | None = None
    if files:
        split_files = [part for raw in files for part in split_brace_aware_csv(raw) if part]

    explicit_path = is_explicit_cli_path(path)
    if not explicit_path and split_files:
        ensure_single_subproject_hints(split_files, json_output=json_output, subject="files")

    ws = resolve_cli_workspace(
        path,
        hint_files=(split_files or None) if not explicit_path else None,
        json_output=json_output,
        strict_config=False,
        require_exists=True,
    )
    normalized_files = (
        normalize_cli_repo_paths(split_files, ws.repo_root, allow_cwd_glob_fallback=True) if split_files else None
    )
    return ws.eidos_dir, ws.repo_root, normalized_files


def context_cmd(
    files: list[str] | None = typer.Option(
        None,
        "--file",
        "-f",
        help="Target source file path(s), comma-separated paths, or quoted glob patterns (e.g. 'src/**/*.{ts,tsx}').",
    ),
    component: str | None = typer.Option(
        None,
        "--component",
        "-c",
        help="Target component identifier (e.g. 'CMP-CORE').",
    ),
    task: str | None = typer.Option(
        None,
        "--task",
        "-t",
        help="Free-text task description or prompt to slice architectural context for.",
    ),
    uncommitted: bool = typer.Option(
        False,
        "--uncommitted",
        "-u",
        help="Slice architectural context for all uncommitted working-tree and staged Git changes.",
    ),
    base: str | None = typer.Option(
        None,
        "--base",
        "-b",
        help="Slice architectural context for files changed relative to a base Git reference (e.g. 'origin/main').",
    ),
    head: str = typer.Option(
        "HEAD",
        "--head",
        help="Head Git reference when slicing with --base (defaults to 'HEAD').",
    ),
    tier: str = typer.Option(
        "guardrails",
        "--tier",
        "-T",
        help="Context slice verbosity tier: 'anchor' (~140 tokens), 'guardrails' (~260 tokens), 'deep' (~500 tokens). Defaults to 'guardrails'.",
    ),
    semantic: bool = typer.Option(
        True,
        "--semantic/--no-semantic",
        help="Enable or disable opt-in Hybrid RRF semantic fusion when spec_embeddings are available.",
    ),
    cochange: bool = typer.Option(
        True,
        "--cochange/--no-cochange",
        help="Enable or disable Stage-0 budgeted Git co-change sibling file hints (guardrails and deep tiers).",
    ),
    envelope: bool = typer.Option(
        False,
        "--envelope",
        help="Output a design-free auditor security envelope (operating envelope, crossed TB-*, TRUST-*, OOS-*, bound policies/invariants) instead of an architectural context slice.",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output context slice as machine-readable JSON instead of Markdown.",
    ),
    path: Path | None = workspace_path_option("Path to eidos directory (defaults to ./eidos)."),
):
    """Extract a compact architectural subgraph slice (C4 components, contracts, capabilities, invariants, policies)."""
    validate_git_diff_flags(
        uncommitted=uncommitted,
        base=base,
        head=head,
        allow_standalone_head=False,
        json_output=json_output,
    )
    tier_norm = tier.strip().lower()
    if tier_norm not in _VALID_CONTEXT_TIERS:
        fail_cli(
            f"Invalid --tier '{tier}'. Expected one of: anchor, guardrails, deep.",
            json_output=json_output,
        )

    effective_path = path
    if (uncommitted or base is not None) and not files and not is_explicit_cli_path(path):
        with cli_error_boundary(json_output=json_output):
            routed_ws, ws_dirs = route_git_diff_workspaces(
                path,
                base_ref=base,
                head_ref=head,
                uncommitted=uncommitted,
                json_output=json_output,
                strict_config=False,
                reject_symlinks=True,
            )
        if routed_ws:
            effective_path = routed_ws[0].raw_eidos_dir
        elif ws_dirs and not has_eidos_markers(Path("eidos")) and not component and not task:
            env_cfg = _validate_cli_env_config(json_output=json_output)
            diff_label = "--uncommitted" if uncommitted else f"{base}...{head}"
            if envelope:
                from eidos.core.index.context.security import build_security_envelope_slice

                env_slice = build_security_envelope_slice(None, files=[], diff_label=diff_label)
                typer.echo(env_slice.to_json() if json_output else env_slice.to_markdown())
                return
            eff_tier = str(resolve_param_from_config("tier", tier_norm, env_cfg.context.default_tier)).strip().lower()
            if json_output:
                from eidos.core.index.context.models import TieredContextSlice

                typer.echo(TieredContextSlice(tier=eff_tier, query={"diff": diff_label}).to_json())
            else:
                typer.echo(f"No changed files detected ({diff_label}).")
            return

    eidos_dir, repo_root, normalized_files = resolve_cli_target_files_and_workspace(
        files,
        effective_path,
        json_output=json_output,
    )
    ws_cfg = resolve_cli_workspace(eidos_dir, require_eidos=False, strict_config=True, json_output=json_output)
    repo_cfg = ws_cfg.config
    eff_tier = str(resolve_param_from_config("tier", tier_norm, repo_cfg.context.default_tier)).strip().lower()
    if eff_tier not in _VALID_CONTEXT_TIERS:
        fail_cli(
            f"Invalid --tier '{eff_tier}'. Expected one of: anchor, guardrails, deep.",
            json_output=json_output,
        )
    eff_semantic = bool(resolve_param_from_config("semantic", semantic, repo_cfg.context.semantic.enabled))
    eff_cochange = bool(resolve_param_from_config("cochange", cochange, repo_cfg.context.cochange.enabled))

    resolved_eidos = _safe_resolve(eidos_dir)
    diff_label: str | None = None
    if uncommitted or base is not None:
        from eidos.vcs.diff import GitResolutionError, get_git_diff_files

        diff_label = "--uncommitted" if uncommitted else f"{base}...{head}"
        with cli_error_boundary(json_output=json_output):
            try:
                diff_files = get_git_diff_files(
                    repo_root,
                    base_ref=base,
                    head_ref=head,
                    uncommitted=uncommitted,
                    repo_config=repo_cfg,
                    eidos_dir=resolved_eidos,
                )
            except GitResolutionError as exc:
                fail_cli(str(exc), json_output=json_output)

        combined = list(dict.fromkeys([*(normalized_files or []), *diff_files]))
        if not combined and not component and not task and not envelope:
            from eidos.core.index.context.models import TieredContextSlice

            if json_output:
                empty_slice = TieredContextSlice(tier=eff_tier, query={"diff": diff_label})
                typer.echo(empty_slice.to_json())
            else:
                typer.echo(f"No changed files detected ({diff_label}).")
            return
        normalized_files = combined if envelope else (combined or None)

    with cli_error_boundary(json_output=json_output):
        idx = get_architectural_index(repo_root=repo_root, eidos_dir=resolved_eidos)
        if envelope:
            from eidos.core.index.context.security import build_security_envelope_slice

            slice_result = build_security_envelope_slice(
                idx,
                files=normalized_files,
                component=component,
                task=task,
                diff_label=diff_label,
            )
        else:
            slice_result = idx.get_tiered_context_slice(
                files=normalized_files,
                component=component,
                task=task,
                tier=eff_tier,
                use_semantic=eff_semantic,
                include_cochange=eff_cochange,
            )

    if json_output:
        typer.echo(slice_result.to_json())
    else:
        typer.echo(slice_result.to_markdown())


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("context", rich_help_panel=PANEL_KNOWLEDGE)(context_cmd)
