"""Installation and workspace health diagnostics (`eidos doctor`)."""

import contextlib
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import typer
from rich.markup import escape
from rich.table import Table

import eidos
from eidos.cli._shared import (
    PANEL_SETUP,
    _safe_exists,
    _safe_is_dir,
    _safe_is_file,
    _safe_is_symlink,
    _safe_resolve,
    cli_error_boundary,
    console,
    echo_json,
    fail_cli,
    get_global_cli_path,
    workspace_path_option,
)
from eidos.cli._workspace import has_eidos_markers, resolve_cli_workspace
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.lifecycle.delta_engine import is_delta_ready_to_apply, list_deltas
from eidos.core.lifecycle.memory import _has_memory_targets, list_memories
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import CONFIG_FILENAME
from eidos.core.workspace.project import _has_symlink_loop, find_git_root
from eidos.plugin.managed_block import _find_unclosed_eof_fence, is_managed_block_opted_out, read_managed_block
from eidos.plugin.version import (
    check_cli_update_status,
    check_plugin_version_status,
    has_eidos_skills_lock_entry,
    has_installed_eidos_skill,
)


def _check_onboarding_governance(plugin_root: Path) -> dict[str, Any]:
    """Verify root AGENTS.md managed-block integrity when Agent Skills or skills-lock.json are present."""
    agents_path = plugin_root / "AGENTS.md"
    onboarding_expected = has_eidos_skills_lock_entry(plugin_root) or has_installed_eidos_skill(plugin_root)

    if not onboarding_expected:
        agents_md_ok = True
        agents_md_status = "not_installed"
        detail = "No Agent Skills installed"
    elif _safe_is_symlink(agents_path):
        agents_md_ok = False
        agents_md_status = "symlink"
        detail = (
            f"Root AGENTS.md ({agents_path}) is a symbolic link; "
            "replace it with a regular file and run 'eidos init --force'"
        )
    elif is_managed_block_opted_out(agents_path, "agents-md"):
        agents_md_ok = True
        agents_md_status = "opted_out"
        detail = f"Opted out via <!-- eidos:agents-md off --> ({agents_path})"
    elif not _safe_is_file(agents_path):
        agents_md_ok = False
        agents_md_status = "missing_file"
        detail = f"Missing root AGENTS.md ({agents_path}); run 'eidos init --force' to restore"
    else:
        try:
            block = read_managed_block(agents_path, "agents-md")
        except (ValueError, OSError, UnicodeDecodeError) as exc:
            agents_md_ok = False
            agents_md_status = "malformed"
            detail = (
                f"Malformed AGENTS.md managed block ({exc}); repair or remove the broken markers in AGENTS.md manually"
            )
        else:
            if block is None or not block.inner.strip():
                unclosed_fence = None
                if block is None:
                    with contextlib.suppress(OSError, UnicodeDecodeError):
                        unclosed_fence = _find_unclosed_eof_fence(agents_path.read_text(encoding="utf-8-sig"))
                if unclosed_fence is not None:
                    fence_char, fence_len, fence_line = unclosed_fence
                    agents_md_ok = False
                    agents_md_status = "malformed"
                    detail = (
                        f"Unclosed fenced code block ({fence_char * fence_len} at line {fence_line}) in {agents_path} "
                        "extends to EOF; close the fence and re-run 'eidos init'"
                    )
                else:
                    agents_md_ok = False
                    agents_md_status = "missing_block"
                    detail = (
                        f"Missing or wiped Eidos managed block in {agents_path}; run 'eidos init --force' to restore"
                    )
            else:
                agents_md_ok = True
                agents_md_status = "valid"
                detail = f"Managed block intact ({agents_path})"

    return {
        "ok": agents_md_ok,
        "status": agents_md_status,
        "expected": onboarding_expected,
        "path": str(agents_path),
        "agents_md_ok": agents_md_ok,
        "detail": detail,
    }


