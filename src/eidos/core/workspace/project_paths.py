"""Polyglot test classification, path normalization, test-binding parsing, and glob ownership matching (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import errno
import os
import re
import subprocess
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    EidosConfig,
    _is_symlink_or_junction,
    expand_brace_globs,
    load_repo_config_with_errors,
)
from eidos.core.workspace.config import _is_junction_entry as _is_junction_entry
from eidos.core.workspace.config import _is_junction_path as _is_junction_path
from eidos.core.workspace.config import _is_symlink_or_junction_entry as _is_symlink_or_junction_entry
from eidos.core.workspace.config import has_brace_glob as has_brace_glob
from eidos.core.workspace.config import parse_first_brace_group as parse_first_brace_group
from eidos.core.workspace.project_globs import _MATCH_BRACE_EXPANSION_LIMIT as _MATCH_BRACE_EXPANSION_LIMIT
from eidos.core.workspace.project_globs import _escape_regex_char_class_body as _escape_regex_char_class_body
from eidos.core.workspace.project_globs import _glob_fragment_to_regex as _glob_fragment_to_regex
from eidos.core.workspace.project_globs import _glob_to_anchored_regex as _glob_to_anchored_regex
from eidos.core.workspace.project_globs import _glob_with_py312_recursive_star as _glob_with_py312_recursive_star
from eidos.core.workspace.project_globs import _is_glob_segment_or_pattern as _is_glob_segment_or_pattern
from eidos.core.workspace.project_globs import _normalize_rel_path as _normalize_rel_path
from eidos.core.workspace.project_globs import _parse_first_brace_group as _parse_first_brace_group
from eidos.core.workspace.project_globs import has_glob_magic as _has_glob_magic
from eidos.core.workspace.project_globs import is_char_class_bracket_segment, match_path_pattern, normalize_rel_path
from eidos.core.workspace.project_globs import matches_owned_paths as matches_owned_paths

STANDARD_EXCLUDED_DIRS = (
    {".git", ".venv", "venv", "node_modules", "vendor", "third_party", "dist", "build", "out", "obj", "target"}
    | {"coverage", "htmlcov", "__pycache__", ".eidos", ".cache", ".spec", "site", ".gradle", ".idea", ".vscode", ".vs"}
    | {".ruff_cache", ".pytest_cache", ".mypy_cache", ".tox", ".nox", ".eggs", ".next", ".nyc_output", ".sass-cache"}
)

_SPEC_SUBDIRS = frozenset(
    {"architecture", "domains", "product", "policies", "personas", "deltas", "explorations", "design", "memory"}
)
_REPO_MARKERS = (".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod")

_NESTED_TEST_DIR_NAMES = {"test", "tests", "__tests__"}
_ROOT_TEST_DIR_NAMES = {"test", "tests", "__tests__", "testing", "spec", "specs"}
_TEST_DIR_EXACT_NAMES = frozenset(
    {"unittests", "unittest", "integrationtests", "integrationtest", "functionaltests", "functionaltest"}
    | {"e2etests", "testproject", "testprojects"}
)
_TEST_DIR_SUFFIXES = (
    *(f"{sep}{stem}" for stem in ("tests", "test") for sep in (".", "_", "-")),
    *(f".{kind}{stem}" for kind in ("unit", "integration", "functional") for stem in ("tests", "test")),
    ".e2etests",
    ".specs",
    ".spec",
)
_POLYGLOT_TEST_CODE_EXTS = frozenset(
    {".py", ".ts", ".mts", ".cts", ".js", ".mjs", ".cjs", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".kts"}
    | {".c", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".swift", ".vue", ".svelte"}
)
_JS_TS_TEST_SUFFIXES = tuple(
    f"{kind}{ext}"
    for ext in (".ts", ".mts", ".cts", ".js", ".mjs", ".cjs", ".tsx", ".jsx")
    for kind in (".test", ".spec")
)
_JVM_TEST_SUFFIXES = ("Test.java", "Tests.java", "Test.kt", "Tests.kt", "Spec.kt")
_PLACEHOLDER_PATHS = frozenset({"N/A", "TBD", "NONE"})


def is_dotnet_bin_dir(dir_path: Path) -> bool:
    """Return True if ``dir_path`` is a .NET ``bin/`` build output directory (not e.g. Rust ``src/bin``)."""
    if dir_path.name.lower() != "bin" or not dir_path.is_dir():
        return False
    parent = dir_path.parent
    if (parent / "obj").is_dir():
        return True
    with contextlib.suppress(OSError), os.scandir(parent) as it:
        for entry in it:
            if entry.name.lower().endswith((".csproj", ".fsproj", ".vbproj")):
                return True
    return (dir_path / "Debug").is_dir() or (dir_path / "Release").is_dir()


def _is_test_dir_segment(seg: str, *, allow_root_names: bool = False) -> bool:
    """Return True if a path segment identifies a test folder or .NET test project (e.g. ``*.Tests``, ``*.UnitTests``)."""
    s = seg.strip().lower()
    if not s:
        return False
    if s in _NESTED_TEST_DIR_NAMES or s in _TEST_DIR_EXACT_NAMES:
        return True
    if allow_root_names and s in _ROOT_TEST_DIR_NAMES:
        return True
    return s.endswith(_TEST_DIR_SUFFIXES)


def _has_excluded_dir_part(rel_path: str, excluded: set[str] | frozenset[str] = STANDARD_EXCLUDED_DIRS) -> bool:
    """Return True if any directory component of rel_path is in excluded."""
    parts = rel_path.replace("\\", "/").split("/")
    return any(part in excluded for part in parts[:-1])


def _has_symlink_loop(path: Path) -> bool:
    """Return True if ``path`` (or an ancestor) hits an ``ELOOP`` symlink cycle across Python 3.11-3.15."""
    try:
        path.stat()
    except OSError as exc:
        return exc.errno == errno.ELOOP or getattr(exc, "winerror", None) == 1921
    except ValueError:
        return False
    return False


def _safe_is_file(path: Path) -> bool:
    """Return ``path.is_file()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_file()
    return False


