"""Central fail-closed CLI workspace containment, discovery, and repository configuration resolution."""

from __future__ import annotations

import contextlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from eidos.cli._shared import (
    _is_subcommand_cli_path,
    _lexical_abs_path,
    _looks_like_path_hint,
    _safe_exists,
    _safe_is_symlink,
    _strip_glob_prefix,
    cli_error_boundary,
    fail_cli,
    get_global_cli_path,
    is_explicit_cli_path,
    normalize_cli_spec_target,
)

if TYPE_CHECKING:
    from eidos.core.workspace.config import EidosConfig


@dataclass(frozen=True)
class CliWorkspace:
    """Validated CLI workspace carrying containment-checked paths and resolved repository configuration."""

    raw_eidos_dir: Path
    eidos_dir: Path
    spec_root: Path
    target_dir: Path
    repo_root: Path
    config_repo_root: Path
    config: EidosConfig
    config_path: Path | None
    config_sources: dict[str, str]
    config_errors: tuple[str, ...]
    symlink_error: str | None = None
    normalized_target: str | None = None


def has_eidos_markers(cand: Path) -> bool:
    """Return True when ``cand`` looks like an ``eidos/`` specification root directory (ignoring cache-only dirs)."""
    from eidos.core.workspace.project import _has_eidos_markers

    return _has_eidos_markers(cand)


def _is_repo_named_eidos(path: Path) -> bool:
    """Return True when ``path`` is named ``eidos`` but is a repository root rather than a spec directory."""
    from eidos.core.workspace.project import _safe_is_dir

    if path.name != "eidos":
        return False
    if has_eidos_markers(path):
        return False
    return _safe_is_dir(path / "eidos") or _safe_exists(path / ".git")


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
            if fb_res is not None and _safe_exists(fb_res):
                return find_repo_root(fb_res)
        return _safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above)))

    resolved_eidos = _safe_resolve_or_none(anchored) or Path(os.path.normpath(str(anchored)))
    if _is_repo_named_eidos(resolved_eidos):
        return resolved_eidos
    if resolved_eidos.name == "eidos":
        return resolved_eidos.parent
    if _safe_exists(resolved_eidos):
        _, repo_root = resolve_spec_and_repo_roots(resolved_eidos)
        return repo_root
    if fallback_start is not None:
        fb_res = _safe_resolve_or_none(fallback_start)
        if fb_res is not None and _safe_exists(fb_res):
            return find_repo_root(fb_res)
    if _safe_exists(resolved_eidos.parent):
        return find_repo_root(resolved_eidos.parent)
    return resolved_eidos.parent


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
    if _safe_is_symlink(anchored_ed) or _has_symlink_loop(anchored_ed):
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


def _resolve_hint_file_eidos_dir(raw_hint: str) -> Path | None:
    """Resolve a target file/glob hint (including planned non-existent subpaths) to its owning sub-project eidos/ dir."""
    from eidos.core.workspace.project import _has_symlink_loop, _safe_resolve_or_none, find_git_root, find_repo_root

    cleaned = _strip_glob_prefix(raw_hint)
    if not cleaned:
        return None
    cand = Path(cleaned)
    cwd_res = _safe_resolve_or_none(Path.cwd()) or Path.cwd()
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
        return existing if _safe_is_symlink(existing) else (_safe_resolve_or_none(existing) or existing)
    hint_repo = find_repo_root(existing)
    hint_eidos = hint_repo / "eidos"
    if has_eidos_markers(hint_eidos) or (_safe_is_symlink(hint_eidos) and _has_symlink_loop(hint_eidos)):
        return hint_eidos if _safe_is_symlink(hint_eidos) else (_safe_resolve_or_none(hint_eidos) or hint_eidos)
    return None


