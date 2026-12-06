"""Zero-configuration project discovery, Git-native file enumeration, and path ownership matching (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import os
import secrets
import subprocess as subprocess
import sys as sys
from dataclasses import dataclass
from pathlib import Path

from eidos.core.spec.parser import (
    is_root_system_spec_file,
    parse_spec_file,
)
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    EidosConfig,
    load_repo_config_with_errors,
)
from eidos.core.workspace.config import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.workspace.config import (
    has_brace_glob as has_brace_glob,
)
from eidos.core.workspace.config import (
    parse_first_brace_group as parse_first_brace_group,
)
from eidos.core.workspace.project_git import (
    _AGENT_BUNDLE_SUBDIRS as _AGENT_BUNDLE_SUBDIRS,
)
from eidos.core.workspace.project_git import (
    _GIT_TRACKED_EXCLUDED_DIRS as _GIT_TRACKED_EXCLUDED_DIRS,
)
from eidos.core.workspace.project_git import (
    _SUBPROJECT_ROOTS_CACHE as _SUBPROJECT_ROOTS_CACHE,
)
from eidos.core.workspace.project_git import (
    _SUBPROJECT_ROOTS_LOCK as _SUBPROJECT_ROOTS_LOCK,
)
from eidos.core.workspace.project_git import (
    _has_eidos_markers,
    _is_inside_plugin_or_assets,
    find_git_root,
)
from eidos.core.workspace.project_git import (
    _infer_enclosing_repo_root_for_plugin_check as _infer_enclosing_repo_root_for_plugin_check,
)
from eidos.core.workspace.project_git import (
    _is_hex_git_oid as _is_hex_git_oid,
)
from eidos.core.workspace.project_git import (
    _list_gitignored_dirs as _list_gitignored_dirs,
)
from eidos.core.workspace.project_git import (
    _subproject_cache_signature as _subproject_cache_signature,
)
from eidos.core.workspace.project_git import (
    clear_subproject_roots_cache as clear_subproject_roots_cache,
)
from eidos.core.workspace.project_git import (
    discover_nested_subproject_prefixes as discover_nested_subproject_prefixes,
)
from eidos.core.workspace.project_git import (
    discover_nested_subproject_roots as discover_nested_subproject_roots,
)
from eidos.core.workspace.project_git import (
    discover_polyglot_test_files as discover_polyglot_test_files,
)
from eidos.core.workspace.project_git import (
    get_tracked_files as get_tracked_files,
)
from eidos.core.workspace.project_git import (
    is_generated_or_vendored as is_generated_or_vendored,
)
from eidos.core.workspace.project_git import (
    is_safe_git_ref as is_safe_git_ref,
)
from eidos.core.workspace.project_git import (
    is_shallow_git_repository as is_shallow_git_repository,
)
from eidos.core.workspace.project_git import (
    read_git_head_sha as read_git_head_sha,
)
from eidos.core.workspace.project_git import (
    resolve_git_dirs as resolve_git_dirs,
)
from eidos.core.workspace.project_git import (
    scope_git_paths_to_subproject as scope_git_paths_to_subproject,
)
from eidos.core.workspace.project_paths import (
    _NESTED_TEST_DIR_NAMES as _NESTED_TEST_DIR_NAMES,
)
from eidos.core.workspace.project_paths import (
    _PLACEHOLDER_PATHS as _PLACEHOLDER_PATHS,
)
from eidos.core.workspace.project_paths import (
    _POLYGLOT_TEST_CODE_EXTS as _POLYGLOT_TEST_CODE_EXTS,
)
from eidos.core.workspace.project_paths import (
    _REPO_MARKERS,
    _SPEC_SUBDIRS,
)
from eidos.core.workspace.project_paths import (
    _ROOT_TEST_DIR_NAMES as _ROOT_TEST_DIR_NAMES,
)
from eidos.core.workspace.project_paths import (
    _TEST_DIR_EXACT_NAMES as _TEST_DIR_EXACT_NAMES,
)
from eidos.core.workspace.project_paths import (
    _TEST_DIR_SUFFIXES as _TEST_DIR_SUFFIXES,
)
from eidos.core.workspace.project_paths import (
    STANDARD_EXCLUDED_DIRS as STANDARD_EXCLUDED_DIRS,
)
from eidos.core.workspace.project_paths import (
    _append_path_values as _append_path_values,
)
from eidos.core.workspace.project_paths import (
    _escape_regex_char_class_body as _escape_regex_char_class_body,
)
from eidos.core.workspace.project_paths import (
    _glob_fragment_to_regex as _glob_fragment_to_regex,
)
from eidos.core.workspace.project_paths import (
    _glob_to_anchored_regex as _glob_to_anchored_regex,
)
from eidos.core.workspace.project_paths import (
    _glob_with_py312_recursive_star as _glob_with_py312_recursive_star,
)
from eidos.core.workspace.project_paths import (
    _has_excluded_dir_part as _has_excluded_dir_part,
)
from eidos.core.workspace.project_paths import (
    _has_symlink_loop as _has_symlink_loop,
)
from eidos.core.workspace.project_paths import (
    _is_dir_excluded_by_patterns as _is_dir_excluded_by_patterns,
)
from eidos.core.workspace.project_paths import (
    _is_glob_segment_or_pattern as _is_glob_segment_or_pattern,
)
from eidos.core.workspace.project_paths import (
    _is_test_dir_segment as _is_test_dir_segment,
)
from eidos.core.workspace.project_paths import (
    _match_exclude_pattern as _match_exclude_pattern,
)
from eidos.core.workspace.project_paths import (
    _normalize_rel_path as _normalize_rel_path,
)
from eidos.core.workspace.project_paths import (
    _parse_first_brace_group as _parse_first_brace_group,
)
from eidos.core.workspace.project_paths import (
    _safe_is_dir as _safe_is_dir,
)
from eidos.core.workspace.project_paths import (
    _safe_is_file as _safe_is_file,
)
from eidos.core.workspace.project_paths import (
    _safe_rel_parts as _safe_rel_parts,
)
from eidos.core.workspace.project_paths import (
    _safe_resolve_or_none as _safe_resolve_or_none,
)
from eidos.core.workspace.project_paths import (
    discover_container_package_paths as discover_container_package_paths,
)
from eidos.core.workspace.project_paths import (
    extract_entity_paths as extract_entity_paths,
)
from eidos.core.workspace.project_paths import (
    is_dotnet_bin_dir as is_dotnet_bin_dir,
)
from eidos.core.workspace.project_paths import (
    is_excluded_by_config as is_excluded_by_config,
)
from eidos.core.workspace.project_paths import (
    is_polyglot_test_file as is_polyglot_test_file,
)
from eidos.core.workspace.project_paths import (
    is_test_binding_path_allowed as is_test_binding_path_allowed,
)
from eidos.core.workspace.project_paths import (
    match_path_pattern as match_path_pattern,
)
from eidos.core.workspace.project_paths import (
    matches_owned_paths as matches_owned_paths,
)
from eidos.core.workspace.project_paths import (
    normalize_rel_path as normalize_rel_path,
)
from eidos.core.workspace.project_paths import (
    parse_test_binding as parse_test_binding,
)

_DEFAULT_BASE_REF_CANDIDATES: tuple[str, ...] = (
    "origin/main",
    "main",
    "origin/master",
    "master",
    "HEAD~1",
)


@dataclass(frozen=True)
class ProjectConfig:
    """Resolved project layout and metadata derived from Git, eidos/system.adoc, and optional eidos/eidos.yaml."""

    repo_root: Path
    eidos_dir: Path
    cache_dir: Path
    system_id: str | None
    system_title: str
    base_ref_candidates: tuple[str, ...] = _DEFAULT_BASE_REF_CANDIDATES
    repo_config: EidosConfig = DEFAULT_CONFIG


def check_not_symlink(
    path: Path,
    *,
    root: Path | None = None,
    stop_at: Path | None = None,
    error_cls: type[Exception] = ValueError,
) -> None:
    """Raise ``error_cls`` if ``path``, ``root``, ``stop_at``, or any ancestor up to ``root``/``stop_at`` is a symlink."""
    if path.is_symlink():
        raise error_cls(f"Destination path '{path}' is a symlink; refusing to operate through symlink.")
    stop_raw: set[Path] = set()
    stop_resolved: set[Path] = set()
    for bound, label in ((root, "root"), (stop_at, "boundary")):
        if bound is not None:
            if bound.is_symlink():
                raise error_cls(f"Destination {label} '{bound}' is a symlink; refusing to operate through symlink.")
            stop_raw.add(bound)
            stop_raw.add(bound.absolute())
            with contextlib.suppress(OSError, RuntimeError):
                stop_resolved.add(bound.resolve(strict=False))

    if stop_raw or stop_resolved:
        if path in stop_raw or path.absolute() in stop_raw:
            return
        with contextlib.suppress(OSError, RuntimeError):
            if path.resolve(strict=False) in stop_resolved:
                return

    for parent in path.parents:
        if (
            not stop_raw
            and not stop_resolved
            and parent.parent == Path(parent.anchor)
            and parent.name in ("tmp", "var", "etc")
        ):
            break
        if parent.is_symlink():
            raise error_cls(
                f"Parent directory '{parent}' of '{path}' is a symlink; refusing to operate through symlink."
            )
        if stop_raw or stop_resolved:
            if parent in stop_raw or parent.absolute() in stop_raw:
                break
            with contextlib.suppress(OSError, RuntimeError):
                if parent.resolve(strict=False) in stop_resolved:
                    break


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    root: Path | None = None,
    default_mode: int = 0o666,
    error_cls: type[Exception] = ValueError,
) -> None:
    """Atomically write ``data`` to ``path``, rejecting symlinks and preserving permissions (or ``default_mode & ~umask``)."""
    check_not_symlink(path, root=root, error_cls=error_cls)
    path.parent.mkdir(parents=True, exist_ok=True)
    check_not_symlink(path, root=root, error_cls=error_cls)

    existing_mode = (path.stat().st_mode & 0o7777) if path.exists() else None
    create_mode = 0o600 if existing_mode is not None else default_mode
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    tmp_path: Path | None = None
    try:
        for _ in range(32):
            cand = path.parent / f".{path.name}.{secrets.token_hex(6)}.tmp"
            try:
                fd = os.open(str(cand), open_flags, create_mode)
            except FileExistsError:
                continue
            tmp_path = cand
            break
        else:  # pragma: no cover
            raise RuntimeError(f"Could not allocate temporary file in '{path.parent}'.")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink()


def find_repo_root(start_dir: Path | None = None) -> Path:
    """Find the nearest owning project/sub-project root containing eidos/ living specifications, or the enclosing .git root."""
    cwd = (start_dir or Path.cwd()).resolve()
    if cwd.is_file():
        cwd = cwd.parent

    for parent in (cwd, *cwd.parents):
        if parent.name == "eidos" and not _is_inside_plugin_or_assets(parent) and _has_eidos_markers(parent):
            return parent.parent
        eidos_cand = parent / "eidos"
        if eidos_cand.is_dir() and not _is_inside_plugin_or_assets(eidos_cand) and _has_eidos_markers(eidos_cand):
            return parent
        if (parent / ".git").exists():
            return parent

    if not _is_inside_plugin_or_assets(cwd) and (cwd.name == "eidos" or _has_eidos_markers(cwd)):
        return cwd.parent

    git_root = find_git_root(cwd)
    if git_root is not None:
        return git_root

    return cwd


def resolve_spec_and_repo_roots(
    root_dir: Path | None = None,
    doc_path: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve (spec_root, repo_root) for standard ('eidos/', '.spec/'), custom ('specs/'), or subdirectory paths."""
    if root_dir is None and doc_path is None:
        repo = find_repo_root(None)
        return (repo / "eidos").resolve(), repo

    base = (root_dir if root_dir is not None else (doc_path.parent if doc_path is not None else Path.cwd())).resolve()
    if _is_inside_plugin_or_assets(base):
        repo = find_repo_root(base)
        return (repo / "eidos").resolve(), repo

    # 1. If base itself is a repo root containing a standard child spec directory ('eidos', '.spec', 'specs')
    for child_name in ("eidos", ".spec", "specs"):
        child = base / child_name
        if child.is_dir() and (child_name == ".spec" or _has_eidos_markers(child)):
            return child.resolve(), base

    if base.name in ("eidos", ".spec", "specs", "spec") and not any(
        p.name in ("eidos", ".spec", "specs", "spec") for p in base.parents
    ):
        return base, base.parent

    def _is_spec_root(cand: Path) -> bool:
        if _is_inside_plugin_or_assets(cand):
            return False
        if any(
            (cand / sub_name).is_dir() and (sub_name == ".spec" or _has_eidos_markers(cand / sub_name))
            for sub_name in ("eidos", ".spec")
        ):
            return False
        if cand.name == ".spec":
            return True
        if cand.name == "eidos":
            return _has_eidos_markers(cand)
        if (cand / "system.adoc").is_file() and is_root_system_spec_file(cand / "system.adoc"):
            return True
        if (cand / "architecture").is_dir():
            arch = cand / "architecture"
            if (
                any((arch / sub).is_dir() for sub in ("containers", "components", "contracts"))
                or any(arch.glob("*.adoc"))
                or any((cand / sub).is_dir() for sub in _SPEC_SUBDIRS - {"architecture"})
            ):
                return True
        return bool(cand.name in ("specs", "spec") and any((cand / sub).is_dir() for sub in _SPEC_SUBDIRS))

    def _repo_root_for_spec_root(spec_cand: Path) -> Path:
        if spec_cand.name in ("eidos", ".spec", "specs", "spec"):
            return spec_cand.parent
        if (spec_cand / "src").is_dir() or any((spec_cand / m).exists() for m in _REPO_MARKERS):
            return spec_cand
        if spec_cand.parent.name.startswith("pytest-"):
            return spec_cand
        return spec_cand.parent

    # 2. Walk (base, *base.parents) (and doc_path parents if provided) to find spec_root
    search_roots = [base]
    if doc_path is not None:
        res_doc_parent = doc_path.resolve().parent
        if res_doc_parent != base:
            search_roots.append(res_doc_parent)

    for start in search_roots:
        for depth, cand in enumerate((start, *start.parents)):
            if depth > 8:
                break
            if cand != start:
                try:
                    rel_first = start.relative_to(cand).parts[0]
                except ValueError:
                    break
                if rel_first in _SPEC_SUBDIRS and _is_spec_root(cand):
                    return cand, _repo_root_for_spec_root(cand)
                eidos_child = cand / "eidos"
                if (
                    "eidos" not in start.name.lower()
                    and "spec" not in start.name.lower()
                    and rel_first not in _SPEC_SUBDIRS
                    and eidos_child.is_dir()
                    and not _is_inside_plugin_or_assets(eidos_child)
                    and _has_eidos_markers(eidos_child)
                    and (
                        find_git_root(cand) is not None
                        or rel_first in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                    )
                ):
                    return eidos_child.resolve(), cand
            elif _is_spec_root(cand):
                return cand, _repo_root_for_spec_root(cand)
            if (cand / ".git").exists():
                break

    if base.name in ("eidos", ".spec", "specs", "spec"):
        return base, base.parent

    # 3. Check if an immediate or ancestor directory is a repo root with markers
    for depth, cand in enumerate((base.parent, *base.parents)):
        if depth > 5:
            break
        if any((cand / m).exists() for m in _REPO_MARKERS):
            try:
                rel_parts = base.relative_to(cand).parts
            except ValueError:
                break
            if rel_parts and rel_parts[0] not in ("src", "tests", "services", "packages"):
                spec_root = (cand / rel_parts[0]).resolve()
                return spec_root, cand
            break

    # 4. Fallback
    if (base.parent / "src").is_dir() or (base.parent / ".git").exists():
        return base, base.parent
    return base, base


