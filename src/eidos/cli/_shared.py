"""Shared CLI primitives: the Rich console, help-panel names, path resolution, and repo config helpers (CMP-CLI-APP)."""

from __future__ import annotations

import contextlib
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import orjson
import typer
from rich.console import Console
from rich.markup import escape

if TYPE_CHECKING:
    from eidos.core.workspace.config import EidosConfig

PANEL_SETUP = "Setup & Workspace"
PANEL_GOVERNANCE = "Governance & Verification"
PANEL_SPECS = "Living Catalog & Mutations"
PANEL_KNOWLEDGE = "Knowledge Graph & AI Context"
PANEL_PORTAL = "Living Web Portal"
PANEL_PLUGINS = "Agent Ecosystem & Plugins"

console = Console()


def echo_json(payload: Any) -> None:
    """Emit machine-readable UTF-8 JSON to stdout without Rich ANSI formatting."""
    typer.echo(
        orjson.dumps(
            payload,
            option=orjson.OPT_INDENT_2 | orjson.OPT_NON_STR_KEYS,
            default=str,
        ).decode("utf-8")
    )


def fail_cli(
    message: str,
    *,
    json_output: bool = False,
    label: str = "Error",
    exit_code: int = 1,
    extra_json: dict[str, Any] | None = None,
) -> NoReturn:
    """Emit a structured JSON error or Rich markup-escaped terminal error and abort with ``typer.Exit``."""
    if json_output:
        payload: dict[str, Any] = {"error": message}
        if extra_json:
            payload.update(extra_json)
        echo_json(payload)
    else:
        console.print(f"[bold red]{escape(label)}:[/bold red] {escape(message)}", soft_wrap=True)
    raise typer.Exit(code=exit_code)


def has_eidos_markers(cand: Path) -> bool:
    """Return True when ``cand`` looks like an ``eidos/`` specification root directory (ignoring cache-only dirs)."""
    from eidos.core.workspace.project import _has_eidos_markers

    return _has_eidos_markers(cand)


def _get_current_cli_context() -> Any:
    """Return the active Typer/Click execution context, supporting both Typer 0.27+ vendored _click and click."""
    try:
        from typer._click.globals import get_current_context
    except ImportError:  # pragma: no cover - fallback for older Typer < 0.27 with standalone click
        import click  # type: ignore[import-not-found]

        get_current_context = click.get_current_context
    return get_current_context(silent=True)


def resolve_param_from_config(param_name: str, cli_value: Any, config_value: Any) -> Any:
    """Return ``cli_value`` if passed explicitly on the CLI (or outside Click/Typer context), else ``config_value``."""
    ctx = _get_current_cli_context()
    if ctx is None:
        return cli_value
    source = ctx.get_parameter_source(param_name)
    if source is not None and getattr(source, "name", None) == "COMMANDLINE":
        return cli_value
    return config_value


def _is_repo_named_eidos(path: Path) -> bool:
    """Return True when ``path`` is named ``eidos`` but is a repository root rather than a spec directory."""
    if path.name != "eidos":
        return False
    if has_eidos_markers(path):
        return False
    return (path / "eidos").is_dir() or (path / ".git").exists()


def resolve_cli_repo_root(eidos_dir: Path, fallback_start: Path | None = None) -> Path:
    """Resolve the governing project/sub-project repository root for a standard or custom spec directory."""
    from eidos.core.workspace.config import CONFIG_FILENAME, _find_symlink_parent_for_config
    from eidos.core.workspace.project import (
        _has_symlink_loop,
        _infer_ambient_mount_repo_root,
        _safe_is_dir,
        _safe_resolve_or_none,
        find_repo_root,
        resolve_spec_and_repo_roots,
    )

    anchored = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    sym_parent = _find_symlink_parent_for_config(anchored / CONFIG_FILENAME, repo_root=None)
    ambient_root = _infer_ambient_mount_repo_root(anchored, sym_parent) if sym_parent is not None else None
    if (sym_parent is not None and ambient_root is None) or _has_symlink_loop(anchored):
        parent_above = sym_parent.parent if sym_parent is not None else anchored.parent
        norm_anchored = Path(os.path.normpath(str(anchored)))
        if (
            sym_parent is not None
            and sym_parent == norm_anchored
            and sym_parent.name in ("eidos", ".spec", "specs", "spec")
        ):
            return _safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above)))
        if _safe_is_dir(parent_above):
            return find_repo_root(parent_above)
        if fallback_start is not None:
            fb_res = _safe_resolve_or_none(fallback_start)
            if fb_res is not None:
                return find_repo_root(fb_res)
        return _safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above)))

    resolved_eidos = _safe_resolve_or_none(anchored) or Path(os.path.normpath(str(anchored)))
    if _is_repo_named_eidos(resolved_eidos):
        return resolved_eidos
    if resolved_eidos.name == "eidos":
        return resolved_eidos.parent
    if resolved_eidos.exists():
        _, repo_root = resolve_spec_and_repo_roots(resolved_eidos)
        return repo_root
    if fallback_start is not None:
        fb_res = _safe_resolve_or_none(fallback_start)
        if fb_res is not None:
            return find_repo_root(fb_res)
    return find_repo_root(resolved_eidos.parent if resolved_eidos.parent.exists() else None)