def resolve_hint_eidos_dirs(hint_files: list[str] | None) -> list[Path]:
    """Return deduplicated owning eidos/ directories resolved across one or more target file/glob hints."""
    if not hint_files:
        return []
    from eidos.core.workspace.project import expand_brace_globs

    found: list[Path] = []
    seen: set[Path] = set()
    for raw_f in hint_files:
        clean_f = str(raw_f or "").strip()
        if not clean_f:
            continue
        variants = expand_brace_globs(clean_f) if ("{" in clean_f and "}" in clean_f) else [clean_f]
        for variant in variants:
            resolved = _resolve_hint_file_eidos_dir(variant)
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


def discover_workspace_eidos_dirs(
    start_dir: Path | None = None,
    *,
    head_ref: str | None = None,
) -> list[Path]:
    """Return all initialized eidos/ directories under ``start_dir`` (root eidos/ first if present, then sorted nested sub-projects).

    When ``head_ref`` is provided and ``start_dir`` resides in a Git repository whose ``head_ref`` tree can be
    inspected, discovers sub-projects strictly from ``head_ref`` via ``git ls-tree`` instead of the working tree.
    """
    from eidos.core.workspace.project import _safe_resolve_or_none, discover_nested_subproject_roots, find_git_root
    from eidos.core.workspace.project_git import _discover_eidos_dirs_at_ref, is_safe_git_ref

    base = (start_dir or Path.cwd()).resolve()
    if head_ref is not None and is_safe_git_ref(head_ref):
        git_root = find_git_root(base)
        if git_root is not None:
            from eidos.vcs.snapshot import _load_head_commit_config

            head_cfg = _load_head_commit_config(git_root, base, "eidos", head_ref)
            at_ref = _discover_eidos_dirs_at_ref(base, head_ref, repo_config=head_cfg)
            if at_ref is not None:
                return at_ref

    found: list[Path] = []
    seen: set[Path] = set()
    root_eidos = base / "eidos"
    if has_eidos_markers(root_eidos):
        found.append(root_eidos)
        seen.add(_safe_resolve_or_none(root_eidos) or root_eidos)
    for sub_root in discover_nested_subproject_roots(base, recursive=True):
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
        if _safe_is_symlink(ed) or _has_symlink_loop(ed):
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
    exclude_memory: bool = False,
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
            changed_abs.append(_lexical_abs_path(Path(norm), git_res))

    if not changed_abs:
        return []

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
                if exclude_memory:
                    ed_prefix = resolve_eidos_rel_prefix(proj_eidos, proj_root)
                    mem_prefix = f"{ed_prefix}/memory" if ed_prefix else "memory"
                    if rel_to_proj == mem_prefix or rel_to_proj.startswith(f"{mem_prefix}/"):
                        break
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
    exclude_memory: bool = False,
) -> list[Path]:
    """Return workspace eidos/ directories with modified files in either uncommitted state or ``base_ref...head_ref``."""
    if uncommitted:
        return resolve_uncommitted_workspace_eidos_dirs(base_dir, eidos_dirs=eidos_dirs, exclude_memory=exclude_memory)

    from eidos.core.workspace.config import load_repo_config_with_errors
    from eidos.core.workspace.project import find_git_root, is_excluded_by_config
    from eidos.vcs.diff import GitResolutionError, get_git_diff_files
    from eidos.vcs.snapshot import _load_head_commit_config

    base = (base_dir or Path.cwd()).resolve()
    projects = list(eidos_dirs) if eidos_dirs is not None else discover_workspace_eidos_dirs(base, head_ref=head_ref)
    if not projects:
        return []

    proj_entries = [(_resolve_cli_config_roots(ed), ed) for ed in projects]
    all_proj_roots = [info[3].resolve() for info, _ in proj_entries]
    use_explicit_nested = eidos_dirs is None or len(projects) > 1

    dirty: list[Path] = []
    first_err: GitResolutionError | None = None
    succeeded_any = False
    for (raw_ed, cfg_root, _display_ed, proj_root), ed in proj_entries:
        proj_res = proj_root.resolve()
        git_root = find_git_root(proj_root)
        raw_eidos_prefix = resolve_eidos_rel_prefix(raw_ed, proj_root)
        eidos_rel_prefix = raw_eidos_prefix or "eidos"
        mem_prefix = f"{raw_eidos_prefix}/memory" if raw_eidos_prefix else "memory"
        if git_root is not None:
            head_cfg = _load_head_commit_config(git_root, proj_res, eidos_rel_prefix, head_ref)
        else:
            head_cfg, _ = load_repo_config_with_errors(eidos_dir=raw_ed, repo_root=cfg_root)
        proj_nested = (
            tuple(
                sorted(
                    f"{other.relative_to(proj_res).as_posix().strip('/')}/"
                    for other in all_proj_roots
                    if other != proj_res and other.is_relative_to(proj_res)
                )
            )
            if use_explicit_nested
            else None
        )
        try:
            diff_files = get_git_diff_files(
                proj_root,
                base_ref=base_ref,
                head_ref=head_ref,
                uncommitted=False,
                repo_config=head_cfg,
                eidos_dir=raw_ed,
                nested_prefixes=proj_nested,
            )
            succeeded_any = True
            filtered = [
                f
                for f in diff_files
                if not is_excluded_by_config(f, head_cfg)
                and not (exclude_memory and (f == mem_prefix or f.startswith(f"{mem_prefix}/")))
            ]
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
    exclude_memory: bool = False,
) -> tuple[Path | None, list[Path]]:
    """Auto-route ``--uncommitted`` / ``--base`` diffs to a single dirty monorepo sub-project or fail on multi-span."""
    if is_explicit_cli_path(path):
        return path, []
    workspace_projects = discover_workspace_eidos_dirs(head_ref=None if uncommitted else head_ref)
    root_eidos = Path.cwd().resolve() / "eidos"
    has_root_eidos = (root_eidos in workspace_projects) if not uncommitted else has_eidos_markers(Path("eidos"))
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
            exclude_memory=exclude_memory,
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


