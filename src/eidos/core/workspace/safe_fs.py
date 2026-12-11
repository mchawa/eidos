"""Contained, symlink-safe, atomic filesystem write and cleanup primitives."""

from __future__ import annotations

import contextlib
import os
import secrets
from pathlib import Path

from eidos.core.workspace.project_paths import _has_symlink_loop, _safe_resolve_or_none
from eidos.core.workspace.workspace_context import validate_contained_path


def _ensure_single_dir_step(cur: Path, *, error_cls: type[Exception]) -> None:
    """Create ``cur`` if absent, failing closed when ``cur`` is a symlink, symlink loop, or non-directory."""
    is_sym = False
    with contextlib.suppress(OSError):
        is_sym = cur.is_symlink()
    if is_sym or _has_symlink_loop(cur):
        raise error_cls(f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory.")
    if cur.exists():
        if not cur.is_dir():
            raise error_cls(f"Directory path '{cur}' exists and is not a directory.")
        return
    cur.mkdir(exist_ok=True)
    recheck_sym = False
    with contextlib.suppress(OSError):
        recheck_sym = cur.is_symlink()
    if recheck_sym or not cur.is_dir():
        raise error_cls(f"Directory path '{cur}' is not a regular directory after creation.")


def _create_missing_chain(target: Path, *, error_cls: type[Exception]) -> None:
    """Walk up to the deepest existing ancestor of ``target``, verify it is a directory, then create missing steps.

    Assumes ``validate_contained_path`` has already verified every ancestor above ``target`` against
    unauthorized symlinks while honoring explicit roots, ambient stops, and OS root-mount exemptions.
    """
    missing: list[Path] = []
    cur = target
    while True:
        if _has_symlink_loop(cur):
            raise error_cls(
                f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory."
            )
        if cur.exists():
            if not cur.is_dir():
                raise error_cls(f"Parent path '{cur}' exists and is not a directory.")
            break
        is_sym = False
        with contextlib.suppress(OSError):
            is_sym = cur.is_symlink()
        if is_sym:
            raise error_cls(
                f"Directory path '{cur}' traverses a symbolic link (symlink); refusing to create directory."
            )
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
            cand = target.parent / f".{target.name}.{secrets.token_hex(6)}.tmp"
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
        if existing_mode is not None:
            os.chmod(tmp_path, existing_mode)
        os.replace(tmp_path, target)
        tmp_path = None
    finally:
        if tmp_path is not None:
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
        raw_p.unlink()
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
    validated.unlink()
    return True