def _resolve_cli_config_roots(
    eidos_dir: Path,
    *,
    fallback_start: Path | None = None,
) -> tuple[Path, Path, Path, Path]:
    """Return ``(raw_eidos, config_repo_root, display_eidos, repo_root)`` preserving symlinks for config checks."""
    from eidos.core.workspace.config import CONFIG_FILENAME
    from eidos.core.workspace.project import (
        _has_symlink_loop,
        _infer_ambient_mount_repo_root,
        _safe_resolve_or_none,
        find_symlink_ancestor,
    )

    raw_eidos = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    sym_parent = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=None)
    ambient_root = _infer_ambient_mount_repo_root(raw_eidos, sym_parent) if sym_parent is not None else None
    repo_root = resolve_cli_repo_root(raw_eidos, fallback_start=fallback_start)
    if ambient_root is not None:
        resolved_eidos = _safe_resolve_or_none(raw_eidos) or Path(os.path.normpath(str(raw_eidos)))
        return raw_eidos, ambient_root, resolved_eidos, repo_root
    if sym_parent is not None or _has_symlink_loop(raw_eidos):
        config_repo_root = sym_parent.parent if sym_parent is not None else repo_root
        display_eidos = Path(os.path.normpath(str(raw_eidos)))
        return raw_eidos, config_repo_root, display_eidos, repo_root
    resolved_eidos = _safe_resolve_or_none(raw_eidos) or Path(os.path.normpath(str(raw_eidos)))
    return raw_eidos, repo_root, resolved_eidos, repo_root


def resolve_eidos_rel_prefix(eidos_dir: Path, repo_root: Path) -> str:
    """Return the normalized repo-relative POSIX directory prefix for ``eidos_dir`` (or ``''`` when equal to ``repo_root``)."""
    from eidos.core.workspace.project import _has_symlink_loop, _safe_resolve_or_none

    resolved_root = _safe_resolve_or_none(repo_root) or Path(os.path.normpath(str(repo_root)))
    anchored_ed = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    if anchored_ed.is_symlink() or _has_symlink_loop(anchored_ed):
        norm_ed = Path(os.path.normpath(str(anchored_ed)))
        for base in (repo_root, resolved_root):
            norm_base = Path(os.path.normpath(str(base if base.is_absolute() else (Path.cwd() / base))))
            if norm_ed == norm_base:
                return ""
            try:
                return norm_ed.relative_to(norm_base).as_posix().strip("/") or "eidos"
            except ValueError:
                continue
        return norm_ed.name or "eidos"
    resolved_ed = _safe_resolve_or_none(anchored_ed) or Path(os.path.normpath(str(anchored_ed)))
    if resolved_ed == resolved_root:
        return ""
    try:
        return resolved_ed.relative_to(resolved_root).as_posix().strip("/") or "eidos"
    except ValueError:
        return resolved_ed.name or "eidos"


def prefix_project_item(rel_prefix: str, item: Any) -> Any:
    """Prefix a diagnostic item with ``[rel_prefix]`` when ``rel_prefix`` names a nested monorepo sub-project."""
    if rel_prefix in ("", "."):
        return item
    return f"[{rel_prefix}] {item}"


def prefix_project_path(rel_prefix: str, path_val: str) -> str:
    """Prefix a repo-relative file path with ``rel_prefix/`` when ``rel_prefix`` names a nested monorepo sub-project."""
    if rel_prefix in ("", "."):
        return path_val
    return f"{rel_prefix}/{path_val}"


def load_cli_repo_config_with_sources(
    eidos_dir: Path,
    *,
    repo_root: Path | None = None,
    json_output: bool = False,
) -> tuple[EidosConfig, Path | None, dict[str, str]]:
    """Load optional ``<eidos_dir>/eidos.yaml`` with per-key provenance for CLI commands, failing closed on errors."""
    from eidos.core.workspace.config import ConfigValidationError, load_repo_config_with_sources

    anchored_eidos = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    effective_root = repo_root if repo_root is not None else resolve_cli_repo_root(anchored_eidos)
    try:
        return load_repo_config_with_sources(eidos_dir=anchored_eidos, repo_root=effective_root)
    except ConfigValidationError as exc:
        fail_cli(
            str(exc),
            json_output=json_output,
            label="Configuration Error",
            extra_json={"errors": list(exc.errors)},
        )


def load_cli_repo_config(
    eidos_dir: Path,
    *,
    repo_root: Path | None = None,
    json_output: bool = False,
) -> EidosConfig:
    """Load optional ``<eidos_dir>/eidos.yaml`` for CLI commands, failing closed with exit code 1 on errors."""
    cfg, _cfg_path, _sources = load_cli_repo_config_with_sources(
        eidos_dir=eidos_dir,
        repo_root=repo_root,
        json_output=json_output,
    )
    return cfg


_GLOB_MAGIC_CHARS = frozenset("*?[{")