def _detect_eidos_dir_access_issue(eidos_dir: Path) -> str | None:
    """Return an error diagnostic when ``eidos_dir`` exists as a non-directory or is unreadable/unsearchable."""
    try:
        st = eidos_dir.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f"Specifications directory '{eidos_dir}' is unreadable ({exc})"
    if not stat.S_ISDIR(st.st_mode):
        return f"Specifications path '{eidos_dir}' exists but is not a directory"
    try:
        with os.scandir(eidos_dir) as it:
            next(it, None)
        with contextlib.suppress(FileNotFoundError):
            (eidos_dir / "system.md").stat()
    except OSError as exc:
        return f"Specifications directory '{eidos_dir}' is unreadable ({exc})"
    return None


def _check_open_deltas(
    eidos_dir: Path,
    specs_exist: bool,
    *,
    schema_error_paths: list[str] | tuple[str, ...] | set[str] | None = None,
) -> dict[str, Any]:
    """Detect open SpecDeltas that satisfy all apply_delta preconditions on disk (advisory, non-blocking)."""
    if not specs_exist or not _safe_is_dir(eidos_dir / "deltas"):
        return {
            "ok": True,
            "status": "clean",
            "active_count": 0,
            "ready_to_apply": [],
            "detail": "No open SpecDeltas",
        }
    active_deltas = list_deltas(eidos_dir, status_filter="active", include_archived=False)
    ready_to_apply: list[str] = []
    for delta in active_deltas:
        delta_id = str(delta.get("id") or "")
        delta_target = str(delta.get("path") or delta_id)
        if not delta_target:
            continue
        ready_item = is_delta_ready_to_apply(
            eidos_dir,
            delta_target,
            delta_rel_path=str(delta.get("relative_path") or ""),
            delta_status=str(delta.get("status") or "proposed"),
            schema_error_paths=schema_error_paths,
        )
        if ready_item is not None:
            ready_to_apply.append(str(ready_item["id"]) or delta_id or Path(delta_target).stem)
    if ready_to_apply:
        sample = ", ".join(ready_to_apply[:3])
        suffix = f" (+{len(ready_to_apply) - 3} more)" if len(ready_to_apply) > 3 else ""
        return {
            "ok": True,
            "status": "ready_to_apply",
            "active_count": len(active_deltas),
            "ready_to_apply": ready_to_apply,
            "detail": (
                f"{len(ready_to_apply)} open SpecDelta(s) already verified on disk "
                f"({sample}{suffix}); run 'eidos delta apply <ID>'"
            ),
        }
    if active_deltas:
        return {
            "ok": True,
            "status": "in_progress",
            "active_count": len(active_deltas),
            "ready_to_apply": [],
            "detail": f"{len(active_deltas)} active SpecDelta(s) in progress",
        }
    return {
        "ok": True,
        "status": "clean",
        "active_count": 0,
        "ready_to_apply": [],
        "detail": "No open SpecDeltas",
    }