def load_project(
    start_dir: Path | None = None,
    eidos_dir: Path | None = None,
    repo_root: Path | None = None,
) -> ProjectConfig:
    """Resolve project root, eidos directory, cache directory, repo configuration, and system metadata."""
    if repo_root is not None:
        root = Path(repo_root).resolve()
        if eidos_dir is not None:
            ed_path = Path(eidos_dir)
            resolved_eidos = ed_path.resolve() if ed_path.is_absolute() else (root / ed_path).resolve()
        else:
            resolved_eidos = (root / "eidos").resolve()
    elif eidos_dir is not None:
        ed = Path(eidos_dir).resolve()
        spec_root, root = resolve_spec_and_repo_roots(ed)
        resolved_eidos = ed if ed.name == "eidos" or not spec_root.exists() else spec_root
    else:
        root = find_repo_root(start_dir)
        resolved_eidos = (root / "eidos").resolve()

    cache_dir = resolved_eidos / ".cache"

    system_id: str | None = None
    system_title: str = root.name

    sys_file = resolved_eidos / "system.adoc"
    if sys_file.is_file():
        try:
            doc = parse_spec_file(sys_file)
            fm = doc.frontmatter or {}
            if fm.get("id"):
                system_id = str(fm["id"]).strip()
            if fm.get("title") or doc.title:
                system_title = str(fm.get("title") or doc.title).strip()
        except OSError:
            pass

    repo_cfg, _ = load_repo_config_with_errors(eidos_dir=resolved_eidos, repo_root=root)
    base_candidates = (
        tuple(dict.fromkeys([repo_cfg.drift.base_ref, *_DEFAULT_BASE_REF_CANDIDATES]))
        if repo_cfg.drift.base_ref
        else _DEFAULT_BASE_REF_CANDIDATES
    )

    return ProjectConfig(
        repo_root=root,
        eidos_dir=resolved_eidos,
        cache_dir=cache_dir,
        system_id=system_id,
        system_title=system_title,
        base_ref_candidates=base_candidates,
        repo_config=repo_cfg,
    )
