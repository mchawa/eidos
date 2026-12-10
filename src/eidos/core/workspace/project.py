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
    is_root_system_spec_file as is_root_system_spec_file,
)
from eidos.core.spec.parser import (
    parse_spec_file,
)
from eidos.core.workspace.config import (
    CONFIG_FILENAME as CONFIG_FILENAME,
)
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    EidosConfig,
)
from eidos.core.workspace.config import (
    _find_symlink_parent_for_config as _find_symlink_parent_for_config,
)
from eidos.core.workspace.config import (
    expand_brace_globs as expand_brace_globs,
)
from eidos.core.workspace.config import (
    has_brace_glob as has_brace_glob,
)
from eidos.core.workspace.config import (
    load_repo_config_with_errors as load_repo_config_with_errors,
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
    _has_eidos_markers as _has_eidos_markers,
)
from eidos.core.workspace.project_git import (
    _infer_enclosing_repo_root_for_plugin_check as _infer_enclosing_repo_root_for_plugin_check,
)
from eidos.core.workspace.project_git import (
    _is_hex_git_oid as _is_hex_git_oid,
)
from eidos.core.workspace.project_git import (
    _is_inside_plugin_or_assets as _is_inside_plugin_or_assets,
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
    find_git_root as find_git_root,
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
from eidos.core.workspace.project_globs import (
    _escape_regex_char_class_body as _escape_regex_char_class_body,
)
from eidos.core.workspace.project_globs import (
    _glob_fragment_to_regex as _glob_fragment_to_regex,
)
from eidos.core.workspace.project_globs import (
    _glob_to_anchored_regex as _glob_to_anchored_regex,
)
from eidos.core.workspace.project_globs import (
    _glob_with_py312_recursive_star as _glob_with_py312_recursive_star,
)
from eidos.core.workspace.project_globs import (
    _is_glob_segment_or_pattern as _is_glob_segment_or_pattern,
)
from eidos.core.workspace.project_globs import (
    _normalize_rel_path as _normalize_rel_path,
)
from eidos.core.workspace.project_globs import (
    _parse_first_brace_group as _parse_first_brace_group,
)
from eidos.core.workspace.project_globs import (
    escape_bracket_glob as escape_bracket_glob,
)
from eidos.core.workspace.project_globs import (
    escape_literal_bracket_segments as escape_literal_bracket_segments,
)
from eidos.core.workspace.project_globs import (
    glob_with_literal_brackets as glob_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    has_char_class_range as has_char_class_range,
)
from eidos.core.workspace.project_globs import (
    has_glob_magic as has_glob_magic,
)
from eidos.core.workspace.project_globs import (
    has_wildcard_glob as has_wildcard_glob,
)
from eidos.core.workspace.project_globs import (
    is_char_class_bracket_segment as is_char_class_bracket_segment,
)
from eidos.core.workspace.project_globs import (
    match_path_pattern as match_path_pattern,
)
from eidos.core.workspace.project_globs import (
    match_pattern_with_literal_brackets as match_pattern_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    matches_owned_paths as matches_owned_paths,
)
from eidos.core.workspace.project_globs import (
    normalize_glob_char_class_negation as normalize_glob_char_class_negation,
)
from eidos.core.workspace.project_globs import (
    normalize_rel_path as normalize_rel_path,
)
from eidos.core.workspace.project_globs import (
    segment_aware_bracket_escape as segment_aware_bracket_escape,
)
from eidos.core.workspace.project_globs import (
    segment_matches_with_literal_brackets as segment_matches_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    split_brace_aware_csv as split_brace_aware_csv,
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
    _REPO_MARKERS as _REPO_MARKERS,
)
from eidos.core.workspace.project_paths import (
    _ROOT_TEST_DIR_NAMES as _ROOT_TEST_DIR_NAMES,
)
from eidos.core.workspace.project_paths import (
    _SPEC_SUBDIRS as _SPEC_SUBDIRS,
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
    _has_excluded_dir_part as _has_excluded_dir_part,
)
from eidos.core.workspace.project_paths import (
    _has_symlink_loop as _has_symlink_loop,
)
from eidos.core.workspace.project_paths import (
    _is_dir_excluded_by_patterns as _is_dir_excluded_by_patterns,
)
from eidos.core.workspace.project_paths import (
    _is_test_dir_segment as _is_test_dir_segment,
)
from eidos.core.workspace.project_paths import (
    _match_exclude_pattern as _match_exclude_pattern,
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
    parse_test_binding as parse_test_binding,
)
from eidos.core.workspace.workspace_context import (
    WorkspaceContext as WorkspaceContext,
)
from eidos.core.workspace.workspace_context import (
    _infer_ambient_mount_repo_root as _infer_ambient_mount_repo_root,
)
from eidos.core.workspace.workspace_context import (
    _is_repo_named_eidos_path as _is_repo_named_eidos_path,
)
from eidos.core.workspace.workspace_context import (
    check_not_symlink as check_not_symlink,
)
from eidos.core.workspace.workspace_context import (
    find_repo_root as find_repo_root,
)
from eidos.core.workspace.workspace_context import (
    find_symlink_ancestor as find_symlink_ancestor,
)
from eidos.core.workspace.workspace_context import (
    resolve_spec_and_repo_roots as resolve_spec_and_repo_roots,
)
from eidos.core.workspace.workspace_context import (
    resolve_workspace_context as resolve_workspace_context,
)
from eidos.core.workspace.workspace_context import (
    validate_contained_path as validate_contained_path,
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


def load_project(
    start_dir: Path | None = None,
    eidos_dir: Path | None = None,
    repo_root: Path | None = None,
) -> ProjectConfig:
    """Resolve project root, eidos directory, cache directory, repo configuration, and system metadata."""
    ws = resolve_workspace_context(
        start_dir=start_dir,
        eidos_dir=eidos_dir,
        repo_root=repo_root,
        compute_nested_prefixes=False,
    )
    root = ws.resolved_repo_root
    resolved_eidos = ws.resolved_eidos_dir
    cache_dir = resolved_eidos / ".cache"

    system_id: str | None = None
    system_title: str = root.name

    sys_file = resolved_eidos / "system.adoc"
    if not ws.is_symlink_or_escape and not sys_file.is_symlink() and _safe_is_file(sys_file):
        try:
            doc = parse_spec_file(sys_file)
            fm = doc.frontmatter or {}
            if fm.get("id"):
                system_id = str(fm["id"]).strip()
            if fm.get("title") or doc.title:
                system_title = str(fm.get("title") or doc.title).strip()
        except OSError:
            pass

    repo_cfg = ws.repo_config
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