def _check_team_memories(eidos_dir: Path, specs_exist: bool) -> dict[str, Any]:
    """Report non-blocking advisory health summary of active team operational memories under eidos/memory/."""
    mem_dir = eidos_dir / "memory"
    if not specs_exist or not _safe_is_dir(mem_dir) or _safe_is_symlink(mem_dir):
        return {
            "ok": True,
            "status": "empty",
            "total_active": 0,
            "fresh": 0,
            "stale": 0,
            "expired": 0,
            "unverifiable": 0,
            "untargeted": 0,
            "detail": "No active team memories (capture gotchas via 'eidos memory add')",
        }

    try:
        entries = list_memories(eidos_dir, status="active", include_archived=False, include_freshness=True)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        return {
            "ok": True,
            "status": "unavailable",
            "total_active": 0,
            "fresh": 0,
            "stale": 0,
            "expired": 0,
            "unverifiable": 0,
            "untargeted": 0,
            "detail": f"Unable to inspect team memories ({exc})",
        }
    total_active = len(entries)
    if total_active == 0:
        return {
            "ok": True,
            "status": "empty",
            "total_active": 0,
            "fresh": 0,
            "stale": 0,
            "expired": 0,
            "unverifiable": 0,
            "untargeted": 0,
            "detail": "No active team memories (capture gotchas via 'eidos memory add')",
        }

    fresh = sum(1 for e in entries if e.get("freshness") == "fresh")
    stale = sum(1 for e in entries if e.get("freshness") == "stale")
    expired = sum(1 for e in entries if e.get("freshness") == "expired")
    unverifiable = sum(1 for e in entries if e.get("freshness") == "unverifiable")
    untargeted = sum(1 for e in entries if not _has_memory_targets(e))
    needs_review = stale + expired + unverifiable

    if needs_review > 0:
        parts = [f"{fresh} fresh"]
        if stale:
            parts.append(f"{stale} stale")
        if expired:
            parts.append(f"{expired} expired")
        if unverifiable:
            parts.append(f"{unverifiable} unverifiable")
        untargeted_suffix = f"; {untargeted} untargeted/global" if untargeted else ""
        return {
            "ok": True,
            "status": "needs_review",
            "total_active": total_active,
            "fresh": fresh,
            "stale": stale,
            "expired": expired,
            "unverifiable": unverifiable,
            "untargeted": untargeted,
            "detail": (
                f"{total_active} active ({', '.join(parts)}{untargeted_suffix}) "
                "— run 'eidos memory audit' or 'eidos memory verify <ID>'"
            ),
        }

    detail = f"{total_active} active ({fresh} fresh)"
    if untargeted:
        detail = (
            f"{total_active} active ({fresh} fresh; {untargeted} untargeted/global — "
            "run 'eidos memory audit' to anchor component-specific notes)"
        )
    return {
        "ok": True,
        "status": "clean",
        "total_active": total_active,
        "fresh": fresh,
        "stale": 0,
        "expired": 0,
        "unverifiable": 0,
        "untargeted": untargeted,
        "detail": detail,
    }


_DOCTOR_SEMANTIC_BADGES: dict[str, str] = {
    "ready": "[bold green]PASS[/bold green]",
    "syncing": "[bold cyan]SYNCING[/bold cyan]",
    "stale": "[bold yellow]WARN[/bold yellow]",
    "incomplete": "[bold yellow]WARN[/bold yellow]",
    "not_synced": "[yellow]NOT SYNCED[/yellow]",
    "disabled": "[dim]DISABLED[/dim]",
    "not_provisioned": "[dim]OPTIONAL[/dim]",
    "not_installed": "[dim]OPTIONAL[/dim]",
}


def _check_semantic_index(sem_info: dict[str, Any] | None, repo_root: Path) -> dict[str, Any]:
    """Report non-blocking advisory health summary of the optional semantic embedding index."""
    _ = repo_root
    if not isinstance(sem_info, dict):
        return {
            "ok": True,
            "status": "unavailable",
            "state": None,
            "detail": "Index not initialized",
        }
    state = str(sem_info.get("state") or "unknown")
    fresh = int(sem_info.get("fresh_entities") or 0)
    total_emb = int(sem_info.get("total_embeddable_entities") or 0)
    stale = int(sem_info.get("stale_or_missing_entities") or 0)
    raw_max_inline = sem_info.get("max_inline_refresh")
    max_inline = int(raw_max_inline) if raw_max_inline is not None else 10
    stale_hint = (
        "refreshes inline on next semantic query or 'eidos index semantic sync'"
        if max_inline > 0 and stale <= max_inline
        else "run 'eidos index semantic sync'"
    )
    details = {
        "ready": f"READY ({fresh}/{total_emb} fresh)",
        "syncing": f"SYNCING ({fresh}/{total_emb} fresh, {stale} pending)",
        "stale": f"STALE ({fresh}/{total_emb} fresh, {stale} stale — {stale_hint})",
        "incomplete": f"INCOMPLETE ({fresh}/{total_emb} fresh — run 'eidos index semantic sync')",
        "not_synced": f"Model ready (0/{total_emb} embedded — run 'eidos index semantic sync')",
        "not_provisioned": "Runtime installed — run 'eidos index semantic setup'",
        "not_installed": "Optional (FTS5 BM25 only; install 'eidos-ai[semantic]')",
        "disabled": "Disabled via eidos.yaml (context.semantic.enabled: false)",
    }
    return {
        "ok": True,
        "status": state,
        "state": state,
        "detail": details.get(state, state),
    }