def _safe_is_dir(path: Path) -> bool:
    """Return ``path.is_dir()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.is_dir()
    return False


def _safe_resolve_or_none(path: Path) -> Path | None:
    """Resolve ``path`` or return ``None`` on ``OSError``, ``ValueError``, or symlink loops across Python 3.11-3.15."""
    with contextlib.suppress(OSError, RuntimeError, ValueError):
        if not _has_symlink_loop(path):
            return path.resolve()
    return None


def _safe_rel_parts(path: Path, resolved_root: Path) -> tuple[str, ...] | None:
    """Resolve ``path`` relative to ``resolved_root`` and return parts, or ``None`` on loop or root escape."""
    resolved = _safe_resolve_or_none(path)
    if resolved is None or not resolved.is_relative_to(resolved_root):
        return None
    return resolved.relative_to(resolved_root).parts


def _is_glob_magic_segment_for_dotdot(seg: str) -> bool:
    """Return True if ``seg`` is a wildcard, brace, or character-class glob segment (never literal ``[id]``/``[...slug]``)."""
    return "*" in seg or "?" in seg or "{" in seg or "}" in seg or is_char_class_bracket_segment(seg)


def normalize_repo_rel_path(
    raw_path: str | Path,
    *,
    repo_root: Path | None = None,
    reject_escaping_symlinks: bool = False,
    preserve_contained_symlinks: bool = False,
) -> tuple[str, bool]:
    """Normalize a repository-relative or absolute path to clean POSIX form and report containment escapes.

    Returns ``(normalized_posix_rel, escaped)`` where ``escaped`` is ``True`` when the path contains NUL,
    traverses above ``repo_root`` via ``..``, collapses ``..`` across a wildcard/brace/char-class glob segment,
    resolves outside ``repo_root``, or (when ``reject_escaping_symlinks=True``) traverses an escaping or looping
    symlink. When ``preserve_contained_symlinks=True`` and containment checks pass, returns the contained
    lexical repo-relative POSIX path instead of dereferencing intra-repo symlinks.
    """
    raw_str = str(raw_path or "").strip()
    if not raw_str:
        return "", False
    if "\x00" in raw_str:
        return "", True

    posix_raw = raw_str.replace("\\", "/")
    collapsed = re.sub(r"/{2,}", "/", posix_raw)
    is_drive_prefix = len(posix_raw) >= 2 and posix_raw[0].isalpha() and posix_raw[1] == ":"
    is_drive_abs = is_drive_prefix and len(posix_raw) >= 3 and posix_raw[2] == "/"
    is_unc = posix_raw.startswith("//")
    is_bslash_rooted = raw_str.startswith("\\")
    if is_drive_prefix and (os.name != "nt" or not is_drive_abs):
        return collapsed, True
    if os.name != "nt" and (is_unc or is_bslash_rooted):
        return collapsed, True
    is_abs = posix_raw.startswith("/") or is_drive_abs or Path(raw_str).is_absolute()

    if is_abs:
        if repo_root is None:
            return collapsed, True
        root_abs = repo_root if repo_root.is_absolute() else (Path.cwd() / repo_root)
        root_res = _safe_resolve_or_none(root_abs)
        norm_root = Path(os.path.normpath(str(root_abs)))
        p_obj = Path(raw_str) if os.name == "nt" else Path(posix_raw)
        if not p_obj.is_absolute() or _has_symlink_loop(p_obj) or root_res is None:
            return collapsed, True
        abs_stack: list[str] = []
        abs_brace_depth = 0
        for part in p_obj.parts[1 if p_obj.anchor else 0 :]:
            if part == "..":
                if abs_brace_depth > 0 or not abs_stack or _is_glob_magic_segment_for_dotdot(abs_stack[-1]):
                    return collapsed, True
                abs_stack.pop()
            else:
                abs_stack.append(part)
            abs_brace_depth = max(0, abs_brace_depth + part.count("{") - part.count("}"))
        p_res = _safe_resolve_or_none(p_obj)
        if p_res is not None and (p_res == root_res or p_res.is_relative_to(root_res)):
            rel = "" if p_res == root_res else p_res.relative_to(root_res).as_posix()
            if reject_escaping_symlinks:
                # Reject escape-and-reenter traversals via in-repo symlinks (with or without '..')
                anchor = p_obj.anchor
                scan_cur = Path(anchor) if anchor else Path(".")
                entered_root = False
                for part in p_obj.parts[1 if anchor else 0 :]:
                    if part in ("", "."):
                        continue
                    scan_cur = scan_cur.parent if part == ".." else scan_cur / part
                    if _has_symlink_loop(scan_cur):
                        return collapsed, True
                    step_res = _safe_resolve_or_none(scan_cur)
                    if step_res is None:
                        return collapsed, True
                    if step_res == root_res or step_res.is_relative_to(root_res):
                        entered_root = True
                    elif entered_root:
                        return collapsed, True
                    scan_cur = step_res
            if preserve_contained_symlinks:
                norm_p = Path(os.path.normpath(str(p_obj)))
                for base in (norm_root, root_res):
                    if norm_p == base:
                        return "", False
                    if norm_p.is_relative_to(base):
                        lex_abs_rel = norm_p.relative_to(base).as_posix()
                        if _safe_resolve_or_none(root_res / lex_abs_rel) == p_res:
                            return lex_abs_rel, False
            return rel, False
        if not reject_escaping_symlinks:
            norm_p = Path(os.path.normpath(str(p_obj)))
            for base in (norm_root, root_res):
                if norm_p == base:
                    return "", False
                if norm_p.is_relative_to(base):
                    return norm_p.relative_to(base).as_posix(), False
        return collapsed, True

    # Relative path: collapse repeated slashes, strip './', and lexically resolve '..' (refusing `<glob>/..`)
    raw_segs = [seg for seg in collapsed.split("/") if seg and seg != "."]
    stack: list[str] = []
    escaped_lex = False
    brace_depth = 0
    for seg in raw_segs:
        if seg == "..":
            if brace_depth > 0 or not stack or _is_glob_magic_segment_for_dotdot(stack[-1]):
                escaped_lex = True
            else:
                stack.pop()
        else:
            stack.append(seg)
        brace_depth = max(0, brace_depth + seg.count("{") - seg.count("}"))

    if escaped_lex:
        lex_escaped = collapsed
        while lex_escaped.startswith("./"):
            lex_escaped = lex_escaped[2:]
        return lex_escaped, True

    lex_rel = "/".join(stack)
    if (len(lex_rel) >= 2 and lex_rel[0].isalpha() and lex_rel[1] == ":") or lex_rel.startswith(("/", "\\")):
        return lex_rel, True
    if reject_escaping_symlinks and repo_root is not None and (lex_rel or raw_segs):
        root_abs = repo_root if repo_root.is_absolute() else (Path.cwd() / repo_root)
        root_res = _safe_resolve_or_none(root_abs)
        if root_res is None:
            return lex_rel or collapsed, True
        # Walk uncollapsed segments first when '..' is present so symlink_escape/../repo/file cannot slip through.
        if ".." in raw_segs:
            u_cur = root_res
            for seg in raw_segs:
                u_cur = u_cur.parent if seg == ".." else (u_cur / seg)
                if _has_symlink_loop(u_cur):
                    return lex_rel or collapsed, True
                step_res = _safe_resolve_or_none(u_cur)
                if step_res is None or (step_res != root_res and not step_res.is_relative_to(root_res)):
                    return lex_rel or collapsed, True
                u_cur = step_res
            rel_out = "" if u_cur == root_res else u_cur.relative_to(root_res).as_posix()
            if preserve_contained_symlinks and lex_rel and _safe_resolve_or_none(root_res / lex_rel) == u_cur:
                return lex_rel, False
            return rel_out, False

        cur = root_res
        for seg in stack:
            cur = cur / seg
            if _has_symlink_loop(cur):
                return lex_rel, True
            step_res = _safe_resolve_or_none(cur)
            if step_res is None or (step_res != root_res and not step_res.is_relative_to(root_res)):
                return lex_rel, True
            cur = step_res
        if preserve_contained_symlinks:
            return lex_rel, False
        rel_out = "" if cur == root_res else cur.relative_to(root_res).as_posix()
        return rel_out, False

    return lex_rel, False


def _match_exclude_pattern(norm_path: str, pattern: str) -> bool:
    """Match ``norm_path`` against an exclude/include pattern, normalizing trailing-slash directory globs."""
    raw = str(pattern).strip().replace("\\", "/")
    if not raw:
        return False
    for sub_pat in expand_brace_globs(raw):
        pat = sub_pat.strip()
        if not pat:
            continue
        if pat.endswith("/"):
            base = pat.rstrip("/")
            if not base:
                continue
            if base.endswith("/**"):
                if match_path_pattern(norm_path, base) > 0:
                    return True
            elif match_path_pattern(norm_path, base) > 0 or match_path_pattern(norm_path, f"{base}/**") > 0:
                return True
        elif match_path_pattern(norm_path, pat) > 0:
            return True
    return False


def _is_dir_excluded_by_patterns(rel_dir: str, patterns: tuple[str, ...] | Iterable[str]) -> bool:
    """Return True if a directory and all its possible descendants are structurally excluded by glob/prefix patterns."""
    pat_list = tuple(patterns)
    if not pat_list:
        return False
    norm = normalize_rel_path(rel_dir)
    if not norm:
        return False
    for raw_pat in pat_list:
        for branch in expand_brace_globs(raw_pat.strip()):
            pat = normalize_rel_path(branch, strip_trailing_slash=False)
            if not pat:
                continue
            if pat.endswith("/") or pat == "**" or pat.endswith("/**"):
                if _match_exclude_pattern(norm, pat):
                    return True
            elif not any(ch in pat for ch in ("*", "?", "[")):
                clean_pat = pat.rstrip("/")
                if clean_pat and (norm == clean_pat or norm.startswith(f"{clean_pat}/")):
                    return True
    return False


def is_excluded_by_config(
    rel_path: str | Path,
    config_or_patterns: EidosConfig | Iterable[str] | None = None,
    *,
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
) -> bool:
    """Return True if ``rel_path`` matches any configured ``workspace.exclude`` (or explicit) glob pattern."""
    patterns: tuple[str, ...]
    if config_or_patterns is None:
        if eidos_dir is None and repo_root is None:
            return False
        cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo_root)
        patterns = cfg.workspace.exclude
    elif isinstance(config_or_patterns, EidosConfig):
        patterns = config_or_patterns.workspace.exclude
    else:
        patterns = tuple(str(p).strip() for p in config_or_patterns if str(p).strip())

    if not patterns:
        return False

    raw_p = Path(rel_path)
    if raw_p.is_absolute() and repo_root is not None:
        resolved_p = _safe_resolve_or_none(raw_p)
        resolved_r = _safe_resolve_or_none(repo_root)
        norm = ""
        if resolved_p is not None and resolved_r is not None:
            with contextlib.suppress(ValueError):
                norm = resolved_p.relative_to(resolved_r).as_posix()
        if not norm:
            abs_r = repo_root if repo_root.is_absolute() else (Path.cwd() / repo_root)
            try:
                norm = Path(os.path.normpath(str(raw_p))).relative_to(Path(os.path.normpath(str(abs_r)))).as_posix()
            except ValueError:
                norm = str(rel_path).replace("\\", "/")
    else:
        norm = normalize_rel_path(str(rel_path))
    if not norm:
        return False
    return any(_match_exclude_pattern(norm, pat) for pat in patterns)


def is_polyglot_test_file(
    path: Path | str,
    repo_root: Path | None = None,
    package_paths: Iterable[str] | None = None,
    *,
    eidos_dir: Path | None = None,
    repo_config: EidosConfig | None = None,
    _resolved_root: Path | None = None,
    _skip_fs_resolve: bool = False,
) -> bool:
    """Determine whether a file path corresponds to an automated test file across polyglot languages."""
    p = Path(path)
    name = p.name

    effective_root = (
        _resolved_root
        if _resolved_root is not None
        else (
            repo_root.resolve()
            if repo_root is not None
            else (eidos_dir.resolve().parent if eidos_dir is not None else None)
        )
    )
    if _skip_fs_resolve and effective_root is not None and not p.is_absolute():
        rel_path = p
    elif effective_root is not None:
        candidate_p = (effective_root / p) if not p.is_absolute() else p
        target_p = _safe_resolve_or_none(candidate_p)
        if target_p is None:
            return False
        try:
            rel_path = target_p.relative_to(effective_root)
        except ValueError:
            if not p.is_absolute():
                return False
            lex_norm = Path(os.path.normpath(str(p)))
            raw_root_norm = (
                Path(os.path.normpath(str(repo_root))) if repo_root is not None and repo_root.is_absolute() else None
            )
            if lex_norm.is_relative_to(effective_root) or (
                raw_root_norm is not None and lex_norm.is_relative_to(raw_root_norm)
            ):
                return False
            # Reject any absolute path that entered effective_root (via benign mount symlink or before '..')
            # and subsequently escaped outside effective_root via an in-repo symlink or '..'.
            anchor = p.anchor
            scan_cur = Path(anchor) if anchor else Path(".")
            for part in p.parts[1 if anchor else 0 :]:
                if part == "..":
                    break
                if part in ("", "."):
                    continue
                scan_cur = scan_cur / part
                res_anc = _safe_resolve_or_none(scan_cur)
                if res_anc is not None and (res_anc == effective_root or res_anc.is_relative_to(effective_root)):
                    return False
            with contextlib.suppress(OSError, RuntimeError):
                if p.is_symlink() and p.parent.resolve().is_relative_to(effective_root):
                    return False
            rel_path = p
    elif p.is_absolute():
        resolved_abs = _safe_resolve_or_none(p)
        if resolved_abs is None:
            return False
        try:
            rel_path = resolved_abs.relative_to(Path.cwd().resolve())
        except ValueError:
            rel_path = p
    else:
        rel_path = p

    if repo_config is not None:
        eff_cfg = repo_config
    elif eidos_dir is not None or repo_root is not None:
        eff_cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo_root)
    else:
        eff_cfg = DEFAULT_CONFIG

    if not rel_path.is_absolute():
        norm_rel = normalize_rel_path(str(rel_path))
        if eff_cfg.workspace.tests.exclude and is_excluded_by_config(norm_rel, eff_cfg.workspace.tests.exclude):
            return False
        if (
            eff_cfg.workspace.tests.include
            and p.suffix.lower() in _POLYGLOT_TEST_CODE_EXTS
            and is_excluded_by_config(norm_rel, eff_cfg.workspace.tests.include)
        ):
            return True

    if rel_path.is_absolute():
        parent_names = [parent.name.lower() for parent in rel_path.parents[:2]]
        in_test_dir = any(_is_test_dir_segment(d, allow_root_names=True) for d in parent_names)
        is_under_src = False
        nested_test_segment = False
    else:
        dir_parts = [part.lower() for part in rel_path.parent.parts]
        is_under_src = bool(dir_parts and dir_parts[0] == "src")
        nested_dir_parts: list[str] = dir_parts[1:] if is_under_src else []

        if not is_under_src and package_paths:
            for raw_pkg in package_paths:
                norm_pkg = str(raw_pkg).strip().replace("\\", "/").strip("/").lower()
                if not norm_pkg or norm_pkg == ".":
                    continue
                pkg_parts = [pt for pt in norm_pkg.split("/") if pt]
                if pkg_parts and len(dir_parts) >= len(pkg_parts) and dir_parts[: len(pkg_parts)] == pkg_parts:
                    is_under_src = True
                    nested_dir_parts = dir_parts[len(pkg_parts) :]
                    break

        nested_test_segment = any(_is_test_dir_segment(seg) for seg in nested_dir_parts)
        in_test_dir = (
            nested_test_segment
            if is_under_src
            else (
                bool(dir_parts and _is_test_dir_segment(dir_parts[0], allow_root_names=True))
                or any(_is_test_dir_segment(part) for part in dir_parts)
            )
        )

    if name.endswith(_JS_TS_TEST_SUFFIXES):
        return True

    if name.endswith("_test.go"):
        return True

    if name.endswith("_test.rs") or (in_test_dir and p.suffix == ".rs"):
        return True

    if name.endswith(_JVM_TEST_SUFFIXES):
        return True

    if p.suffix.lower() == ".cs" and (
        name.endswith(("Tests.cs", "_Tests.cs", "_Test.cs", ".Tests.cs", ".Test.cs"))
        or (name.endswith("Test.cs") and len(name) > len("Test.cs"))
    ):
        return True

    if is_under_src:
        return bool(nested_test_segment and p.suffix.lower() in _POLYGLOT_TEST_CODE_EXTS)

    if p.suffix == ".py" and (name.startswith("test_") or name.endswith("_test.py")):
        return True

    return bool(in_test_dir and p.suffix.lower() in _POLYGLOT_TEST_CODE_EXTS)


def discover_container_package_paths(eidos_dir: Path) -> list[str]:
    """Scan ``architecture/containers/*.md`` for declared ``source_path`` prefixes."""
    cnt_dir = eidos_dir / "architecture" / "containers"
    if not cnt_dir.is_dir():
        return []
    pkg_paths: list[str] = []
    for spec_fp in sorted(cnt_dir.glob("*.md")):
        try:
            content = spec_fp.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        fm, _body, _err = extract_frontmatter(content)
        if not isinstance(fm, dict):
            continue
        raw_paths: list[str] = []
        _append_path_values(raw_paths, fm.get("source_path"))
        for cand in raw_paths:
            for exp_cand in expand_brace_globs(cand.strip().strip("\"'").strip()):
                val = exp_cand.strip()
                if val.endswith("/**") and not any(ch in val[:-3] for ch in "*?["):
                    val = val[:-3]
                val = val.rstrip("/")
                if val and val not in pkg_paths:
                    pkg_paths.append(val)
    return pkg_paths


def _is_absolute_or_unc_path(raw: str) -> bool:
    """Return True if ``raw`` is empty, contains NUL, or has a POSIX, Windows drive, or UNC root anchor."""
    s = str(raw or "").strip()
    if not s or "\x00" in s or s.startswith(("/", "\\")) or (len(s) >= 2 and s[0].isalpha() and s[1] == ":"):
        return True
    p = Path(s)
    return p.is_absolute() or bool(p.anchor)


def parse_test_binding(raw_binding: Any, *, allow_bare_file: bool = False) -> tuple[str, str] | None:
    """Parse ``file::func`` or ``file::Class::method`` into ``(normalized_file, symbol)``, or ``None`` if invalid."""
    if not isinstance(raw_binding, str):
        return None
    s = raw_binding.strip()
    if not s or s.upper() in _PLACEHOLDER_PATHS:
        return None
    if "::" not in s:
        if not allow_bare_file or _is_absolute_or_unc_path(s):
            return None
        norm_bare = normalize_rel_path(s, strip_leading_slash=False)
        if (
            not norm_bare
            or norm_bare == "."
            or _is_absolute_or_unc_path(norm_bare)
            or norm_bare.upper() in _PLACEHOLDER_PATHS
            or ".." in norm_bare.split("/")
        ):
            return None
        return norm_bare, ""
    raw_file, raw_sym = s.split("::", 1)
    if _is_absolute_or_unc_path(raw_file):
        return None
    norm_file = normalize_rel_path(raw_file, strip_leading_slash=False)
    raw_sym_stripped = raw_sym.strip()
    if (
        not norm_file
        or norm_file == "."
        or _is_absolute_or_unc_path(norm_file)
        or norm_file.upper() in _PLACEHOLDER_PATHS
        or ".." in norm_file.split("/")
        or not raw_sym_stripped
        or raw_sym_stripped.upper() in _PLACEHOLDER_PATHS
    ):
        return None
    if any(ch.isspace() for ch in raw_sym_stripped):
        if raw_sym_stripped.startswith(":") or not raw_sym_stripped.strip(": \t\r\n"):
            return None
        sym = raw_sym_stripped
    else:
        sym_parts = raw_sym_stripped.split("::")
        if any(not pt.strip() for pt in sym_parts):
            return None
        sym = "::".join(pt.strip() for pt in sym_parts)
    if not sym or sym.upper() in _PLACEHOLDER_PATHS:
        return None
    return norm_file, sym


_NESTED_SUBPROJECT_SKIP_DIRS = STANDARD_EXCLUDED_DIRS | {"eidos", "assets", "docs", "tests", "test", "__tests__"}


_EIDOS_FM_TYPE_RE = re.compile(r"^\s*type:\s*['\"]?[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*['\"]?\s*$")
_EIDOS_FM_ID_RE = re.compile(r"^\s*id:\s*['\"]?[A-Z][A-Z0-9]*-[A-Za-z0-9_.-]+['\"]?\s*$")


def _text_has_eidos_spec_frontmatter(head: str) -> bool:
    """Return True when ``head`` begins with YAML frontmatter declaring an Eidos ``type`` or ``id``."""
    lines = head.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:40]:
        stripped = line.strip()
        if stripped in ("---", "..."):
            return False
        if _EIDOS_FM_TYPE_RE.match(line) or _EIDOS_FM_ID_RE.match(line):
            return True
    return False


def _has_eidos_spec_frontmatter(path: Path) -> bool:
    """Return True when ``path`` begins with YAML frontmatter declaring an Eidos ``type`` or ``id``."""
    try:
        with path.open("rb") as fh:
            head = fh.read(2048).decode("utf-8", errors="ignore")
    except OSError:
        return False
    return _text_has_eidos_spec_frontmatter(head)


def _has_eidos_markers_local(cand: Path) -> bool:
    """Return True if ``cand`` looks like an initialized Eidos specification directory."""
    if not _safe_is_dir(cand):
        return False
    if _safe_is_file(cand / "system.md") or any(_safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS):
        return True
    with contextlib.suppress(OSError):
        return any(
            _safe_is_file(p)
            and not p.name.startswith("_")
            and p.name.lower() != "readme.md"
            and _has_eidos_spec_frontmatter(p)
            for p in cand.glob("*.md")
        )
    return False


def _is_under_nested_subproject_on_disk(
    rel_path: str,
    root_res: Path,
    sub_excl: tuple[str, ...],
    *,
    active_eidos_res: Path | None = None,
) -> bool:
    """Return True if ``rel_path`` or any ancestor dir of ``rel_path`` under ``root_res`` is a nested Eidos subproject."""
    parts = [seg for seg in rel_path.split("/") if seg and seg != "."]
    if not parts:
        return False
    cur = root_res
    rel_parts_so_far: list[str] = []
    for seg in parts:
        if seg in _NESTED_SUBPROJECT_SKIP_DIRS or seg.startswith("."):
            return False
        cur = cur / seg
        rel_parts_so_far.append(seg)
        rel_cur = "/".join(rel_parts_so_far)
        if (
            seg == "plugins"
            and len(rel_parts_so_far) >= 2
            and rel_parts_so_far[-2] in (".agents", ".claude", ".cursor")
        ):
            return False
        if (
            len(rel_parts_so_far) >= 2
            and rel_parts_so_far[-2] == "assets"
            and seg in ("onboarding", "schemas", "templates")
        ):
            return False
        if sub_excl:
            if _is_dir_excluded_by_patterns(rel_cur, sub_excl):
                return False
            if is_excluded_by_config(rel_cur, sub_excl) or is_excluded_by_config(f"{rel_cur}/eidos", sub_excl):
                continue
        eidos_cand = cur / "eidos"
        if eidos_cand.is_symlink() or _has_symlink_loop(eidos_cand):
            continue
        cand_res = _safe_resolve_or_none(eidos_cand)
        cur_res = _safe_resolve_or_none(cur)
        if (
            cand_res is None
            or cur_res is None
            or not cand_res.is_relative_to(cur_res)
            or cand_res == root_res / "eidos"
        ):
            continue
        if active_eidos_res is not None and cand_res == active_eidos_res:
            continue
        if _has_eidos_markers_local(eidos_cand):
            return True
    return False


def is_test_binding_path_allowed(
    rel_file: str,
    repo_root: Path,
    *,
    eidos_dir: Path | None = None,
    repo_config: EidosConfig | None = None,
    nested_prefixes: tuple[str, ...] | None = None,
) -> tuple[bool, Path | None]:
    """Verify ``rel_file`` stays strictly inside ``repo_root``, outside nested subprojects, and not excluded."""
    raw_str = str(rel_file or "").strip()
    if _is_absolute_or_unc_path(raw_str):
        return False, None
    norm_input = normalize_rel_path(raw_str, strip_leading_slash=False)
    if (
        not norm_input
        or norm_input == "."
        or _is_absolute_or_unc_path(norm_input)
        or norm_input.upper() in _PLACEHOLDER_PATHS
        or ".." in norm_input.split("/")
    ):
        return False, None
    parts = [seg for seg in norm_input.split("/") if seg and seg != "."]
    if not parts:
        return False, None
    root_res = repo_root.resolve()
    cur = root_res
    for seg in parts:
        cur = cur / seg
        step_res = _safe_resolve_or_none(cur)
        if step_res is None or not step_res.is_relative_to(root_res):
            return False, None
        cur = step_res
    abs_p = cur
    if abs_p == root_res:
        return False, None
    norm_rel = abs_p.relative_to(root_res).as_posix()
    clean_input = "/".join(parts)

    flt = RepoFileFilter.for_repo(
        root_res,
        eidos_dir=eidos_dir,
        repo_config=repo_config,
        nested_prefixes=nested_prefixes,
    )
    for check_rel in dict.fromkeys((clean_input, norm_rel)):
        if flt.is_excluded(check_rel) or flt.is_under_nested_subproject(check_rel):
            return False, None
        if flt.repo_config.workspace.tests.exclude and is_excluded_by_config(
            check_rel, flt.repo_config.workspace.tests.exclude
        ):
            return False, None
    return True, abs_p


def _append_path_values(target: list[str], raw_val: Any) -> None:
    if isinstance(raw_val, str) and raw_val.strip():
        clean = raw_val.strip().replace("\\", "/")
        if clean.upper() not in _PLACEHOLDER_PATHS and clean not in target:
            target.append(clean)
    elif isinstance(raw_val, list):
        for item in raw_val:
            if isinstance(item, str) and item.strip():
                clean = item.strip().replace("\\", "/")
                if clean.upper() not in _PLACEHOLDER_PATHS and clean not in target:
                    target.append(clean)


def extract_entity_paths(entity_data: dict[str, Any]) -> list[str]:
    """Extract all declared ownership path patterns from source_path or specification_file."""
    patterns: list[str] = []

    for key in ("source_path", "specification_file"):
        _append_path_values(patterns, entity_data.get(key))

    return patterns


def _iter_root_glob_files(
    root_res: Path,
    patterns: Iterable[str],
    *,
    eidos_res: Path | None = None,
    nested_roots: set[Path] | frozenset[Path] = frozenset(),
    nested_prefixes: tuple[str, ...] = (),
    ws_exclude: tuple[str, ...] = (),
    allowed_dot_dirs: set[str] | frozenset[str] = frozenset(),
) -> list[tuple[str, Path]]:
    """Return sorted ``(rel_posix, abs_path)`` files matching root-level globs (empty static prefix before ``*?[``).

    Depth-1 patterns (e.g. ``*.tf``, ``*.yaml``) only inspect ``root_res`` directly; recursive patterns
    (e.g. ``**/*.tf``, ``*/*.yaml``) perform a pruned walk excluding ``STANDARD_EXCLUDED_DIRS``, ``eidos``,
    ``eidos_res``, nested subprojects, symlinks/junctions, .NET ``bin/``, and ``workspace.exclude``.
    """
    clean_pats = tuple(
        dict.fromkeys(
            norm
            for raw in patterns
            if (norm := normalize_rel_path(str(raw or ""), strip_leading_slash=True, strip_trailing_slash=False))
            and not norm.startswith("..")
            and not (len(norm) >= 2 and norm[1] == ":")
        )
    )
    if not clean_pats or not _safe_is_dir(root_res):
        return []

    dot_leaf_pats = tuple(p for p in clean_pats if p.rsplit("/", 1)[-1].startswith("."))
    needs_recursive = any("/" in p or "**" in p for p in clean_pats)

    def _matches(rel_p: str, fn: str, in_allowed_dot: bool) -> bool:
        active = clean_pats if (not fn.startswith(".") or in_allowed_dot) else dot_leaf_pats
        return bool(active) and any(match_path_pattern(rel_p, pat) > 0 for pat in active)

    def _under_nested(rel_p: str) -> bool:
        return bool(nested_prefixes) and (rel_p.startswith(nested_prefixes) or f"{rel_p}/".startswith(nested_prefixes))

    found: dict[str, Path] = {}
    if not needs_recursive:
        with contextlib.suppress(OSError), os.scandir(root_res) as it:
            for entry in sorted(it, key=lambda e: e.name):
                name = entry.name
                try:
                    if entry.is_dir(follow_symlinks=False):
                        continue
                    is_sym = entry.is_symlink()
                    if not is_sym and not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if _under_nested(name) or (ws_exclude and is_excluded_by_config(name, ws_exclude)):
                    continue
                if not _matches(name, name, False):
                    continue
                p_file = Path(entry.path)
                res_f = _safe_resolve_or_none(p_file)
                if res_f is None or not res_f.is_relative_to(root_res) or not _safe_is_file(res_f):
                    continue
                found[name] = p_file
        return sorted(found.items())

    for dirpath, dirnames, filenames in os.walk(str(root_res)):
        cur_p = Path(dirpath)
        next_dirs: list[str] = []
        for d in sorted(dirnames):
            child = cur_p / d
            if (
                d in STANDARD_EXCLUDED_DIRS
                or d == "eidos"
                or (d.startswith(".") and d not in allowed_dot_dirs)
                or _is_symlink_or_junction(child)
                or (res_child := _safe_resolve_or_none(child)) is None
                or not res_child.is_relative_to(root_res)
                or (eidos_res is not None and res_child == eidos_res)
                or res_child in nested_roots
                or _safe_is_file(child / ".git")
                or _safe_is_dir(child / ".git")
                or is_dotnet_bin_dir(child)
            ):
                continue
            rel_d = child.relative_to(root_res).as_posix()
            if _under_nested(rel_d) or (ws_exclude and _is_dir_excluded_by_patterns(rel_d, ws_exclude)):
                continue
            next_dirs.append(d)
        dirnames[:] = next_dirs

        cur_rel = cur_p.relative_to(root_res).as_posix()
        in_allowed_dot = (
            bool(allowed_dot_dirs) and cur_rel != "." and any(seg in allowed_dot_dirs for seg in cur_rel.split("/"))
        )
        for fn in sorted(filenames):
            rel_p = fn if cur_rel == "." else f"{cur_rel}/{fn}"
            if _under_nested(rel_p) or (ws_exclude and is_excluded_by_config(rel_p, ws_exclude)):
                continue
            if not _matches(rel_p, fn, in_allowed_dot):
                continue
            p_file = cur_p / fn
            res_f = _safe_resolve_or_none(p_file)
            if res_f is None or not res_f.is_relative_to(root_res) or not _safe_is_file(res_f):
                continue
            found[rel_p] = p_file
    return sorted(found.items())


def _find_git_root_local(start_dir: Path) -> Path | None:
    """Return enclosing Git worktree root (``.git`` dir or file), or ``None``."""
    base = _safe_resolve_or_none(start_dir) or _safe_resolve_or_none(start_dir.parent) or start_dir.parent
    if _safe_is_file(base):
        base = base.parent
    for parent in (base, *base.parents):
        if _safe_is_dir(parent / ".git") or _safe_is_file(parent / ".git"):
            return parent
    return None


def _run_git_cmd(
    args: list[str], cwd: Path, *, input_data: str | None = None, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        input=input_data,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _check_attr_from_tree_fallback(
    run_cwd: Path, source_ref: str, base_tail: list[str], input_data: str
) -> subprocess.CompletedProcess[str] | None:
    """Evaluate ``.gitattributes`` from ``source_ref`` via a temp index (Git < 2.40 fallback)."""
    tree_arg = source_ref if source_ref.endswith("^{tree}") else f"{source_ref}^{{tree}}"
    rev = _run_git_cmd(["git", "rev-parse", "--verify", "--quiet", "--end-of-options", tree_arg], run_cwd)
    if rev.returncode == 129:
        rev = _run_git_cmd(["git", "rev-parse", "--verify", "--quiet", tree_arg], run_cwd)
    tree_sha = rev.stdout.strip() if rev.returncode == 0 else ""
    if len(tree_sha) not in (40, 64) or not all(c in "0123456789abcdefABCDEF" for c in tree_sha):
        return None
    with tempfile.TemporaryDirectory(prefix="eidos_gitattr_") as idx_tmp:
        idx_env = {**os.environ, "GIT_INDEX_FILE": str(Path(idx_tmp) / "index")}
        if (
            _run_git_cmd(
                ["git", "-c", "core.sparseCheckout=false", "read-tree", "--", tree_sha], run_cwd, env=idx_env
            ).returncode
            != 0
        ):
            return None
        return _run_git_cmd(
            ["git", "-c", "core.quotePath=false", "check-attr", "--cached", *base_tail],
            run_cwd,
            input_data=input_data,
            env=idx_env,
        )


@dataclass(frozen=True)
class RepoFileFilter:
    """Unified workspace.exclude, .gitattributes generated/vendored, submodule, and monorepo prefix boundary."""

    repo_root: Path
    eidos_dir: Path | None = None
    git_repo_root: Path | None = None
    source_ref: str | None = None
    repo_config: EidosConfig = DEFAULT_CONFIG
    nested_prefixes: tuple[str, ...] | None = None
    git_cwd: Path | None = None
    repo_rel_prefix: str = ""
    is_external_snapshot: bool = False
    has_git_root: bool = False

    @classmethod
    def for_repo(
        cls,
        repo_root: Path,
        *,
        eidos_dir: Path | None = None,
        git_repo_root: Path | None = None,
        source_ref: str | None = None,
        repo_config: EidosConfig | None = None,
        nested_prefixes: tuple[str, ...] | None = None,
    ) -> RepoFileFilter:
        """Build a ``RepoFileFilter`` resolving config, enclosing Git root, and monorepo subproject prefix."""
        eff_repo = _safe_resolve_or_none(repo_root) or repo_root
        if repo_config is not None:
            cfg = repo_config
        elif eidos_dir is not None or _safe_is_file(eff_repo / "eidos" / "eidos.yaml"):
            cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=eff_repo)
        else:
            cfg = DEFAULT_CONFIG
        raw_anchor = git_repo_root if git_repo_root is not None else repo_root
        actual_git = _find_git_root_local(raw_anchor)
        git_cwd = actual_git if actual_git is not None else raw_anchor
        git_res, repo_res = _safe_resolve_or_none(git_cwd), _safe_resolve_or_none(repo_root)
        prefix, is_ext = "", False
        if git_res is not None:
            repo_parts = _safe_rel_parts(repo_res, git_res) if repo_res is not None else None
            if repo_parts is not None:
                prefix = "/".join(repo_parts)
            else:
                is_ext = True
                gr_res = _safe_resolve_or_none(git_repo_root) if git_repo_root is not None else None
                gr_parts = _safe_rel_parts(gr_res, git_res) if gr_res is not None else None
                if gr_parts:
                    prefix = "/".join(gr_parts)
                elif eidos_dir is not None and eidos_dir.is_absolute():
                    ed_res = _safe_resolve_or_none(eidos_dir)
                    ed_parts = _safe_rel_parts(ed_res, git_res) if ed_res is not None else None
                    if ed_parts and len(ed_parts) >= 2:
                        prefix = "/".join(ed_parts[:-1])
        clean_nested = (
            tuple(f"{p.strip('/')}/" for p in nested_prefixes if p.strip("/")) if nested_prefixes is not None else None
        )
        return cls(
            repo_root=eff_repo,
            eidos_dir=eidos_dir,
            git_repo_root=git_repo_root,
            source_ref=source_ref,
            repo_config=cfg,
            nested_prefixes=clean_nested,
            git_cwd=git_cwd,
            repo_rel_prefix=prefix,
            is_external_snapshot=is_ext,
            has_git_root=actual_git is not None,
        )

    def _normalize_input_path(self, raw_path: str | Path) -> str:
        """Normalize a repo-relative or ``repo_root``-contained absolute path to clean POSIX form."""
        raw_str = str(raw_path or "").strip()
        if not raw_str or "\x00" in raw_str:
            return ""
        raw_p = Path(raw_path)
        if raw_p.is_absolute():
            pairs = (
                (_safe_resolve_or_none(raw_p), _safe_resolve_or_none(self.repo_root)),
                (Path(os.path.normpath(str(raw_p))), Path(os.path.normpath(str(self.repo_root)))),
            )
            for cand_p, cand_r in pairs:
                if cand_p is not None and cand_r is not None and cand_p.is_relative_to(cand_r):
                    return "" if cand_p == cand_r else normalize_rel_path(cand_p.relative_to(cand_r).as_posix())
            if isinstance(raw_path, Path):
                return ""
        return normalize_rel_path(raw_str)

    @staticmethod
    def prefix_pathspec(pathspec: str, sub_prefix: str) -> str:
        """Prefix a subproject-relative Git pathspec with ``sub_prefix`` relative to the enclosing Git root."""
        clean_prefix = sub_prefix.strip("/")
        if not clean_prefix:
            return pathspec
        esc_prefix = re.sub(r"([*?\[\]])", r"[\1]", clean_prefix)
        if m := re.match(r"^:\(([^)]*)\)(.*)$", pathspec):
            body, rest = m.group(1), m.group(2)
            eff = clean_prefix if "literal" in {t.strip().lower() for t in body.split(",") if t.strip()} else esc_prefix
            return f":({body}){eff}/{rest}" if rest else f":({body}){eff}"
        if m := re.match(r"^:([!^/]+)(?::)?(.*)$", pathspec):
            sig, rest = m.group(1), m.group(2)
            tail = f"{esc_prefix}/{rest}" if rest else esc_prefix
            if clean_prefix.startswith(":"):
                kw = ",".join(k for cond, k in (("/" in sig, "top"), ("!" in sig or "^" in sig, "exclude")) if cond)
                return f":({kw}){tail}"
            return f":{sig}{tail}"
        if _has_glob_magic(pathspec):
            joined_glob = f"{esc_prefix}/{pathspec}"
            return f":(glob){joined_glob}" if clean_prefix.startswith(":") else joined_glob
        joined = f"{clean_prefix}/{pathspec}"
        return f":(literal){joined}" if (_has_glob_magic(clean_prefix) or clean_prefix.startswith(":")) else joined

    def prefix_git_pathspec(self, pathspec: str) -> str:
        """Prefix ``pathspec`` with this filter's resolved ``repo_rel_prefix``."""
        return self.prefix_pathspec(pathspec, self.repo_rel_prefix)

    def is_excluded(self, rel_path: str | Path) -> bool:
        """Return True if ``rel_path`` matches configured ``workspace.exclude`` patterns."""
        ws_excl = self.repo_config.workspace.exclude
        return bool(ws_excl) and is_excluded_by_config(rel_path, ws_excl, repo_root=self.repo_root)

    def is_dir_excluded(self, rel_dir: str | Path) -> bool:
        """Return True if ``rel_dir`` and all descendants are excluded by ``workspace.exclude``."""
        ws_excl = self.repo_config.workspace.exclude
        norm_dir = self._normalize_input_path(rel_dir)
        return bool(ws_excl and norm_dir) and _is_dir_excluded_by_patterns(norm_dir, ws_excl)

    def is_submodule_dir(self, dir_path: Path) -> bool:
        """Return True if ``dir_path`` is a nested Git repository or submodule (``.git`` file or dir)."""
        res_dir = _safe_resolve_or_none(dir_path) or dir_path
        return res_dir != self.repo_root and (_safe_is_file(dir_path / ".git") or _safe_is_dir(dir_path / ".git"))

    def is_under_submodule(self, rel_path: str | Path) -> bool:
        """Return True if any proper ancestor directory of ``rel_path`` under ``repo_root`` is a Git submodule."""
        parts = [seg for seg in self._normalize_input_path(rel_path).split("/") if seg and seg != "."]
        cur = self.repo_root
        for seg in parts[:-1]:
            cur = cur / seg
            if self.is_submodule_dir(cur):
                return True
        return False

    def is_under_nested_subproject(self, rel_path: str | Path) -> bool:
        """Return True if ``rel_path`` falls inside a nested Eidos subproject under ``repo_root``."""
        norm = self._normalize_input_path(rel_path)
        if not norm:
            return False
        if self.nested_prefixes is not None:
            return bool(self.nested_prefixes) and (
                norm.startswith(self.nested_prefixes) or f"{norm}/".startswith(self.nested_prefixes)
            )
        ed_p = Path(self.eidos_dir) if self.eidos_dir is not None else None
        ed_res = _safe_resolve_or_none(ed_p if ed_p.is_absolute() else (self.repo_root / ed_p)) if ed_p else None
        return _is_under_nested_subproject_on_disk(
            norm, self.repo_root, self.repo_config.workspace.subprojects_exclude, active_eidos_res=ed_res
        )

    def generated_or_vendored(self, rel_paths: Iterable[str | Path] | str | Path) -> set[str]:
        """Return normalized subset of ``rel_paths`` marked ``linguist-generated`` or ``linguist-vendored``."""
        paths_list = [rel_paths] if isinstance(rel_paths, (str, Path)) else list(rel_paths)
        if not paths_list or not self.has_git_root or self.git_cwd is None:
            return set()
        ref = self.source_ref
        if ref is not None and (
            not ref or ref.startswith("-") or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ref)
        ):
            return set()
        sub_prefix = self.repo_rel_prefix.strip("/")
        git_to_caller: dict[str, list[str]] = {}
        for raw_p in paths_list:
            if norm_p := self._normalize_input_path(raw_p):
                git_to_caller.setdefault(f"{sub_prefix}/{norm_p}" if sub_prefix else norm_p, []).append(norm_p)
        if not git_to_caller:
            return set()
        input_data = "\0".join(git_to_caller)
        base_tail = ["--stdin", "-z", "linguist-generated", "linguist-vendored"]
        cmd = [
            "git",
            "-c",
            "core.quotePath=false",
            "check-attr",
            *([f"--source={ref}"] if ref is not None else []),
            *base_tail,
        ]
        skipped: set[str] = set()
        with contextlib.suppress(OSError):
            res = _run_git_cmd(cmd, self.git_cwd, input_data=input_data)
            if ref is not None and res.returncode != 0:
                err_low = (res.stderr or "").lower()
                if res.returncode == 129 or "unknown option" in err_low or "usage:" in err_low:
                    if (fb := _check_attr_from_tree_fallback(self.git_cwd, ref, base_tail, input_data)) is None:
                        return skipped
                    res = fb
            if res.returncode == 0 and res.stdout:
                tokens = res.stdout.split("\0")
                for idx in range(0, len(tokens) - 2, 3):
                    if tokens[idx + 2].lower() in ("true", "set"):
                        skipped.update(git_to_caller.get(tokens[idx], ()))
        return skipped

    def excluded_paths(
        self,
        rel_paths: Iterable[str | Path] | str | Path,
        *,
        include_generated: bool = True,
        include_submodules: bool = False,
        include_nested: bool = False,
    ) -> set[str]:
        """Return normalized paths excluded by config, nested/submodule checks, or ``.gitattributes``."""
        raw_items = [rel_paths] if isinstance(rel_paths, (str, Path)) else list(rel_paths)
        norm_items = [n for p in raw_items if (n := self._normalize_input_path(p))]
        if not norm_items:
            return set()
        excluded: set[str] = set()
        remaining: list[str] = []
        for p in dict.fromkeys(norm_items):
            if (
                self.is_excluded(p)
                or (include_nested and self.is_under_nested_subproject(p))
                or (include_submodules and self.is_under_submodule(p))
            ):
                excluded.add(p)
            else:
                remaining.append(p)
        if include_generated and remaining:
            excluded.update(self.generated_or_vendored(remaining))
        return excluded