def _detect_cli_eidos_symlink_error(eidos_dir: Path, raw_eidos: Path, config_repo_root: Path) -> str | None:
    """Return a containment diagnostic when ``eidos_dir`` is a symlink, traverses a symlink, or loops."""
    from eidos.core.workspace.config import CONFIG_FILENAME, _find_symlink_parent_for_config
    from eidos.core.workspace.project import _has_symlink_loop

    if _has_symlink_loop(eidos_dir) or _has_symlink_loop(raw_eidos):
        return f"Specifications directory '{eidos_dir}' traverses a symbolic link (symlink loop)."
    sym_parent = _find_symlink_parent_for_config(raw_eidos / CONFIG_FILENAME, repo_root=config_repo_root)
    if sym_parent is not None:
        return f"Specifications directory '{eidos_dir}' traverses a symbolic link (symlink: '{sym_parent}')."
    return None


def reject_symlinked_cli_eidos_dir(
    eidos_dir: Path,
    *,
    json_output: bool = False,
    label: str = "Error",
    extra_json: dict[str, Any] | None = None,
) -> None:
    """Fail closed when ``eidos_dir`` is a symlink, traverses a symlinked ancestor, or contains a symlink loop."""
    raw_eidos, config_repo_root, _, _ = _resolve_cli_config_roots(eidos_dir)
    err = _detect_cli_eidos_symlink_error(eidos_dir, raw_eidos, config_repo_root)
    if err is not None:
        fail_cli(err, json_output=json_output, label=label, extra_json=extra_json)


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
    explicit_target: bool = False,
) -> Path:
    """Resolve the active eidos/ dir, failing closed with discovered sub-project hints at a rootless monorepo."""
    eidos_dir = resolve_cli_eidos_dir(
        target_path,
        hint_files=hint_files,
        param_name=param_name,
        explicit_target=explicit_target,
    )
    if (
        not explicit_target
        and not is_explicit_cli_path(target_path, param_name=param_name)
        and not has_eidos_markers(eidos_dir)
    ):
        from eidos.core.workspace.project import discover_nested_subproject_roots

        nested = [sub / "eidos" for sub in discover_nested_subproject_roots(Path.cwd(), recursive=True)]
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
    *,
    param_name: str = "path",
    explicit_target: bool = False,
) -> Path:
    """Resolve the active ``eidos/`` specification directory for CLI commands (supporting global -p and monorepo sub-projects)."""
    from eidos.core.workspace.config import CONFIG_FILENAME
    from eidos.core.workspace.project import (
        _has_symlink_loop,
        _safe_is_dir,
        _safe_is_file,
        _safe_resolve_or_none,
        find_git_root,
        find_repo_root,
    )

    explicit_sub = explicit_target or _is_subcommand_cli_path(target_path, param_name=param_name)
    global_path = get_global_cli_path()
    if not explicit_sub and global_path is not None:
        target_path = global_path
    explicit = explicit_sub or (global_path is not None)
    if target_path is None or (not explicit and target_path == Path("eidos")):
        if hint_files:
            resolved_hints = resolve_hint_eidos_dirs(hint_files)
            if resolved_hints:
                return resolved_hints[0]
        resolved = Path("eidos")
        if _safe_is_symlink(resolved) or _has_symlink_loop(resolved) or has_eidos_markers(resolved):
            return resolved
        repo_root_cand = find_repo_root()
        repo_eidos = repo_root_cand / "eidos"
        if _safe_is_symlink(repo_eidos) or _has_symlink_loop(repo_eidos) or has_eidos_markers(repo_eidos):
            return repo_eidos
        dot_spec = repo_root_cand / ".spec"
        if _safe_is_dir(dot_spec) and (has_eidos_markers(dot_spec) or _safe_is_file(dot_spec / CONFIG_FILENAME)):
            return dot_spec
        specs_dir = repo_root_cand / "specs"
        if _safe_is_dir(specs_dir) and has_eidos_markers(specs_dir):
            return specs_dir
        if has_eidos_markers(Path(".")):
            return Path(".")
        return resolved
    if _safe_is_symlink(target_path) or _has_symlink_loop(target_path):
        return target_path
    child_eidos = target_path / "eidos"
    child_eidos_is_spec = (
        _safe_is_symlink(child_eidos)
        or _has_symlink_loop(child_eidos)
        or (
            _safe_is_dir(child_eidos)
            and (has_eidos_markers(child_eidos) or _safe_is_file(child_eidos / CONFIG_FILENAME))
        )
    )
    if child_eidos_is_spec and not has_eidos_markers(target_path):
        return child_eidos
    if _safe_is_dir(target_path) and not has_eidos_markers(target_path):
        dot_spec = target_path / ".spec"
        if _safe_is_dir(dot_spec) and (has_eidos_markers(dot_spec) or _safe_is_file(dot_spec / CONFIG_FILENAME)):
            return dot_spec
        if _safe_is_dir(target_path / "specs") and has_eidos_markers(target_path / "specs"):
            return target_path / "specs"
        if _safe_exists(target_path / ".git"):
            return child_eidos
        if "eidos" not in target_path.name.lower():
            git_root = find_git_root(target_path)
            repo = find_repo_root(target_path)
            repo_eidos_cand = repo / "eidos"
            target_res = _safe_resolve_or_none(target_path)
            if (
                target_res is not None
                and repo != target_res
                and (
                    _safe_is_symlink(repo_eidos_cand)
                    or _has_symlink_loop(repo_eidos_cand)
                    or has_eidos_markers(repo_eidos_cand)
                )
                and (
                    (git_root is not None and repo != git_root)
                    or target_path.name in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                )
            ):
                return repo_eidos_cand
        if _safe_is_dir(child_eidos):
            try:
                if not any(child_eidos.iterdir()):
                    return child_eidos
            except OSError:
                pass
    return target_path


