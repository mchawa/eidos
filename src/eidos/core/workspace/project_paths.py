"""Polyglot test classification, path normalization, test-binding parsing, and glob ownership matching (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import errno
import fnmatch
import os
import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.config import (
    DEFAULT_CONFIG,
    EidosConfig,
    expand_brace_globs,
    has_brace_glob,
    load_repo_config_with_errors,
    parse_first_brace_group,
)

STANDARD_EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "vendor",
    "third_party",
    "dist",
    "build",
    "out",
    "obj",
    "target",
    "coverage",
    "htmlcov",
    "__pycache__",
    ".eidos",
    ".cache",
    ".spec",
    "site",
    ".gradle",
    ".idea",
    ".vscode",
    ".vs",
    ".ruff_cache",
    ".pytest_cache",
    ".mypy_cache",
    ".tox",
    ".nox",
    ".eggs",
    ".next",
    ".nyc_output",
    ".sass-cache",
}

_SPEC_SUBDIRS = frozenset(
    {
        "architecture",
        "domains",
        "product",
        "policies",
        "personas",
        "deltas",
        "explorations",
        "design",
        "memory",
    }
)
_REPO_MARKERS = (".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod")

_NESTED_TEST_DIR_NAMES = {"test", "tests", "__tests__"}
_ROOT_TEST_DIR_NAMES = {"test", "tests", "__tests__", "testing", "spec", "specs"}
_TEST_DIR_EXACT_NAMES = frozenset(
    {
        "unittests",
        "unittest",
        "integrationtests",
        "integrationtest",
        "functionaltests",
        "functionaltest",
        "e2etests",
        "testproject",
        "testprojects",
    }
)
_TEST_DIR_SUFFIXES = (
    ".tests",
    ".test",
    ".unittests",
    ".unittest",
    ".integrationtests",
    ".integrationtest",
    ".functionaltests",
    ".functionaltest",
    ".e2etests",
    ".specs",
    ".spec",
    "_tests",
    "_test",
    "-tests",
    "-test",
)

_POLYGLOT_TEST_CODE_EXTS = frozenset(
    {
        ".py",
        ".ts",
        ".mts",
        ".cts",
        ".js",
        ".mjs",
        ".cjs",
        ".tsx",
        ".jsx",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".kts",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".vue",
        ".svelte",
    }
)

_PLACEHOLDER_PATHS = frozenset({"N/A", "TBD", "NONE"})
_parse_first_brace_group = parse_first_brace_group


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


def _glob_with_py312_recursive_star(base_dir: Path, pat: str) -> list[Path]:
    """Expand ``pat`` under ``base_dir``, appending ``/*`` on trailing ``/**`` for Python < 3.13."""
    pats = [pat]
    if sys.version_info < (3, 13):
        if pat == "**":
            pats.append("**/*")
        elif pat.endswith("/**"):
            pats.append(f"{pat}/*")
    seen: dict[Path, None] = {}
    for gp in pats:
        with contextlib.suppress(OSError, RuntimeError, ValueError, NotImplementedError):
            for cand in base_dir.glob(gp):
                seen[cand] = None
    return sorted(seen)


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
    """Return True if a directory and its descendants are excluded by glob/prefix patterns."""
    pat_list = tuple(patterns)
    if not pat_list:
        return False
    norm = normalize_rel_path(rel_dir)
    if not norm:
        return False
    probe_alpha = f"{norm}/a"
    probe_digits = f"{norm}/1/2"
    return any(
        _match_exclude_pattern(norm, pat)
        and _match_exclude_pattern(probe_alpha, pat)
        and _match_exclude_pattern(probe_digits, pat)
        for pat in pat_list
    )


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
        try:
            norm = raw_p.resolve().relative_to(repo_root.resolve()).as_posix()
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
) -> bool:
    """Determine whether a file path corresponds to an automated test file across polyglot languages."""
    p = Path(path)
    name = p.name

    effective_root = (
        repo_root.resolve()
        if repo_root is not None
        else (eidos_dir.resolve().parent if eidos_dir is not None else None)
    )
    if effective_root is not None:
        candidate_p = (effective_root / p) if not p.is_absolute() else p
        target_p = _safe_resolve_or_none(candidate_p)
        if target_p is None:
            return False
        try:
            rel_path = target_p.relative_to(effective_root)
        except ValueError:
            if not p.is_absolute():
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

    if any(
        name.endswith(ext)
        for ext in (
            ".test.ts",
            ".spec.ts",
            ".test.js",
            ".spec.js",
            ".test.tsx",
            ".spec.tsx",
            ".test.jsx",
            ".spec.jsx",
        )
    ):
        return True

    if name.endswith("_test.go"):
        return True

    if name.endswith("_test.rs") or (in_test_dir and p.suffix == ".rs"):
        return True

    if any(
        name.endswith(ext)
        for ext in (
            "Test.java",
            "Tests.java",
            "Test.kt",
            "Tests.kt",
            "Spec.kt",
        )
    ):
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
    """Scan ``architecture/containers/*.adoc`` for declared ``source_path`` prefixes."""
    cnt_dir = eidos_dir / "architecture" / "containers"
    if not cnt_dir.is_dir():
        return []
    pkg_paths: list[str] = []
    for adoc in sorted(cnt_dir.glob("*.adoc")):
        try:
            content = adoc.read_text(encoding="utf-8", errors="replace")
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


