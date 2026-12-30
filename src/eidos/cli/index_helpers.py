"""Shared helpers, workspace/index openers, and monkeypatch-safe facade hooks for ``eidos index`` commands."""

import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar, cast

from rich.markup import escape

from eidos.cli._shared import (
    _escape_glob_brackets,
    _glob_with_py312_recursive_star,
    _has_cli_glob_magic,
    _safe_exists,
    _safe_is_file,
    _safe_resolve,
    console,
    is_explicit_cli_path,
    normalize_cli_repo_paths,
)
from eidos.cli._workspace import (
    CliWorkspace,
    format_rel_eidos_paths,
    resolve_cli_workspace,
    route_git_diff_workspaces,
)
from eidos.core.index.graph.graph_index import get_architectural_index
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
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
_FACADE_DEFAULTS: dict[str, Any] = {}


def _resolve_facade(name: str, local_val: _T) -> _T:
    """Resolve ``name`` honoring monkeypatches applied to ``eidos.cli.index_commands`` or the caller module."""
    facade = sys.modules.get("eidos.cli.index_commands")
    default_val = _FACADE_DEFAULTS.get(name, local_val)
    if facade is not None:
        facade_val = getattr(facade, name, default_val)
        if facade_val is not default_val:
            return cast(_T, facade_val)
    return local_val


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
            if _safe_exists(base / as_posix):
                return False
    return True


def _nested_subproject_hints(path: Path | None) -> list[str]:
    """Return formatted nested sub-project eidos/ paths when invoked from a monorepo root without --path."""
    if is_explicit_cli_path(path):
        return []
    nested = [sub / "eidos" for sub in discover_nested_subproject_roots(Path.cwd(), recursive=True)]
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
    _resolve_facade("console", console).print(
        f"{prefix}[dim]Tip: Nested monorepo sub-projects also exist ({escape(', '.join(nested_hints))}) — {escape(action_hint)}.[/dim]"
    )


def _resolve_index_workspace(
    path: Path | None,
    *,
    hint_files: list[str] | None = None,
    json_output: bool = False,
) -> CliWorkspace:
    """Resolve the active workspace for index commands and fail closed when missing, symlinked, or misconfigured."""
    resolver = _resolve_facade("resolve_cli_workspace", resolve_cli_workspace)
    if resolver is not resolve_cli_workspace:
        return resolver(
            path,
            hint_files=hint_files,
            json_output=json_output,
            strict_config=True,
            require_exists=True,
        )
    return resolve_cli_workspace(
        path,
        hint_files=hint_files,
        json_output=json_output,
        strict_config=True,
        require_exists=True,
    )


def _open_cli_index(ws: CliWorkspace) -> Any:
    """Open ``ArchitecturalIndex`` scoped explicitly to ``(ws.repo_root, ws.eidos_dir)``."""
    resolved_eidos = _safe_resolve(ws.eidos_dir)
    resolved_root = _safe_resolve(ws.repo_root)
    factory = _resolve_facade("get_architectural_index", get_architectural_index)
    if factory is _DEFAULT_GET_ARCHITECTURAL_INDEX:
        return factory(repo_root=resolved_root, eidos_dir=resolved_eidos)
    try:
        return factory(repo_root=resolved_root, eidos_dir=resolved_eidos)
    except TypeError:
        return factory(eidos_dir=resolved_eidos)


def _run_with_semantic_progress(
    mode: str,
    *,
    json_output: bool,
    fn: Callable[[Callable[[dict[str, Any]], None] | None], _T],
) -> _T:
    """Execute ``fn(progress_cb)`` inside ``_semantic_cli_progress`` when human Rich output is enabled."""
    from eidos.core.index.semantic import _semantic_cli_progress

    active_console = _resolve_facade("console", console)
    with _semantic_cli_progress(console=active_console, mode=mode, enabled=not json_output) as prog:
        return fn(prog.callback)


def _print_semantic_sync_summary(sem_res: dict[str, Any]) -> None:
    """Render the shared Rich summary line for semantic embedding synchronization."""
    _resolve_facade("console", console).print(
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
    resolved_root = _safe_resolve(repo_root)
    for item in norm_inputs:
        norm_f = normalize_rel_path(item)
        if not norm_f or norm_f == ".":
            continue
        if not _has_cli_glob_magic(norm_f) or _safe_is_file(resolved_root / norm_f):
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


_FACADE_DEFAULTS.update(
    {
        "get_architectural_index": _DEFAULT_GET_ARCHITECTURAL_INDEX,
        "console": console,
        "resolve_cli_workspace": resolve_cli_workspace,
        "route_git_diff_workspaces": route_git_diff_workspaces,
        "_is_php_fqcn_query": _is_php_fqcn_query,
        "_nested_subproject_hints": _nested_subproject_hints,
        "_print_nested_subproject_tip": _print_nested_subproject_tip,
        "_resolve_index_workspace": _resolve_index_workspace,
        "_open_cli_index": _open_cli_index,
        "_run_with_semantic_progress": _run_with_semantic_progress,
        "_print_semantic_sync_summary": _print_semantic_sync_summary,
        "_expand_affected_test_file_targets": _expand_affected_test_file_targets,
    }
)