def _strip_glob_prefix(raw: str) -> str:
    """Return the static leading directory prefix of a path or glob pattern."""
    norm = raw.strip().replace("\\", "/")
    if not any(ch in norm for ch in _GLOB_MAGIC_CHARS):
        return norm
    lead_slash = "//" if norm.startswith("//") else ("/" if norm.startswith("/") else "")
    prefix_segs: list[str] = []
    for seg in norm.split("/"):
        if not seg:
            continue
        if any(ch in seg for ch in _GLOB_MAGIC_CHARS):
            break
        prefix_segs.append(seg)
    if not prefix_segs:
        return ""
    joined = f"{lead_slash}{'/'.join(prefix_segs)}"
    if len(prefix_segs) == 1 and len(prefix_segs[0]) == 2 and prefix_segs[0][1] == ":":
        return f"{joined}/"
    return joined


def _lexical_abs_path(raw_path: Path, base_dir: Path) -> Path:
    """Normalize a path lexically against ``base_dir`` without dereferencing leaf symlinks."""
    combined = raw_path if raw_path.is_absolute() else (base_dir / raw_path)
    return Path(os.path.normpath(str(combined)))


def _safe_exists(path: Path) -> bool:
    """Return ``path.exists()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.exists()
    return False


def _nearest_existing_dir_depth(base_dir: Path, rel_parents: list[Path]) -> int:
    """Return the path-part depth of the deepest existing ancestor directory in ``rel_parents`` under ``base_dir``."""
    from eidos.core.workspace.project import _safe_is_dir

    for parent in rel_parents:
        if _safe_is_dir(base_dir / parent):
            return len(parent.parts)
    return 0


def _resolve_hint_file_eidos_dir(raw_hint: str) -> Path | None:
    """Resolve a target file/glob hint (including planned non-existent subpaths) to its owning sub-project eidos/ dir."""
    from eidos.core.workspace.project import _has_symlink_loop, find_git_root, find_repo_root

    cleaned = _strip_glob_prefix(raw_hint)
    if not cleaned:
        return None
    cand = Path(cleaned)
    cwd_res = Path.cwd().resolve()
    abs_cand = _lexical_abs_path(cand, cwd_res)
    cwd_git_root = find_git_root(cwd_res)

    walk_base = Path(abs_cand.anchor)
    if cwd_git_root is not None and abs_cand.is_relative_to(cwd_git_root):
        walk_base = cwd_git_root
    elif abs_cand.is_relative_to(cwd_res):
        walk_base = cwd_res
    else:
        for parent in (cwd_res, *cwd_res.parents):
            if abs_cand.is_relative_to(parent):
                walk_base = parent
                break

    existing: Path | None = walk_base if _safe_exists(walk_base) else None
    if existing is not None and abs_cand != walk_base:
        cur = walk_base
        for part in abs_cand.relative_to(walk_base).parts:
            nxt = cur / part
            try:
                is_link = nxt.is_symlink()
                exists_nxt = False if is_link else nxt.exists()
            except OSError:
                existing = cur
                break
            if is_link:
                if cur == Path(cur.anchor) and part in ("tmp", "var", "etc"):
                    cur = nxt
                    existing = cur
                    continue
                existing = cur
                break
            if not exists_nxt:
                existing = cur
                break
            cur = nxt
            existing = cur
    if existing is None:
        return None
    if (
        not cand.is_absolute()
        and cwd_git_root is not None
        and existing != cwd_git_root
        and not existing.is_relative_to(cwd_git_root)
    ):
        return None
    if existing.name == "eidos" and has_eidos_markers(existing):
        return existing if existing.is_symlink() else existing.resolve()
    hint_repo = find_repo_root(existing)
    hint_eidos = hint_repo / "eidos"
    if has_eidos_markers(hint_eidos) or (hint_eidos.is_symlink() and _has_symlink_loop(hint_eidos)):
        return hint_eidos if hint_eidos.is_symlink() else hint_eidos.resolve()
    return None


def resolve_hint_eidos_dirs(hint_files: list[str] | None) -> list[Path]:
    """Return deduplicated owning eidos/ directories resolved across one or more target file/glob hints."""
    if not hint_files:
        return []
    found: list[Path] = []
    seen: set[Path] = set()
    for raw_f in hint_files:
        if not raw_f or not str(raw_f).strip():
            continue
        resolved = _resolve_hint_file_eidos_dir(str(raw_f))
        if resolved is not None and resolved not in seen:
            seen.add(resolved)
            found.append(resolved)
    return found


def ensure_single_subproject_hints(
    hint_candidates: list[str],
    *,
    json_output: bool = False,
    subject: str = "--file targets",
) -> list[Path]:
    """Resolve owning ``eidos/`` directories for ``hint_candidates`` and fail closed when spanning >1 sub-project."""
    spanned = resolve_hint_eidos_dirs(hint_candidates)
    if len(spanned) > 1:
        rel_spanned = format_rel_eidos_paths(spanned)
        msg = (
            f"Target {subject} span multiple independent Eidos sub-projects: {', '.join(rel_spanned)}. "
            "Re-run per sub-project with '--path <subproject>/eidos'."
        )
        fail_cli(msg, json_output=json_output, extra_json={"discovered_subprojects": rel_spanned})
    return spanned


def get_global_cli_path() -> Path | None:
    """Return the root-level global ``--path`` / ``-p`` option from the active Click/Typer context, if set."""
    ctx = _get_current_cli_context()
    if ctx is None:
        return None
    root_ctx = ctx.find_root()
    if isinstance(root_ctx.obj, dict):
        val = root_ctx.obj.get("global_path")
        if isinstance(val, Path):
            return val
    return None


def _is_subcommand_cli_path(target_path: Path | None, param_name: str = "path") -> bool:
    """Return True when the active subcommand explicitly received its own path parameter on the CLI."""
    ctx = _get_current_cli_context()
    if ctx is not None:
        for cand_name in dict.fromkeys((param_name, "target_path", "path")):
            if cand_name in getattr(ctx, "params", {}):
                source = ctx.get_parameter_source(cand_name)
                if source is not None:
                    return getattr(source, "name", None) == "COMMANDLINE"
    return target_path is not None and target_path != Path("eidos")


def is_explicit_cli_path(target_path: Path | None, param_name: str = "path") -> bool:
    """Return True when either the subcommand path parameter or the global root ``-p``/``--path`` was explicitly passed."""
    return _is_subcommand_cli_path(target_path, param_name=param_name) or (get_global_cli_path() is not None)


def discover_workspace_eidos_dirs(start_dir: Path | None = None) -> list[Path]:
    """Return all initialized eidos/ directories under ``start_dir`` (root eidos/ first if present, then sorted nested sub-projects)."""
    from eidos.core.workspace.project import _safe_resolve_or_none, discover_nested_subproject_roots

    base = (start_dir or Path.cwd()).resolve()
    found: list[Path] = []
    seen: set[Path] = set()
    root_eidos = base / "eidos"
    if has_eidos_markers(root_eidos):
        found.append(root_eidos)
        seen.add(_safe_resolve_or_none(root_eidos) or root_eidos)
    for sub_root in discover_nested_subproject_roots(base):
        sub_eidos = sub_root / "eidos"
        sub_key = _safe_resolve_or_none(sub_eidos) or sub_eidos
        if sub_key not in seen and has_eidos_markers(sub_eidos):
            found.append(sub_eidos)
            seen.add(sub_key)
    return found


def format_rel_eidos_paths(eidos_dirs: list[Path], base_dir: Path | None = None) -> list[str]:
    """Format resolved eidos/ paths cleanly relative to ``base_dir`` (POSIX style) for diagnostics and hints."""
    from eidos.core.workspace.project import _has_symlink_loop, _safe_resolve_or_none

    base = (base_dir or Path.cwd()).resolve()
    formatted: list[str] = []
    for ed in eidos_dirs:
        if ed.is_symlink() or _has_symlink_loop(ed):
            res = Path(os.path.normpath(str(ed if ed.is_absolute() else (Path.cwd() / ed))))
        else:
            res = _safe_resolve_or_none(ed) or Path(os.path.normpath(str(ed)))
        try:
            formatted.append(res.relative_to(base).as_posix())
        except ValueError:
            formatted.append(str(res))
    return formatted


def resolve_uncommitted_workspace_eidos_dirs(
    base_dir: Path | None = None,
    *,
    eidos_dirs: list[Path] | None = None,
) -> list[Path]:
    """Return the subset of workspace eidos/ directories whose project tree has uncommitted Git changes."""
    import subprocess

    from eidos.core.workspace.config import load_repo_config_with_errors
    from eidos.core.workspace.project import find_git_root, is_excluded_by_config

    base = (base_dir or Path.cwd()).resolve()
    projects = list(eidos_dirs) if eidos_dirs is not None else discover_workspace_eidos_dirs(base)
    if not projects:
        return []
    git_root = find_git_root(base)
    if git_root is None:
        return []
    git_res = git_root.resolve()
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=str(git_res),
            capture_output=True,
            check=False,
        )
    except OSError:
        return []
    if proc.returncode != 0 or not proc.stdout:
        return []

    tokens = proc.stdout.split(b"\x00")
    changed_abs: list[Path] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy = entry[:2].decode("utf-8", errors="replace")
        rel_path = entry[3:].decode("utf-8", errors="replace")
        raw_paths = [rel_path]
        if ("R" in xy or "C" in xy) and idx < len(tokens) and tokens[idx]:
            raw_paths.append(tokens[idx].decode("utf-8", errors="replace"))
            idx += 1
        for p_str in raw_paths:
            norm = p_str.replace("\\", "/")
            if norm.startswith(("eidos/.cache/", ".cache/", ".git/")) or "/.cache/" in norm or "/.git/" in norm:
                continue
            # Keep lexical path under git_res so symlinks stay attributed to their containing sub-project.
            changed_abs.append(_lexical_abs_path(Path(norm), git_res))

    if not changed_abs:
        return []

    # Match most-specific project root first so nested sub-project edits never bleed into a root eidos/ project.
    proj_pairs = sorted(
        [(resolve_cli_repo_root(ed), ed) for ed in projects],
        key=lambda item: len(item[0].parts),
        reverse=True,
    )
    proj_configs: dict[Path, EidosConfig] = {}
    matched: set[Path] = set()
    for ch_path in changed_abs:
        for proj_root, proj_eidos in proj_pairs:
            if ch_path == proj_root or ch_path.is_relative_to(proj_root):
                if proj_eidos not in proj_configs:
                    raw_ed, cfg_root, _, _ = _resolve_cli_config_roots(proj_eidos)
                    proj_configs[proj_eidos], _ = load_repo_config_with_errors(eidos_dir=raw_ed, repo_root=cfg_root)
                rel_to_proj = ch_path.relative_to(proj_root).as_posix()
                if not is_excluded_by_config(rel_to_proj, proj_configs[proj_eidos]):
                    matched.add(proj_eidos)
                break

    return [ed for ed in projects if ed in matched]


def resolve_git_diff_workspace_eidos_dirs(
    base_dir: Path | None = None,
    *,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    eidos_dirs: list[Path] | None = None,
) -> list[Path]:
    """Return workspace eidos/ directories with modified files in either uncommitted state or ``base_ref...head_ref``."""
    if uncommitted:
        return resolve_uncommitted_workspace_eidos_dirs(base_dir, eidos_dirs=eidos_dirs)

    from eidos.core.workspace.config import load_repo_config_with_errors
    from eidos.core.workspace.project import find_git_root, is_excluded_by_config
    from eidos.vcs.diff import GitResolutionError, get_git_diff_files
    from eidos.vcs.snapshot import _load_head_commit_config

    base = (base_dir or Path.cwd()).resolve()
    projects = list(eidos_dirs) if eidos_dirs is not None else discover_workspace_eidos_dirs(base)
    if not projects:
        return []

    dirty: list[Path] = []
    first_err: GitResolutionError | None = None
    succeeded_any = False
    for ed in projects:
        raw_ed, cfg_root, _display_ed, proj_root = _resolve_cli_config_roots(ed)
        git_root = find_git_root(proj_root)
        if git_root is not None:
            eidos_rel_prefix = resolve_eidos_rel_prefix(raw_ed, proj_root) or "eidos"
            head_cfg = _load_head_commit_config(git_root, proj_root.resolve(), eidos_rel_prefix, head_ref)
        else:
            head_cfg, _ = load_repo_config_with_errors(eidos_dir=raw_ed, repo_root=cfg_root)
        try:
            diff_files = get_git_diff_files(
                proj_root,
                base_ref=base_ref,
                head_ref=head_ref,
                uncommitted=False,
                repo_config=head_cfg,
                eidos_dir=raw_ed,
            )
            succeeded_any = True
            filtered = [f for f in diff_files if not is_excluded_by_config(f, head_cfg)]
            if filtered:
                dirty.append(ed)
        except GitResolutionError as exc:
            if base_ref is not None:
                raise
            if first_err is None:
                first_err = exc
    if not succeeded_any and first_err is not None:
        raise first_err
    return dirty


def route_git_diff_subproject(
    path: Path | None,
    *,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    json_output: bool = False,
) -> tuple[Path | None, list[Path]]:
    """Auto-route ``--uncommitted`` / ``--base`` diffs to a single dirty monorepo sub-project or fail on multi-span."""
    if is_explicit_cli_path(path):
        return path, []
    workspace_projects = discover_workspace_eidos_dirs()
    has_root_eidos = has_eidos_markers(Path("eidos"))
    if not (len(workspace_projects) > 1 or (workspace_projects and not has_root_eidos)):
        return None, workspace_projects

    from eidos.vcs.diff import GitResolutionError

    diff_label = "--uncommitted" if uncommitted else f"{base_ref}...{head_ref}"
    try:
        dirty_projects = resolve_git_diff_workspace_eidos_dirs(
            base_ref=base_ref,
            head_ref=head_ref,
            uncommitted=uncommitted,
            eidos_dirs=workspace_projects,
        )
    except GitResolutionError as exc:
        fail_cli(str(exc), json_output=json_output)

    if len(dirty_projects) == 1:
        return dirty_projects[0], workspace_projects
    if len(dirty_projects) > 1:
        rel_dirty = format_rel_eidos_paths(dirty_projects)
        msg = (
            f"Modified files span multiple independent Eidos sub-projects ({diff_label}): "
            f"{', '.join(rel_dirty)}. Re-run with '--path <subproject>/eidos' for each target sub-project."
        )
        fail_cli(msg, json_output=json_output, extra_json={"discovered_subprojects": rel_dirty})
    return None, workspace_projects


def _has_cli_glob_magic(path_str: str) -> bool:
    """Return True when ``path_str`` contains glob wildcards or a multi-option ``{a,b}`` brace group."""
    from eidos.core.workspace.project import has_brace_glob

    return any(ch in path_str for ch in "*?[") or has_brace_glob(path_str)


def _escape_glob_brackets(pattern: str) -> str:
    """Escape paired ``[...]`` segments as ``[[]...]`` so ``Path.glob`` matches literal ``[id]`` route folders."""
    return re.sub(r"\[(?=[^\]]*\])", "[[]", pattern)


def _dir_matches_glob_variants(base_dir: Path, variants: list[str], *, want_files: bool) -> bool:
    """Return True if any brace-expanded ``variant`` matches an existing file or directory under ``base_dir``."""
    from eidos.core.workspace.project import _glob_with_py312_recursive_star, _safe_is_dir, _safe_is_file

    pred = _safe_is_file if want_files else _safe_is_dir
    for variant in variants:
        if not any(ch in variant for ch in ("*", "?")) and pred(base_dir / variant):
            return True
        matches = [p for p in _glob_with_py312_recursive_star(base_dir, variant) if pred(p)]
        if not matches and "[" in variant and any(ch in variant for ch in ("*", "?")):
            escaped = _escape_glob_brackets(variant)
            if escaped != variant:
                matches = [p for p in _glob_with_py312_recursive_star(base_dir, escaped) if pred(p)]
        if matches:
            return True
    return False


def normalize_cli_repo_paths(
    raw_paths: list[str],
    repo_root: Path,
    *,
    allow_cwd_glob_fallback: bool = False,
) -> list[str]:
    """Normalize CLI file paths and glob patterns relative to ``repo_root`` (POSIX style)."""
    if not raw_paths:
        return []
    resolved_root = repo_root.resolve()
    cwd_resolved = Path.cwd().resolve()
    normalized: list[str] = []
    for raw_f in raw_paths:
        clean_raw = raw_f.strip()
        if not clean_raw:
            continue
        clean_posix = clean_raw.replace("\\", "/")
        p_f = Path(clean_posix)
        if not p_f.is_absolute() and not (resolved_root / clean_posix).exists() and (cwd_resolved / p_f).exists():
            abs_cwd_cand = (cwd_resolved / p_f).resolve()
            if abs_cwd_cand.is_relative_to(resolved_root):
                normalized.append(abs_cwd_cand.relative_to(resolved_root).as_posix())
                continue
        if _has_cli_glob_magic(clean_raw):
            from eidos.core.workspace.project import _safe_resolve_or_none

            clean_pat = clean_posix
            was_absolute_glob = Path(clean_pat).is_absolute()
            if was_absolute_glob:
                p_abs = Path(clean_pat)
                abs_parts = p_abs.parts
                first_abs_glob = next(
                    (i for i, part in enumerate(abs_parts) if _has_cli_glob_magic(part) or "{" in part),
                    len(abs_parts),
                )
                static_parts = abs_parts[:first_abs_glob]
                tail_parts = abs_parts[first_abs_glob:]
                if static_parts:
                    res_static = _safe_resolve_or_none(Path(*static_parts))
                    if res_static is not None and res_static.is_relative_to(resolved_root):
                        rel_static = res_static.relative_to(resolved_root).as_posix()
                        tail_str = "/".join(tail_parts)
                        if rel_static == ".":
                            clean_pat = tail_str
                        elif tail_str:
                            clean_pat = f"{rel_static}/{tail_str}"
                        else:
                            clean_pat = rel_static
                    elif res_static is not None:
                        tail_str = "/".join(tail_parts)
                        clean_pat = f"{res_static.as_posix()}/{tail_str}" if tail_str else res_static.as_posix()
            while clean_pat.startswith("./"):
                clean_pat = clean_pat[2:]
            if not clean_pat.startswith("/") and not was_absolute_glob:
                segs = [s for s in clean_pat.split("/") if s]
                first_glob = next((i for i, s in enumerate(segs) if _has_cli_glob_magic(s) or "{" in s), len(segs))
                static_head = "/".join(segs[:first_glob])
                glob_tail = "/".join(segs[first_glob:])
                if clean_pat.startswith("../") or (
                    cwd_resolved != resolved_root and resolved_root.is_relative_to(cwd_resolved)
                ):
                    resolved_head = (cwd_resolved / static_head).resolve() if static_head else cwd_resolved
                    if resolved_head == resolved_root:
                        clean_pat = glob_tail
                    elif resolved_head.is_relative_to(resolved_root):
                        rel_head = resolved_head.relative_to(resolved_root).as_posix()
                        clean_pat = f"{rel_head}/{glob_tail}" if glob_tail else rel_head
                    elif clean_pat.startswith("../") and allow_cwd_glob_fallback:
                        clean_pat = f"{resolved_head.as_posix()}/{glob_tail}" if glob_tail else resolved_head.as_posix()
                elif (
                    allow_cwd_glob_fallback
                    and cwd_resolved != resolved_root
                    and cwd_resolved.is_relative_to(resolved_root)
                ):
                    raw_parent = clean_pat.rsplit("/", 1)[0] if "/" in clean_pat else ""
                    parent_pat = (
                        raw_parent if any(not _has_cli_glob_magic(seg) for seg in raw_parent.split("/") if seg) else ""
                    )
                    from eidos.core.workspace.project import expand_brace_globs

                    pat_variants = expand_brace_globs(clean_pat)
                    parent_variants = expand_brace_globs(parent_pat) if parent_pat else []
                    root_has_match = _dir_matches_glob_variants(
                        resolved_root, pat_variants, want_files=True
                    ) or _dir_matches_glob_variants(resolved_root, parent_variants, want_files=False)
                    if not root_has_match:
                        cwd_has_match = (
                            _dir_matches_glob_variants(cwd_resolved, pat_variants, want_files=True)
                            or _dir_matches_glob_variants(cwd_resolved, parent_variants, want_files=False)
                            or ((cwd_resolved / clean_pat).exists() and not (resolved_root / clean_pat).exists())
                            or (
                                bool(raw_parent)
                                and not any(ch in raw_parent for ch in ("*", "?"))
                                and (cwd_resolved / raw_parent).is_dir()
                                and not (resolved_root / raw_parent).is_dir()
                            )
                        )
                        if cwd_has_match:
                            rel_cwd = cwd_resolved.relative_to(resolved_root).as_posix()
                            clean_pat = f"{rel_cwd}/{clean_pat}"
            normalized.append(clean_pat)
            continue

        from eidos.core.workspace.project import _safe_resolve_or_none

        if p_f.is_absolute():
            abs_cand = _safe_resolve_or_none(p_f) or _lexical_abs_path(p_f, cwd_resolved)
            if abs_cand.is_relative_to(resolved_root):
                normalized.append(abs_cand.relative_to(resolved_root).as_posix())
            else:
                normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
            continue

        abs_cand = _safe_resolve_or_none(cwd_resolved / p_f) or _lexical_abs_path(p_f, cwd_resolved)
        root_lex = _lexical_abs_path(p_f, resolved_root)
        exists_in_cwd = _safe_exists(abs_cand)
        exists_in_root = root_lex.is_relative_to(resolved_root) and _safe_exists(root_lex)

        if abs_cand.is_relative_to(resolved_root) and exists_in_cwd:
            normalized.append(abs_cand.relative_to(resolved_root).as_posix())
        elif exists_in_root:
            normalized.append(root_lex.relative_to(resolved_root).as_posix())
        elif abs_cand.is_relative_to(resolved_root):
            if cwd_resolved != resolved_root and cwd_resolved.is_relative_to(resolved_root):
                is_explicit_cwd = (
                    clean_posix.startswith("../")
                    or clean_posix == ".."
                    or clean_posix.startswith("./")
                    or clean_posix == "."
                )
                norm_rel_p = Path(os.path.normpath(clean_posix))
                rel_parents = [parent for parent in norm_rel_p.parents if parent != Path(".")]
                if is_explicit_cwd or not rel_parents:
                    normalized.append(abs_cand.relative_to(resolved_root).as_posix())
                else:
                    root_depth = _nearest_existing_dir_depth(resolved_root, rel_parents)
                    cwd_depth = _nearest_existing_dir_depth(cwd_resolved, rel_parents)
                    if cwd_depth > 0 and cwd_depth >= root_depth:
                        normalized.append(abs_cand.relative_to(resolved_root).as_posix())
                    elif root_lex.is_relative_to(resolved_root):
                        normalized.append(root_lex.relative_to(resolved_root).as_posix())
                    else:
                        normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
            else:
                normalized.append(abs_cand.relative_to(resolved_root).as_posix())
        else:
            normalized.append(clean_posix if not allow_cwd_glob_fallback else raw_f)
    return normalized


def _looks_like_path_hint(raw: str | None) -> bool:
    """Return True if a CLI argument resembles a filesystem path rather than a bare entity ID or symbol."""
    if not raw or not raw.strip():
        return False
    val = raw.strip()
    if any(
        val.upper().startswith(verb)
        for verb in ("GET /", "POST /", "PUT /", "PATCH /", "DELETE /", "HEAD /", "OPTIONS /")
    ):
        return False
    if "/" in val or "\\" in val or val.lower().endswith(".adoc"):
        return True
    return Path(val).exists()


def normalize_cli_spec_target(target: str, eidos_dir: Path) -> str:
    """Strip an outer monorepo prefix from a path-shaped spec/delta/memory target so stem lookups work with or without .adoc."""
    raw = target.strip()
    if not raw or not _looks_like_path_hint(raw):
        return target
    from eidos.core.workspace.project import _safe_resolve_or_none

    resolved_eidos = _safe_resolve_or_none(eidos_dir) or Path(os.path.normpath(str(eidos_dir)))
    cwd_res = Path.cwd().resolve()
    cand = Path(raw)
    abs_cand = _lexical_abs_path(cand, cwd_res)
    if abs_cand.is_relative_to(resolved_eidos):
        return abs_cand.relative_to(resolved_eidos).as_posix()
    return target


def reject_symlinked_cli_eidos_dir(eidos_dir: Path, *, json_output: bool = False) -> None:
    """Fail closed when ``eidos_dir`` is a symlink, traverses a symlinked ancestor, or contains a symlink loop."""
    from eidos.core.workspace.config import CONFIG_FILENAME, _find_symlink_parent_for_config
    from eidos.core.workspace.project import _has_symlink_loop

    raw_eidos, config_repo_root, _, _ = _resolve_cli_config_roots(eidos_dir)
    if _has_symlink_loop(eidos_dir) or _has_symlink_loop(raw_eidos):
        fail_cli(
            f"Specifications directory '{eidos_dir}' traverses a symbolic link loop.",
            json_output=json_output,
        )
    sym_parent = _find_symlink_parent_for_config(raw_eidos / CONFIG_FILENAME, repo_root=config_repo_root)
    if sym_parent is not None:
        fail_cli(
            f"Specifications directory '{eidos_dir}' traverses a symbolic link ('{sym_parent}').",
            json_output=json_output,
        )


def resolve_cli_spec_target_and_dir(
    target: str,
    path: Path | None,
    *,
    json_output: bool = False,
    param_name: str = "path",
) -> tuple[Path, str]:
    """Resolve ``(eidos_dir, normalized_target)`` for a CLI spec/delta/memory target ID or filesystem path."""
    path_hints = (
        [target] if (_looks_like_path_hint(target) and not is_explicit_cli_path(path, param_name=param_name)) else None
    )
    eidos_dir = require_cli_eidos_dir(path, hint_files=path_hints, json_output=json_output, param_name=param_name)
    return eidos_dir, normalize_cli_spec_target(target, eidos_dir)


def require_cli_eidos_dir(
    target_path: Path | None = None,
    *,
    hint_files: list[str] | None = None,
    json_output: bool = False,
    param_name: str = "path",
) -> Path:
    """Resolve the active eidos/ dir, failing closed with discovered sub-project hints at a rootless monorepo."""
    eidos_dir = resolve_cli_eidos_dir(target_path, hint_files=hint_files)
    if not is_explicit_cli_path(target_path, param_name=param_name) and not has_eidos_markers(eidos_dir):
        from eidos.core.workspace.project import discover_nested_subproject_roots

        nested = [sub / "eidos" for sub in discover_nested_subproject_roots(Path.cwd())]
        if nested:
            rel_list = format_rel_eidos_paths(nested)
            msg = (
                f"No root 'eidos/' specifications found in '{Path.cwd().resolve()}'. "
                f"Discovered monorepo sub-projects: {', '.join(rel_list)}. "
                f"Re-run with '--path <subproject>/eidos' (or run from the target sub-project directory)."
            )
            fail_cli(msg, json_output=json_output, extra_json={"discovered_subprojects": rel_list})
    return eidos_dir


def resolve_cli_eidos_dir(
    target_path: Path | None = None,
    hint_files: list[str] | None = None,
) -> Path:
    """Resolve the active ``eidos/`` specification directory for CLI commands (supporting global -p and monorepo sub-projects)."""
    from eidos.core.workspace.config import CONFIG_FILENAME
    from eidos.core.workspace.project import _safe_is_file, find_git_root, find_repo_root

    explicit_sub = _is_subcommand_cli_path(target_path)
    global_path = get_global_cli_path()
    if not explicit_sub and global_path is not None:
        target_path = global_path
    explicit = explicit_sub or (global_path is not None)
    if target_path is None or (not explicit and target_path == Path("eidos")):
        if hint_files:
            for raw_f in hint_files:
                if not raw_f or not str(raw_f).strip():
                    continue
                resolved_hint = _resolve_hint_file_eidos_dir(str(raw_f))
                if resolved_hint is not None:
                    return resolved_hint
        resolved = Path("eidos")
        if has_eidos_markers(resolved):
            return resolved
        repo_eidos = find_repo_root() / "eidos"
        if has_eidos_markers(repo_eidos):
            return repo_eidos
        if has_eidos_markers(Path(".")):
            return Path(".")
        return resolved
    if (target_path / "eidos").is_dir() and not has_eidos_markers(target_path):
        return target_path / "eidos"
    if target_path.is_dir() and not has_eidos_markers(target_path):
        dot_spec = target_path / ".spec"
        if dot_spec.is_dir() and (has_eidos_markers(dot_spec) or _safe_is_file(dot_spec / CONFIG_FILENAME)):
            return dot_spec
        if (target_path / "specs").is_dir() and has_eidos_markers(target_path / "specs"):
            return target_path / "specs"
        if (target_path / ".git").exists():
            return target_path / "eidos"
        if "eidos" not in target_path.name.lower():
            git_root = find_git_root(target_path)
            repo = find_repo_root(target_path)
            if (
                repo != target_path.resolve()
                and has_eidos_markers(repo / "eidos")
                and (
                    (git_root is not None and repo != git_root)
                    or target_path.name in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                )
            ):
                return repo / "eidos"
    return target_path


def __getattr__(name: str) -> Any:
    if name == "_glob_with_py312_recursive_star":
        from eidos.core.workspace.project import _glob_with_py312_recursive_star

        return _glob_with_py312_recursive_star
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