def _is_portal_spec_root(cand: Path) -> bool:
    """Return True when ``cand`` is a true Eidos spec root (matching ``resolve_spec_and_repo_roots``)."""
    from eidos.core.workspace.project import _SPEC_SUBDIRS, _safe_is_dir, _safe_is_file
    from eidos.core.workspace.project_paths import _has_eidos_spec_frontmatter

    if cand.name == ".spec":
        return True
    if cand.name == "eidos":
        return has_eidos_markers(cand)
    if _safe_is_file(cand / "system.md") and cand.parent.name != "systems":
        return True
    arch = cand / "architecture"
    if _safe_is_dir(arch):
        if any(_safe_is_dir(arch / sub) for sub in ("containers", "components", "contracts")) or any(
            _safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS - {"architecture"}
        ):
            return True
        with contextlib.suppress(OSError):
            if any(p.name.lower() != "readme.md" and _has_eidos_spec_frontmatter(p) for p in arch.glob("*.md")):
                return True
    return bool(cand.name in ("specs", "spec") and any(_safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS))


def _resolve_portal_safe_roots(
    target: Path,
    *,
    json_output: bool = False,
    label: str = "Error",
) -> tuple[Path, Path, Path, Path]:
    """Validate ``target`` and any discovered ancestor ``eidos/`` directory before dereferencing portal roots."""
    from eidos.core.spec.references import _find_enclosing_git_root
    from eidos.core.workspace.project import _SPEC_SUBDIRS, _has_symlink_loop, _safe_is_dir, _safe_resolve_or_none
    from eidos.portal.generator import _resolve_portal_roots

    reject_symlinked_cli_eidos_dir(target, json_output=json_output, label=label)
    if _safe_resolve_or_none(target) is None:
        fail_cli(
            f"Specifications directory '{target}' cannot be resolved safely (possible symlink loop).",
            json_output=json_output,
            label=label,
        )
    if not _safe_exists(target):
        fail_cli(f"Specifications directory '{target}' not found.", json_output=json_output, label=label)
    if not _safe_is_dir(target):
        fail_cli(f"Specifications path '{target}' is not a directory.", json_output=json_output, label=label)

    anchored = target if target.is_absolute() else (Path.cwd() / target)
    anchored_res = _safe_resolve_or_none(anchored)
    enclosing_git = _find_enclosing_git_root(anchored)

    for child_name in ("eidos", ".spec", "specs"):
        cand_child = anchored / child_name
        if (_safe_is_symlink(cand_child) or _has_symlink_loop(cand_child)) and (
            child_name in ("eidos", ".spec") or _has_symlink_loop(cand_child) or has_eidos_markers(cand_child)
        ):
            reject_symlinked_cli_eidos_dir(cand_child, json_output=json_output, label=label)

    if not _is_portal_spec_root(anchored):
        for depth, cand_parent in enumerate((anchored, *anchored.parents)):
            if depth > 8:
                break
            if cand_parent != anchored:
                rel_first = anchored.relative_to(cand_parent).parts[0]
                if rel_first in _SPEC_SUBDIRS and _is_portal_spec_root(cand_parent):
                    reject_symlinked_cli_eidos_dir(cand_parent, json_output=json_output, label=label)
                    break
                if (
                    "eidos" not in anchored.name.lower()
                    and "spec" not in anchored.name.lower()
                    and rel_first not in _SPEC_SUBDIRS
                    and (
                        enclosing_git is not None
                        or _safe_exists(cand_parent / ".git")
                        or rel_first in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                    )
                ):
                    for child_name in ("eidos", ".spec", "specs"):
                        cand_eidos = cand_parent / child_name
                        if (_safe_is_symlink(cand_eidos) or _has_symlink_loop(cand_eidos)) and (
                            child_name in ("eidos", ".spec")
                            or _has_symlink_loop(cand_eidos)
                            or has_eidos_markers(cand_eidos)
                        ):
                            reject_symlinked_cli_eidos_dir(cand_eidos, json_output=json_output, label=label)
                    if has_eidos_markers(cand_parent / "eidos"):
                        break
            if _safe_exists(cand_parent / ".git") or (enclosing_git is not None and cand_parent == enclosing_git):
                break

    spec_root, repo_root = _resolve_portal_roots(target)

    raw_spec_cand: Path | None = None
    if anchored_res == spec_root:
        raw_spec_cand = anchored
    else:
        for anc in (anchored, *anchored.parents):
            for cand_root in (anc, anc / "eidos", anc / ".spec", anc / "specs"):
                if _safe_resolve_or_none(cand_root) == spec_root:
                    reject_symlinked_cli_eidos_dir(cand_root, json_output=json_output, label=label)
                    raw_spec_cand = cand_root
                    break
            if raw_spec_cand is not None or (anc != anchored and _safe_exists(anc / ".git")):
                break
    raw_spec, config_repo_root, _, _ = _resolve_cli_config_roots(raw_spec_cand or spec_root)
    return raw_spec, spec_root, repo_root, config_repo_root


