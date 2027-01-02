"""Spec-to-code drift detection command (`eidos drift`)."""

from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.table import Table

from eidos.cli._shared import (
    PANEL_GOVERNANCE,
    _safe_exists,
    _safe_is_dir,
    _safe_is_symlink,
    _safe_resolve,
    _safe_resolve_or_none,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    is_cli_param_explicit,
    is_explicit_cli_path,
    prefix_project_item,
    prefix_project_path,
    resolve_param_from_config,
    workspace_path_option,
)
from eidos.cli._workspace import (
    discover_workspace_eidos_dirs,
    format_rel_eidos_paths,
    resolve_cli_workspace,
    resolve_eidos_rel_prefix,
    route_git_diff_workspaces,
)
from eidos.core.spec.boundary_validator import format_evidence_preview
from eidos.core.workspace.project import (
    _has_symlink_loop,
    find_git_root,
    is_safe_git_ref,
)
from eidos.vcs import GitResolutionError, detect_drift
from eidos.vcs.cross_layer import CROSS_LAYER_REL_PRIORITY
from eidos.vcs.security_impact import aggregate_monorepo_security_impact, format_security_impact_lines
from eidos.vcs.snapshot import _load_head_commit_config

_DEFAULT_DETECT_DRIFT = detect_drift


def _head_tree_has_eidos_dir(eidos_dir: Path, head: str) -> bool:
    """Return True when ``eidos_dir`` maps to a directory tree present in git ref ``head``."""
    import subprocess

    if not is_safe_git_ref(head):
        return False
    resolved_ed = _safe_resolve_or_none(eidos_dir)
    if resolved_ed is None:
        return False
    repo_root = resolve_cli_workspace(
        resolved_ed,
        require_eidos=False,
        strict_config=False,
        reject_symlinks=False,
    ).repo_root
    git_root = find_git_root(repo_root)
    if git_root is None:
        return False
    git_root_res = _safe_resolve_or_none(git_root)
    if git_root_res is None:
        return False
    try:
        rel_in_git = resolved_ed.relative_to(git_root_res).as_posix().strip("/")
    except ValueError:
        return False
    tree_spec = f"{head}:{rel_in_git}" if rel_in_git else f"{head}^{{tree}}"
    try:
        proc = subprocess.run(
            ["git", "cat-file", "-t", tree_spec],
            cwd=str(git_root_res),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "tree"


def _validate_drift_eidos_dir(
    eidos_dir: Path,
    *,
    head: str,
    uncommitted: bool,
    json_output: bool,
    explicit_path: bool = False,
) -> None:
    """Fail closed when ``eidos_dir`` is a non-directory, non-spec sibling dir, or missing (unless in non-HEAD tree)."""
    if _has_symlink_loop(eidos_dir):
        fail_cli(
            f"Path '{eidos_dir}' traverses a symbolic link loop.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )
    if _safe_exists(eidos_dir) and not _safe_is_dir(eidos_dir):
        fail_cli(
            f"Path '{eidos_dir}' is not a directory.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )
    if explicit_path and _safe_exists(eidos_dir) and _safe_is_dir(eidos_dir) and not _safe_is_symlink(eidos_dir):
        from eidos.cli._workspace import detect_non_spec_sibling_dir_error

        non_spec_err = detect_non_spec_sibling_dir_error(eidos_dir, eidos_dir)
        if non_spec_err is not None:
            fail_cli(non_spec_err, json_output=json_output, extra_json={"is_clean": False})
    if (
        detect_drift is _DEFAULT_DETECT_DRIFT
        and not _safe_exists(eidos_dir)
        and (uncommitted or not _head_tree_has_eidos_dir(eidos_dir, head))
    ):
        fail_cli(
            f"Directory '{eidos_dir}' not found.",
            json_output=json_output,
            extra_json={"is_clean": False},
        )


def _build_drift_json_payload(result: Any) -> dict[str, Any]:
    """Build the canonical JSON dictionary for a single project's drift report."""
    return {
        "is_clean": result.is_clean,
        "drift_detected": result.drift_detected,
        "workflow_mode": result.workflow_mode,
        "boundaries_only": bool(getattr(result, "boundaries_only", False)),
        "code_files": result.classification.code_files,
        "structural_code_files": result.structural_code_files,
        "body_only_code_files": result.body_only_code_files,
        "spec_files": result.classification.spec_files,
        "delta_files": result.classification.delta_files,
        "test_files": result.classification.test_files,
        "touched_components": result.touched_components,
        "unmapped_code_files": result.unmapped_code_files,
        "valid_specs": result.validation_report.valid_docs,
        "total_specs": result.validation_report.total_docs,
        "validation_errors": result.validation_errors,
        "validation_warnings": result.validation_warnings,
        "uncovered_invariants": [inv.invariant_id for inv in result.uncovered_invariants],
        "orphan_invariants": [{"invariant_id": oid, "location": loc} for oid, loc in result.orphan_invariants],
        "remediation_suggestions": result.remediation_suggestions,
        "trivially_covered_files": result.trivially_covered_files,
        "boundary_violations": result.boundary_violations,
        "ratchet_shrink_candidates": result.ratchet_shrink_candidates,
        "ready_to_apply_deltas": result.ready_to_apply_deltas,
        "untouched_consumers": result.untouched_consumers,
        "cross_layer_review": getattr(result, "cross_layer_review", []),
        "affected_memories": result.affected_memories,
        "affected_tests": result.affected_tests,
        "unanalyzed_owned_files": list(getattr(result, "unanalyzed_owned_files", []) or []),
        "analysis_coverage": dict(getattr(result, "analysis_coverage", None) or {}),
        "security_impact": getattr(result, "security_impact", None),
    }


def _merge_monorepo_analysis_coverage(
    project_entries: list[dict[str, Any]], *, max_samples: int = 10
) -> dict[str, Any]:
    """Deterministically aggregate per-project ``analysis_coverage`` dicts across monorepo sub-projects."""
    from eidos.core.index.languages.base import CapabilityTier
    from eidos.core.index.sync.analysis_coverage import empty_analysis_coverage

    if not project_entries:
        return empty_analysis_coverage()
    cap = max(1, int(max_samples))
    langs: dict[str, dict[str, Any]] = {}
    tcounts = Counter({CapabilityTier.TIER_1_SEMANTIC.value: 0, CapabilityTier.TIER_2_SYNTACTIC.value: 0})
    unmapped_exts: Counter[str] = Counter()
    unana_exts: Counter[str] = Counter()
    unana_samples: set[str] = set()
    total_f = covered_f = unmapped_f = unana_cnt = 0
    unres: dict[str, dict[str, Any]] = {}

    for entry in project_entries:
        proj_root = str(entry.get("project_root") or "")
        cov = entry.get("analysis_coverage")
        if not isinstance(cov, Mapping):
            continue
        lct = cov.get("language_capability_tiers")
        if isinstance(lct, Mapping):
            total_f += int(lct.get("total_files") or 0)
            covered_f += int(lct.get("covered_files") or 0)
            unmapped_f += int(lct.get("unmapped_file_count") or 0)
            tcounts.update({str(k): int(v or 0) for k, v in (lct.get("tier_counts") or {}).items()})
            unmapped_exts.update({str(k): int(v or 0) for k, v in (lct.get("unmapped_extensions") or {}).items()})
            for item in lct.get("languages") or []:
                if isinstance(item, Mapping) and (name := str(item.get("name") or "")):
                    slot = langs.setdefault(
                        name,
                        {
                            "name": name,
                            "display_name": str(item.get("display_name") or name),
                            "tier": str(item.get("tier") or ""),
                            "file_count": 0,
                            "extensions": set(),
                            "capabilities": dict(item.get("capabilities") or {}),
                        },
                    )
                    slot["file_count"] += int(item.get("file_count") or 0)
                    slot["extensions"].update(str(e) for e in (item.get("extensions") or []) if e)
        uof = cov.get("unanalyzed_owned_files")
        if isinstance(uof, Mapping):
            unana_cnt += int(uof.get("count") or 0)
            unana_exts.update({str(k): int(v or 0) for k, v in (uof.get("by_extension") or {}).items()})
            unana_samples.update(prefix_project_path(proj_root, str(s)) for s in (uof.get("sample_files") or []) if s)
        ulib = cov.get("unresolved_local_imports_by_lang")
        if isinstance(ulib, Mapping):
            for lang, lang_data in ulib.items():
                if not isinstance(lang_data, Mapping):
                    continue
                slot = unres.setdefault(
                    str(lang), {"total_imports": 0, "unresolved_count": 0, "prefixes": [], "locations": set()}
                )
                slot["total_imports"] += int(lang_data.get("total_imports") or 0)
                slot["unresolved_count"] += int(lang_data.get("unresolved_count") or 0)
                for pref in lang_data.get("sample_prefixes") or []:
                    if (ps := str(pref)) and ps not in slot["prefixes"]:
                        slot["prefixes"].append(ps)
                slot["locations"].update(
                    prefix_project_path(proj_root, str(loc)) for loc in (lang_data.get("sample_locations") or []) if loc
                )

    lpayload = [{**langs[n], "extensions": sorted(langs[n]["extensions"])} for n in sorted(langs)]
    return {
        "language_capability_tiers": {
            "languages": lpayload,
            "detected_tiers": {item["name"]: item["tier"] for item in lpayload},
            "tier_counts": dict(tcounts),
            "total_files": total_f,
            "covered_files": covered_f,
            "unmapped_file_count": unmapped_f,
            "unmapped_extensions": dict(sorted(unmapped_exts.items())),
        },
        "unanalyzed_owned_files": {
            "count": unana_cnt,
            "by_extension": dict(sorted(unana_exts.items())),
            "sample_files": sorted(unana_samples)[:cap],
        },
        "unresolved_local_imports_by_lang": {
            lang: {
                "total_imports": s["total_imports"],
                "unresolved_count": s["unresolved_count"],
                "sample_prefixes": s["prefixes"][:cap],
                "sample_locations": sorted(s["locations"])[:cap],
            }
            for lang, s in sorted(unres.items())
            if s["total_imports"] > 0
        },
    }


def _evaluate_project_drift(
    eidos_dir: Path,
    *,
    base: str | None,
    head: str,
    uncommitted: bool,
    warn_only: bool,
    fail_on_warnings: bool,
    strict: bool,
    boundaries_only: bool = False,
) -> tuple[Any, bool, bool, Path, Path]:
    """Evaluate drift for one eidos_dir and return (result, eff_warn_only, eff_fail_on_warnings, repo_root, resolved_eidos)."""
    cli_ws = resolve_cli_workspace(
        eidos_dir,
        require_eidos=False,
        strict_config=False,
        reject_symlinks=False,
    )
    raw_eidos = cli_ws.raw_eidos_dir
    display_eidos = cli_ws.eidos_dir
    repo_root = cli_ws.repo_root
    has_eidos_symlink_issue = cli_ws.symlink_error is not None

    git_root = find_git_root(repo_root)
    eval_cfg_errors: list[str] = []
    if uncommitted or git_root is None:
        eval_cfg = cli_ws.config
        eval_cfg_errors = list(cli_ws.config_errors)
    else:
        eidos_rel_prefix = (
            resolve_eidos_rel_prefix(raw_eidos if has_eidos_symlink_issue else display_eidos, repo_root) or "eidos"
        )
        eval_cfg = _load_head_commit_config(git_root, _safe_resolve(repo_root), eidos_rel_prefix, head)

    cli_strict = resolve_param_from_config("strict", strict, None)
    cfg_warn_only = False if (eval_cfg_errors or has_eidos_symlink_issue) else eval_cfg.drift.warn_only
    eff_warn_only = bool(resolve_param_from_config("warn_only", warn_only, cfg_warn_only))
    eff_fail_on_warnings = bool(
        resolve_param_from_config("fail_on_warnings", fail_on_warnings, eval_cfg.drift.fail_on_warnings)
    )

    from eidos.core.workspace.project import resolve_workspace_context

    ws = resolve_workspace_context(
        eidos_dir=raw_eidos if has_eidos_symlink_issue else display_eidos,
        repo_root=repo_root,
        head_ref=head,
        base_ref=base,
        compute_nested_prefixes=False,
    )
    if detect_drift is _DEFAULT_DETECT_DRIFT:
        result = detect_drift(
            repo_root=repo_root,
            base_ref=base,
            head_ref=head,
            eidos_dir=raw_eidos if has_eidos_symlink_issue else display_eidos,
            uncommitted=uncommitted,
            strict=cli_strict,
            boundaries_only=boundaries_only,
            workspace=ws,
        )
    else:
        call_kwargs: dict[str, Any] = {
            "repo_root": repo_root,
            "base_ref": base,
            "head_ref": head,
            "eidos_dir": raw_eidos if has_eidos_symlink_issue else display_eidos,
            "uncommitted": uncommitted,
            "strict": cli_strict,
        }
        if boundaries_only:
            call_kwargs["boundaries_only"] = True
        result = detect_drift(**call_kwargs)

    if has_eidos_symlink_issue:
        sym_msg = cli_ws.symlink_error or f"Specifications directory '{raw_eidos}' traverses a symbolic link."
        if not any("symbolic link" in err.lower() for err in result.validation_errors):
            err_key = resolve_eidos_rel_prefix(raw_eidos, repo_root) or "eidos"
            result.validation_report.schema_errors.setdefault(err_key, []).append(sym_msg)
        result.is_clean = False
        if sym_msg not in result.eval_config_errors:
            result.eval_config_errors.append(sym_msg)

    # Re-resolve warn_only / fail_on_warnings against the final evaluated config (handles fallback to uncommitted mode
    # and forces fail-closed exit code 1 whenever <eidos_dir>/eidos.yaml itself failed validation on eval_root).
    final_cfg = result.eval_config if result.eval_config is not None else eval_cfg
    has_final_cfg_errors = (
        bool(eval_cfg_errors)
        or has_eidos_symlink_issue
        or bool(result.eval_config_errors)
        or any(k == "eidos.yaml" or k.endswith("/eidos.yaml") for k in result.validation_report.schema_errors)
    )
    final_cfg_warn_only = False if has_final_cfg_errors else final_cfg.drift.warn_only
    eff_warn_only = bool(resolve_param_from_config("warn_only", warn_only, final_cfg_warn_only))
    eff_fail_on_warnings = bool(
        resolve_param_from_config("fail_on_warnings", fail_on_warnings, final_cfg.drift.fail_on_warnings)
    )
    return result, eff_warn_only, eff_fail_on_warnings, repo_root, display_eidos


def _load_head_commit_warn_only(
    git_root: Path,
    repo_root: Path,
    eidos_rel_prefix: str,
    head_ref: str,
) -> bool:
    """Resolve ``drift.warn_only`` from ``head_ref`` config + env, failing closed on any config/symlink error."""
    import subprocess

    from eidos.core.workspace.config import CONFIG_FILENAME, parse_config_yaml_text
    from eidos.vcs.snapshot import _head_tree_has_symlink

    env_cfg, env_errs, _ = parse_config_yaml_text("", repo_root=None)
    if env_errs:
        return False
    if not is_safe_git_ref(head_ref):
        return bool(env_cfg.drift.warn_only)

    git_root_res = _safe_resolve_or_none(git_root) or git_root
    repo_root_res = _safe_resolve_or_none(repo_root) or repo_root
    sub_prefix = (
        str(repo_root_res.relative_to(git_root_res)).replace("\\", "/").strip("/")
        if (repo_root_res != git_root_res and repo_root_res.is_relative_to(git_root_res))
        else ""
    )
    clean_eidos_rel = eidos_rel_prefix.replace("\\", "/").strip("/")
    rel_config = "/".join(p for p in (sub_prefix, clean_eidos_rel, CONFIG_FILENAME) if p)
    if any(ch in rel_config for ch in ("\x00", "\r", "\n")) or _head_tree_has_symlink(
        git_root_res, head_ref, "", rel_config
    ):
        return False

    raw_text = ""
    try:
        ls_res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "ls-tree", "-z", "--end-of-options", head_ref, "--", rel_config],
            cwd=git_root_res,
            capture_output=True,
            check=False,
        )
        if ls_res.returncode == 0:
            ls_out = (ls_res.stdout or b"").decode("utf-8", errors="surrogateescape")
            matched_rec = next(
                (r for r in ls_out.split("\0") if r and r.split("\t", 1)[-1] == rel_config),
                "",
            )
            if matched_rec:
                if not matched_rec.startswith(("100644 ", "100755 ")):
                    return False
                show_res = subprocess.run(
                    ["git", "show", "--end-of-options", f"{head_ref}:{rel_config}", "--"],
                    cwd=git_root_res,
                    capture_output=True,
                    check=False,
                )
                if show_res.returncode != 0:
                    return False
                raw_text = (show_res.stdout or b"").decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False

    cfg, errs, sources = parse_config_yaml_text(raw_text, repo_root=None)
    if errs:
        return False
    if (
        raw_text
        and sources.get("portal.build.out_dir") == "file"
        and _head_tree_has_symlink(git_root_res, head_ref, sub_prefix, cfg.portal.build.out_dir)
    ):
        return False
    return bool(cfg.drift.warn_only)


def _resolve_project_cfg_warn_only(
    eidos_dir: Path | None,
    *,
    head: str,
    uncommitted: bool,
) -> bool:
    """Resolve config/env ``drift.warn_only`` for one project on ``GitResolutionError``, failing closed on errors."""
    try:
        cli_ws = resolve_cli_workspace(
            eidos_dir,
            require_eidos=False,
            strict_config=False,
            reject_symlinks=False,
        )
    except (typer.Exit, OSError, ValueError, RuntimeError):
        return False
    if cli_ws.symlink_error is not None:
        return False
    git_root = find_git_root(cli_ws.repo_root)
    if uncommitted or git_root is None:
        if cli_ws.config_errors:
            return False
        return bool(cli_ws.config.drift.warn_only)
    eidos_rel_prefix = resolve_eidos_rel_prefix(cli_ws.eidos_dir, cli_ws.repo_root)
    return _load_head_commit_warn_only(git_root, cli_ws.repo_root, eidos_rel_prefix, head)


def _resolve_git_error_warn_only(
    eidos_dirs: list[Path | None],
    *,
    head: str,
    uncommitted: bool,
    warn_only: bool,
) -> bool:
    """Resolve effective ``warn_only`` when ``eidos drift`` handles ``GitResolutionError``."""
    if is_cli_param_explicit("warn_only"):
        return bool(warn_only)
    targets = eidos_dirs or [None]
    cfg_warn_only = all(_resolve_project_cfg_warn_only(ed, head=head, uncommitted=uncommitted) for ed in targets)
    return bool(resolve_param_from_config("warn_only", warn_only, cfg_warn_only))


def _render_rich_drift_report(result: Any, eff_fail_on_warnings: bool) -> None:
    """Render Rich terminal summary for a single project's drift report."""
    is_boundaries_only = bool(getattr(result, "boundaries_only", False))
    if is_boundaries_only:
        mode_badge = "[bold magenta]Boundaries-Only Mode[/bold magenta]"
    elif result.workflow_mode == "planned":
        mode_badge = "[bold cyan]Planned Mode (SpecDelta)[/bold cyan]"
    else:
        mode_badge = "[bold green]Direct Mode (Co-Evolution)[/bold green]"
    console.print(f"[bold cyan]Eidos Spec-to-Code Drift Detection[/bold cyan] ({mode_badge})\n")

    table = Table(title="Spec-Code Synchronization Summary", show_header=True)
    table.add_column("Metric", style="bold cyan")
    table.add_column("Count", justify="right")
    table.add_column("Status", justify="center")

    code_count = len(result.classification.code_files)
    struct_count = len(result.structural_code_files)
    body_count = len(result.body_only_code_files)
    spec_count = len(result.classification.spec_files)
    delta_count = len(result.classification.delta_files)

    if is_boundaries_only:
        code_status = "[dim]Boundaries-Only[/dim]"
    else:
        code_status = (
            "[bold yellow]Needs Spec[/bold yellow]"
            if (result.drift_detected and code_count > 0)
            else "[bold green]Synced[/bold green]"
        )
    spec_status = "[bold green]Updated[/bold green]" if spec_count else "[dim]Unchanged[/dim]"
    delta_status = "[bold cyan]Active[/bold cyan]" if delta_count else "[dim]None (Direct)[/dim]"

    code_count_str = f"{code_count} ({struct_count} structural, {body_count} body-only)" if code_count > 0 else "0"
    table.add_row("Modified Code Files", code_count_str, code_status)
    table.add_row("Modified Living Specs", str(spec_count), spec_status)
    table.add_row("Modified SpecDeltas", str(delta_count), delta_status)
    table.add_row(
        "Modified Test Files",
        str(len(result.classification.test_files)),
        "[bold green]✓[/bold green]" if result.classification.test_files else "[dim]—[/dim]",
    )

    val_status = (
        "[bold green]100% Pass[/bold green]" if result.validation_report.is_clean else "[bold red]FAIL[/bold red]"
    )
    table.add_row(
        "Living Specs Validated",
        f"{result.validation_report.valid_docs}/{result.validation_report.total_docs}",
        val_status,
    )

    console.print(table)

    if result.touched_components:
        console.print(
            f"\n[bold blue]Impacted Components:[/bold blue] {escape(', '.join(str(c) for c in result.touched_components))}"
        )

    has_non_code_drift = bool(result.uncovered_invariants or result.orphan_invariants)
    if result.drift_detected or has_non_code_drift:
        if is_boundaries_only and result.drift_detected:
            console.print("\n[bold red]✗ ARCHITECTURAL BOUNDARY DRIFT DETECTED:[/bold red]")
        elif result.drift_detected and code_count > 0:
            console.print("\n[bold yellow]⚠️  SPEC-TO-CODE DRIFT DETECTED:[/bold yellow]")
        elif result.drift_detected:
            console.print("\n[bold yellow]⚠️  NON-CODE SPECIFICATION DRIFT DETECTED:[/bold yellow]")
        else:
            console.print("\n[bold red]✗ INVARIANT TRACEABILITY DRIFT DETECTED:[/bold red]")
        for rem in result.remediation_suggestions:
            console.print(f"  [yellow]•[/yellow] {escape(str(rem))}", soft_wrap=True)
        if is_boundaries_only:
            console.print(
                "\n[dim]Tip: Remove the forbidden import(s) or adjust ratchet_baseline in the owning architecture spec.[/dim]"
            )
        else:
            console.print(
                "\n[dim]Tip: Update the impacted living specifications in eidos/ or create a SpecDelta via [bold green]eidos delta create[/bold green].[/dim]"
            )

    if not result.validation_report.is_clean:
        if result.validation_report.schema_errors:
            console.print("\n[bold red]✗ Specification Schema Errors:[/bold red]")
            for p, errs in result.validation_report.schema_errors.items():
                console.print(f"  [red]• {escape(str(p))}:[/red] {escape('; '.join(str(e) for e in errs))}")
        if result.validation_report.broken_references:
            console.print("\n[bold red]✗ Broken Cross-References:[/bold red]")
            for ref in result.validation_report.broken_references:
                console.print(f"  [red]•[/red] {escape(str(ref))}")

    if result.boundary_violations:
        console.print("\n[bold red]✗ Architectural Import Boundary Violations:[/bold red]")
        for bv in result.boundary_violations:
            ev_items = bv.get("evidence") or []
            ev_preview = format_evidence_preview(
                ev_items,
                max_items=5,
                total_evidence=bv.get("total_evidence"),
            )
            ev_str = f" {escape('[' + ev_preview + ']')}" if ev_preview else ""
            console.print(
                f"  [red]• {escape(str(bv['source']))} -> {escape(str(bv['target']))}[/red] ({escape(str(bv['rule']))}): "
                f"observed {bv['observed_imports']} coupling(s), max allowed {bv['max_imports']}{ev_str}",
                soft_wrap=True,
            )

    if result.ratchet_shrink_candidates:
        console.print("\n[bold cyan]→ Ratchet Tightening Opportunities (Advisory):[/bold cyan]")
        for sc in result.ratchet_shrink_candidates:
            console.print(
                f"  [cyan]• {escape(str(sc['source']))} -> {escape(str(sc['target']))}[/cyan] ({escape(str(sc.get('spec_path', '')))}): "
                f"observed {sc['observed_imports']} < max_imports {sc['max_imports']} ({escape(str(sc['action']))})"
            )

    if result.validation_warnings:
        console.print("\n[bold yellow]⚠ Advisory Validation Warnings:[/bold yellow]")
        for warn in result.validation_warnings:
            console.print(f"  [yellow]•[/yellow] {escape(str(warn))}")

    if result.ready_to_apply_deltas:
        console.print("\n[bold yellow]⚠ Open SpecDeltas Ready to Apply (Advisory):[/bold yellow]")
        for rtd in result.ready_to_apply_deltas:
            rtd_id = escape(str(rtd["id"]))
            console.print(
                f"  [yellow]• {rtd_id}[/yellow] ({escape(str(rtd['path']))}, status={escape(str(rtd['status']))}): "
                f"{rtd['verified_mutations']}/{rtd['total_mutations']} mutations verified — "
                f"run [bold green]eidos delta apply {rtd_id}[/bold green]"
            )

    unanalyzed_owned = getattr(result, "unanalyzed_owned_files", []) or []
    if unanalyzed_owned:
        console.print(
            f"\n[bold cyan]→ Unanalyzed Changed Files Inside Owned source_paths ({len(unanalyzed_owned)}, Advisory):[/bold cyan]"
        )
        console.print(
            "  [dim]Eidos does not AST-analyze these file types; review owning specs if behavior or schema changed.[/dim]"
        )
        for uof in unanalyzed_owned[:15]:
            upath = escape(str(uof.get("path") or ""))
            owner_id = escape(str(uof.get("owner_id") or ""))
            owner_name = str(uof.get("owner_name") or "").strip()
            ext = str(uof.get("extension") or "").strip()
            owner_label = f"{owner_id} ({escape(owner_name)})" if owner_name and owner_name != owner_id else owner_id
            ext_badge = f" [dim]{escape('[' + ext + ']')}[/dim]" if ext else ""
            console.print(f"  [cyan]• {upath}[/cyan]{ext_badge} — owned by {owner_label}")
        if len(unanalyzed_owned) > 15:
            console.print(
                f"  [dim]... and {len(unanalyzed_owned) - 15} more ({len(unanalyzed_owned)} total; use --json for full list)[/dim]"
            )

    if result.untouched_consumers:
        console.print("\n[bold cyan]→ Untouched Sibling Consumers to Review (Advisory):[/bold cyan]")
        for uc in result.untouched_consumers[:15]:
            owner_part = f" ({escape(uc['owner'])})" if uc.get("owner") else ""
            via_part = f" via {escape(uc['via'])}" if uc.get("via") else ""
            syms = uc.get("symbols") or []
            if syms:
                sym_preview = ", ".join(syms[:5]) + (f" (+{len(syms) - 5})" if len(syms) > 5 else "")
                sym_part = f" — {escape(sym_preview)}"
            else:
                sym_part = ""
            kinds_badge = escape(f"[{', '.join(uc.get('change_kinds') or [])}]")
            console.print(
                f"  [cyan]• {escape(uc['file'])}:{uc['line']}[/cyan]{owner_part} -> "
                f"{escape(uc['target_file'])}{via_part} {kinds_badge}{sym_part}"
            )
        if len(result.untouched_consumers) > 15:
            console.print(
                f"  [dim]... and {len(result.untouched_consumers) - 15} more (use --json for full list)[/dim]"
            )

    cross_layer_review = getattr(result, "cross_layer_review", [])
    if cross_layer_review:
        console.print("\n[bold cyan]→ Cross-Layer Specs to Review (Advisory):[/bold cyan]")
        for clr in cross_layer_review[:15]:
            tid = escape(str(clr.get("target_id") or ""))
            tpath = escape(str(clr.get("target_path") or ""))
            reason = escape(str(clr.get("reason") or ""))
            trigs = clr.get("triggers") or []
            all_changes: list[str] = []
            for t in trigs:
                for ch in t.get("changes") or []:
                    ch_str = str(ch)
                    if ch_str not in all_changes:
                        all_changes.append(ch_str)
            if all_changes:
                ch_preview = ", ".join(all_changes[:3]) + (
                    f" (+{len(all_changes) - 3})" if len(all_changes) > 3 else ""
                )
                ch_badge = f" [dim]{escape('[' + ch_preview + ']')}[/dim]"
            else:
                ch_badge = ""
            console.print(f"  [cyan]• {tid}[/cyan] ({tpath}) — {reason}{ch_badge}")
        if len(cross_layer_review) > 15:
            console.print(f"  [dim]... and {len(cross_layer_review) - 15} more (use --json for full list)[/dim]")

    if result.affected_memories:
        console.print("\n[bold cyan]→ Team Operational Memories Affected by Diff (Advisory):[/bold cyan]")
        for mem in result.affected_memories[:10]:
            mfresh = str(mem.get("freshness") or "fresh")
            if mfresh in ("stale", "expired"):
                fresh_badge = f"[yellow]{escape(mfresh)}[/yellow]"
            elif mfresh == "unverifiable":
                fresh_badge = f"[dim]{escape(mfresh)}[/dim]"
            else:
                fresh_badge = f"[green]{escape(mfresh)}[/green]"
            mid = escape(str(mem.get("id") or ""))
            msum = escape(str(mem.get("summary") or mem.get("title") or ""))
            console.print(f"  [cyan]• {mid}[/cyan] ({fresh_badge}): {msum}")
            if mfresh != "fresh":
                mreason = str(mem.get("freshness_reason") or "").strip()
                reason_prefix = f"{escape(mreason)} — " if mreason else ""
                console.print(
                    f"    [dim]{reason_prefix}verify via [bold]eidos memory verify {mid}[/bold] "
                    f"or retire via [bold]eidos memory archive {mid}[/bold][/dim]"
                )
        if len(result.affected_memories) > 10:
            console.print(f"  [dim]... and {len(result.affected_memories) - 10} more (use --json for full list)[/dim]")

    if result.affected_tests:
        console.print("\n[bold cyan]→ Affected Tests to Run (Advisory):[/bold cyan]")
        for at in result.affected_tests[:15]:
            tgt = escape(str(at.get("target") or at.get("file") or ""))
            tier = escape(str(at.get("tier") or ""))
            reasons = at.get("reasons") or []
            reason_suffix = f" — {escape(str(reasons[0]))}" if reasons else ""
            console.print(f"  [cyan]• {tgt}[/cyan] [dim]\\[{tier}][/dim]{reason_suffix}")
        if len(result.affected_tests) > 15:
            console.print(f"  [dim]... and {len(result.affected_tests) - 15} more (use --json for full list)[/dim]")

    for sec_line in format_security_impact_lines(getattr(result, "security_impact", None)):
        console.print(sec_line, soft_wrap=True)

    has_advisory_warnings = bool(result.validation_warnings or result.ready_to_apply_deltas)
    if result.is_clean and eff_fail_on_warnings and has_advisory_warnings:
        parts: list[str] = []
        if result.validation_warnings:
            parts.append(f"{len(result.validation_warnings)} advisory validation warning(s)")
        if result.ready_to_apply_deltas:
            parts.append(f"{len(result.ready_to_apply_deltas)} ready-to-apply open SpecDelta(s)")
        console.print(
            f"\n[bold red]✗ Verification Failed (--fail-on-warnings):[/bold red] {' and '.join(parts)} detected."
        )
    elif result.is_clean:
        if is_boundaries_only:
            console.print(
                "\n[bold green]✓ Verification Passed![/bold green] Architectural import boundaries are clean."
            )
        else:
            console.print(
                "\n[bold green]✓ Verification Passed![/bold green] Living specifications and code are synchronized."
            )


def drift_cmd(
    base: str | None = typer.Option(
        None,
        "--base",
        "-b",
        help="Base git reference to compare against (e.g. origin/main, main).",
    ),
    head: str = typer.Option(
        "HEAD",
        "--head",
        help="Head git reference to compare (defaults to HEAD).",
    ),
    uncommitted: bool = typer.Option(
        False,
        "--uncommitted",
        "-u",
        help="Analyze uncommitted working tree and staged changes instead of branch diff.",
    ),
    path: Path | None = workspace_path_option("Path to eidos specifications directory (defaults to ./eidos)."),
    warn_only: bool = typer.Option(
        False,
        "--warn-only/--no-warn-only",
        help="Do not exit with code 1 on drift or validation failures.",
    ),
    fail_on_warnings: bool = typer.Option(
        False,
        "--fail-on-warnings/--no-fail-on-warnings",
        help="Exit with code 1 when advisory validation warnings or ready-to-apply open SpecDeltas are present (unless --warn-only is set).",
    ),
    strict: bool = typer.Option(
        False,
        "--strict/--no-strict",
        help="Treat body-only code changes as drift unless accompanied by a 1-hop spec, active SpecDelta, or test update.",
    ),
    boundaries_only: bool = typer.Option(
        False,
        "--boundaries-only",
        help="Enforce architectural import boundaries and ratchet baselines only (skip spec-coverage, public-surface, contract-parity, and invariant checks).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output raw JSON verification result.",
    ),
):
    """Detect spec-to-code drift, schema validity, and invariant test coverage."""
    from eidos.cli._shared import validate_git_diff_flags

    validate_git_diff_flags(
        uncommitted=uncommitted,
        base=base,
        head=head,
        allow_standalone_head=True,
        json_output=json_output,
        extra_json={"is_clean": False},
    )
    cwd_res = _safe_resolve(Path.cwd())
    explicit_path = is_explicit_cli_path(path)
    try:
        with cli_error_boundary(
            json_output=json_output,
            extra_json={"is_clean": False},
            passthrough=(GitResolutionError,),
        ):
            routed_workspaces, all_projects = route_git_diff_workspaces(
                path,
                base_ref=base,
                head_ref=head,
                uncommitted=uncommitted,
                json_output=json_output,
                strict_config=False,
                reject_symlinks=False,
                allow_multi=True,
                fail_on_git_error=False,
            )
    except GitResolutionError as err:
        err_targets: list[Path | None] = (
            [path]
            if explicit_path
            else (list(discover_workspace_eidos_dirs(cwd_res, head_ref=None if uncommitted else head)) or [path])
        )
        eff_warn_only = _resolve_git_error_warn_only(
            err_targets,
            head=head,
            uncommitted=uncommitted,
            warn_only=warn_only,
        )
        if not eff_warn_only:
            fail_cli(
                str(err),
                json_output=json_output,
                label="Git Resolution Error",
                extra_json={"is_clean": False},
            )
        if json_output:
            echo_json({"error": str(err), "is_clean": False})
        else:
            console.print(f"[bold red]Git Resolution Error:[/bold red] {escape(str(err))}", soft_wrap=True)
        return

    root_eidos = cwd_res / "eidos"
    nested_projects = [p for p in all_projects if p != root_eidos]
    target_eidos_dirs: list[Path] | None = (
        [w.raw_eidos_dir for w in routed_workspaces] if (not explicit_path and nested_projects) else None
    )

    if target_eidos_dirs is not None and len(target_eidos_dirs) > 1:
        project_entries: list[dict[str, Any]] = []
        any_should_fail = False
        for ed in target_eidos_dirs:
            rel_ed = format_rel_eidos_paths([ed], cwd_res)[0]
            try:
                with cli_error_boundary(
                    json_output=json_output,
                    extra_json={"is_clean": False},
                    passthrough=(GitResolutionError,),
                ):
                    res, eff_warn, eff_fail_warn, proj_root, resolved_ed = _evaluate_project_drift(
                        ed,
                        base=base,
                        head=head,
                        uncommitted=uncommitted,
                        warn_only=warn_only,
                        fail_on_warnings=fail_on_warnings,
                        strict=strict,
                        boundaries_only=boundaries_only,
                    )
            except GitResolutionError as err:
                eff_warn = _resolve_git_error_warn_only(
                    [ed],
                    head=head,
                    uncommitted=uncommitted,
                    warn_only=warn_only,
                )
                if not eff_warn:
                    any_should_fail = True
                proj_rel = format_rel_eidos_paths([ed.parent], cwd_res)[0]
                project_entries.append(
                    {
                        "project_root": proj_rel,
                        "eidos_dir": rel_ed,
                        "is_clean": False,
                        "drift_detected": False,
                        "error": str(err),
                    }
                )
                if not json_output:
                    console.print(
                        f"\n[bold magenta]=== Project: {escape(proj_rel)} ({escape(rel_ed)}) ===[/bold magenta]"
                    )
                    console.print(f"[bold red]Git Resolution Error:[/bold red] {escape(str(err))}", soft_wrap=True)
                continue

            proj_root_res = _safe_resolve(proj_root)
            try:
                proj_rel = proj_root_res.relative_to(cwd_res).as_posix()
            except ValueError:
                proj_rel = str(proj_root_res)
            payload = _build_drift_json_payload(res)
            payload["project_root"] = proj_rel
            payload["eidos_dir"] = format_rel_eidos_paths([resolved_ed], cwd_res)[0]
            project_entries.append(payload)

            has_escalatable = bool(res.validation_warnings or res.ready_to_apply_deltas)
            if (not res.is_clean or (eff_fail_warn and has_escalatable)) and not eff_warn:
                any_should_fail = True

            if not json_output:
                console.print(
                    f"\n[bold magenta]=== Project: {escape(proj_rel)} ({escape(payload['eidos_dir'])}) ===[/bold magenta]"
                )
                _render_rich_drift_report(res, eff_fail_warn)

        if json_output:
            agg_data = {
                "is_clean": all(bool(p.get("is_clean")) for p in project_entries),
                "drift_detected": any(bool(p.get("drift_detected")) for p in project_entries),
                "boundaries_only": bool(boundaries_only),
                "monorepo_projects": project_entries,
                "code_files": [
                    prefix_project_path(p["project_root"], f) for p in project_entries for f in p.get("code_files", [])
                ],
                "structural_code_files": [
                    prefix_project_path(p["project_root"], f)
                    for p in project_entries
                    for f in p.get("structural_code_files", [])
                ],
                "body_only_code_files": [
                    prefix_project_path(p["project_root"], f)
                    for p in project_entries
                    for f in p.get("body_only_code_files", [])
                ],
                "spec_files": [
                    prefix_project_path(p["project_root"], f) for p in project_entries for f in p.get("spec_files", [])
                ],
                "delta_files": [
                    prefix_project_path(p["project_root"], f) for p in project_entries for f in p.get("delta_files", [])
                ],
                "test_files": [
                    prefix_project_path(p["project_root"], f) for p in project_entries for f in p.get("test_files", [])
                ],
                "touched_components": list(
                    dict.fromkeys(c for p in project_entries for c in p.get("touched_components", []))
                ),
                "unmapped_code_files": [
                    prefix_project_path(p["project_root"], f)
                    for p in project_entries
                    for f in p.get("unmapped_code_files", [])
                ],
                "validation_errors": [
                    prefix_project_item(p["project_root"], e)
                    for p in project_entries
                    for e in p.get("validation_errors", [])
                ],
                "validation_warnings": [
                    prefix_project_item(p["project_root"], w)
                    for p in project_entries
                    for w in p.get("validation_warnings", [])
                ],
                "uncovered_invariants": [inv for p in project_entries for inv in p.get("uncovered_invariants", [])],
                "orphan_invariants": [
                    {**oi, "project_root": p["project_root"]}
                    for p in project_entries
                    for oi in p.get("orphan_invariants", [])
                ],
                "trivially_covered_files": [
                    {
                        **tcf,
                        "project_root": p["project_root"],
                        "file": prefix_project_path(p["project_root"], str(tcf.get("file") or "")),
                        "owner": (
                            prefix_project_path(p["project_root"], str(tcf.get("owner") or ""))
                            if tcf.get("owner")
                            else ""
                        ),
                        "spec_files": [
                            prefix_project_path(p["project_root"], str(sf)) for sf in (tcf.get("spec_files") or [])
                        ],
                    }
                    for p in project_entries
                    for tcf in p.get("trivially_covered_files", [])
                ],
                "boundary_violations": [
                    {**bv, "project_root": p["project_root"]}
                    for p in project_entries
                    for bv in p.get("boundary_violations", [])
                ],
                "ratchet_shrink_candidates": [
                    {
                        **rsc,
                        "project_root": p["project_root"],
                        "spec_path": (
                            prefix_project_path(p["project_root"], str(rsc.get("spec_path") or ""))
                            if rsc.get("spec_path")
                            else ""
                        ),
                    }
                    for p in project_entries
                    for rsc in p.get("ratchet_shrink_candidates", [])
                ],
                "ready_to_apply_deltas": sorted(
                    [
                        {
                            **rd,
                            "project_root": p["project_root"],
                            "path": prefix_project_path(p["project_root"], str(rd.get("path") or "")),
                        }
                        for p in project_entries
                        for rd in p.get("ready_to_apply_deltas", [])
                    ],
                    key=lambda item: (
                        str(item.get("project_root") or ""),
                        str(item.get("id") or ""),
                        str(item.get("path") or ""),
                    ),
                ),
                "untouched_consumers": sorted(
                    [
                        {
                            **uc,
                            "project_root": p["project_root"],
                            "file": prefix_project_path(p["project_root"], str(uc.get("file") or "")),
                            "target_file": prefix_project_path(p["project_root"], str(uc.get("target_file") or "")),
                            "via": (prefix_project_path(p["project_root"], str(uc["via"])) if uc.get("via") else None),
                        }
                        for p in project_entries
                        for uc in p.get("untouched_consumers", [])
                    ],
                    key=lambda item: (
                        str(item.get("project_root") or ""),
                        str(item.get("target_file") or ""),
                        str(item.get("file") or ""),
                        int(item.get("line") or 0),
                    ),
                ),
                "affected_memories": sorted(
                    [
                        {
                            **am,
                            "project_root": p["project_root"],
                            "relative_path": prefix_project_path(p["project_root"], str(am.get("relative_path") or "")),
                            "matched_paths": [
                                prefix_project_path(p["project_root"], str(mp))
                                for mp in (am.get("matched_paths") or [])
                            ],
                        }
                        for p in project_entries
                        for am in p.get("affected_memories", [])
                    ],
                    key=lambda item: (str(item.get("project_root") or ""), str(item.get("id") or "")),
                ),
                "unanalyzed_owned_files": sorted(
                    [
                        {
                            **uof,
                            "project_root": p["project_root"],
                            "path": prefix_project_path(p["project_root"], str(uof.get("path") or "")),
                        }
                        for p in project_entries
                        for uof in p.get("unanalyzed_owned_files", [])
                    ],
                    key=lambda item: (str(item.get("path") or ""), str(item.get("owner_id") or "")),
                ),
                "remediation_suggestions": [
                    prefix_project_item(p["project_root"], r)
                    for p in project_entries
                    for r in p.get("remediation_suggestions", [])
                ],
                "cross_layer_review": sorted(
                    [
                        {
                            **clr,
                            "project_root": p["project_root"],
                            "target_path": prefix_project_path(p["project_root"], str(clr.get("target_path") or "")),
                            "triggers": [
                                {
                                    **t,
                                    "spec_path": prefix_project_path(p["project_root"], str(t.get("spec_path") or "")),
                                }
                                for t in (clr.get("triggers") or [])
                            ],
                        }
                        for p in project_entries
                        for clr in p.get("cross_layer_review", [])
                    ],
                    key=lambda item: (
                        CROSS_LAYER_REL_PRIORITY.get(str(item.get("relationship") or ""), 99),
                        str(item.get("project_root") or ""),
                        str(item.get("target_id") or ""),
                    ),
                ),
                "affected_tests": sorted(
                    [
                        {
                            **at,
                            "project_root": p["project_root"],
                            "file": prefix_project_path(p["project_root"], str(at.get("file") or "")),
                            "target": (
                                f"{prefix_project_path(p['project_root'], str(at.get('file') or ''))}::{at['test_name']}"
                                if at.get("test_name")
                                else prefix_project_path(
                                    p["project_root"], str(at.get("target") or at.get("file") or "")
                                )
                            ),
                            "triggered_by": [
                                prefix_project_path(p["project_root"], str(tb)) for tb in (at.get("triggered_by") or [])
                            ],
                        }
                        for p in project_entries
                        for at in p.get("affected_tests", [])
                    ],
                    key=lambda item: (
                        item["tier_rank"] if isinstance(item.get("tier_rank"), int) else 99,
                        str(item.get("file") or ""),
                        str(item.get("target") or ""),
                    ),
                ),
                "analysis_coverage": _merge_monorepo_analysis_coverage(project_entries),
                "security_impact": aggregate_monorepo_security_impact(project_entries, prefix_path=prefix_project_path),
            }
            echo_json(agg_data)

        if any_should_fail:
            raise typer.Exit(code=1)
        return

    eidos_dir = target_eidos_dirs[0] if target_eidos_dirs else routed_workspaces[0].raw_eidos_dir
    _validate_drift_eidos_dir(
        eidos_dir,
        head=head,
        uncommitted=uncommitted,
        json_output=json_output,
        explicit_path=explicit_path,
    )
    routed_subproject = bool(target_eidos_dirs and target_eidos_dirs[0] != (cwd_res / "eidos"))
    try:
        with cli_error_boundary(
            json_output=json_output,
            extra_json={"is_clean": False},
            passthrough=(GitResolutionError,),
        ):
            result, eff_warn_only, eff_fail_on_warnings, repo_root, resolved_eidos = _evaluate_project_drift(
                eidos_dir,
                base=base,
                head=head,
                uncommitted=uncommitted,
                warn_only=warn_only,
                fail_on_warnings=fail_on_warnings,
                strict=strict,
                boundaries_only=boundaries_only,
            )
    except GitResolutionError as err:
        eff_warn_only = _resolve_git_error_warn_only(
            [eidos_dir],
            head=head,
            uncommitted=uncommitted,
            warn_only=warn_only,
        )
        if not eff_warn_only:
            fail_cli(
                str(err),
                json_output=json_output,
                label="Git Resolution Error",
                extra_json={"is_clean": False},
            )
        if json_output:
            echo_json({"error": str(err), "is_clean": False})
        else:
            console.print(f"[bold red]Git Resolution Error:[/bold red] {escape(str(err))}", soft_wrap=True)
        return

    if json_output:
        data = _build_drift_json_payload(result)
        if routed_subproject:
            repo_root_res = _safe_resolve(repo_root)
            try:
                data["project_root"] = repo_root_res.relative_to(cwd_res).as_posix()
            except ValueError:
                data["project_root"] = str(repo_root_res)
            data["eidos_dir"] = format_rel_eidos_paths([resolved_eidos], cwd_res)[0]
        echo_json(data)
    else:
        if routed_subproject:
            rel_ed = format_rel_eidos_paths([resolved_eidos], cwd_res)[0]
            console.print(f"[dim]Auto-routed to monorepo sub-project: {escape(rel_ed)}[/dim]\n")
        _render_rich_drift_report(result, eff_fail_on_warnings)

    has_escalatable_advisories = bool(result.validation_warnings or result.ready_to_apply_deltas)
    if (not result.is_clean or (eff_fail_on_warnings and has_escalatable_advisories)) and not eff_warn_only:
        raise typer.Exit(code=1)


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("drift", rich_help_panel=PANEL_GOVERNANCE)(drift_cmd)
