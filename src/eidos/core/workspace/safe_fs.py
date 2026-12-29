"""Contained, symlink-safe, atomic filesystem write and cleanup primitives."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import secrets
import stat
import sys
from pathlib import Path

from eidos.core.workspace.config import (
    _ambient_stop_ancestors,
    _find_enclosing_git_root_for_path,
    _is_root_mount_exemption,
)
from eidos.core.workspace.project_paths import (
    _has_symlink_loop,
    _is_symlink_or_junction,
    _safe_resolve_or_none,
)
from eidos.core.workspace.project_paths import (
    _is_junction_entry as _is_junction_entry,
)
from eidos.core.workspace.project_paths import (
    _is_junction_path as _is_junction_path,
)
from eidos.core.workspace.workspace_context import validate_contained_path

_CHMOD_SUPPORTS_DIR_FD = os.chmod in os.supports_dir_fd


def _ensure_single_dir_step(cur: Path, *, error_cls: type[Exception]) -> None:
    """Create ``cur`` if absent, failing closed when ``cur`` is a symlink, junction, loop, or non-directory."""
    if _is_symlink_or_junction(cur) or _has_symlink_loop(cur):
        raise error_cls(f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory.")
    if cur.exists():
        if not cur.is_dir():
            raise error_cls(f"Directory path '{cur}' exists and is not a directory.")
        return
    cur.mkdir(exist_ok=True)
    if _is_symlink_or_junction(cur) or not cur.is_dir():
        raise error_cls(f"Directory path '{cur}' is not a regular directory after creation.")


def _create_missing_chain(
    target: Path,
    *,
    error_cls: type[Exception],
    allow_existing_mount_ancestors: bool = False,
) -> None:
    """Walk up to the deepest existing ancestor of ``target``, verify it is a directory, then create missing steps.

    Assumes ``validate_contained_path`` has already verified every ancestor above ``target`` against
    unauthorized symlinks while honoring explicit roots, ambient stops, and OS root-mount exemptions.
    """
    enclosing_git = _find_enclosing_git_root_for_path(target, include_self=False, stop_at_hostile_symlink=True)
    git_stop = enclosing_git if (enclosing_git is not None and target.is_relative_to(enclosing_git)) else None
    ambient_stops = set() if (allow_existing_mount_ancestors or git_stop is not None) else _ambient_stop_ancestors()
    missing: list[Path] = []
    cur = target
    while True:
        if _has_symlink_loop(cur):
            raise error_cls(
                f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory."
            )
        if _is_symlink_or_junction(cur):
            is_approved_ancestor = (
                cur != target
                and (git_stop is None or (cur != git_stop and not cur.is_relative_to(git_stop)))
                and (allow_existing_mount_ancestors or cur in ambient_stops or _is_root_mount_exemption(cur))
            )
            if is_approved_ancestor and cur.exists():
                if not cur.is_dir():
                    raise error_cls(f"Parent path '{cur}' exists and is not a directory.")
                break
            raise error_cls(
                f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory."
            )
        if cur.exists():
            if not cur.is_dir():
                raise error_cls(f"Parent path '{cur}' exists and is not a directory.")
            break
        missing.append(cur)
        if cur.parent == cur:
            break
        cur = cur.parent
    for step in reversed(missing):
        _ensure_single_dir_step(step, error_cls=error_cls)


def safe_mkdir(
    path: Path,
    *,
    root: Path | None = None,
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Create directory ``path`` segment-by-segment, rejecting any symlink or non-directory component below ``root``."""
    raw_p = Path(path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    norm_target = Path(os.path.normpath(str(uncollapsed)))

    validate_contained_path(
        raw_p,
        root=root,
        require_contained=(root is not None),
        error_cls=error_cls,
    )

    if root is not None:
        raw_root = Path(root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        norm_root = Path(os.path.normpath(str(anchored_root)))
        if norm_target == norm_root or norm_target.is_relative_to(norm_root):
            base_dir = norm_root
            rel_parts = norm_target.relative_to(norm_root).parts
        else:
            res_root = _safe_resolve_or_none(anchored_root) or norm_root
            res_target = _safe_resolve_or_none(uncollapsed) or norm_target
            base_dir = res_root
            rel_parts = res_target.relative_to(res_root).parts

        if not base_dir.exists():
            _create_missing_chain(base_dir, error_cls=error_cls, allow_existing_mount_ancestors=True)
        elif not base_dir.is_dir():
            raise error_cls(f"Root path '{root}' exists and is not a directory.")

        cur = base_dir
        for seg in rel_parts:
            cur = cur / seg
            _ensure_single_dir_step(cur, error_cls=error_cls)
    else:
        _create_missing_chain(norm_target, error_cls=error_cls)

    return validate_contained_path(
        raw_p,
        root=root,
        require_contained=(root is not None),
        error_cls=error_cls,
    )


def _replace_with_nt_readonly_retry(tmp_path: Path, target: Path, *, existing_mode: int | None) -> None:
    """Atomically replace ``target`` with ``tmp_path``, clearing Windows read-only attributes when needed."""
    if sys.platform != "win32":
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        os.replace(tmp_path, target)
        return
    try:
        os.replace(tmp_path, target)
    except PermissionError:
        if _is_symlink_or_junction(target):
            raise
        _make_writable_contained(target)
        os.replace(tmp_path, target)
    if existing_mode is not None:
        with contextlib.suppress(OSError):
            os.chmod(target, existing_mode)


def _unlink_with_nt_readonly_retry(path: Path, *, is_symlink: bool = False) -> None:
    """Unlink ``path``, clearing Windows read-only attributes on real files before retrying on PermissionError."""
    try:
        path.unlink()
    except PermissionError:
        if sys.platform == "win32" and not is_symlink and not _is_symlink_or_junction(path):
            _make_writable_contained(path)
            path.unlink()
        else:
            raise


def _build_temp_filename(target_name: str, token: str) -> str:
    """Build a dot-prefixed atomic temp filename bounded to <=255 UTF-8 bytes even for long OS-legal names."""
    suffix = f".{token}.tmp"
    raw_bytes = target_name.encode("utf-8", errors="surrogateescape")
    if len(raw_bytes) <= 235 and len(target_name) <= 235:
        return f".{target_name}{suffix}"
    digest = hashlib.sha256(raw_bytes).hexdigest()[:12]
    prefix_chars: list[str] = []
    used = 0
    for ch in target_name:
        ch_len = len(ch.encode("utf-8", errors="surrogateescape"))
        if used + ch_len > 120:
            break
        prefix_chars.append(ch)
        used += ch_len
    return f".{''.join(prefix_chars)}.{digest}{suffix}"


def safe_write_bytes(
    path: Path,
    data: bytes,
    *,
    root: Path | None = None,
    default_mode: int = 0o666,
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Atomically write ``data`` to ``path``, enforcing symlink containment, safe_mkdir, mode preservation, and os.replace."""
    raw_p = Path(path)
    if raw_p.name in ("", ".", ".."):
        raise error_cls(f"Invalid output file path '{path}'.")
    validated = validate_contained_path(
        raw_p,
        root=root,
        require_contained=(root is not None),
        error_cls=error_cls,
    )
    if validated.exists() and validated.is_dir():
        raise error_cls(f"Output file path '{path}' exists and is a directory.")

    if root is not None:
        raw_root = Path(root)
        anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
        res_root = _safe_resolve_or_none(anchored_root)
        if res_root is not None and validated == res_root:
            raise error_cls(f"Output file path '{path}' cannot overwrite root directory '{root}'.")
    safe_mkdir(validated.parent, root=root, error_cls=error_cls)

    target = validate_contained_path(
        raw_p,
        root=root,
        require_contained=(root is not None),
        error_cls=error_cls,
    )
    if target.exists() and target.is_dir():
        raise error_cls(f"Output file path '{path}' exists and is a directory.")

    existing_mode = (target.stat().st_mode & 0o7777) if target.exists() else None
    create_mode = 0o600 if existing_mode is not None else default_mode
    open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    tmp_path: Path | None = None
    try:
        for _ in range(32):
            cand = target.parent / _build_temp_filename(target.name, secrets.token_hex(6))
            try:
                fd = os.open(str(cand), open_flags, create_mode)
            except FileExistsError:
                continue
            tmp_path = cand
            break
        else:  # pragma: no cover
            raise RuntimeError(f"Could not allocate temporary file in '{target.parent}'.")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        _replace_with_nt_readonly_retry(tmp_path, target, existing_mode=existing_mode)
        tmp_path = None
    finally:
        if tmp_path is not None:
            if sys.platform == "win32":
                _make_writable_contained(tmp_path)
            with contextlib.suppress(OSError):
                tmp_path.unlink()
    return target


def atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    root: Path | None = None,
    default_mode: int = 0o666,
    error_cls: type[Exception] = ValueError,
) -> None:
    """Atomically write ``data`` to ``path``, rejecting symlinks and preserving permissions (or ``default_mode & ~umask``)."""
    safe_write_bytes(path, data, root=root, default_mode=default_mode, error_cls=error_cls)


def safe_write_text(
    path: Path,
    text: str,
    *,
    root: Path | None = None,
    encoding: str = "utf-8",
    default_mode: int = 0o666,
    error_cls: type[Exception] = ValueError,
) -> Path:
    """Atomically write UTF-8 (or ``encoding``) ``text`` to ``path`` via ``safe_write_bytes``."""
    return safe_write_bytes(
        path,
        text.encode(encoding),
        root=root,
        default_mode=default_mode,
        error_cls=error_cls,
    )


def safe_unlink(
    path: Path,
    *,
    root: Path | None = None,
    missing_ok: bool = True,
    allow_symlink: bool = False,
    error_cls: type[Exception] = ValueError,
) -> bool:
    """Unlink file ``path`` after verifying symlink containment under ``root`` (optionally allowing symlink leaves)."""
    raw_p = Path(path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    if allow_symlink:
        if raw_p.name in ("", ".", ".."):
            raise error_cls(f"Refusing to unlink invalid path '{path}'.")
        validate_contained_path(
            uncollapsed.parent,
            root=root,
            require_contained=(root is not None),
            error_cls=error_cls,
        )
        is_sym = False
        with contextlib.suppress(OSError):
            is_sym = raw_p.is_symlink()
        if not is_sym and not raw_p.exists():
            if missing_ok:
                return False
            raise FileNotFoundError(f"File '{path}' not found.")
        if not is_sym and raw_p.is_dir():
            raise error_cls(f"Path '{path}' is a directory; refusing to unlink.")
        _unlink_with_nt_readonly_retry(raw_p, is_symlink=is_sym)
        return True

    if raw_p.name in ("", ".", ".."):
        raise error_cls(f"Refusing to unlink invalid path '{path}'.")
    validated = validate_contained_path(
        raw_p,
        root=root,
        require_contained=(root is not None),
        error_cls=error_cls,
    )
    if not validated.exists():
        if missing_ok:
            return False
        raise FileNotFoundError(f"File '{path}' not found.")
    if validated.is_dir():
        raise error_cls(f"Path '{path}' is a directory; refusing to unlink.")
    _unlink_with_nt_readonly_retry(validated)
    return True


_SUPPORTS_SAFE_FD: bool = (
    os.name != "nt"
    and os.open in os.supports_dir_fd
    and (os.lstat in os.supports_dir_fd or os.stat in os.supports_dir_fd)
    and os.unlink in os.supports_dir_fd
    and os.rmdir in os.supports_dir_fd
    and os.scandir in os.supports_fd
    and hasattr(os, "O_NOFOLLOW")
)


def _make_writable_contained(p: Path) -> None:
    """Grant owner write (and traverse for directories) permissions on a real, non-symlink/junction entry."""
    try:
        st = os.lstat(p)
    except OSError:
        return
    if stat.S_ISLNK(st.st_mode) or _is_junction_path(p):
        return
    add_bits = stat.S_IWUSR | (stat.S_IXUSR | stat.S_IRUSR if stat.S_ISDIR(st.st_mode) else 0)
    with contextlib.suppress(OSError):
        os.chmod(p, stat.S_IMODE(st.st_mode) | add_bits)


def _open_contained_dir_fd(
    name: str,
    *,
    parent_fd: int,
    expected_st: os.stat_result,
    display_path: Path,
    error_cls: type[Exception],
) -> int:
    """Open child directory ``name`` inside ``parent_fd`` with ``O_NOFOLLOW``, verifying ``samestat``."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
    try:
        child_fd = os.open(name, flags, dir_fd=parent_fd)
    except PermissionError:
        # Directory lacks owner read/traverse bits (e.g. 0o000): re-verify lstat via dir_fd before chmod.
        re_st = os.lstat(name, dir_fd=parent_fd)
        if not os.path.samestat(expected_st, re_st) or stat.S_ISLNK(re_st.st_mode) or not stat.S_ISDIR(re_st.st_mode):
            raise error_cls(f"Directory '{display_path}' changed concurrently; refusing to traverse.") from None
        target_mode = stat.S_IMODE(re_st.st_mode) | 0o700
        if _CHMOD_SUPPORTS_DIR_FD:
            os.chmod(name, target_mode, dir_fd=parent_fd)
        else:
            os.chmod(display_path, target_mode)
        child_fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        if getattr(exc, "errno", None) in (errno.ELOOP, errno.ENOTDIR):
            raise error_cls(
                f"Directory '{display_path}' is a symbolic link or non-directory; refusing to traverse."
            ) from exc
        raise

    try:
        f_st = os.fstat(child_fd)
        if not os.path.samestat(expected_st, f_st) or not stat.S_ISDIR(f_st.st_mode):
            raise error_cls(f"Directory '{display_path}' changed concurrently; refusing to traverse.")
    except BaseException:
        os.close(child_fd)
        raise
    return child_fd


def _remove_contained_tree_fd(
    dir_fd: int,
    display_path: Path,
    *,
    root_dev: int,
    error_cls: type[Exception],
) -> None:
    """TOCTOU-safe POSIX recursive directory removal using ``dir_fd`` + ``O_NOFOLLOW`` + ``samestat`` + ``fchmod``."""
    f_st = os.fstat(dir_fd)
    if not stat.S_ISDIR(f_st.st_mode) or f_st.st_dev != root_dev:
        raise error_cls(f"Path '{display_path}' is not a contained directory on the root filesystem.")
    if (stat.S_IMODE(f_st.st_mode) & 0o700) != 0o700:
        with contextlib.suppress(OSError):
            os.fchmod(dir_fd, stat.S_IMODE(f_st.st_mode) | 0o700)

    with os.scandir(dir_fd) as it:
        names = [entry.name for entry in it]

    for name in names:
        child_display = display_path / name
        try:
            ent_st = os.lstat(name, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(ent_st.st_mode):
            os.unlink(name, dir_fd=dir_fd)
            continue
        if stat.S_ISDIR(ent_st.st_mode):
            if ent_st.st_dev != root_dev:
                raise error_cls(
                    f"Nested directory '{child_display}' crosses a filesystem mount boundary; refusing to remove."
                )
            child_fd = _open_contained_dir_fd(
                name,
                parent_fd=dir_fd,
                expected_st=ent_st,
                display_path=child_display,
                error_cls=error_cls,
            )
            try:
                _remove_contained_tree_fd(child_fd, child_display, root_dev=root_dev, error_cls=error_cls)
            finally:
                os.close(child_fd)
            os.rmdir(name, dir_fd=dir_fd)
            continue
        os.unlink(name, dir_fd=dir_fd)


def _remove_contained_tree(
    cur_dir: Path,
    *,
    res_root: Path,
    root_dev: int | None = None,
    error_cls: type[Exception],
) -> None:
    """Recursively remove ``cur_dir`` using ``os.scandir`` without ever descending into symlinks, junctions, or mounts."""
    try:
        st = os.lstat(cur_dir)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or _is_junction_path(cur_dir):
        raise error_cls(f"Directory path '{cur_dir}' is a symlink or junction; refusing to traverse.")
    if not stat.S_ISDIR(st.st_mode):
        raise error_cls(f"Path '{cur_dir}' is not a directory.")
    if root_dev is not None and st.st_dev != root_dev:
        raise error_cls(f"Directory '{cur_dir}' crosses a filesystem mount boundary; refusing to remove.")
    if os.name != "nt" and (stat.S_IMODE(st.st_mode) & 0o700) != 0o700:
        _make_writable_contained(cur_dir)

    try:
        with os.scandir(cur_dir) as it:
            entries = list(it)
    except PermissionError:
        _make_writable_contained(cur_dir)
        with os.scandir(cur_dir) as it:
            entries = list(it)

    for entry in entries:
        entry_path = Path(entry.path)
        if entry.is_symlink():
            try:
                os.unlink(entry_path)
            except PermissionError:
                _make_writable_contained(cur_dir)
                try:
                    os.unlink(entry_path)
                except OSError:
                    os.rmdir(entry_path)
            except IsADirectoryError:
                os.rmdir(entry_path)
            continue

        if _is_junction_entry(entry):
            try:
                os.rmdir(entry_path)
            except PermissionError:
                _make_writable_contained(cur_dir)
                os.rmdir(entry_path)
            continue

        if entry.is_dir(follow_symlinks=False):
            if root_dev is not None:
                try:
                    ent_st = os.lstat(entry_path)
                except FileNotFoundError:
                    continue
                if ent_st.st_dev != root_dev:
                    raise error_cls(
                        f"Nested directory '{entry_path}' crosses a filesystem mount boundary; refusing to remove."
                    )
            entry_res = _safe_resolve_or_none(entry_path)
            if entry_res is None or entry_res == res_root or not entry_res.is_relative_to(res_root):
                raise error_cls(f"Nested directory '{entry_path}' resolves outside containment root '{res_root}'.")
            _remove_contained_tree(entry_path, res_root=res_root, root_dev=root_dev, error_cls=error_cls)
            continue

        try:
            os.unlink(entry_path)
        except PermissionError:
            _make_writable_contained(cur_dir)
            _make_writable_contained(entry_path)
            os.unlink(entry_path)

    try:
        os.rmdir(cur_dir)
    except PermissionError:
        if cur_dir.parent != cur_dir:
            parent_res = _safe_resolve_or_none(cur_dir.parent)
            if parent_res is not None and (parent_res == res_root or parent_res.is_relative_to(res_root)):
                _make_writable_contained(cur_dir.parent)
        _make_writable_contained(cur_dir)
        os.rmdir(cur_dir)


def _check_no_junction_traversal(
    uncollapsed: Path,
    norm_target: Path,
    norm_root: Path,
    res_root: Path,
    *,
    orig_path: Path,
    error_cls: type[Exception],
) -> None:
    """Reject junctions at ``root`` itself, on uncollapsed segments, or on any segment below ``root``."""
    if _is_junction_path(norm_root):
        raise error_cls(f"Containment root '{norm_root}' is a directory junction; refusing to remove.")
    if _is_junction_path(norm_target):
        raise error_cls(f"Directory path '{orig_path}' is a directory junction; refusing to remove.")

    # Walk uncollapsed path segments BEFORE normpath so 'junc/../other' and mount-prefixed paths cannot hide junctions.
    parts = uncollapsed.parts
    if parts:
        cur_raw = Path(parts[0])
        entered_root = cur_raw == norm_root or _safe_resolve_or_none(cur_raw) == res_root
        for seg in parts[1:]:
            if seg == ".":
                continue
            cur_raw = cur_raw / seg
            if entered_root:
                if seg != ".." and _is_junction_path(cur_raw):
                    raise error_cls(f"Directory path '{orig_path}' traverses a directory junction; refusing to remove.")
            else:
                if cur_raw == norm_root or _safe_resolve_or_none(cur_raw) == res_root:
                    entered_root = True

    for base_root in (norm_root, res_root):
        if norm_target.is_relative_to(base_root) and norm_target != base_root:
            cur_j = base_root
            for seg in norm_target.relative_to(base_root).parts:
                cur_j = cur_j / seg
                if _is_junction_path(cur_j):
                    raise error_cls(f"Directory path '{orig_path}' traverses a directory junction; refusing to remove.")


def safe_rmtree(
    path: Path,
    *,
    root: Path,
    missing_ok: bool = True,
    error_cls: type[Exception] = ValueError,
) -> bool:
    """Recursively remove directory ``path`` strictly within ``root``, without following symlinks, junctions, or mounts."""
    raw_p = Path(path)
    if raw_p.name in ("", ".", ".."):
        raise error_cls(f"Refusing to remove invalid directory path '{path}'.")

    raw_root = Path(root)
    anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
    res_root = _safe_resolve_or_none(anchored_root)
    if res_root is None:
        raise error_cls(f"Containment root '{root}' could not be resolved.")

    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    norm_root = Path(os.path.normpath(str(anchored_root)))
    norm_target = Path(os.path.normpath(str(uncollapsed)))
    _check_no_junction_traversal(
        uncollapsed,
        norm_target,
        norm_root,
        res_root,
        orig_path=raw_p,
        error_cls=error_cls,
    )

    validated = validate_contained_path(
        raw_p,
        root=root,
        require_contained=True,
        error_cls=error_cls,
    )
    if validated == res_root:
        raise error_cls(f"Refusing to remove containment root directory '{root}'.")

    # Reject any junction ancestor between res_root and validated after resolution as well.
    if validated.is_relative_to(res_root):
        cur_v = res_root
        for seg in validated.relative_to(res_root).parts:
            cur_v = cur_v / seg
            if _is_junction_path(cur_v):
                raise error_cls(f"Directory path '{path}' traverses a directory junction; refusing to remove.")

    try:
        st = os.lstat(validated)
    except FileNotFoundError:
        if missing_ok:
            return False
        raise FileNotFoundError(f"Directory '{path}' not found.") from None

    if stat.S_ISLNK(st.st_mode):
        raise error_cls(f"Directory path '{path}' is a symbolic link; refusing to remove recursively.")
    if not stat.S_ISDIR(st.st_mode):
        raise error_cls(f"Path '{path}' exists and is not a directory.")

    root_dev: int | None = None
    with contextlib.suppress(OSError):
        root_dev = os.lstat(res_root).st_dev
    if root_dev is not None and st.st_dev != root_dev:
        raise error_cls(f"Directory '{path}' crosses a filesystem mount boundary; refusing to remove.")

    if _SUPPORTS_SAFE_FD and root_dev is not None:
        parent_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        parent_st = os.lstat(validated.parent)
        parent_fd = os.open(str(validated.parent), parent_flags)
        try:
            pf_st = os.fstat(parent_fd)
            if not os.path.samestat(parent_st, pf_st) or pf_st.st_dev != root_dev:
                raise error_cls(f"Parent directory of '{path}' changed concurrently or crosses a mount boundary.")
            top_fd = _open_contained_dir_fd(
                validated.name,
                parent_fd=parent_fd,
                expected_st=st,
                display_path=validated,
                error_cls=error_cls,
            )
            try:
                _remove_contained_tree_fd(top_fd, validated, root_dev=root_dev, error_cls=error_cls)
            finally:
                os.close(top_fd)
            try:
                os.rmdir(validated.name, dir_fd=parent_fd)
            except PermissionError:
                if validated.parent == res_root or validated.parent.is_relative_to(res_root):
                    with contextlib.suppress(OSError):
                        os.fchmod(parent_fd, stat.S_IMODE(pf_st.st_mode) | 0o700)
                os.rmdir(validated.name, dir_fd=parent_fd)
        finally:
            os.close(parent_fd)
        return True

    _remove_contained_tree(validated, res_root=res_root, root_dev=root_dev, error_cls=error_cls)
    return True
