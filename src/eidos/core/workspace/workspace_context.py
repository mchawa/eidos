"""Validated WorkspaceContext construction and canonical symlink-safe containment (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from eidos.core.spec.parser import is_root_system_spec_file
from eidos.core.workspace.config import (
    _find_nearest_git_root,
    _find_symlink_parent_for_config,
    _safe_has_git_marker,
)
from eidos.core.workspace.project_git import (
    _has_eidos_markers,
    _is_inside_plugin_or_assets,
    discover_nested_subproject_prefixes,
    find_git_root,
)
from eidos.core.workspace.project_paths import (
    _REPO_MARKERS,
    _SPEC_SUBDIRS,
    _has_symlink_loop,
    _is_symlink_or_junction,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
)

if TYPE_CHECKING:
    from eidos.core.workspace.config import EidosConfig


def find_symlink_ancestor(raw_path: Path, *, repo_root: Path | None = None) -> Path | None:
    """Return the first symlinked ancestor directory of ``raw_path`` strictly below ``repo_root`` (or cwd / nearest ``.git``)."""
    return _find_symlink_parent_for_config(raw_path, repo_root=repo_root)


def _has_in_repo_or_direct_symlink(raw_path: Path, *, allow_toplevel_git_repo: bool = False) -> Path | None:
    """Return ``raw_path`` if it is a symlink/junction, or any symlink/junction strictly below its nearest ``.git`` root."""
    uncollapsed = raw_path if raw_path.is_absolute() else (Path.cwd() / raw_path)
    norm = Path(os.path.normpath(str(uncollapsed)))
    git_root = _find_nearest_git_root(norm)
    if git_root is not None:
        sym_below = _find_symlink_parent_for_config(uncollapsed / "_probe", repo_root=git_root)
        if sym_below is not None:
            return sym_below
    for cand in (raw_path, uncollapsed, norm):
        if _is_symlink_or_junction(cand):
            if (
                allow_toplevel_git_repo
                and git_root is None
                and _safe_has_git_marker(cand)
                and cand.name not in ("eidos", ".spec", "specs", "spec")
            ):
                return None
            return cand
    return None


def _has_upward_symlink_ancestor(path: Path) -> Path | None:
    """Return the first upward/self-ancestor symlink above ``path`` (e.g. ``repo/evil_sym -> repo``), or ``None``."""
    for anc in path.parents:
        if _is_symlink_or_junction(anc):
            anc_res = _safe_resolve_or_none(anc)
            anc_par_res = _safe_resolve_or_none(anc.parent)
            if anc_res is None or (
                anc_par_res is not None and (anc_par_res == anc_res or anc_par_res.is_relative_to(anc_res))
            ):
                return anc
    return None


def _step_contained_segments(
    start: Path,
    rel_parts: tuple[str, ...],
    *,
    orig_path: Path,
    root: Path | None,
    require_contained: bool,
    error_cls: type[Exception],
) -> None:
    """Walk lexical segments strictly below ``start``, rejecting symlinks/junctions and post-entry ``..`` escapes."""
    cur = start
    depth = 0
    for seg in rel_parts:
        if seg in ("", "."):
            continue
        if seg == "..":
            if depth == 0:
                if root is not None and require_contained:
                    raise error_cls(f"Path '{orig_path}' escapes repository root '{root}' via '..' traversal.")
                break
            depth -= 1
            cur = cur.parent
            continue
        cur = cur / seg
        depth += 1
        if _is_symlink_or_junction(cur):
            raise error_cls(
                f"Parent directory '{cur}' of '{orig_path}' is a symlink or junction; refusing to operate through symlink."
            )


def _find_bound_entry(
    uncollapsed: Path,
    b_anchored: Path,
    b_norm: Path,
    b_res: Path | None,
    *,
    orig_path: Path,
    error_cls: type[Exception],
) -> tuple[Path, tuple[str, ...]] | None:
    """Return ``(entry_prefix, remaining_parts)`` where ``uncollapsed`` enters the containment boundary, or ``None``."""
    for cand in dict.fromkeys(p for p in (b_anchored, b_norm, b_res) if p is not None):
        if uncollapsed.parts[: len(cand.parts)] == cand.parts:
            return cand, uncollapsed.parts[len(cand.parts) :]
    anchor = uncollapsed.anchor
    cur = Path(anchor) if anchor else Path(".")
    for idx in range(1 if anchor else 0, len(uncollapsed.parts)):
        part = uncollapsed.parts[idx]
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if cur == b_norm or (
            b_res is not None and not _is_symlink_or_junction(cur) and _safe_resolve_or_none(cur) == b_res
        ):
            if cur != b_norm and (bad_anc := _has_upward_symlink_ancestor(cur)) is not None:
                raise error_cls(
                    f"Parent directory '{bad_anc}' of '{orig_path}' is a symlink or junction; "
                    "refusing to operate through symlink."
                )
            return cur, uncollapsed.parts[idx + 1 :]
    return None


def _reject_dotdot_popped_symlinks(
    uncollapsed: Path,
    *,
    orig_label: Path | str,
    error_cls: type[Exception],
) -> None:
    """Reject any symlink/junction segment erased by a following ``..`` segment."""
    if ".." not in uncollapsed.parts:
        return
    anchor = uncollapsed.anchor
    cur = Path(anchor) if anchor else Path(".")
    for part in uncollapsed.parts[1 if anchor else 0 :]:
        if part in ("", "."):
            continue
        if part == "..":
            if _is_symlink_or_junction(cur):
                raise error_cls(
                    f"Parent directory '{cur}' of '{orig_label}' is a symlink or junction; "
                    "refusing to operate through symlink."
                )
            cur = cur.parent
            continue
        cur = cur / part


def validate_contained_path(
    path: Path,
    *,
    root: Path | None = None,
    stop_at: Path | None = None,
    require_contained: bool = True,
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Validate that ``path`` has no symlinks/junctions below ``root``/``stop_at`` and stays contained within ``root``."""
    if "\x00" in str(path):
        raise error_cls(f"Destination path '{path}' contains an embedded NUL byte.")
    raw_p = Path(path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    norm_path = Path(os.path.normpath(str(uncollapsed)))

    for cand in (raw_p, uncollapsed, norm_path):
        if _is_symlink_or_junction(cand):
            raise error_cls(f"Destination path '{path}' is a symlink or junction; refusing to operate through symlink.")
    if _has_symlink_loop(uncollapsed):
        raise error_cls(f"Destination path '{path}' contains a symlink loop; refusing to operate through symlink.")
    _reject_dotdot_popped_symlinks(uncollapsed, orig_label=path, error_cls=error_cls)

    resolved_bounds: dict[str, tuple[Path, Path, Path | None]] = {}
    for bound, label in ((root, "root"), (stop_at, "boundary")):
        if bound is not None:
            if "\x00" in str(bound):
                raise error_cls(f"Destination {label} '{bound}' contains an embedded NUL byte.")
            raw_b = Path(bound)
            anchored_b = raw_b if raw_b.is_absolute() else (Path.cwd() / raw_b)
            norm_b = Path(os.path.normpath(str(anchored_b)))
            for b_cand in (raw_b, anchored_b, norm_b):
                if _is_symlink_or_junction(b_cand):
                    raise error_cls(
                        f"Destination {label} '{bound}' is a symlink or junction; refusing to operate through symlink."
                    )
            if _has_symlink_loop(anchored_b):
                raise error_cls(
                    f"Destination {label} '{bound}' contains a symlink loop; refusing to operate through symlink."
                )
            _reject_dotdot_popped_symlinks(anchored_b, orig_label=bound, error_cls=error_cls)
            b_git = _find_nearest_git_root(norm_b)
            if b_git is not None and norm_b != b_git:
                sym_b = _find_symlink_parent_for_config(anchored_b / "_probe", repo_root=b_git)
                if sym_b is not None:
                    raise error_cls(
                        f"Destination {label} '{bound}' traverses a symlink or junction ('{sym_b}'); "
                        "refusing to operate through symlink."
                    )
            resolved_bounds[label] = (anchored_b, norm_b, _safe_resolve_or_none(anchored_b))

    active_info = resolved_bounds.get("root") or resolved_bounds.get("boundary")
    entered = False
    if active_info is not None:
        entry = _find_bound_entry(uncollapsed, *active_info, orig_path=path, error_cls=error_cls)
        if entry is not None:
            entered = True
            _step_contained_segments(
                entry[0], entry[1], orig_path=path, root=root, require_contained=require_contained, error_cls=error_cls
            )
        if not (root is not None and require_contained) and norm_path.is_relative_to(active_info[1]):
            _step_contained_segments(
                active_info[1],
                norm_path.relative_to(active_info[1]).parts,
                orig_path=path,
                root=None,
                require_contained=False,
                error_cls=error_cls,
            )
    elif not raw_p.is_absolute():
        _step_contained_segments(
            Path.cwd(), raw_p.parts, orig_path=path, root=None, require_contained=False, error_cls=error_cls
        )

    if not (root is not None and require_contained):
        git_root = _find_nearest_git_root(norm_path)
        if git_root is not None:
            git_entry = _find_bound_entry(
                uncollapsed,
                git_root,
                git_root,
                _safe_resolve_or_none(git_root),
                orig_path=path,
                error_cls=error_cls,
            )
            if git_entry is not None:
                _step_contained_segments(
                    git_entry[0],
                    git_entry[1],
                    orig_path=path,
                    root=None,
                    require_contained=False,
                    error_cls=error_cls,
                )
            if norm_path.is_relative_to(git_root):
                _step_contained_segments(
                    git_root,
                    norm_path.relative_to(git_root).parts,
                    orig_path=path,
                    root=None,
                    require_contained=False,
                    error_cls=error_cls,
                )

    resolved_path = _safe_resolve_or_none(uncollapsed)
    if root is not None and require_contained:
        resolved_root = resolved_bounds["root"][2]
        if resolved_path is None or resolved_root is None:
            raise error_cls(f"Path '{path}' could not be resolved safely within root '{root}'.")
        if resolved_path != resolved_root and not resolved_path.is_relative_to(resolved_root):
            raise error_cls(f"Path '{path}' escapes repository root '{root}'.")
        if not entered:
            raise error_cls(
                f"Destination path '{path}' traverses a symlink or junction; refusing to operate through symlink."
            )

    return resolved_path if resolved_path is not None else norm_path


@dataclass(frozen=True)
class ContainedPath:
    """Immutable capability token representing a symlink-validated, root-contained filesystem path."""

    raw: Path
    resolved: Path
    root: Path | None = None


def resolve_contained_path(
    path: Path,
    *,
    root: Path | None = None,
    stop_at: Path | None = None,
    allow_missing: bool = False,
    error_cls: type[Exception] = ValueError,
) -> ContainedPath:
    """Validate ``path`` against symlinks, loops, and containment, returning an immutable ``ContainedPath``.

    Always validates symlink and containment invariants before checking existence so dangling symlinks and
    containment escapes fail closed with ``error_cls``. When ``allow_missing=False`` (default), raises
    ``FileNotFoundError`` if the validated target does not exist on disk.
    """
    raw_path = Path(path)
    resolved_path = validate_contained_path(
        raw_path,
        root=root,
        stop_at=stop_at,
        require_contained=root is not None,
        error_cls=error_cls,
    )
    resolved_root: Path | None = None
    if root is not None:
        raw_root = Path(root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        resolved_root = _safe_resolve_or_none(anchored_root) or Path(os.path.normpath(str(anchored_root)))
    if not allow_missing:
        try:
            os.stat(resolved_path)
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise FileNotFoundError(f"Contained path does not exist: '{path}'") from exc
        except OSError as exc:
            raise error_cls(f"Path '{path}' could not be inspected safely: {exc}") from exc
    return ContainedPath(raw=raw_path, resolved=resolved_path, root=resolved_root)


def check_not_symlink(
    path: Path,
    *,
    root: Path | None = None,
    stop_at: Path | None = None,
    error_cls: type[Exception] = ValueError,
) -> None:
    """Raise ``error_cls`` if ``path``, ``root``, ``stop_at``, or any ancestor below ``root``/``stop_at`` is a symlink."""
    validate_contained_path(path, root=root, stop_at=stop_at, require_contained=False, error_cls=error_cls)


def _is_repo_named_eidos_path(path: Path) -> bool:
    """Return True when ``path`` is named ``eidos`` but is a repository root rather than a spec directory."""
    if path.name != "eidos":
        return False
    return _safe_is_dir(path / "eidos") or _safe_has_git_marker(path)


def find_repo_root(start_dir: Path | None = None) -> Path:
    """Find the nearest owning project/sub-project root containing eidos/ living specifications, or the enclosing .git root."""
    raw_cwd = start_dir or Path.cwd()
    cwd = _safe_resolve_or_none(raw_cwd) or Path(
        os.path.normpath(str(raw_cwd if raw_cwd.is_absolute() else (Path.cwd() / raw_cwd)))
    )
    if _safe_is_file(cwd):
        cwd = cwd.parent

    for parent in (cwd, *cwd.parents):
        eidos_cand = parent / "eidos"
        if _safe_is_dir(eidos_cand) and not _is_inside_plugin_or_assets(eidos_cand) and _has_eidos_markers(eidos_cand):
            return parent
        if _safe_has_git_marker(parent):
            return parent
        if (
            parent.name == "eidos"
            and _has_eidos_markers(parent)
            and not _is_inside_plugin_or_assets(parent)
            and not _is_repo_named_eidos_path(parent)
        ):
            return parent.parent

    if (
        not _has_symlink_loop(cwd)
        and not _is_inside_plugin_or_assets(cwd)
        and not _is_repo_named_eidos_path(cwd)
        and (cwd.name == "eidos" or _has_eidos_markers(cwd))
    ):
        return cwd.parent

    git_root = None if _has_symlink_loop(cwd) else find_git_root(cwd)
    if git_root is not None:
        return git_root

    return cwd


def resolve_spec_and_repo_roots(
    root_dir: Path | None = None,
    doc_path: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve (spec_root, repo_root) for standard ('eidos/', '.spec/'), custom ('specs/'), or subdirectory paths."""
    from eidos.core.workspace.config import CONFIG_FILENAME

    def _safe_exists_local(p: Path) -> bool:
        with contextlib.suppress(OSError, ValueError):
            return p.exists()
        return False

    if root_dir is None and doc_path is None:
        cwd_now = Path.cwd()
        if _has_symlink_loop(cwd_now):
            norm_cwd = Path(os.path.normpath(str(cwd_now)))
            return norm_cwd / "eidos", norm_cwd
        repo = find_repo_root(None)
        eidos_dir = repo / "eidos"
        if _is_symlink_or_junction(eidos_dir) or _has_symlink_loop(eidos_dir):
            return eidos_dir, repo
        return (_safe_resolve_or_none(eidos_dir) or eidos_dir), repo

    raw_base = root_dir if root_dir is not None else (doc_path.parent if doc_path is not None else Path.cwd())
    raw_base_abs = Path(os.path.normpath(str(raw_base if raw_base.is_absolute() else (Path.cwd() / raw_base))))
    if (
        _has_symlink_loop(raw_base)
        or _has_in_repo_or_direct_symlink(raw_base, allow_toplevel_git_repo=True) is not None
    ):
        return raw_base_abs, (
            raw_base_abs.parent if raw_base_abs.name in ("eidos", ".spec", "specs", "spec") else raw_base_abs
        )
    base = _safe_resolve_or_none(raw_base)
    if base is None:
        return raw_base_abs, (
            raw_base_abs.parent if raw_base_abs.name in ("eidos", ".spec", "specs", "spec") else raw_base_abs
        )
    if _is_inside_plugin_or_assets(base):
        repo = find_repo_root(base)
        eidos_dir = repo / "eidos"
        if _is_symlink_or_junction(eidos_dir) or _has_symlink_loop(eidos_dir):
            return eidos_dir, repo
        return (_safe_resolve_or_none(eidos_dir) or eidos_dir), repo

    for child_name in ("eidos", ".spec", "specs"):
        child = base / child_name
        if _is_symlink_or_junction(child) or _has_symlink_loop(child):
            if child_name == "eidos" or (
                _safe_is_dir(child)
                and (_has_eidos_markers(child) or (child_name == ".spec" and _safe_is_file(child / CONFIG_FILENAME)))
            ):
                return child, base
            continue
        if _safe_is_dir(child) and (
            _has_eidos_markers(child) or (child_name == ".spec" and _safe_is_file(child / CONFIG_FILENAME))
        ):
            return (_safe_resolve_or_none(child) or child), base

    is_named_repo_root = _safe_has_git_marker(base) or _safe_is_dir(base / "eidos")
    if (
        base.name in ("eidos", ".spec", "specs", "spec")
        and not is_named_repo_root
        and not any(p.name in ("eidos", ".spec", "specs", "spec") for p in base.parents)
    ):
        return base, base.parent

    def _is_spec_root(cand: Path) -> bool:
        if _is_inside_plugin_or_assets(cand):
            return False
        if any(
            _safe_is_dir(cand / sub_name)
            and (
                _has_eidos_markers(cand / sub_name)
                or (sub_name == ".spec" and _safe_is_file(cand / sub_name / CONFIG_FILENAME))
            )
            for sub_name in ("eidos", ".spec")
        ):
            return False
        if cand.name == ".spec":
            return True
        if cand.name == "eidos":
            return _has_eidos_markers(cand)
        if _safe_is_file(cand / "system.md") and is_root_system_spec_file(cand / "system.md"):
            return True
        if _safe_is_dir(cand / "architecture"):
            from eidos.core.workspace.project_paths import _has_eidos_spec_frontmatter

            arch = cand / "architecture"
            arch_md_match = False
            with contextlib.suppress(OSError):
                arch_md_match = any(
                    p.name.lower() != "readme.md" and _has_eidos_spec_frontmatter(p) for p in arch.glob("*.md")
                )
            if (
                any(_safe_is_dir(arch / sub) for sub in ("containers", "components", "contracts"))
                or arch_md_match
                or any(_safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS - {"architecture"})
            ):
                return True
        return bool(cand.name in ("specs", "spec") and any(_safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS))

    def _repo_root_for_spec_root(spec_cand: Path) -> Path:
        if _safe_has_git_marker(spec_cand):
            return spec_cand
        if spec_cand.name in ("eidos", ".spec", "specs", "spec") and not _safe_is_dir(spec_cand / "eidos"):
            return spec_cand.parent
        if _safe_is_dir(spec_cand / "src") or any(_safe_exists_local(spec_cand / m) for m in _REPO_MARKERS):
            return spec_cand
        if spec_cand.parent.name.startswith("pytest-"):
            return spec_cand
        return spec_cand.parent

    search_roots = [base]
    if doc_path is not None and not _has_symlink_loop(doc_path) and _has_in_repo_or_direct_symlink(doc_path) is None:
        res_doc = _safe_resolve_or_none(doc_path)
        res_doc_parent = res_doc.parent if res_doc is not None else _safe_resolve_or_none(doc_path.parent)
        if res_doc_parent is not None and res_doc_parent != base:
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
                is_eidos_sym = _is_symlink_or_junction(eidos_child) or _has_symlink_loop(eidos_child)
                if (
                    "eidos" not in start.name.lower()
                    and "spec" not in start.name.lower()
                    and rel_first not in _SPEC_SUBDIRS
                    and not _is_inside_plugin_or_assets(eidos_child)
                    and (is_eidos_sym or (_safe_is_dir(eidos_child) and _has_eidos_markers(eidos_child)))
                    and (
                        find_git_root(cand) is not None
                        or rel_first in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                    )
                ):
                    if is_eidos_sym:
                        return eidos_child, cand
                    return (_safe_resolve_or_none(eidos_child) or eidos_child), cand
            elif _is_spec_root(cand):
                return cand, _repo_root_for_spec_root(cand)
            if _safe_has_git_marker(cand):
                break

    if base.name in ("eidos", ".spec", "specs", "spec") and not is_named_repo_root:
        return base, base.parent
    if is_named_repo_root:
        eidos_dir = base / "eidos"
        return ((_safe_resolve_or_none(eidos_dir) or eidos_dir) if _safe_is_dir(eidos_dir) else base), base

    for depth, cand in enumerate((base.parent, *base.parents)):
        if depth > 5:
            break
        if any(_safe_exists_local(cand / m) for m in _REPO_MARKERS):
            try:
                rel_parts = base.relative_to(cand).parts
            except ValueError:
                break
            if rel_parts and rel_parts[0] not in ("src", "tests", "services", "packages"):
                cand_spec = cand / rel_parts[0]
                if _is_symlink_or_junction(cand_spec) or _has_symlink_loop(cand_spec):
                    return cand_spec, cand
                spec_root = _safe_resolve_or_none(cand_spec) or cand_spec
                return spec_root, cand
            break

    if _safe_is_dir(base.parent / "src") or _safe_has_git_marker(base.parent):
        return base, base.parent
    return base, base


def _compute_eidos_rel_prefix(raw_eidos: Path, resolved_eidos: Path, raw_root: Path, resolved_root: Path) -> str:
    """Compute the normalized repo-relative POSIX directory prefix for ``eidos_dir`` (or ``''`` if equal to root)."""
    norm_raw_root = Path(os.path.normpath(str(raw_root)))
    norm_raw_eidos = Path(os.path.normpath(str(raw_eidos)))
    for cand_eidos, cand_root in ((raw_eidos, raw_root), (norm_raw_eidos, norm_raw_root), (raw_eidos, resolved_root)):
        if cand_eidos == cand_root:
            return ""
        try:
            rel_cand = cand_eidos.relative_to(cand_root)
            if rel_cand.parts and ".." not in rel_cand.parts:
                return str(rel_cand).replace("\\", "/").strip("/")
        except ValueError:
            continue
    if resolved_eidos == resolved_root:
        return ""
    try:
        return str(resolved_eidos.relative_to(resolved_root)).replace("\\", "/").strip("/") or "eidos"
    except ValueError:
        return resolved_eidos.name or "eidos"


@dataclass(frozen=True)
class WorkspaceContext:
    """Immutable validated workspace boundary constructed once at CLI/API entrypoints (DEC-WORKSPACE-VALIDATED-CONTEXT)."""

    raw_eidos_dir: Path
    resolved_eidos_dir: Path
    raw_repo_root: Path
    resolved_repo_root: Path
    git_root: Path | None
    eidos_rel_prefix: str
    repo_config: EidosConfig
    config_errors: tuple[str, ...] = ()
    nested_prefixes: tuple[str, ...] = ()
    head_ref: str = "HEAD"
    base_ref: str | None = None
    is_symlink_or_escape: bool = False
    containment_error: str | None = None

    def validate_path(
        self,
        target: Path,
        *,
        require_contained: bool = True,
        error_cls: type[Exception] = ValueError,
    ) -> Path:
        """Validate ``target`` against this workspace's non-dereferenced ``raw_repo_root`` containment boundary."""
        return validate_contained_path(
            target,
            root=self.raw_repo_root,
            require_contained=require_contained,
            error_cls=error_cls,
        )

    def resolve_contained_path(
        self,
        target: Path,
        *,
        allow_missing: bool = False,
        error_cls: type[Exception] = ValueError,
    ) -> ContainedPath:
        """Validate ``target`` against ``raw_repo_root`` and return an immutable ``ContainedPath`` capability."""
        return resolve_contained_path(
            target,
            root=self.raw_repo_root,
            allow_missing=allow_missing,
            error_cls=error_cls,
        )


def resolve_workspace_context(
    *,
    start_dir: Path | None = None,
    eidos_dir: Path | None = None,
    repo_root: Path | None = None,
    head_ref: str = "HEAD",
    base_ref: str | None = None,
    repo_config: EidosConfig | None = None,
    config_errors: Sequence[str] | None = None,
    compute_nested_prefixes: bool = True,
) -> WorkspaceContext:
    """Construct a validated ``WorkspaceContext`` preserving unresolved paths for fail-closed symlink/containment checks."""
    from eidos.core.workspace.config import (
        CONFIG_FILENAME,
        load_repo_config_with_errors,
        validate_config_file,
    )

    _real_dir_tail = "specifications must reside in a real directory inside the repository."
    is_symlink_or_escape = False
    containment_error: str | None = None

    if repo_root is not None:
        raw_root = Path(repo_root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        norm_anchored_root = Path(os.path.normpath(str(anchored_root)))
        resolved_root = _safe_resolve_or_none(anchored_root) or norm_anchored_root
        raw_eidos = (
            (Path(eidos_dir) if Path(eidos_dir).is_absolute() else (anchored_root / eidos_dir))
            if eidos_dir is not None
            else (anchored_root / "eidos")
        )
        config_root = anchored_root
        sym_parent = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
        norm_raw_eidos = Path(os.path.normpath(str(raw_eidos)))
        if (
            _is_symlink_or_junction(anchored_root)
            or _is_symlink_or_junction(norm_anchored_root)
            or _has_symlink_loop(anchored_root)
        ):
            containment_error = (
                f"Repository root '{anchored_root}' traverses a symbolic link or symlink loop; {_real_dir_tail}"
            )
        elif _has_symlink_loop(raw_eidos):
            containment_error = f"Specifications directory '{raw_eidos}' contains a symlink loop; {_real_dir_tail}"
        elif _is_symlink_or_junction(raw_eidos) or _is_symlink_or_junction(norm_raw_eidos):
            containment_error = f"Specifications directory '{raw_eidos}' is a symbolic link; {_real_dir_tail}"
        elif sym_parent is not None:
            containment_error = f"Parent directory '{sym_parent}' of '{raw_eidos}' is a symbolic link; {_real_dir_tail}"
        if containment_error is not None:
            resolved_eidos = norm_raw_eidos
            is_symlink_or_escape = True
        else:
            resolved_eidos = _safe_resolve_or_none(raw_eidos) or norm_raw_eidos
            if resolved_eidos != resolved_root and not resolved_eidos.is_relative_to(resolved_root):
                is_symlink_or_escape = True
                containment_error = (
                    f"Specifications directory '{raw_eidos}' resolves outside repository root '{resolved_root}'."
                )
    elif eidos_dir is not None:
        raw_ed = Path(eidos_dir)
        anchored_ed = raw_ed if raw_ed.is_absolute() else (Path.cwd() / raw_ed)
        norm_anchored = Path(os.path.normpath(str(anchored_ed)))
        sym_parent = find_symlink_ancestor(anchored_ed / CONFIG_FILENAME, repo_root=None)
        if sym_parent is not None or _has_symlink_loop(anchored_ed):
            raw_eidos = anchored_ed
            parent_above = sym_parent.parent if sym_parent is not None else anchored_ed.parent
            is_direct_spec_sym = (
                sym_parent is not None
                and sym_parent == norm_anchored
                and sym_parent.name in ("eidos", ".spec", "specs", "spec")
            )
            resolved_root = (
                find_repo_root(parent_above)
                if (not is_direct_spec_sym and _safe_is_dir(parent_above))
                else (_safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above))))
            )
            config_root = parent_above
            resolved_eidos = norm_anchored
            is_symlink_or_escape = True
            if _has_symlink_loop(anchored_ed):
                containment_error = f"Specifications directory '{raw_eidos}' contains a symlink loop; {_real_dir_tail}"
            elif sym_parent == norm_anchored:
                containment_error = f"Specifications directory '{raw_eidos}' is a symbolic link; {_real_dir_tail}"
            else:
                containment_error = (
                    f"Parent directory '{sym_parent}' of '{raw_eidos}' is a symbolic link; {_real_dir_tail}"
                )
        else:
            matched_child: Path | None = None
            if _safe_is_dir(anchored_ed) and not _is_inside_plugin_or_assets(anchored_ed):
                for child_name in ("eidos", ".spec", "specs"):
                    child = anchored_ed / child_name
                    if child_name == "eidos" and (_is_symlink_or_junction(child) or _has_symlink_loop(child)):
                        matched_child = child
                        break
                    if _safe_is_dir(child) and (
                        _has_eidos_markers(child) or (child_name == ".spec" and _safe_is_file(child / CONFIG_FILENAME))
                    ):
                        matched_child = child
                        break
            if matched_child is not None:
                raw_eidos = matched_child
                config_root = anchored_ed
                resolved_root = _safe_resolve_or_none(anchored_ed) or norm_anchored
            else:
                ed = _safe_resolve_or_none(anchored_ed) or norm_anchored
                spec_root, resolved_root = resolve_spec_and_repo_roots(ed)
                resolved_eidos = spec_root if spec_root.exists() else ed
                if _safe_resolve_or_none(anchored_ed) == resolved_eidos:
                    raw_eidos = anchored_ed
                    config_root = (
                        anchored_ed.parent
                        if _safe_resolve_or_none(anchored_ed.parent) == resolved_root
                        else (anchored_ed if _safe_resolve_or_none(anchored_ed) == resolved_root else resolved_root)
                    )
                else:
                    raw_eidos = next(
                        (
                            c
                            for n in ("eidos", ".spec", "specs")
                            if _safe_resolve_or_none(c := resolved_root / n) == resolved_eidos
                        ),
                        resolved_eidos,
                    )
                    config_root = resolved_root
            child_sym = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
            if _is_symlink_or_junction(raw_eidos) or child_sym is not None or _has_symlink_loop(raw_eidos):
                resolved_eidos = Path(os.path.normpath(str(raw_eidos)))
                is_symlink_or_escape = True
                containment_error = (
                    f"Specifications directory '{raw_eidos}' traverses a symbolic link; {_real_dir_tail}"
                )
            elif matched_child is not None:
                resolved_eidos = _safe_resolve_or_none(raw_eidos) or Path(os.path.normpath(str(raw_eidos)))
    else:
        raw_start = Path(start_dir) if start_dir is not None else Path.cwd()
        anchored_start = raw_start if raw_start.is_absolute() else (Path.cwd() / raw_start)
        norm_start = Path(os.path.normpath(str(anchored_start)))
        start_sym = _has_in_repo_or_direct_symlink(anchored_start, allow_toplevel_git_repo=True)
        start_loop = _has_symlink_loop(anchored_start)
        if start_sym is not None or start_loop:
            parent_above = start_sym.parent if start_sym is not None else anchored_start.parent
            resolved_root = (
                find_repo_root(parent_above)
                if _safe_is_dir(parent_above)
                else (_safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above))))
            )
            config_root = parent_above
            base_parent = (
                start_sym
                if (start_sym is not None and not (norm_start == start_sym or norm_start.is_relative_to(start_sym)))
                else anchored_start
            )
            raw_eidos = (
                base_parent
                if base_parent.name in ("eidos", ".spec", "specs", "spec")
                and not _is_repo_named_eidos_path(base_parent)
                else (base_parent / "eidos")
            )
            resolved_eidos = Path(os.path.normpath(str(raw_eidos)))
            is_symlink_or_escape = True
            containment_error = (
                f"Start directory '{anchored_start}' contains a symlink loop; {_real_dir_tail}"
                if start_loop
                else f"Start directory '{anchored_start}' traverses a symbolic link ('{start_sym}'); {_real_dir_tail}"
            )
        else:
            resolved_root = find_repo_root(start_dir)
            raw_eidos = resolved_root / "eidos"
            config_root = resolved_root
            if find_symlink_ancestor(
                raw_eidos / CONFIG_FILENAME, repo_root=config_root
            ) is not None or _has_symlink_loop(raw_eidos):
                resolved_eidos = raw_eidos
                is_symlink_or_escape = True
                containment_error = (
                    f"Specifications directory '{raw_eidos}' traverses a symbolic link; {_real_dir_tail}"
                )
            else:
                resolved_eidos = _safe_resolve_or_none(raw_eidos) or raw_eidos

    if repo_config is None:
        cfg, cfg_errors = load_repo_config_with_errors(eidos_dir=raw_eidos, repo_root=config_root)
    else:
        cfg = repo_config
        if config_errors is not None:
            cfg_errors = list(config_errors)
        else:
            cfg_cand = raw_eidos / CONFIG_FILENAME
            cfg_errors = (
                validate_config_file(cfg_cand, repo_root=config_root)
                if (cfg_cand.exists() or cfg_cand.is_symlink() or _has_symlink_loop(cfg_cand))
                else []
            )

    git_root = None if _has_symlink_loop(resolved_root) else find_git_root(resolved_root)
    eidos_rel_prefix = _compute_eidos_rel_prefix(raw_eidos, resolved_eidos, config_root, resolved_root)
    nested_prefixes: tuple[str, ...] = ()
    if compute_nested_prefixes and not is_symlink_or_escape and _safe_is_dir(resolved_root):
        nested_prefixes = tuple(
            discover_nested_subproject_prefixes(
                resolved_root,
                repo_config=cfg,
            )
        )

    return WorkspaceContext(
        raw_eidos_dir=raw_eidos,
        resolved_eidos_dir=resolved_eidos,
        raw_repo_root=config_root,
        resolved_repo_root=resolved_root,
        git_root=git_root,
        eidos_rel_prefix=eidos_rel_prefix,
        repo_config=cfg,
        config_errors=tuple(cfg_errors),
        nested_prefixes=nested_prefixes,
        head_ref=head_ref,
        base_ref=base_ref,
        is_symlink_or_escape=is_symlink_or_escape,
        containment_error=containment_error,
    )
