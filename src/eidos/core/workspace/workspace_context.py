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
    _ambient_stop_ancestors,
    _find_enclosing_git_root_for_path,
    _find_symlink_below_git_root,
    _find_symlink_parent_for_config,
    _find_tainted_pwd_symlink_for_path,
    _is_root_mount_exemption,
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
    """Return the first symlinked ancestor directory of ``raw_path`` under ``repo_root`` (or ambient/git bounds).

    Checks both the uncollapsed lexical path (after absolutizing relative paths against ``Path.cwd()``)
    and the ``os.path.normpath``-collapsed path so ``sub/symlink/../target`` traversals cannot bypass detection.
    """
    return _find_symlink_parent_for_config(raw_path, repo_root=repo_root)


def validate_contained_path(
    path: Path,
    *,
    root: Path | None = None,
    stop_at: Path | None = None,
    require_contained: bool = True,
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Validate that ``path`` has no symlinks (uncollapsed or normalized) and stays contained within ``root``.

    Raises ``error_cls`` on any symlink target, symlink ancestor inside ``root``/``stop_at``, symlink loop,
    or containment escape when ``root`` is supplied and ``require_contained=True``.
    """
    raw_p = Path(path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    norm_path = Path(os.path.normpath(str(uncollapsed)))

    for cand in (raw_p, uncollapsed, norm_path):
        if _is_symlink_or_junction(cand):
            raise error_cls(f"Destination path '{path}' is a symlink; refusing to operate through symlink.")

    if _has_symlink_loop(uncollapsed):
        raise error_cls(f"Destination path '{path}' contains a symlink loop; refusing to operate through symlink.")

    tainted_pwd = _find_tainted_pwd_symlink_for_path(raw_p, norm_path)
    if tainted_pwd is not None:
        raise error_cls(
            f"Parent directory '{tainted_pwd}' of '{path}' is a symlink; refusing to operate through symlink."
        )

    stop_raw: set[Path] = set()
    stop_resolved: set[Path] = set()
    for bound, label in ((root, "root"), (stop_at, "boundary")):
        if bound is not None:
            raw_b = Path(bound)
            anchored_b = raw_b if raw_b.is_absolute() else (Path.cwd() / raw_b)
            norm_b = Path(os.path.normpath(str(anchored_b)))
            for b_cand in (raw_b, anchored_b, norm_b):
                if _is_symlink_or_junction(b_cand):
                    raise error_cls(f"Destination {label} '{bound}' is a symlink; refusing to operate through symlink.")
            tainted_bound = _find_symlink_below_git_root(anchored_b) or _find_tainted_pwd_symlink_for_path(
                raw_b, norm_b
            )
            if tainted_bound is not None:
                raise error_cls(
                    f"Destination {label} '{bound}' traverses a symlink ('{tainted_bound}'); "
                    "refusing to operate through symlink."
                )
            if _has_symlink_loop(anchored_b):
                raise error_cls(
                    f"Destination {label} '{bound}' contains a symlink loop; refusing to operate through symlink."
                )
            stop_raw.add(raw_b)
            stop_raw.add(anchored_b)
            stop_raw.add(norm_b)
            res_b = _safe_resolve_or_none(anchored_b)
            if res_b is not None:
                stop_resolved.add(res_b)

    has_dotdot = ".." in uncollapsed.parts
    all_stop_bases = stop_raw | stop_resolved
    stop_raw_prefixes = tuple(
        os.path.normcase(s if s.endswith(("/", "\\")) else f"{s}{os.sep}") for b in stop_raw if (s := str(b))
    )
    norm_under_stop_raw = bool(stop_raw_prefixes and os.path.normcase(str(norm_path)).startswith(stop_raw_prefixes))

    def _is_strictly_below_stop(cand: Path) -> bool:
        if any(cand != base and cand.is_relative_to(base) for base in all_stop_bases):
            return True
        return any(anc in all_stop_bases or (_safe_resolve_or_none(anc) in stop_resolved) for anc in cand.parents)

    resolved_path: Path | None = None
    resolved_computed = False
    at_boundary = False
    if not has_dotdot and (stop_raw or stop_resolved):
        if raw_p in stop_raw or uncollapsed in stop_raw or norm_path in stop_raw:
            at_boundary = True
        elif not norm_under_stop_raw:
            resolved_path = _safe_resolve_or_none(uncollapsed)
            resolved_computed = True
            if resolved_path is not None and resolved_path in stop_resolved and not _is_strictly_below_stop(norm_path):
                at_boundary = True

    if not at_boundary:
        has_explicit_stop = bool(stop_raw or stop_resolved)
        ambient_stops = set() if has_explicit_stop else _ambient_stop_ancestors()
        enclosing_git = (
            None if has_explicit_stop else _find_enclosing_git_root_for_path(uncollapsed, include_self=False)
        )
        git_stop = enclosing_git if (enclosing_git is not None and norm_path.is_relative_to(enclosing_git)) else None
        # 1. Check uncollapsed lexical segments when path contains '..' so sub/symlink/../file cannot hide a symlink.
        if has_dotdot:
            bound_ancestors: set[Path] = set()
            for b_path in stop_raw:
                bound_ancestors.update(b_path.parents)
            root_res_bound: Path | None = None
            if root is not None and require_contained:
                raw_rb = Path(root)
                anchored_rb = raw_rb if raw_rb.is_absolute() else (Path.cwd() / raw_rb)
                root_res_bound = _safe_resolve_or_none(anchored_rb)
            anchor = uncollapsed.anchor
            cur = Path(anchor) if anchor else Path(".")
            start_idx = 1 if anchor else 0
            # Start checking strictly below the deepest explicit/ambient boundary to respect benign mount parents.
            bound_prefix_idx = start_idx - 1
            entered_root_bound = False
            found_git_prefix = False
            scan_cur = cur
            for idx in range(start_idx, len(uncollapsed.parts)):
                part = uncollapsed.parts[idx]
                if part == "..":
                    break
                if part in ("", "."):
                    continue
                scan_cur = scan_cur / part
                if has_explicit_stop:
                    scan_res = _safe_resolve_or_none(scan_cur)
                    if root_res_bound is not None and scan_res == root_res_bound:
                        entered_root_bound = True
                    if scan_cur in stop_raw or (not _is_strictly_below_stop(scan_cur) and (scan_res in stop_resolved)):
                        bound_prefix_idx = idx
                        cur = scan_cur
                elif not found_git_prefix and (scan_cur in ambient_stops or _is_root_mount_exemption(scan_cur)):
                    bound_prefix_idx = idx
                    cur = scan_cur
                elif not found_git_prefix and not _is_symlink_or_junction(scan_cur) and _safe_has_git_marker(scan_cur):
                    bound_prefix_idx = idx
                    cur = scan_cur
                    found_git_prefix = True
            for idx in range(bound_prefix_idx + 1, len(uncollapsed.parts)):
                part = uncollapsed.parts[idx]
                if part in ("", "."):
                    continue
                if part == "..":
                    cur = cur.parent
                    if entered_root_bound and root_res_bound is not None:
                        cur_res = _safe_resolve_or_none(cur)
                        if cur_res is None or (
                            cur_res != root_res_bound and not cur_res.is_relative_to(root_res_bound)
                        ):
                            raise error_cls(f"Path '{path}' escapes repository root '{root}' via '..' traversal.")
                    continue
                cur = cur / part
                if cur in bound_ancestors or cur in stop_raw:
                    if root_res_bound is not None and _safe_resolve_or_none(cur) == root_res_bound:
                        entered_root_bound = True
                    continue
                if (
                    not has_explicit_stop
                    and not found_git_prefix
                    and (cur in ambient_stops or _is_root_mount_exemption(cur))
                ):
                    continue
                if _is_symlink_or_junction(cur):
                    raise error_cls(
                        f"Parent directory '{cur}' of '{path}' is a symlink; refusing to operate through symlink."
                    )
                if root_res_bound is not None and not entered_root_bound:
                    cur_res = _safe_resolve_or_none(cur)
                    if cur_res is not None and (cur_res == root_res_bound or cur_res.is_relative_to(root_res_bound)):
                        entered_root_bound = True

        # 2. Walk normalized parents up to explicit stop bounds (or enclosing .git / ambient / OS root-mount exemptions).
        for parent in norm_path.parents:
            if not has_explicit_stop:
                if git_stop is not None:
                    if parent == git_stop:
                        break
                elif parent in ambient_stops or _is_root_mount_exemption(parent):
                    break
            if _is_symlink_or_junction(parent):
                raise error_cls(
                    f"Parent directory '{parent}' of '{path}' is a symlink; refusing to operate through symlink."
                )
            if not has_explicit_stop and git_stop is None and _safe_has_git_marker(parent):
                break
            if has_explicit_stop:
                if parent in stop_raw:
                    break
                if not norm_under_stop_raw and not _is_strictly_below_stop(parent):
                    res_parent = _safe_resolve_or_none(parent)
                    if res_parent is not None and res_parent in stop_resolved:
                        break

    if not resolved_computed:
        resolved_path = _safe_resolve_or_none(uncollapsed)
    if root is not None and require_contained:
        raw_root = Path(root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        resolved_root = _safe_resolve_or_none(anchored_root)
        if resolved_path is None or resolved_root is None:
            raise error_cls(f"Path '{path}' could not be resolved safely within root '{root}'.")
        if resolved_path != resolved_root and not resolved_path.is_relative_to(resolved_root):
            raise error_cls(f"Path '{path}' escapes repository root '{root}'.")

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
    """Raise ``error_cls`` if ``path``, ``root``, ``stop_at``, or any ancestor up to ``root``/``stop_at`` is a symlink."""
    validate_contained_path(path, root=root, stop_at=stop_at, require_contained=False, error_cls=error_cls)


def _is_repo_named_eidos_path(path: Path) -> bool:
    """Return True when ``path`` is named ``eidos`` but is a repository root rather than a spec directory."""
    if path.name != "eidos":
        return False
    return _safe_is_dir(path / "eidos") or _safe_has_git_marker(path)


def _infer_ambient_mount_repo_root(raw_eidos: Path, sym_parent: Path) -> Path | None:
    """Return a non-symlink repo root below a benign mount-parent symlink, or None if the symlink is in-repo/target."""
    uncollapsed = raw_eidos if raw_eidos.is_absolute() else (Path.cwd() / raw_eidos)
    if _has_symlink_loop(uncollapsed) or ".." in uncollapsed.parts:
        return None
    norm_eidos = Path(os.path.normpath(str(uncollapsed)))
    if _is_symlink_or_junction(norm_eidos):
        return None
    if sym_parent == norm_eidos or sym_parent == norm_eidos.parent:
        return None
    try:
        rel_parts = norm_eidos.relative_to(sym_parent).parts
    except ValueError:
        return None
    if len(rel_parts) < 2:
        return None
    cur = sym_parent
    for part in rel_parts:
        cur = cur / part
        if _is_symlink_or_junction(cur):
            return None
    stop_ancestors = _ambient_stop_ancestors()
    for anc in sym_parent.parents:
        if _safe_has_git_marker(anc) or _has_eidos_markers(anc / "eidos"):
            return None
        if anc in stop_ancestors or _is_root_mount_exemption(anc):
            break
    if norm_eidos.name in ("eidos", ".spec", "specs", "spec") and not _is_repo_named_eidos_path(norm_eidos):
        return norm_eidos.parent
    for anc in norm_eidos.parents:
        if anc == sym_parent or not anc.is_relative_to(sym_parent):
            break
        if (
            anc.name in ("eidos", ".spec", "specs", "spec")
            and anc.parent != sym_parent
            and not _is_repo_named_eidos_path(anc)
        ):
            return anc.parent
    if norm_eidos.parent != sym_parent:
        return norm_eidos.parent
    return None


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
        with contextlib.suppress(OSError):
            return p.exists()
        return False

    if root_dir is None and doc_path is None:
        repo = find_repo_root(None)
        return (_safe_resolve_or_none(repo / "eidos") or (repo / "eidos")), repo

    raw_base = root_dir if root_dir is not None else (doc_path.parent if doc_path is not None else Path.cwd())
    base = _safe_resolve_or_none(raw_base)
    if base is None:
        raw_base_abs = Path(os.path.normpath(str(raw_base if raw_base.is_absolute() else (Path.cwd() / raw_base))))
        return raw_base_abs, (
            raw_base_abs.parent if raw_base_abs.name in ("eidos", ".spec", "specs", "spec") else raw_base_abs
        )
    if _is_inside_plugin_or_assets(base):
        repo = find_repo_root(base)
        return (_safe_resolve_or_none(repo / "eidos") or (repo / "eidos")), repo

    for child_name in ("eidos", ".spec", "specs"):
        child = base / child_name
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
    if doc_path is not None:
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
                if (
                    "eidos" not in start.name.lower()
                    and "spec" not in start.name.lower()
                    and rel_first not in _SPEC_SUBDIRS
                    and _safe_is_dir(eidos_child)
                    and not _is_inside_plugin_or_assets(eidos_child)
                    and _has_eidos_markers(eidos_child)
                    and (
                        find_git_root(cand) is not None
                        or rel_first in ("src", "lib", "app", "tests", "test", "pkg", "cmd", "internal")
                    )
                ):
                    return (_safe_resolve_or_none(eidos_child) or eidos_child), cand
            elif _is_spec_root(cand):
                return cand, _repo_root_for_spec_root(cand)
            if _safe_has_git_marker(cand):
                break

    if base.name in ("eidos", ".spec", "specs", "spec") and not is_named_repo_root:
        return base, base.parent
    if is_named_repo_root:
        eidos_dir = base / "eidos"
        is_ed_sym = False
        with contextlib.suppress(OSError):
            is_ed_sym = eidos_dir.is_symlink()
        if is_ed_sym or _has_symlink_loop(eidos_dir):
            return eidos_dir, base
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
                spec_root = _safe_resolve_or_none(cand / rel_parts[0]) or (cand / rel_parts[0])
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

    is_symlink_or_escape = False
    containment_error: str | None = None

    if repo_root is not None:
        raw_root = Path(repo_root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        norm_anchored_root = Path(os.path.normpath(str(anchored_root)))
        resolved_root = _safe_resolve_or_none(anchored_root) or norm_anchored_root
        if eidos_dir is not None:
            ed_path = Path(eidos_dir)
            raw_eidos = ed_path if ed_path.is_absolute() else (anchored_root / ed_path)
        else:
            raw_eidos = anchored_root / "eidos"
        config_root = anchored_root
        sym_parent = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
        norm_raw_eidos = Path(os.path.normpath(str(raw_eidos)))
        is_root_sym = _is_symlink_or_junction(anchored_root) or _is_symlink_or_junction(norm_anchored_root)
        is_direct_sym = _is_symlink_or_junction(raw_eidos) or _is_symlink_or_junction(norm_raw_eidos)
        if is_root_sym or _has_symlink_loop(anchored_root):
            resolved_eidos = norm_raw_eidos
            is_symlink_or_escape = True
            containment_error = (
                f"Repository root '{anchored_root}' traverses a symbolic link or symlink loop; "
                "specifications must reside in a real directory inside the repository."
            )
        elif is_direct_sym:
            resolved_eidos = norm_raw_eidos
            is_symlink_or_escape = True
            containment_error = (
                f"Specifications directory '{raw_eidos}' is a symbolic link; "
                "specifications must reside in a real directory inside the repository."
            )
        elif sym_parent is not None:
            resolved_eidos = norm_raw_eidos
            is_symlink_or_escape = True
            containment_error = (
                f"Parent directory '{sym_parent}' of '{raw_eidos}' is a symbolic link; "
                "specifications must reside in a real directory inside the repository."
            )
        elif _has_symlink_loop(raw_eidos):
            resolved_eidos = norm_raw_eidos
            is_symlink_or_escape = True
            containment_error = (
                f"Specifications directory '{raw_eidos}' contains a symlink loop; "
                "specifications must reside in a real directory inside the repository."
            )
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
        sym_parent = find_symlink_ancestor(anchored_ed / CONFIG_FILENAME, repo_root=None)
        ambient_root = _infer_ambient_mount_repo_root(anchored_ed, sym_parent) if sym_parent is not None else None
        if ambient_root is None and sym_parent is not None and not _has_symlink_loop(anchored_ed):
            norm_anc = Path(os.path.normpath(str(anchored_ed)))
            if not _is_symlink_or_junction(norm_anc) and sym_parent != norm_anc and ".." not in anchored_ed.parts:
                for child_name in ("eidos", ".spec", "specs"):
                    cand_child = anchored_ed / child_name
                    if (
                        _safe_is_dir(cand_child)
                        and (
                            _has_eidos_markers(cand_child)
                            or (child_name == ".spec" and _safe_is_file(cand_child / CONFIG_FILENAME))
                        )
                        and _infer_ambient_mount_repo_root(cand_child, sym_parent) is not None
                    ):
                        ambient_root = norm_anc
                        break
        if (sym_parent is not None and ambient_root is None) or _has_symlink_loop(anchored_ed):
            raw_eidos = anchored_ed
            parent_above = sym_parent.parent if sym_parent is not None else anchored_ed.parent
            norm_anchored = Path(os.path.normpath(str(anchored_ed)))
            if (
                sym_parent is not None
                and sym_parent == norm_anchored
                and sym_parent.name in ("eidos", ".spec", "specs", "spec")
            ):
                resolved_root = _safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above)))
            elif _safe_is_dir(parent_above):
                resolved_root = find_repo_root(parent_above)
            else:
                resolved_root = _safe_resolve_or_none(parent_above) or Path(os.path.normpath(str(parent_above)))
            config_root = parent_above
            resolved_eidos = norm_anchored
            is_symlink_or_escape = True
            if _has_symlink_loop(anchored_ed):
                containment_error = (
                    f"Specifications directory '{raw_eidos}' contains a symlink loop; "
                    "specifications must reside in a real directory inside the repository."
                )
            elif sym_parent == norm_anchored:
                containment_error = (
                    f"Specifications directory '{raw_eidos}' is a symbolic link; "
                    "specifications must reside in a real directory inside the repository."
                )
            else:
                containment_error = (
                    f"Parent directory '{sym_parent}' of '{raw_eidos}' is a symbolic link; "
                    "specifications must reside in a real directory inside the repository."
                )
        else:
            matched_child: Path | None = None
            if _safe_is_dir(anchored_ed) and not _is_inside_plugin_or_assets(anchored_ed):
                for child_name in ("eidos", ".spec", "specs"):
                    child = anchored_ed / child_name
                    is_child_sym = _is_symlink_or_junction(child)
                    if child_name == "eidos" and (is_child_sym or _has_symlink_loop(child)):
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
                resolved_root = _safe_resolve_or_none(anchored_ed) or Path(os.path.normpath(str(anchored_ed)))
                child_sym = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
                is_matched_sym = _is_symlink_or_junction(raw_eidos)
                if is_matched_sym or child_sym is not None or _has_symlink_loop(raw_eidos):
                    resolved_eidos = Path(os.path.normpath(str(raw_eidos)))
                    is_symlink_or_escape = True
                    containment_error = (
                        f"Specifications directory '{raw_eidos}' traverses a symbolic link; "
                        "specifications must reside in a real directory inside the repository."
                    )
                else:
                    resolved_eidos = _safe_resolve_or_none(raw_eidos) or Path(os.path.normpath(str(raw_eidos)))
            else:
                ed = _safe_resolve_or_none(anchored_ed) or Path(os.path.normpath(str(anchored_ed)))
                spec_root, resolved_root = resolve_spec_and_repo_roots(ed)
                resolved_eidos = spec_root if spec_root.exists() else ed
                if _safe_resolve_or_none(anchored_ed) == resolved_eidos:
                    raw_eidos = anchored_ed
                    if ambient_root is not None and _safe_resolve_or_none(ambient_root) == resolved_root:
                        config_root = ambient_root
                    else:
                        config_root = (
                            anchored_ed.parent
                            if _safe_resolve_or_none(anchored_ed.parent) == resolved_root
                            else resolved_root
                        )
                else:
                    raw_eidos = resolved_eidos
                    for child_name in ("eidos", ".spec", "specs"):
                        child = resolved_root / child_name
                        if _safe_resolve_or_none(child) == resolved_eidos:
                            raw_eidos = child
                            break
                    config_root = resolved_root
                child_sym = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
                if child_sym is not None or _has_symlink_loop(raw_eidos):
                    resolved_eidos = Path(os.path.normpath(str(raw_eidos)))
                    is_symlink_or_escape = True
                    containment_error = (
                        f"Specifications directory '{raw_eidos}' traverses a symbolic link; "
                        "specifications must reside in a real directory inside the repository."
                    )
    else:
        resolved_root = find_repo_root(start_dir)
        raw_eidos = resolved_root / "eidos"
        config_root = resolved_root
        sym_parent = find_symlink_ancestor(raw_eidos / CONFIG_FILENAME, repo_root=config_root)
        if sym_parent is not None or _has_symlink_loop(raw_eidos):
            resolved_eidos = raw_eidos
            is_symlink_or_escape = True
            containment_error = (
                f"Specifications directory '{raw_eidos}' traverses a symbolic link; "
                "specifications must reside in a real directory inside the repository."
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
