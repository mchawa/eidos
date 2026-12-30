"""Contained, symlink-safe, atomic filesystem write and cleanup primitives."""

from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import shutil
import stat
import sys
from pathlib import Path

from eidos.core.workspace.config import _safe_has_git_marker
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


def _create_missing_chain(target: Path, *, error_cls: type[Exception]) -> None:
    """Walk up to the deepest existing ancestor of ``target``, verify it is a directory, then create missing steps."""
    missing: list[Path] = []
    cur = target
    while True:
        if _is_symlink_or_junction(cur):
            in_git_repo = any(not _is_symlink_or_junction(anc) and _safe_has_git_marker(anc) for anc in cur.parents)
            if cur != target and not in_git_repo and cur.exists():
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
            _create_missing_chain(base_dir, error_cls=error_cls)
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
    if raw_p.name in ("", ".", ".."):
        raise error_cls(f"Refusing to unlink invalid path '{path}'.")
    if allow_symlink:
        uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
        validate_contained_path(
            uncollapsed.parent, root=root, require_contained=(root is not None), error_cls=error_cls
        )
        target = raw_p
        is_sym = False
        with contextlib.suppress(OSError):
            is_sym = raw_p.is_symlink()
    else:
        target = validate_contained_path(raw_p, root=root, require_contained=(root is not None), error_cls=error_cls)
        is_sym = False
    if not is_sym and not target.exists():
        if missing_ok:
            return False
        raise FileNotFoundError(f"File '{path}' not found.")
    if not is_sym and target.is_dir():
        raise error_cls(f"Path '{path}' is a directory; refusing to unlink.")
    _unlink_with_nt_readonly_retry(target, is_symlink=is_sym)
    return True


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


def _prepare_tree_writable_contained(cur_dir: Path) -> None:
    """Grant owner rwx/w permissions on real non-symlink/junction entries under ``cur_dir`` before ``shutil.rmtree``."""
    _make_writable_contained(cur_dir)
    try:
        with os.scandir(cur_dir) as it:
            entries = list(it)
    except OSError:
        return
    for entry in entries:
        if entry.is_symlink() or _is_junction_entry(entry):
            continue
        entry_path = Path(entry.path)
        if entry.is_dir(follow_symlinks=False):
            _prepare_tree_writable_contained(entry_path)
        else:
            _make_writable_contained(entry_path)


def safe_rmtree(
    path: Path,
    *,
    root: Path,
    missing_ok: bool = True,
    error_cls: type[Exception] = ValueError,
) -> bool:
    """Recursively remove directory ``path`` strictly within ``root``, without following symlinks or junctions."""
    raw_p = Path(path)
    if raw_p.name in ("", ".", ".."):
        raise error_cls(f"Refusing to remove invalid directory path '{path}'.")

    raw_root = Path(root)
    anchored_root = raw_root if raw_root.is_absolute() else (Path.cwd() / raw_root)
    res_root = _safe_resolve_or_none(anchored_root)
    if res_root is None:
        raise error_cls(f"Containment root '{root}' could not be resolved.")

    validated = validate_contained_path(
        raw_p,
        root=root,
        require_contained=True,
        error_cls=error_cls,
    )
    if validated == res_root:
        raise error_cls(f"Refusing to remove containment root directory '{root}'.")

    try:
        st = os.lstat(validated)
    except FileNotFoundError:
        if missing_ok:
            return False
        raise FileNotFoundError(f"Directory '{path}' not found.") from None

    if stat.S_ISLNK(st.st_mode) or _is_junction_path(validated):
        raise error_cls(f"Directory path '{path}' is a symlink or junction; refusing to remove recursively.")
    if not stat.S_ISDIR(st.st_mode):
        raise error_cls(f"Path '{path}' exists and is not a directory.")

    try:
        shutil.rmtree(validated)
    except PermissionError:
        if validated.parent == res_root or validated.parent.is_relative_to(res_root):
            _make_writable_contained(validated.parent)
        _prepare_tree_writable_contained(validated)
        shutil.rmtree(validated)
    return True