def detect_non_spec_sibling_dir_error(candidate: Path, raw_eidos: Path) -> str | None:
    """Return an error message when ``raw_eidos`` is a non-spec sibling directory inside a governed repository."""
    from eidos.core.workspace.config import CONFIG_FILENAME
    from eidos.core.workspace.project import (
        _safe_is_dir,
        _safe_is_file,
        _safe_resolve_or_none,
        resolve_spec_and_repo_roots,
    )

    raw_res = _safe_resolve_or_none(raw_eidos)
    if raw_res is None or not _safe_is_dir(raw_res):
        return None
    if has_eidos_markers(raw_eidos) or _safe_is_file(raw_eidos / CONFIG_FILENAME):
        return None
    spec_root, _ = resolve_spec_and_repo_roots(raw_eidos)
    if (
        spec_root != raw_res
        and not raw_res.is_relative_to(spec_root)
        and (has_eidos_markers(spec_root) or _safe_is_file(spec_root / CONFIG_FILENAME))
    ):
        return (
            f"Directory '{candidate}' is not an Eidos specifications directory "
            f"(governing specs are at '{spec_root}'). Pass '--path {spec_root}' instead."
        )
    return None


def resolve_cli_workspace(
    target_path: Path | None = None,
    *,
    hint_files: list[str] | None = None,
    spec_target: str | None = None,
    json_output: bool = False,
    param_name: str = "path",
    explicit_target: bool = False,
    strict_config: bool = True,
    require_eidos: bool = True,
    allow_portal_ascent: bool = False,
    reject_symlinks: bool = True,
    require_exists: bool = False,
    fallback_start: Path | None = None,
    extra_error_json: dict[str, Any] | None = None,
    error_label: str = "Error",
) -> CliWorkspace:
    """Single fail-closed CLI chokepoint resolving paths, symlink containment, and repository configuration."""
    from eidos.core.workspace.config import find_config_file, load_repo_config_with_errors
    from eidos.core.workspace.project import _safe_is_dir

    eff_hints = hint_files
    if (
        spec_target is not None
        and eff_hints is None
        and _looks_like_path_hint(spec_target)
        and not explicit_target
        and not is_explicit_cli_path(target_path, param_name=param_name)
    ):
        eff_hints = [spec_target]

    symlink_error: str | None = None
    if allow_portal_ascent:
        with cli_error_boundary(json_output=json_output, label=error_label, extra_json=extra_error_json):
            candidate = resolve_cli_eidos_dir(
                target_path,
                hint_files=eff_hints,
                param_name=param_name,
                explicit_target=explicit_target,
            )
            raw_eidos, display_eidos, repo_root, config_repo_root = _resolve_portal_safe_roots(
                candidate,
                json_output=json_output,
                label=error_label,
            )
    else:
        with cli_error_boundary(json_output=json_output, label=error_label, extra_json=extra_error_json):
            if require_eidos:
                candidate = require_cli_eidos_dir(
                    target_path,
                    hint_files=eff_hints,
                    json_output=json_output,
                    param_name=param_name,
                    explicit_target=explicit_target,
                )
            else:
                candidate = resolve_cli_eidos_dir(
                    target_path,
                    hint_files=eff_hints,
                    param_name=param_name,
                    explicit_target=explicit_target,
                )
            raw_eidos, config_repo_root, display_eidos, repo_root = _resolve_cli_config_roots(
                candidate,
                fallback_start=fallback_start,
            )
            symlink_error = _detect_cli_eidos_symlink_error(candidate, raw_eidos, config_repo_root)
        if symlink_error is not None and reject_symlinks:
            fail_cli(
                symlink_error,
                json_output=json_output,
                label=error_label,
                extra_json=extra_error_json,
            )
        if reject_symlinks and _safe_exists(candidate) and not _safe_is_dir(candidate):
            fail_cli(
                f"Path '{candidate}' is not a directory.",
                json_output=json_output,
                label=error_label,
                extra_json=extra_error_json,
            )
        if require_exists:
            if not _safe_exists(candidate):
                fail_cli(
                    f"Directory '{candidate}' not found.",
                    json_output=json_output,
                    label=error_label,
                    extra_json=extra_error_json,
                )
            if not _safe_is_dir(candidate):
                fail_cli(
                    f"Path '{candidate}' is not a directory.",
                    json_output=json_output,
                    label=error_label,
                    extra_json=extra_error_json,
                )

    is_explicit = explicit_target or is_explicit_cli_path(target_path, param_name=param_name)
    config_eidos = raw_eidos
    config_root = config_repo_root
    resolved_target_dir = display_eidos
    resolved_spec_root = display_eidos
    if not allow_portal_ascent and symlink_error is None and _safe_exists(raw_eidos):
        from eidos.core.workspace.project import _safe_resolve_or_none, resolve_spec_and_repo_roots

        with cli_error_boundary(json_output=json_output, label=error_label, extra_json=extra_error_json):
            spec_root, _resolved_repo = resolve_spec_and_repo_roots(raw_eidos)
        raw_res = _safe_resolve_or_none(raw_eidos)
        if raw_res is not None and spec_root != raw_res:
            if raw_res.is_relative_to(spec_root):
                cand_raw_spec: Path | None = None
                for anc in raw_eidos.parents:
                    if _safe_resolve_or_none(anc) == spec_root:
                        cand_raw_spec = anc
                        break
                config_eidos = cand_raw_spec or spec_root
                sub_sym_err = _detect_cli_eidos_symlink_error(config_eidos, config_eidos, config_repo_root)
                if sub_sym_err is not None:
                    symlink_error = sub_sym_err
                    if reject_symlinks:
                        fail_cli(
                            symlink_error,
                            json_output=json_output,
                            label=error_label,
                            extra_json=extra_error_json,
                        )
                    _, config_root, _, _ = _resolve_cli_config_roots(config_eidos, fallback_start=fallback_start)
                else:
                    resolved_spec_root = spec_root
            elif reject_symlinks and is_explicit and (require_eidos or strict_config):
                non_spec_err = detect_non_spec_sibling_dir_error(candidate, raw_eidos)
                if non_spec_err is not None:
                    fail_cli(
                        non_spec_err,
                        json_output=json_output,
                        label=error_label,
                        extra_json=extra_error_json,
                    )

    with cli_error_boundary(json_output=json_output, label=error_label, extra_json=extra_error_json):
        if strict_config:
            cfg, cfg_path, cfg_sources = load_cli_repo_config_with_sources(
                config_eidos,
                repo_root=config_root,
                json_output=json_output,
            )
            cfg_errors: tuple[str, ...] = ()
        else:
            cfg_path = find_config_file(eidos_dir=config_eidos, repo_root=config_root)
            cfg, err_list = load_repo_config_with_errors(eidos_dir=config_eidos, repo_root=config_root)
            cfg_sources = {}
            cfg_errors = tuple(err_list)

    norm_target = normalize_cli_spec_target(spec_target, resolved_spec_root) if spec_target is not None else None
    return CliWorkspace(
        raw_eidos_dir=raw_eidos,
        eidos_dir=resolved_spec_root,
        spec_root=resolved_spec_root,
        target_dir=resolved_target_dir,
        repo_root=repo_root,
        config_repo_root=config_repo_root,
        config=cfg,
        config_path=cfg_path,
        config_sources=cfg_sources,
        config_errors=cfg_errors,
        symlink_error=symlink_error,
        normalized_target=norm_target,
    )


