"""Schema validation, symlink/junction containment, and introspection for eidos/eidos.yaml (CMP-REPO-CONFIG)."""

from __future__ import annotations

import contextlib
import errno
import functools
import math
import os
import stat
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import jsonschema
from jsonschema.protocols import Validator as JsonSchemaValidator

from eidos.core.spec.parser import YamlError, resolve_local_schema_ref, safe_load_yaml
from eidos.core.workspace.assets import get_config_schema_path
from eidos.core.workspace.config_models import (
    CONFIG_ENV_VARS,
    CONFIG_FILENAME,
    CONFIG_SCHEMA_VERSION,
    STARTER_CONFIG_YAML,
)


@functools.lru_cache(maxsize=1)
def _load_config_schema() -> dict[str, Any]:
    """Load the bundled closed Draft 2020-12 configuration schema from disk."""
    schema_path = get_config_schema_path()
    data = safe_load_yaml(schema_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError(f"Bundled configuration schema at '{schema_path}' is not a YAML mapping.")
    return data


@functools.lru_cache(maxsize=1)
def _get_config_validator() -> JsonSchemaValidator:
    """Return a cached Draft 2020-12 jsonschema validator for eidos/eidos.yaml."""
    schema = _load_config_schema()
    return jsonschema.Draft202012Validator(
        schema,
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    )


def _has_symlink_loop_local(path: Path) -> bool:
    """Return True if ``path`` (or an ancestor) hits an ``ELOOP`` symlink cycle across Python 3.11-3.15."""
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921
    except ValueError:
        return False
    return False


def _safe_resolve_path(path: Path) -> Path | None:
    """Resolve ``path`` safely across Python 3.11-3.15, returning None on symlink loops or OS errors."""
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        if not _has_symlink_loop_local(path):
            return path.resolve()
    return None


def _safe_has_git_marker(directory: Path) -> bool:
    """Return True if ``directory / '.git'`` exists, suppressing OS and path-value errors."""
    with contextlib.suppress(OSError, ValueError):
        return (directory / ".git").exists()
    return False


def _has_eidos_project_marker_local(directory: Path) -> bool:
    """Return True if ``directory / 'eidos'`` contains canonical Eidos living-spec or config markers."""
    cand = directory / "eidos"
    with contextlib.suppress(OSError, ValueError):
        if not cand.is_dir():
            return False
        if (cand / "system.md").is_file() or (cand / CONFIG_FILENAME).is_file():
            return True
        return any(
            (cand / sub).is_dir()
            for sub in ("architecture", "domains", "policies", "personas", "design", "deltas", "explorations")
        )
    return False


def _find_enclosing_git_root_for_path(
    path: Path,
    *,
    include_self: bool = False,
    stop_at_hostile_symlink: bool = False,
) -> Path | None:
    """Return the outermost non-symlink ``.git`` repo root enclosing ``path`` (walking top-down before ``..``)."""
    raw = Path(path)
    uncollapsed = raw if raw.is_absolute() else (Path.cwd() / raw)
    parts = uncollapsed.parts
    limit = len(parts) if include_self else max(0, len(parts) - 1)
    if limit == 0:
        return None
    anchor = uncollapsed.anchor
    cur = Path(anchor) if anchor else Path(".")
    start_idx = 1 if anchor else 0
    seen_eidos_project = False
    for idx in range(start_idx, limit):
        part = parts[idx]
        if part == "..":
            break
        if part in ("", "."):
            continue
        cur = cur / part
        is_sym = _is_symlink_or_junction(cur)
        if is_sym:
            if not stop_at_hostile_symlink or _is_root_mount_exemption(cur):
                continue
            if seen_eidos_project or cur.name in ("eidos", ".spec", "specs", "spec"):
                return None
            sym_res = _safe_resolve_path(cur)
            par_res = _safe_resolve_path(cur.parent)
            is_dir = False
            with contextlib.suppress(OSError, ValueError):
                is_dir = cur.is_dir()
            if sym_res is None or not is_dir:
                return None
            if par_res is not None and (par_res == sym_res or par_res.is_relative_to(sym_res)):
                return None
            continue
        if _safe_has_git_marker(cur):
            return cur
        if stop_at_hostile_symlink and not _is_root_mount_exemption(cur) and _has_eidos_project_marker_local(cur):
            seen_eidos_project = True
    return None


def _find_symlink_below_git_root(path: Path) -> Path | None:
    """Return the first symlink/junction in ``path`` (including ``path`` itself) strictly below an enclosing ``.git`` root."""
    raw = Path(path)
    uncollapsed = raw if raw.is_absolute() else (Path.cwd() / raw)
    norm = Path(os.path.normpath(str(uncollapsed)))
    for cand in (uncollapsed, norm) if norm != uncollapsed else (uncollapsed,):
        parts = cand.parts
        if not parts:
            continue
        anchor = cand.anchor
        cur = Path(anchor) if anchor else Path(".")
        start_idx = 1 if anchor else 0
        git_root: Path | None = None
        for idx in range(start_idx, len(parts)):
            part = parts[idx]
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                if git_root is not None and cur != git_root and not cur.is_relative_to(git_root):
                    git_root = None
                continue
            cur = cur / part
            is_sym = _is_symlink_or_junction(cur)
            if git_root is not None:
                if is_sym:
                    return cur
            elif not is_sym and _safe_has_git_marker(cur):
                git_root = cur
    return None


def _find_tainted_pwd_symlink_for_path(raw_path: Path, norm_abs: Path) -> Path | None:
    """If ``$PWD`` resolves to ``Path.cwd()`` through a symlink below ``.git`` and ``raw_path`` targets ``cwd``, return it."""
    pwd_env = os.environ.get("PWD")
    if not pwd_env:
        return None
    pwd_p = Path(pwd_env)
    if not pwd_p.is_absolute():
        return None
    cwd_res = _safe_resolve_path(Path.cwd())
    if cwd_res is None or _safe_resolve_path(pwd_p) != cwd_res:
        return None
    tainted_sym = _find_symlink_below_git_root(pwd_p)
    if tainted_sym is None:
        return None
    if not Path(raw_path).is_absolute():
        return tainted_sym
    tainted_roots: tuple[Path, ...] = (cwd_res,)
    tainted_target = _safe_resolve_path(tainted_sym)
    if tainted_target is not None and tainted_target != cwd_res:
        tainted_roots = (cwd_res, tainted_target)

    def _under_tainted(cand: Path | None) -> bool:
        return cand is not None and any(cand == base or cand.is_relative_to(base) for base in tainted_roots)

    if _under_tainted(norm_abs):
        return tainted_sym
    if _under_tainted(_safe_resolve_path(norm_abs)):
        return tainted_sym
    if _under_tainted(_safe_resolve_path(norm_abs.parent)):
        return tainted_sym
    return None


def _ambient_stop_ancestors() -> set[Path]:
    """Return trusted ambient mount-root boundaries (``$TMPDIR``, ``cwd``, ``$PWD``, ``$HOME``) outside enclosing Git repos."""
    stops: set[Path] = set()
    cwd_p = Path.cwd()
    cwd_res = _safe_resolve_path(cwd_p)
    pwd_env = os.environ.get("PWD")
    pwd_p = Path(pwd_env) if pwd_env else None
    pwd_matches_cwd = bool(
        pwd_p is not None and pwd_p.is_absolute() and cwd_res is not None and _safe_resolve_path(pwd_p) == cwd_res
    )
    pwd_tainted = bool(pwd_matches_cwd and pwd_p is not None and _find_symlink_below_git_root(pwd_p) is not None)

    def _add_if_safe_stop(base: Path) -> None:
        norm_base = Path(os.path.normpath(str(base)))
        if (
            _find_symlink_below_git_root(base) is not None
            or _find_enclosing_git_root_for_path(norm_base, include_self=False) is not None
        ):
            return
        stops.add(base)
        stops.add(norm_base)
        resolved_base = _safe_resolve_path(base)
        if (
            resolved_base is not None
            and _find_symlink_below_git_root(resolved_base) is None
            and _find_enclosing_git_root_for_path(resolved_base, include_self=False) is None
        ):
            stops.add(resolved_base)

    _add_if_safe_stop(Path(tempfile.gettempdir()))
    if not pwd_tainted:
        _add_if_safe_stop(cwd_p)
    with contextlib.suppress(OSError, RuntimeError):
        _add_if_safe_stop(Path.home())
    if pwd_matches_cwd and not pwd_tainted and pwd_p is not None:
        norm_pwd = Path(os.path.normpath(str(pwd_p)))
        if _find_enclosing_git_root_for_path(norm_pwd, include_self=False) is None:
            stops.add(pwd_p)
            stops.add(norm_pwd)
    return stops


def _is_root_mount_exemption(anc: Path) -> bool:
    """Return True only for absolute top-level OS mount symlinks (``/tmp``, ``/var``, ``/etc``)."""
    return anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc")


def _is_junction_path(p: Path) -> bool:
    """Return True if ``p`` is a Windows NTFS directory junction / mount point reparse point."""
    is_junc_fn = getattr(os.path, "isjunction", None)
    if is_junc_fn is not None:
        with contextlib.suppress(OSError, ValueError):
            if is_junc_fn(p):
                return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None:
        with contextlib.suppress(OSError, ValueError):
            st = os.lstat(p)
            if getattr(st, "st_reparse_tag", 0) == mount_tag:
                return True
    return False


def _is_junction_entry(entry: os.DirEntry[str]) -> bool:
    """Return True if ``entry`` is a Windows NTFS directory junction without following reparse targets."""
    is_junc_fn = getattr(entry, "is_junction", None)
    if is_junc_fn is not None:
        with contextlib.suppress(OSError):
            if is_junc_fn():
                return True
    mount_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    if mount_tag is not None:
        with contextlib.suppress(OSError):
            st = entry.stat(follow_symlinks=False)
            if getattr(st, "st_reparse_tag", 0) == mount_tag:
                return True
    return False


def _is_symlink_or_junction(p: Path) -> bool:
    """Return True if ``p`` is a symbolic link or Windows NTFS directory junction."""
    with contextlib.suppress(OSError, ValueError):
        if p.is_symlink():
            return True
    return _is_junction_path(p)


def _is_symlink_or_junction_entry(entry: os.DirEntry[str]) -> bool:
    """Return True if ``entry`` is a symbolic link or Windows NTFS directory junction."""
    with contextlib.suppress(OSError):
        if entry.is_symlink():
            return True
    return _is_junction_entry(entry)


def _find_symlink_parent_for_config(raw_path: Path, *, repo_root: Path | None = None) -> Path | None:
    """Return the first symlinked ancestor directory of ``raw_path`` under ``repo_root`` (or ambient/git bounds).

    Checks both the uncollapsed lexical path (after absolutizing relative paths against ``Path.cwd()``)
    and the ``os.path.normpath``-collapsed path so ``sub/symlink/../target`` traversals cannot bypass detection.
    """
    raw_p = Path(raw_path)
    uncollapsed = raw_p if raw_p.is_absolute() else (Path.cwd() / raw_p)
    raw_abs = Path(os.path.normpath(str(uncollapsed)))
    tainted_pwd = _find_tainted_pwd_symlink_for_path(raw_p, raw_abs)
    if tainted_pwd is not None:
        return tainted_pwd
    stop_ancestors = _ambient_stop_ancestors()

    def _is_ambient_stop(anc: Path) -> bool:
        return anc in stop_ancestors or _is_root_mount_exemption(anc)

    def _walk_uncollapsed_from(
        start_dir: Path,
        rel_dir_parts: tuple[str, ...],
        *,
        allow_ambient_stops: bool = True,
    ) -> Path | None:
        cur = start_dir
        for part in rel_dir_parts:
            if part in ("", "."):
                continue
            if part == "..":
                cur = cur.parent
                continue
            cur = cur / part
            if allow_ambient_stops and _is_ambient_stop(cur):
                continue
            if _is_symlink_or_junction(cur):
                return cur
        return None

    uncollapsed_dir_parts = uncollapsed.parts[:-1]
    if repo_root is not None:
        rr = Path(repo_root)
        rr_uncollapsed = rr if rr.is_absolute() else (Path.cwd() / rr)
        tainted_rr = _find_symlink_below_git_root(rr_uncollapsed)
        if tainted_rr is not None:
            return tainted_rr
        root_raw = Path(os.path.normpath(str(rr_uncollapsed)))
        root_res = _safe_resolve_path(root_raw)
        for base_root in dict.fromkeys(p for p in (root_raw, root_res) if p is not None):
            base_parts = base_root.parts
            if len(uncollapsed_dir_parts) >= len(base_parts) and uncollapsed_dir_parts[: len(base_parts)] == base_parts:
                sym = _walk_uncollapsed_from(
                    base_root,
                    uncollapsed_dir_parts[len(base_parts) :],
                    allow_ambient_stops=False,
                )
                if sym is not None:
                    return sym
                try:
                    rel_parts = raw_abs.relative_to(base_root).parts
                except ValueError:
                    return None
                cur = base_root
                for part in rel_parts[:-1]:
                    cur = cur / part
                    if _is_symlink_or_junction(cur):
                        return cur
                return None

        stop_ancestors.add(rr)
        stop_ancestors.add(root_raw)
        if root_res is not None:
            stop_ancestors.add(root_res)

    found_git_stop = False
    deepest_stop_path: Path | None = None
    if uncollapsed_dir_parts:
        anchor = uncollapsed.anchor
        cur = Path(anchor) if anchor else Path(".")
        start_idx = 1 if anchor else 0
        deepest_stop_idx = start_idx - 1
        deepest_stop_path = cur
        for idx in range(start_idx, len(uncollapsed_dir_parts)):
            part = uncollapsed_dir_parts[idx]
            if part == "..":
                break
            if part in ("", "."):
                continue
            cur = cur / part
            is_sym = _is_symlink_or_junction(cur)
            if not found_git_stop and _is_ambient_stop(cur):
                deepest_stop_idx = idx
                deepest_stop_path = cur
            elif not is_sym and not found_git_stop and raw_abs.is_relative_to(cur) and _safe_has_git_marker(cur):
                deepest_stop_idx = idx
                deepest_stop_path = cur
                found_git_stop = True
        sym = _walk_uncollapsed_from(
            deepest_stop_path,
            uncollapsed_dir_parts[deepest_stop_idx + 1 :],
            allow_ambient_stops=not found_git_stop,
        )
        if sym is not None:
            return sym

    for anc in raw_abs.parents:
        if found_git_stop and anc == deepest_stop_path:
            break
        if not found_git_stop and _is_ambient_stop(anc):
            break
        if _is_symlink_or_junction(anc):
            return anc
        if not found_git_stop and _safe_has_git_marker(anc):
            break
    return None


def _check_config_symlink_and_containment(config_path: Path, *, repo_root: Path | None = None) -> str | None:
    """Return an error message if ``config_path`` or an ancestor dir is a symlink or resolves outside ``repo_root``."""
    p = Path(config_path)
    sym_parent = _find_symlink_parent_for_config(p, repo_root=repo_root)
    if sym_parent is not None:
        return (
            f"Parent directory '{sym_parent}' of '{p}' is a symbolic link; "
            "eidos/eidos.yaml must reside inside a real directory inside the repository."
        )
    if p.is_symlink():
        if not p.exists():
            return f"Configuration file '{p}' is a broken symbolic link."
        return (
            f"Configuration file '{p}' is a symbolic link; "
            "eidos/eidos.yaml must be a regular file inside the repository."
        )
    if _has_symlink_loop_local(p):
        return f"Configuration file '{p}' traverses a symbolic link loop."
    if repo_root is not None:
        root_res = _safe_resolve_path(Path(repo_root))
        p_res = _safe_resolve_path(p)
        if root_res is not None and (p_res is None or not p_res.is_relative_to(root_res)):
            return (
                f"Configuration file '{p}' resolves outside repository root '{root_res}'; "
                "eidos/eidos.yaml must be a regular file inside the repository."
            )
    return None


def _resolve_config_candidate_and_root(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> tuple[Path, Path]:
    """Resolve the canonical (config_candidate_path, inferred_repo_root) strictly inside <eidos_dir>."""
    if eidos_dir is not None:
        ed = Path(eidos_dir)
        if repo_root is not None:
            rr = Path(repo_root)
            inferred_root = _safe_resolve_path(rr) or Path(os.path.normpath(str(rr)))
            raw_anchored_ed = ed if ed.is_absolute() else (rr / ed)
            if _find_symlink_parent_for_config(raw_anchored_ed / CONFIG_FILENAME, repo_root=rr) is None:
                anchored_ed = Path(os.path.normpath(str(raw_anchored_ed)))
                resolved_ed = _safe_resolve_path(anchored_ed)
                if resolved_ed is not None:
                    anchored_ed = resolved_ed
            else:
                anchored_ed = raw_anchored_ed
        else:
            raw_anchored_ed = ed if ed.is_absolute() else (Path.cwd() / ed)
            sym_parent = _find_symlink_parent_for_config(raw_anchored_ed / CONFIG_FILENAME, repo_root=None)
            if sym_parent is None:
                anchored_ed = Path(os.path.normpath(str(raw_anchored_ed)))
                resolved_ed = _safe_resolve_path(anchored_ed)
                if resolved_ed is not None:
                    anchored_ed = resolved_ed
                inferred_root = _safe_resolve_path(anchored_ed.parent) or anchored_ed.parent
            else:
                anchored_ed = raw_anchored_ed
                inferred_root = _safe_resolve_path(sym_parent.parent) or sym_parent.parent
        return anchored_ed / CONFIG_FILENAME, inferred_root
    if repo_root is not None:
        rr = Path(repo_root)
        sym_parent = _find_symlink_parent_for_config(rr / "eidos" / CONFIG_FILENAME, repo_root=rr)
        if sym_parent is not None:
            inferred_root = _safe_resolve_path(sym_parent.parent) or sym_parent.parent
            return rr / "eidos" / CONFIG_FILENAME, inferred_root
        root = _safe_resolve_path(rr) or Path(os.path.normpath(str(rr)))
        return root / "eidos" / CONFIG_FILENAME, root
    raw_default_ed = Path.cwd() / "eidos"
    sym_parent = _find_symlink_parent_for_config(raw_default_ed / CONFIG_FILENAME, repo_root=None)
    if sym_parent is not None:
        inferred_root = _safe_resolve_path(sym_parent.parent) or sym_parent.parent
        return raw_default_ed / CONFIG_FILENAME, inferred_root
    cwd = _safe_resolve_path(Path.cwd()) or Path.cwd()
    return cwd / "eidos" / CONFIG_FILENAME, cwd


def find_config_file(
    eidos_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
) -> Path | None:
    """Locate the optional repository configuration file strictly at ``<eidos_dir>/eidos.yaml``."""
    candidate, inferred_root = _resolve_config_candidate_and_root(eidos_dir=eidos_dir, repo_root=repo_root)
    check_root = Path(repo_root) if repo_root is not None else inferred_root
    sym_parent = _find_symlink_parent_for_config(candidate, repo_root=check_root)
    with contextlib.suppress(OSError):
        if candidate.is_symlink():
            return candidate
    if sym_parent is not None:
        if _has_symlink_loop_local(candidate):
            return candidate
        with contextlib.suppress(OSError):
            if candidate.exists() or candidate.is_symlink():
                return candidate
        norm_cand = Path(os.path.normpath(str(candidate)))
        if _has_symlink_loop_local(norm_cand):
            return candidate
        with contextlib.suppress(OSError):
            if norm_cand.exists() or norm_cand.is_symlink():
                return candidate
        return None
    with contextlib.suppress(OSError):
        if candidate.is_file():
            resolved = _safe_resolve_path(candidate)
            if resolved is None or not resolved.is_relative_to(inferred_root):
                return candidate
            return resolved
    return None


def _normalize_portal_out_dir(raw_out_dir: str) -> str:
    """Normalize a validated relative portal.build.out_dir path into canonical POSIX segments."""
    norm = raw_out_dir.strip().replace("\\", "/")
    parts = [seg for seg in norm.split("/") if seg and seg != "."]
    return "/".join(parts)


def parse_first_brace_group(pattern: str, start: int = 0) -> tuple[int, int, list[str]] | None:
    """Find the first valid ``'{a,b}'`` brace group at or after ``start``; returns ``(open_idx, close_idx, options)``."""
    n = len(pattern)
    idx = start
    while idx < n:
        if pattern[idx] == "{":
            depth = 1
            j = idx + 1
            parts: list[str] = []
            seg_start = j
            while j < n and depth > 0:
                ch = pattern[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        parts.append(pattern[seg_start:j])
                        break
                elif ch == "," and depth == 1:
                    parts.append(pattern[seg_start:j])
                    seg_start = j + 1
                j += 1
            if depth == 0 and len(parts) >= 2:
                return idx, j, parts
        idx += 1
    return None


def has_brace_glob(pattern: str) -> bool:
    """Return True if ``pattern`` contains at least one valid ``'{a,b}'`` brace expansion group."""
    return parse_first_brace_group(pattern, 0) is not None


def expand_brace_globs(pattern: str, max_expansions: int = 256) -> list[str]:
    """Deterministically expand ``'{a,b}'`` brace groups (iterative, deduplicated, advancing past unclosed ``{``)."""
    if parse_first_brace_group(pattern, 0) is None:
        return [pattern]
    cap = max(1, max_expansions)
    expanded: list[str] = []
    seen: set[str] = set()
    visited_states: set[str] = {pattern}
    stack: list[str] = [pattern]
    while stack and len(expanded) < cap:
        cur = stack.pop()
        group = parse_first_brace_group(cur, 0)
        if group is None:
            if cur not in seen:
                seen.add(cur)
                expanded.append(cur)
            continue
        open_idx, close_idx, options = group
        prefix = cur[:open_idx]
        suffix = cur[close_idx + 1 :]
        unique_options = list(dict.fromkeys(options))
        for opt in reversed(unique_options):
            nxt = f"{prefix}{opt}{suffix}"
            if nxt not in visited_states:
                visited_states.add(nxt)
                stack.append(nxt)
    return expanded


def _brace_expansion_exceeds_limit(pattern: str, *, limit: int = 256) -> bool:
    """Return True if expanding ``'{a,b}'`` brace groups in ``pattern`` would exceed ``limit`` patterns."""
    if parse_first_brace_group(pattern, 0) is None:
        return False
    count = 0
    stack: list[str] = [pattern]
    while stack:
        cur = stack.pop()
        group = parse_first_brace_group(cur, 0)
        if group is None:
            count += 1
            if count > limit:
                return True
            continue
        open_idx, close_idx, options = group
        prefix = cur[:open_idx]
        suffix = cur[close_idx + 1 :]
        for opt in options:
            stack.append(f"{prefix}{opt}{suffix}")
    return False


def _find_non_finite_floats(obj: Any, prefix: str = "") -> list[str]:
    """Return validation error messages for any non-finite float (.inf, -.inf, .nan) in parsed YAML."""
    errs: list[str] = []
    if isinstance(obj, float) and not math.isfinite(obj):
        loc = f"Property '{prefix}'" if prefix else "Root configuration"
        errs.append(f"{loc}: non-finite floating-point value ({obj}) is not allowed.")
    elif isinstance(obj, dict):
        for k, v in obj.items():
            child = f"{prefix}.{k}" if prefix else str(k)
            errs.extend(_find_non_finite_floats(v, child))
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            child = f"{prefix}[{idx}]" if prefix else f"[{idx}]"
            errs.extend(_find_non_finite_floats(item, child))
    return errs


def _validate_mirror_url(raw_url: str, *, field_label: str = "context.semantic.model_mirror_url") -> str | None:
    """Validate an HTTP(S) mirror URL, rejecting file://, non-HTTP schemes, control chars, invalid ports, and credentials."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_url):
        return f"Property '{field_label}': URL must not contain control characters or newlines."
    cleaned = raw_url.strip()
    if not cleaned:
        return f"Property '{field_label}': must be a non-empty http:// or https:// URL."
    if any(ch.isspace() for ch in cleaned):
        return f"Property '{field_label}': URL '{raw_url}' must not contain whitespace."
    if any(ch in cleaned for ch in ("?", "#", ";", "\\")):
        return (
            f"Property '{field_label}': URL '{raw_url}' must be a clean base URL "
            "without query string, fragment, path parameters, or backslashes."
        )
    try:
        parsed = urlparse(cleaned)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        return f"Property '{field_label}': malformed URL '{raw_url}' ({exc})."
    scheme = (parsed.scheme or "").lower()
    if "@" in (parsed.netloc or "") or parsed.username is not None or parsed.password is not None:
        return f"Property '{field_label}': must not embed credentials in URLs committed to eidos/eidos.yaml."
    if (parsed.netloc or "").endswith(":"):
        return f"Property '{field_label}': empty port specifier in URL '{raw_url}'."
    if scheme not in ("http", "https") or not hostname:
        return (
            f"Property '{field_label}': must use an 'https://' or 'http://' URL scheme with a valid host "
            f"(got '{raw_url}'; file:// and other schemes are forbidden)."
        )
    if port is not None and not (1 <= port <= 65535):
        return f"Property '{field_label}': invalid port '{port}' in URL '{raw_url}'."
    return None


def _validate_portal_out_dir(raw_out_dir: str, *, repo_root: Path | None = None) -> str | None:
    """Validate that portal.build.out_dir stays strictly contained within repo_root (no '.', '..', abs, or symlinks)."""
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_out_dir):
        return "Property 'portal.build.out_dir': path must not contain control characters or null bytes."
    cleaned = raw_out_dir.strip()
    if not cleaned:
        return "Property 'portal.build.out_dir': must be a non-empty repository-relative directory path."
    norm = cleaned.replace("\\", "/")
    if Path(cleaned).is_absolute() or norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":"):
        return (
            f"Property 'portal.build.out_dir': absolute path '{raw_out_dir}' is forbidden; "
            "specify a relative directory strictly inside the repository root."
        )
    raw_parts = [seg for seg in norm.split("/") if seg]
    if any(seg == ".." for seg in raw_parts):
        return (
            f"Property 'portal.build.out_dir': parent traversal '..' in '{raw_out_dir}' is forbidden; "
            "output directory must remain inside the repository root."
        )
    effective_parts = [seg for seg in raw_parts if seg != "."]
    if not effective_parts:
        return (
            f"Property 'portal.build.out_dir': '{raw_out_dir}' resolves to the repository root itself; "
            "specify a dedicated subdirectory (e.g. 'site' or 'docs/portal')."
        )
    if repo_root is not None:
        import stat as _stat

        try:
            root_res = repo_root.resolve()
            cur = root_res
            for seg in effective_parts:
                cur = cur / seg
                try:
                    st = os.lstat(cur)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                if _stat.S_ISLNK(st.st_mode):
                    return (
                        f"Property 'portal.build.out_dir': '{raw_out_dir}' traverses a symbolic link ('{seg}'), "
                        "which is forbidden to prevent repository escape."
                    )
            resolved_target = cur.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            return f"Property 'portal.build.out_dir': invalid path '{raw_out_dir}' ({exc})."
        if resolved_target == root_res or not resolved_target.is_relative_to(root_res):
            return f"Property 'portal.build.out_dir': '{raw_out_dir}' escapes the repository root '{root_res}'."
    return None


def _validate_drift_base_ref(raw_ref: str, *, field_label: str) -> str | None:
    """Reject empty, option-like (leading '-'), whitespace, or control-character Git refs."""
    cleaned = raw_ref.strip()
    if (
        not cleaned
        or cleaned.startswith("-")
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in cleaned)
    ):
        return (
            f"{field_label} has invalid Git ref '{raw_ref}' "
            "(must not start with '-' or contain whitespace or control characters)."
        )
    return None


def _validate_yaml_drift_base_ref(parsed: Any) -> str | None:
    """Validate optional ``drift.base_ref`` string from parsed ``eidos.yaml`` content."""
    if not isinstance(parsed, dict):
        return None
    drift_sec = parsed.get("drift")
    if isinstance(drift_sec, dict) and isinstance(drift_sec.get("base_ref"), str):
        return _validate_drift_base_ref(drift_sec["base_ref"], field_label="Property 'drift.base_ref'")
    return None


def validate_config_data(data: Any, *, repo_root: Path | None = None) -> list[str]:
    """Validate parsed eidos/eidos.yaml data against Draft 2020-12 schema and security containment rules."""
    if data is None:
        return []
    if not isinstance(data, dict):
        return ["Root configuration must be a YAML mapping (key/value object)."]

    errors: list[str] = []
    raw_version = data.get("version")
    unsupported_future_version = (
        isinstance(raw_version, (int, float))
        and not isinstance(raw_version, bool)
        and math.isfinite(raw_version)
        and raw_version > CONFIG_SCHEMA_VERSION
    )
    if unsupported_future_version:
        errors.append(
            f"Property 'version': unsupported eidos.yaml schema version {raw_version} "
            f"(this Eidos CLI supports version {CONFIG_SCHEMA_VERSION}). "
            "Upgrade Eidos ('uv tool upgrade eidos-ai' or 'pip install -U eidos-ai') to use newer configuration versions."
        )

    raw_mirror_url: str | None = None
    ctx_sec = data.get("context")
    if isinstance(ctx_sec, dict):
        sem_sec = ctx_sec.get("semantic")
        if isinstance(sem_sec, dict) and isinstance(sem_sec.get("model_mirror_url"), str):
            raw_mirror_url = sem_sec["model_mirror_url"]
    mirror_url_err = _validate_mirror_url(raw_mirror_url) if raw_mirror_url is not None else None

    validator = _get_config_validator()
    for err in sorted(validator.iter_errors(data), key=lambda e: (list(e.absolute_path), e.message)):
        path_parts = [str(p) for p in err.absolute_path]
        loc = ".".join(path_parts)
        if unsupported_future_version and loc == "version" and err.validator == "const":
            continue
        if mirror_url_err is not None and loc == "context.semantic.model_mirror_url":
            continue
        prefix = f"Property '{loc}'" if loc else "Root configuration"
        msg = err.message
        if err.validator == "additionalProperties":
            msg = (
                f"{msg}. Run 'eidos config schema' to inspect supported keys, "
                "or upgrade Eidos ('uv tool upgrade eidos-ai') if this config targets a newer release."
            )
        full_msg = f"{prefix}: {msg}"
        if full_msg not in errors:
            errors.append(full_msg)

    if mirror_url_err is not None and mirror_url_err not in errors:
        errors.append(mirror_url_err)

    ref_err = _validate_yaml_drift_base_ref(data)
    if ref_err is not None and ref_err not in errors:
        errors.append(ref_err)

    portal_sec = data.get("portal")
    if isinstance(portal_sec, dict):
        build_sec = portal_sec.get("build")
        if isinstance(build_sec, dict) and isinstance(build_sec.get("out_dir"), str):
            out_err = _validate_portal_out_dir(build_sec["out_dir"], repo_root=repo_root)
            if out_err is not None and out_err not in errors:
                errors.append(out_err)

    for nf_err in _find_non_finite_floats(data):
        if nf_err not in errors:
            errors.append(nf_err)

    glob_fields: list[tuple[str, Any]] = []
    ws_sec = data.get("workspace")
    if isinstance(ws_sec, dict):
        glob_fields.append(("workspace.exclude", ws_sec.get("exclude")))
        glob_fields.append(("workspace.subprojects_exclude", ws_sec.get("subprojects_exclude")))
        ws_tests = ws_sec.get("tests")
        if isinstance(ws_tests, dict):
            glob_fields.append(("workspace.tests.include", ws_tests.get("include")))
            glob_fields.append(("workspace.tests.exclude", ws_tests.get("exclude")))
    dr_sec = data.get("drift")
    if isinstance(dr_sec, dict):
        glob_fields.append(("drift.ignore_paths", dr_sec.get("ignore_paths")))
        glob_fields.append(("drift.structural_globs", dr_sec.get("structural_globs")))
    for field_name, raw_list in glob_fields:
        if isinstance(raw_list, list):
            for pat in raw_list:
                if isinstance(pat, str) and _brace_expansion_exceeds_limit(pat, limit=256):
                    msg = (
                        f"Property '{field_name}': glob pattern '{pat}' exceeds the maximum "
                        "brace expansion limit (256)."
                    )
                    if msg not in errors:
                        errors.append(msg)

    return errors


def _read_and_validate_config_file(
    config_path: Path,
    *,
    repo_root: Path | None = None,
    non_regular_entry: bool = False,
) -> tuple[Any, list[str]]:
    """Read, YAML-parse, and schema-validate ``config_path`` on disk without raising."""
    p = Path(config_path)
    symlink_or_containment_err = _check_config_symlink_and_containment(p, repo_root=repo_root)
    if symlink_or_containment_err is not None:
        return None, [symlink_or_containment_err]
    if non_regular_entry or not p.is_file():
        return None, [f"Configuration file '{p}' does not exist or is not a regular file."]
    try:
        raw_text = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, [f"Could not read configuration file '{p}': {exc}"]
    try:
        parsed = safe_load_yaml(raw_text)
    except YamlError as exc:
        return None, [f"Invalid YAML syntax: {exc}"]

    effective_root = repo_root if repo_root is not None else (_safe_resolve_path(p.parent) or p.parent).parent
    file_errs = validate_config_data(parsed, repo_root=effective_root)
    return (None if file_errs else parsed), file_errs


def validate_config_file(config_path: Path, *, repo_root: Path | None = None) -> list[str]:
    """Validate an eidos/eidos.yaml file on disk, failing closed on syntax, schema, URL, or containment violations."""
    _parsed, errs = _read_and_validate_config_file(config_path, repo_root=repo_root)
    return errs


_resolve_schema_node = resolve_local_schema_ref


def _summarize_schema_type(node: dict[str, Any], defs: dict[str, Any]) -> str:
    resolved = _resolve_schema_node(node, defs)
    if "const" in resolved:
        return f"integer = {resolved['const']}"
    if "enum" in resolved:
        return f"enum({' | '.join(str(v) for v in resolved['enum'])})"
    if "anyOf" in resolved:
        parts = [_summarize_schema_type(branch, defs) for branch in resolved["anyOf"] if isinstance(branch, dict)]
        return " | ".join(parts)
    typ = resolved.get("type")
    if isinstance(typ, list):
        return " | ".join(str(t) for t in typ)
    if typ == "array":
        if "prefixItems" in resolved:
            return "[integer >= 0, integer >= 0]"
        items = resolved.get("items")
        if isinstance(items, dict):
            return f"array<{_summarize_schema_type(items, defs)}>"
        return "array"
    if typ == "integer":
        if resolved.get("minimum") == 1 and "maximum" not in resolved:
            return "integer (>= 1)"
        if "minimum" in resolved and "maximum" in resolved:
            return f"integer ({resolved['minimum']}..{resolved['maximum']})"
        if "minimum" in resolved:
            return f"integer (>= {resolved['minimum']})"
    if typ == "number" and "exclusiveMinimum" in resolved:
        return f"number (> {resolved['exclusiveMinimum']})"
    return str(typ or "any")


def _flatten_schema_properties(
    props: dict[str, Any],
    defs: dict[str, Any],
    env_by_key: dict[str, list[str]],
    *,
    prefix: str = "",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for key, raw_node in props.items():
        if not isinstance(raw_node, dict):
            continue
        node = _resolve_schema_node(raw_node, defs)
        dotted = f"{prefix}.{key}" if prefix else key
        sub_props = node.get("properties")
        if node.get("type") == "object" and isinstance(sub_props, dict):
            rows.extend(_flatten_schema_properties(sub_props, defs, env_by_key, prefix=dotted))
            continue
        row: dict[str, Any] = {
            "key": dotted,
            "type": _summarize_schema_type(node, defs),
            "default": node.get("default"),
            "description": str(node.get("description") or "").strip(),
        }
        if "enum" in node:
            row["enum"] = list(node["enum"])
        if dotted in env_by_key:
            row["env_vars"] = list(env_by_key[dotted])
        rows.append(row)
    return rows


def get_config_schema_info() -> dict[str, Any]:
    """Return offline schema metadata, section/key constraints, defaults, and EIDOS_* env var mappings."""
    schema = _load_config_schema()
    raw_defs = schema.get("$defs")
    defs = raw_defs if isinstance(raw_defs, dict) else {}
    raw_props = schema.get("properties")
    props = raw_props if isinstance(raw_props, dict) else {}

    env_by_key: dict[str, list[str]] = {}
    for item in CONFIG_ENV_VARS:
        env_by_key.setdefault(item["config_key"], []).append(item["env_var"])

    sections: list[dict[str, Any]] = []
    all_keys: list[dict[str, Any]] = []
    for sec_name, sec_node in props.items():
        if not isinstance(sec_node, dict):
            continue
        resolved = _resolve_schema_node(sec_node, defs)
        if resolved.get("type") == "object" and isinstance(resolved.get("properties"), dict):
            sec_keys = _flatten_schema_properties(resolved["properties"], defs, env_by_key, prefix=sec_name)
            sections.append(
                {
                    "name": sec_name,
                    "description": str(resolved.get("description") or "").strip(),
                    "keys": sec_keys,
                }
            )
            all_keys.extend(sec_keys)
        else:
            top_item = {
                "key": sec_name,
                "type": _summarize_schema_type(resolved, defs),
                "default": resolved.get("default"),
                "description": str(resolved.get("description") or "").strip(),
            }
            all_keys.append(top_item)

    return {
        "schema_version": CONFIG_SCHEMA_VERSION,
        "filename": CONFIG_FILENAME,
        "canonical_path": f"eidos/{CONFIG_FILENAME}",
        "schema_path": "assets/schemas/config/eidos-config.v1.schema.yaml",
        "additional_properties": False,
        "precedence": ["CLI flags", "EIDOS_* env vars", "eidos/eidos.yaml", "built-in defaults"],
        "sections": sections,
        "keys": all_keys,
        "env_vars": [dict(item) for item in CONFIG_ENV_VARS],
        "starter_yaml": STARTER_CONFIG_YAML,
        "schema": schema,
    }