def _has_eidos_markers_local(cand: Path) -> bool:
    """Return True if ``cand`` looks like an initialized Eidos specification directory."""
    if not _safe_is_dir(cand):
        return False
    if _safe_is_file(cand / "system.adoc") or any(_safe_is_dir(cand / sub) for sub in _SPEC_SUBDIRS):
        return True
    with contextlib.suppress(OSError):
        return any(
            _safe_is_file(p) and not p.name.startswith("_") and p.name.lower() != "readme.adoc"
            for p in cand.glob("*.adoc")
        )
    return False


def _is_under_nested_subproject_on_disk(
    rel_path: str,
    root_res: Path,
    sub_excl: tuple[str, ...],
    *,
    active_eidos_res: Path | None = None,
) -> bool:
    """Return True if any proper ancestor dir of ``rel_path`` under ``root_res`` is a nested Eidos subproject."""
    parts = [seg for seg in rel_path.split("/") if seg and seg != "."]
    if len(parts) < 2:
        return False
    cur = root_res
    rel_parts_so_far: list[str] = []
    for seg in parts[:-1]:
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
            and seg in ("plugin_reference", "schemas", "templates")
        ):
            return False
        if sub_excl:
            if _is_dir_excluded_by_patterns(rel_cur, sub_excl):
                return False
            if is_excluded_by_config(rel_cur, sub_excl) or is_excluded_by_config(f"{rel_cur}/eidos", sub_excl):
                continue
        eidos_cand = cur / "eidos"
        if active_eidos_res is not None:
            cand_res = _safe_resolve_or_none(eidos_cand)
            if cand_res is not None and cand_res == active_eidos_res:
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

    if repo_config is not None:
        cfg = repo_config
    elif eidos_dir is not None or (root_res / "eidos" / "eidos.yaml").exists():
        cfg, _ = load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=root_res)
    else:
        cfg = DEFAULT_CONFIG

    active_eidos_res: Path | None = None
    if eidos_dir is not None:
        ed_p = Path(eidos_dir)
        active_eidos_res = _safe_resolve_or_none(ed_p if ed_p.is_absolute() else (root_res / ed_p))

    for check_rel in dict.fromkeys((clean_input, norm_rel)):
        if cfg.workspace.exclude and is_excluded_by_config(check_rel, cfg.workspace.exclude):
            return False, None
        if cfg.workspace.tests.exclude and is_excluded_by_config(check_rel, cfg.workspace.tests.exclude):
            return False, None
        if nested_prefixes is not None:
            if nested_prefixes and any(
                check_rel == (np := pref.rstrip("/")) or check_rel.startswith(f"{np}/")
                for pref in nested_prefixes
                if pref.rstrip("/")
            ):
                return False, None
        elif _is_under_nested_subproject_on_disk(
            check_rel,
            root_res,
            cfg.workspace.subprojects_exclude,
            active_eidos_res=active_eidos_res,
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


def normalize_rel_path(
    raw: str,
    *,
    strip_leading_slash: bool = True,
    strip_trailing_slash: bool = True,
) -> str:
    """Normalize a relative POSIX path or pattern without stripping leading dots from dotfiles."""
    s = raw.strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    if strip_leading_slash:
        s = s.lstrip("/")
    if strip_trailing_slash:
        s = s.rstrip("/")
    return s


def _normalize_rel_path(raw: str) -> str:
    """Normalize a relative path or pattern preserving trailing directory slashes for glob matching."""
    return normalize_rel_path(raw, strip_leading_slash=True, strip_trailing_slash=False)


def _is_glob_segment_or_pattern(pat: str) -> bool:
    return any(ch in pat for ch in ("*", "?", "[")) or has_brace_glob(pat)


def _escape_regex_char_class_body(cls_body: str) -> str:
    """Escape nested '[' and set-operator pairs inside '[...]' to prevent Python 3.14 FutureWarnings."""
    escaped = re.sub(r"(?<!\\)\[", r"\\[", cls_body)
    for pair in ("&&", "~~", "||", "--"):
        escaped = escaped.replace(pair, "\\" + pair)
    return escaped


def _glob_fragment_to_regex(glob_pat: str, *, literal_brackets: bool = False) -> str:
    """Convert a POSIX path glob fragment (supporting **, *, ?, [...], and {a,b}) into an unanchored regex."""
    i = 0
    n = len(glob_pat)
    out: list[str] = []
    while i < n:
        if glob_pat[i : i + 4] == "/**/":
            out.append("(?:/|/.+/)")
            i += 4
        elif glob_pat[i : i + 3] == "**/" and (i == 0 or glob_pat[i - 1] == "/"):
            out.append("(?:.+/)?")
            i += 3
        elif glob_pat[i : i + 3] == "/**" and i + 3 == n:
            out.append("(?:/.*)?")
            i += 3
        elif glob_pat[i : i + 2] == "**":
            out.append(".*")
            i += 2
        elif glob_pat[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob_pat[i] == "?":
            out.append("[^/]")
            i += 1
        elif glob_pat[i] == "{":
            brace = _parse_first_brace_group(glob_pat, i)
            if brace is not None and brace[0] == i:
                _, close_idx, options = brace
                alt_regexes = [_glob_fragment_to_regex(opt, literal_brackets=literal_brackets) for opt in options]
                out.append(f"(?:{'|'.join(alt_regexes)})")
                i = close_idx + 1
            else:
                out.append(re.escape("{"))
                i += 1
        elif glob_pat[i] == "[" and not literal_brackets:
            j = i + 1
            if j < n and glob_pat[j] in ("!", "^"):
                j += 1
            if j < n and glob_pat[j] == "]":
                j += 1
            while j < n and glob_pat[j] != "]":
                j += 1
            if j < n:
                cls_body = glob_pat[i + 1 : j]
                if cls_body.startswith(("!", "^")):
                    rest = cls_body[1:]
                    if "/" in rest:
                        cls_body = "^" + _escape_regex_char_class_body(rest)
                    elif rest == "-":
                        cls_body = r"^/\-"
                    elif rest.startswith(("]", "-")):
                        first_ch = rest[0]
                        rem = _escape_regex_char_class_body(rest[1:])
                        cls_body = (
                            ("^" + first_ch + rem[:-1] + r"/\-")
                            if rem.endswith("-") and not rem.endswith(r"\-")
                            else ("^" + first_ch + rem + "/")
                        )
                    else:
                        cls_body = "^/" + _escape_regex_char_class_body(rest)
                else:
                    cls_body = _escape_regex_char_class_body(cls_body)
                out.append(f"[{cls_body}]")
                i = j + 1
            else:
                out.append(re.escape("["))
                i += 1
        else:
            out.append(re.escape(glob_pat[i]))
            i += 1
    return "".join(out)


def _glob_to_anchored_regex(glob_pat: str, *, literal_brackets: bool = False) -> str:
    """Convert a POSIX path glob pattern into a full-path anchored regex where '*' does not cross '/'."""
    return f"^{_glob_fragment_to_regex(glob_pat, literal_brackets=literal_brackets)}$"


_MATCH_BRACE_EXPANSION_LIMIT = 256


def match_path_pattern(rel_file: str, pattern: str) -> int:
    """Return specificity score (>0) if rel_file matches pattern, or 0 if no match.

    Higher scores indicate more specific ownership matches:
    - Exact file path match: 2000 + len(pattern)
    - Directory prefix or glob with leading directory prefix: 500 + len(leading_dir_prefix) + len(tail_literals)
    - Wildcard-only or root-level glob match (e.g. '**/*.css', '*.py'): 100 + len(tail_literals)
    """
    norm_file = _normalize_rel_path(rel_file)
    norm_pat = _normalize_rel_path(pattern)
    if not norm_file or not norm_pat:
        return 0

    # 0. Expand brace globs ('{a,b}') into individual branches so directory prefixes
    #    (e.g. 'src/{auth,billing}') match descendants and specificity scores are never
    #    inflated by non-matching sibling alternatives.
    if has_brace_glob(norm_pat):
        expanded = expand_brace_globs(norm_pat, max_expansions=_MATCH_BRACE_EXPANSION_LIMIT + 1)
        if expanded and len(expanded) <= _MATCH_BRACE_EXPANSION_LIMIT:
            best = 0
            for branch in expanded:
                if branch == norm_pat or has_brace_glob(branch):
                    continue
                score = match_path_pattern(norm_file, branch)
                if score > best:
                    best = score
            return best

    # 1. Exact literal path or directory prefix (including Next.js/SvelteKit [id] route segments)
    if not any(ch in norm_pat for ch in "*?") and not has_brace_glob(norm_pat):
        if norm_file == norm_pat:
            return 2000 + len(norm_pat)
        prefix = norm_pat.rstrip("/")
        if prefix and (norm_file == prefix or norm_file.startswith(prefix + "/")):
            return 500 + len(prefix)
        if "[" not in norm_pat:
            return 0

    # 2. Literal 'dir/**' recursive directory prefix before character-class globbing
    if norm_pat.endswith("/**") and not any(ch in norm_pat[:-3] for ch in "*?") and not has_brace_glob(norm_pat[:-3]):
        base_dir = norm_pat[:-3].rstrip("/")
        if base_dir and (norm_file == base_dir or norm_file.startswith(base_dir + "/")):
            return (500 if "/" in norm_pat else 100) + len(base_dir)
        if "[" not in base_dir:
            return 0

    # 3. Glob pattern matching: compute literal directory prefix before the first wildcard segment
    parts = [p for p in norm_pat.split("/") if p]

    def _score_glob_segments(literal_brackets: bool) -> int:
        leading_parts: list[str] = []
        for idx, seg in enumerate(parts):
            is_glob = (
                (any(ch in seg for ch in ("*", "?")) or has_brace_glob(seg))
                if literal_brackets
                else _is_glob_segment_or_pattern(seg)
            )
            if is_glob:
                break
            if idx < len(parts) - 1:
                leading_parts.append(seg)
        leading_dir_prefix = "/".join(leading_parts)
        has_leading_dir = bool(leading_dir_prefix) and "/" in norm_pat
        tail_segments = parts[len(leading_parts) :]
        if literal_brackets:
            meta_chars = "*?{},/" if has_brace_glob(norm_pat) else "*?/"
        else:
            meta_chars = "*?[]{},/" if has_brace_glob(norm_pat) else "*?[]/"
        tail_literals = "".join(ch for seg in tail_segments for ch in seg if ch not in meta_chars)
        if has_leading_dir:
            return 500 + len(leading_dir_prefix) + len(tail_literals)
        return 100 + len(tail_literals)

    regex_str = _glob_to_anchored_regex(norm_pat)
    try:
        matched = bool(re.match(regex_str, norm_file))
    except re.error:
        matched = fnmatch.fnmatchcase(norm_file, norm_pat)

    if matched:
        return _score_glob_segments(literal_brackets=False)

    if has_brace_glob(norm_pat) and not any(ch in norm_pat for ch in "*?"):
        dir_prefix_pat = f"{norm_pat.rstrip('/')}/**"
        if dir_prefix_pat != "/**":
            dir_regex_str = _glob_to_anchored_regex(dir_prefix_pat)
            try:
                dir_matched = bool(re.match(dir_regex_str, norm_file))
            except re.error:
                dir_matched = False
            if dir_matched:
                return _score_glob_segments(literal_brackets=False)

    if "[" in norm_pat and "[" in norm_file:
        lit_regex_str = _glob_to_anchored_regex(norm_pat, literal_brackets=True)
        try:
            lit_matched = bool(re.match(lit_regex_str, norm_file))
        except re.error:
            lit_matched = False
        if lit_matched:
            return _score_glob_segments(literal_brackets=True)
        if has_brace_glob(norm_pat) and not any(ch in norm_pat for ch in "*?"):
            dir_prefix_pat = f"{norm_pat.rstrip('/')}/**"
            if dir_prefix_pat != "/**":
                lit_dir_regex = _glob_to_anchored_regex(dir_prefix_pat, literal_brackets=True)
                try:
                    lit_dir_matched = bool(re.match(lit_dir_regex, norm_file))
                except re.error:
                    lit_dir_matched = False
                if lit_dir_matched:
                    return _score_glob_segments(literal_brackets=True)

    return 0


def matches_owned_paths(rel_file: str, patterns: list[str]) -> tuple[bool, int]:
    """Check if rel_file matches any pattern in patterns; returns (matched, best_specificity_score)."""
    best = 0
    for pat in patterns:
        score = match_path_pattern(rel_file, pat)
        if score > best:
            best = score
    return (best > 0), best