def doctor_cmd(
    path: Path | None = workspace_path_option("Path to project or eidos directory (defaults to current directory)."),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Output machine-readable JSON diagnostics report.",
    ),
):
    """Run health checks on the Eidos CLI installation, Git repository, living specs, index, and agent plugin."""
    ws = resolve_cli_workspace(
        path,
        json_output=json_output,
        strict_config=False,
        require_eidos=False,
        reject_symlinks=False,
        fallback_start=path or get_global_cli_path() or Path.cwd(),
    )
    explicit_raw = path if path is not None else get_global_cli_path()
    if ws.symlink_error is None and explicit_raw is not None:
        if not _safe_exists(explicit_raw):
            fail_cli(f"Directory '{explicit_raw}' not found.", json_output=json_output)
        if not _safe_is_dir(explicit_raw):
            fail_cli(f"Path '{explicit_raw}' is not a directory.", json_output=json_output)
    raw_eidos = ws.raw_eidos_dir
    config_repo_root = ws.config_repo_root
    eidos_dir = ws.eidos_dir
    repo_root = ws.repo_root
    has_eidos_symlink_issue = ws.symlink_error is not None

    path_bin = shutil.which("eidos")
    venv_bin = _safe_resolve(Path(sys.executable)).parent / ("eidos.exe" if sys.platform == "win32" else "eidos")
    eidos_bin = path_bin or (str(venv_bin) if _safe_is_file(venv_bin) else sys.executable)
    cli_on_path = bool(path_bin)
    cli_ok = bool(eidos_bin)

    git_probe_dirs: list[Path] = [repo_root]
    probe_extra = explicit_raw if explicit_raw is not None else Path.cwd()
    if ".git" in probe_extra.parts and _safe_resolve(probe_extra) != _safe_resolve(repo_root):
        git_probe_dirs.append(probe_extra)

    git_ok = True
    try:
        for probe_dir in git_probe_dirs:
            res = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=str(probe_dir),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res.returncode != 0 or res.stdout.strip() != "true":
                git_ok = False
                break
    except OSError:
        git_ok = False

    cfg_path = ws.config_path
    repo_cfg = ws.config
    cfg_errors = list(ws.config_errors)
    if cfg_errors:
        cfg_status = "invalid"
        cfg_ok = False
        cfg_detail = "; ".join(cfg_errors)
    elif cfg_path is not None:
        cfg_status = "valid"
        cfg_ok = True
        rel_cfg = str(cfg_path.relative_to(repo_root)) if cfg_path.is_relative_to(repo_root) else str(cfg_path)
        cfg_detail = f"Valid configuration ({rel_cfg})"
    else:
        cfg_status = "absent"
        cfg_ok = True
        cfg_detail = "Not configured (using built-in defaults; optional: run 'eidos config init')"
    repo_config_check = {
        "ok": cfg_ok,
        "status": cfg_status,
        "path": str(cfg_path) if cfg_path is not None else str(eidos_dir / CONFIG_FILENAME),
        "errors": list(cfg_errors),
        "detail": cfg_detail,
    }

    with cli_error_boundary(json_output=json_output):
        eidos_dir_access_issue = (
            None
            if (has_eidos_symlink_issue or _has_symlink_loop(raw_eidos))
            else _detect_eidos_dir_access_issue(eidos_dir)
        )
        has_eidos_dir_issue = has_eidos_symlink_issue or (eidos_dir_access_issue is not None)
        specs_exist = (not has_eidos_dir_issue) and (not _has_symlink_loop(raw_eidos)) and has_eidos_markers(eidos_dir)
        safe_specs_exist = specs_exist
        specs_valid = False
        total_specs = 0
        valid_specs = 0
        invalid_specs = 0
        schema_error_count = 0
        broken_reference_count = 0
        warning_count = 0
        schema_error_paths: tuple[str, ...] | None = None
        if safe_specs_exist:
            from eidos.core.workspace.project import resolve_workspace_context

            doc_ws = resolve_workspace_context(
                eidos_dir=eidos_dir,
                repo_root=config_repo_root,
                repo_config=repo_cfg,
                compute_nested_prefixes=False,
            )
            val_report = SpecValidator().validate_directory(eidos_dir, workspace=doc_ws)
            specs_valid = val_report.is_clean
            total_specs = val_report.total_docs
            valid_specs = val_report.valid_docs
            invalid_specs = val_report.invalid_docs
            schema_error_count = sum(len(errs) for errs in val_report.schema_errors.values())
            broken_reference_count = len(val_report.broken_references)
            warning_count = len(val_report.warnings)
            schema_error_paths = tuple(val_report.schema_errors.keys())

        if has_eidos_symlink_issue and ws.symlink_error is not None:
            living_specs_detail = ws.symlink_error
        elif eidos_dir_access_issue is not None:
            living_specs_detail = eidos_dir_access_issue
        elif not specs_exist:
            living_specs_detail = "Run 'eidos init' to initialize"
        elif specs_valid:
            living_specs_detail = f"{valid_specs}/{total_specs} valid specs in {eidos_dir}"
            if warning_count > 0:
                living_specs_detail += f" ({warning_count} warning(s))"
        else:
            failure_parts: list[str] = []
            if schema_error_count > 0:
                failure_parts.append(f"{schema_error_count} schema error(s)")
            if broken_reference_count > 0:
                failure_parts.append(f"{broken_reference_count} broken reference(s)")
            fallback = f"{invalid_specs} invalid spec(s)" if invalid_specs > 0 else "validation failed"
            summary = ", ".join(failure_parts) or fallback
            living_specs_detail = (
                f"{valid_specs}/{total_specs} valid specs in {eidos_dir} — {summary}; run 'eidos validate'"
            )

        db_path = eidos_dir / ".cache" / "index.db"
        index_ok = False
        index_entities = 0
        semantic_info: dict[str, Any] | None = None
        if safe_specs_exist:
            try:
                idx = get_architectural_index(repo_root=repo_root, eidos_dir=eidos_dir)
                st = idx.get_index_status()
                index_ok = True
                index_entities = st.get("total_entities", 0)
                sem_raw = st.get("semantic")
                if isinstance(sem_raw, dict):
                    semantic_info = sem_raw
            except (OSError, RuntimeError, sqlite3.Error):
                index_ok = False

        plugin_root = find_git_root(repo_root) or repo_root
        plugin_status = check_plugin_version_status(project_dir=plugin_root)
        agent_plugin_status = str(plugin_status.get("status") or "not_installed")
        plugin_installed = agent_plugin_status != "not_installed"
        agent_plugin_ok = agent_plugin_status not in ("outdated", "cli_too_old", "invalid")
        agents_md_check = _check_onboarding_governance(plugin_root)
        open_deltas_check = _check_open_deltas(eidos_dir, safe_specs_exist, schema_error_paths=schema_error_paths)
        team_memories_check = _check_team_memories(eidos_dir, safe_specs_exist)
        semantic_index_check = _check_semantic_index(semantic_info, repo_root)
        cli_update = (
            check_cli_update_status() if repo_cfg.doctor.updates_check else check_cli_update_status(allow_network=False)
        )

    checks = {
        "cli_binary": {
            "ok": cli_ok,
            "on_path": cli_on_path,
            "eidos_bin": eidos_bin,
            "version": eidos.__version__,
        },
        "cli_update": {
            "ok": True,
            "status": cli_update.get("status"),
            "installed_version": cli_update.get("installed_version"),
            "latest_version": cli_update.get("latest_version"),
            "update_available": bool(cli_update.get("update_available")),
            "upgrade_command": cli_update.get("upgrade_command"),
        },
        "git_repository": {
            "ok": git_ok,
            "repo_root": str(repo_root),
        },
        "repo_config": repo_config_check,
        "living_specs": {
            "ok": safe_specs_exist and specs_valid,
            "exists": specs_exist,
            "valid": specs_valid,
            "valid_docs": valid_specs,
            "total_docs": total_specs,
            "invalid_docs": invalid_specs,
            "schema_error_count": schema_error_count,
            "broken_reference_count": broken_reference_count,
            "warning_count": warning_count,
            "eidos_dir": str(eidos_dir),
            "detail": living_specs_detail,
        },
        "knowledge_graph_index": {
            "ok": index_ok,
            "db_path": str(db_path),
            "total_entities": index_entities,
        },
        "agent_plugin": {
            "ok": agent_plugin_ok,
            "installed": plugin_installed,
            "status": agent_plugin_status,
            "expected_version": plugin_status.get("expected_version"),
            "installed_version": plugin_status.get("installed_version"),
            "min_cli_version": plugin_status.get("min_cli_version"),
            "cli_version": plugin_status.get("cli_version"),
            "skill_path": plugin_status.get("skill_path"),
            "status_text": plugin_status.get("status_text"),
            "agents_md_ok": agents_md_check["agents_md_ok"],
        },
        "agents_md": agents_md_check,
        "open_deltas": open_deltas_check,
        "team_memories": team_memories_check,
        "semantic_index": semantic_index_check,
    }
    overall_ok = (
        cli_ok
        and git_ok
        and checks["repo_config"]["ok"]
        and not has_eidos_dir_issue
        and (not specs_exist or (specs_valid and index_ok))
        and checks["agent_plugin"]["ok"]
        and checks["agents_md"]["ok"]
    )

    if json_output:
        echo_json({"healthy": overall_ok, "checks": checks})
        if not overall_ok:
            raise typer.Exit(code=1)
        return

    table = Table(title="Eidos Environment & Workspace Doctor", show_header=True, header_style="bold cyan")
    table.add_column("Check", style="bold white")
    table.add_column("Status", justify="center")
    table.add_column("Details", style="dim")

    table.add_row(
        "CLI Binary on PATH",
        "[bold green]PASS[/bold green]" if cli_on_path else "[bold yellow]WARN[/bold yellow]",
        escape(
            f"{eidos_bin} (v{eidos.__version__})"
            if cli_on_path
            else f"Active via virtualenv/interpreter ({eidos_bin}); not on global PATH (v{eidos.__version__})"
        ),
    )
    update_status = cli_update.get("status")
    table.add_row(
        "CLI Update Check",
        "[bold green]PASS[/bold green]"
        if update_status in ("up_to_date", "newer")
        else ("[bold yellow]WARN[/bold yellow]" if update_status == "update_available" else "[dim]SKIPPED[/dim]"),
        escape(str(cli_update.get("status_text") or f"Installed: v{eidos.__version__}")),
    )
    table.add_row(
        "Git Repository",
        "[bold green]PASS[/bold green]" if git_ok else "[bold red]FAIL[/bold red]",
        escape(str(repo_root)),
    )
    if cfg_status == "invalid":
        cfg_badge = "[bold red]FAIL[/bold red]"
    elif cfg_status == "valid":
        cfg_badge = "[bold green]PASS[/bold green]"
    else:
        cfg_badge = "[dim]ABSENT[/dim]"
    table.add_row(
        "Repo Configuration",
        cfg_badge,
        escape(str(cfg_detail)),
    )
    table.add_row(
        "Living Specifications",
        "[bold red]FAIL[/bold red]"
        if has_eidos_dir_issue
        else (
            "[bold green]PASS[/bold green]"
            if (specs_exist and specs_valid)
            else ("[bold yellow]UNINITIALIZED[/bold yellow]" if not specs_exist else "[bold red]FAIL[/bold red]")
        ),
        escape(str(living_specs_detail)),
    )
    table.add_row(
        "SQLite Knowledge Graph",
        "[bold green]PASS[/bold green]" if index_ok else "[bold yellow]WARN[/bold yellow]",
        escape(
            f"{index_entities} entities indexed ({db_path.relative_to(repo_root) if db_path.is_relative_to(repo_root) else db_path})"
        ),
    )
    if agent_plugin_status == "up_to_date":
        plugin_badge = "[bold green]PASS[/bold green]"
        plugin_details = (
            f"Installed: v{plugin_status.get('installed_version')} / Expected: v{plugin_status.get('expected_version')} "
            f"({plugin_status.get('skill_path')})"
        )
    elif agent_plugin_status == "not_installed":
        plugin_badge = "[dim]NOT INSTALLED[/dim]"
        plugin_details = (
            "Optional: Run 'npx skills add mchawa/eidos' (or 'uvx npx-skills add mchawa/eidos' without Node)"
        )
    elif agent_plugin_status == "newer":
        plugin_badge = "[bold yellow]NEWER[/bold yellow]"
        plugin_details = str(plugin_status.get("status_text") or "")
    elif agent_plugin_status in ("outdated", "cli_too_old", "invalid"):
        plugin_badge = f"[bold red]{escape(agent_plugin_status.upper())}[/bold red]"
        plugin_details = str(plugin_status.get("status_text") or "")
    else:
        plugin_badge = f"[bold yellow]{escape(agent_plugin_status.upper())}[/bold yellow]"
        plugin_details = str(plugin_status.get("status_text") or "")

    table.add_row(
        "Agent Skill Status",
        plugin_badge,
        escape(plugin_details),
    )

    if not agents_md_check["ok"]:
        onboarding_badge = "[bold red]FAIL[/bold red]"
    elif agents_md_check["status"] == "not_installed":
        onboarding_badge = "[dim]NOT INSTALLED[/dim]"
    elif agents_md_check["status"] == "opted_out":
        onboarding_badge = "[dim]OPTED OUT[/dim]"
    else:
        onboarding_badge = "[bold green]PASS[/bold green]"

    table.add_row(
        "Onboarding Governance",
        onboarding_badge,
        escape(str(agents_md_check["detail"])),
    )

    deltas_badge = (
        "[bold yellow]WARN[/bold yellow]"
        if open_deltas_check["status"] == "ready_to_apply"
        else "[bold green]PASS[/bold green]"
    )
    table.add_row(
        "Open SpecDeltas",
        deltas_badge,
        escape(str(open_deltas_check["detail"])),
    )

    mem_status = team_memories_check["status"]
    if mem_status == "needs_review":
        mem_badge = "[bold yellow]WARN[/bold yellow]"
    elif mem_status == "empty":
        mem_badge = "[dim]EMPTY[/dim]"
    elif mem_status == "unavailable":
        mem_badge = "[dim]UNAVAILABLE[/dim]"
    else:
        mem_badge = "[bold green]PASS[/bold green]"
    table.add_row(
        "Team Memories",
        mem_badge,
        escape(str(team_memories_check["detail"])),
    )

    sem_chk_status = str(semantic_index_check.get("status") or "unavailable")
    sem_badge = _DOCTOR_SEMANTIC_BADGES.get(sem_chk_status, "[dim]SKIPPED[/dim]")
    table.add_row(
        "Semantic Index",
        sem_badge,
        escape(str(semantic_index_check["detail"])),
    )

    console.print(table)
    if not overall_ok:
        raise typer.Exit(code=1)


def register(app: typer.Typer) -> None:
    """Attach the root-level commands owned by this module to the root Typer app."""
    app.command("doctor", rich_help_panel=PANEL_SETUP)(doctor_cmd)