def route_git_diff_workspaces(
    path: Path | None,
    *,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    json_output: bool = False,
    strict_config: bool = False,
    reject_symlinks: bool = False,
    allow_multi: bool = False,
    fail_on_git_error: bool = True,
    param_name: str = "path",
    exclude_memory: bool = False,
) -> tuple[list[CliWorkspace], list[Path]]:
    """Route uncommitted or commit-range Git diffs to one or more validated ``CliWorkspace`` instances."""
    if is_explicit_cli_path(path, param_name=param_name):
        ws = resolve_cli_workspace(
            path,
            json_output=json_output,
            param_name=param_name,
            strict_config=strict_config,
            require_eidos=False,
            reject_symlinks=reject_symlinks,
        )
        return [ws], []

    if allow_multi:
        cwd_res = Path.cwd().resolve()
        all_projects = discover_workspace_eidos_dirs(cwd_res, head_ref=None if uncommitted else head_ref)
        root_eidos = cwd_res / "eidos"
        has_root = (root_eidos in all_projects) if not uncommitted else has_eidos_markers(root_eidos)
        nested_projects = [p for p in all_projects if p != root_eidos]
        if nested_projects:
            from eidos.vcs.diff import GitResolutionError

            try:
                dirty_projects = resolve_git_diff_workspace_eidos_dirs(
                    cwd_res,
                    base_ref=base_ref,
                    head_ref=head_ref,
                    uncommitted=uncommitted,
                    eidos_dirs=all_projects,
                    exclude_memory=exclude_memory,
                )
            except GitResolutionError as exc:
                if fail_on_git_error:
                    fail_cli(str(exc), json_output=json_output)
                raise
            if dirty_projects:
                target_dirs = dirty_projects
            elif has_root:
                target_dirs = [root_eidos]
            else:
                target_dirs = all_projects
            workspaces = [
                resolve_cli_workspace(
                    proj_ed,
                    json_output=json_output,
                    param_name=param_name,
                    strict_config=strict_config,
                    require_eidos=False,
                    reject_symlinks=reject_symlinks,
                )
                for proj_ed in target_dirs
            ]
            return workspaces, all_projects
        ws = resolve_cli_workspace(
            path,
            json_output=json_output,
            param_name=param_name,
            strict_config=strict_config,
            require_eidos=False,
            reject_symlinks=reject_symlinks,
        )
        return [ws], all_projects

    routed_dir, ws_dirs = route_git_diff_subproject(
        path,
        base_ref=base_ref,
        head_ref=head_ref,
        uncommitted=uncommitted,
        json_output=json_output,
        exclude_memory=exclude_memory,
    )
    if routed_dir is None:
        return [], ws_dirs
    ws = resolve_cli_workspace(
        routed_dir,
        json_output=json_output,
        param_name=param_name,
        strict_config=strict_config,
        require_eidos=False,
        reject_symlinks=reject_symlinks,
    )
    return [ws], ws_dirs
