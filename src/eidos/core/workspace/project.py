"""Zero-configuration project discovery, Git-native file enumeration, and path ownership matching."""

from __future__ import annotations

import contextlib
import fnmatch
import os
import subprocess
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import _NON_ROOT_SPEC_SUBDIRS, parse_spec_file
from eidos.core.workspace.config import DEFAULT_CONFIG, EidosConfig, load_repo_config_with_errors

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


_AGENT_BUNDLE_SUBDIRS = frozenset(
    {
        "plugins",
        "skills",
        "rules",
        "workflows",
        "agents",
        "hooks",
        "commands",
    }
)
_GIT_TRACKED_EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".eidos",
        ".cache",
        ".ruff_cache",
        ".pytest_cache",
        ".mypy_cache",
        ".tox",
        ".nox",
    }
)
_SUBPROJECT_ROOTS_CACHE: dict[Path, tuple[tuple[tuple[tuple[str, int], ...], tuple[str, ...]], list[Path]]] = {}
_SUBPROJECT_ROOTS_LOCK = threading.Lock()


def is_safe_git_ref(ref: str) -> bool:
    """Return True when ``ref`` is non-empty and free of leading '-', whitespace, and control chars."""
    return (
        isinstance(ref, str)
        and bool(ref)
        and not ref.startswith("-")
        and not any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in ref)
    )


def clear_subproject_roots_cache() -> None:
    """Clear the in-memory discover_nested_subproject_roots cache."""
    with _SUBPROJECT_ROOTS_LOCK:
        _SUBPROJECT_ROOTS_CACHE.clear()


def _infer_enclosing_repo_root_for_plugin_check(resolved_path: Path) -> Path | None:
    """Find an enclosing Git or project root so ancestor '.agents' folders above repo_root are ignored."""
    git_root = find_git_root(resolved_path)
    if git_root is not None:
        return git_root

    candidates = [resolved_path, *resolved_path.parents] if resolved_path.is_dir() else list(resolved_path.parents)
    for anc in reversed(candidates):
        if any((anc / marker).exists() for marker in _REPO_MARKERS) or (anc / "src").is_dir():
            return anc
        eidos_dir = anc / "eidos"
        if anc.name != ".agents" and _has_eidos_markers(eidos_dir):
            return anc
    return None


def _is_inside_plugin_or_assets(path: Path, repo_root: Path | None = None) -> bool:
    """Return True if path is inside a repository-relative .agents, plugins, or assets bundle directory."""
    resolved_path = path.resolve()
    effective_root = (
        repo_root.resolve() if repo_root is not None else _infer_enclosing_repo_root_for_plugin_check(resolved_path)
    )
    if effective_root is not None:
        try:
            parts = resolved_path.relative_to(effective_root).parts
        except ValueError:
            return False
        for idx, part in enumerate(parts):
            if part == ".agents":
                return True
            if part == "plugins" and idx > 0 and parts[idx - 1] in (".agents", ".claude", ".cursor"):
                return True
            if (
                part == "assets"
                and idx + 1 < len(parts)
                and parts[idx + 1] in ("plugin_reference", "schemas", "templates")
            ):
                return True
        return False

    parts = resolved_path.parts
    for idx, part in enumerate(parts):
        if part == ".agents" and idx + 1 < len(parts) and parts[idx + 1] in _AGENT_BUNDLE_SUBDIRS:
            return True
        if part == "plugins" and idx > 0 and parts[idx - 1] in (".agents", ".claude", ".cursor"):
            return True
        if part == "assets" and idx + 1 < len(parts) and parts[idx + 1] in ("plugin_reference", "schemas", "templates"):
            return True
    return False


def _has_eidos_markers(cand: Path) -> bool:
    """Return True if cand is an initialized Eidos specification directory (ignoring cache-only directories)."""
    if not cand.is_dir():
        return False
    if (cand / "system.adoc").is_file() or any((cand / sub).is_dir() for sub in _SPEC_SUBDIRS):
        return True
    return any(
        p.is_file() and not p.name.startswith("_") and p.name.lower() != "readme.adoc" for p in cand.glob("*.adoc")
    )


def find_git_root(start_dir: Path | None = None) -> Path | None:
    """Find the enclosing Git worktree root (.git) across ancestor directories, or None if not in a Git repo."""
    cwd = (start_dir or Path.cwd()).resolve()
    if cwd.is_file():
        cwd = cwd.parent

    for parent in (cwd, *cwd.parents):
        if (parent / ".git").exists():
            return parent

    return None


def _subproject_cache_signature(root: Path, skip_dirs: set[str]) -> tuple[tuple[str, int], ...]:
    """Build a lightweight directory and .gitignore mtime signature across candidate nested subproject levels."""
    sig: list[tuple[str, int]] = []

    def _scan_dir(dir_path: Path, rel_prefix: str, depth: int) -> None:
        try:
            with os.scandir(dir_path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            return
        for entry in entries:
            if entry.name == ".gitignore":
                with contextlib.suppress(OSError):
                    key = f"{rel_prefix}/.gitignore" if rel_prefix else ".gitignore"
                    sig.append((key, entry.stat(follow_symlinks=False).st_mtime_ns))
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not is_dir:
                continue
            if entry.name == "eidos" and rel_prefix:
                with contextlib.suppress(OSError):
                    sig.append((f"{rel_prefix}/eidos", entry.stat(follow_symlinks=False).st_mtime_ns))
                continue
            if entry.name in skip_dirs or entry.name.startswith("."):
                continue
            child_rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            with contextlib.suppress(OSError):
                sig.append((child_rel, entry.stat(follow_symlinks=False).st_mtime_ns))
            if depth < 3:
                _scan_dir(Path(entry.path), child_rel, depth + 1)

    with contextlib.suppress(OSError):
        sig.append((".", root.stat().st_mtime_ns))
        _scan_dir(root, "", 1)
    return tuple(sig)


def _list_gitignored_dirs(root: Path) -> set[Path]:
    """Return resolved gitignored directories under root so os.walk prunes them without descending."""
    if find_git_root(root) is None:
        return set()
    try:
        res = subprocess.run(
            ["git", "ls-files", "--others", "-i", "--exclude-standard", "--directory", "-z"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            return {(root / item.rstrip("/")).resolve() for item in res.stdout.split("\0") if item.strip()}
    except OSError:
        pass
    return set()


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


def discover_nested_subproject_roots(
    repo_root: Path,
    *,
    repo_config: EidosConfig | None = None,
) -> list[Path]:
    """Return resolved child directories under repo_root that contain their own independent eidos/ specification root."""
    root = repo_root.resolve()
    if not root.is_dir():
        return []
    cfg = repo_config if repo_config is not None else load_repo_config_with_errors(repo_root=root)[0]
    sub_excl = cfg.workspace.subprojects_exclude
    skip_dirs = STANDARD_EXCLUDED_DIRS | {"eidos", "assets", "docs", "tests", "test", "__tests__"}
    sig = (_subproject_cache_signature(root, skip_dirs), sub_excl)
    with _SUBPROJECT_ROOTS_LOCK:
        cached = _SUBPROJECT_ROOTS_CACHE.get(root)
    if cached is not None and cached[0] == sig and all(_has_eidos_markers(p / "eidos") for p in cached[1]):
        return list(cached[1])

    ignored_dirs = _list_gitignored_dirs(root)
    nested: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(root):
        cur = Path(dirpath)
        if cur != root:
            rel_cur = cur.relative_to(root).as_posix()
            if sub_excl and (
                is_excluded_by_config(rel_cur, sub_excl) or is_excluded_by_config(f"{rel_cur}/eidos", sub_excl)
            ):
                if _is_dir_excluded_by_patterns(rel_cur, sub_excl):
                    dirnames[:] = []
                continue
            eidos_cand = cur / "eidos"
            if _has_eidos_markers(eidos_cand) and not _is_inside_plugin_or_assets(eidos_cand, repo_root=root):
                nested.append(cur.resolve())
                dirnames[:] = []
                continue
        next_dirs: list[str] = []
        for d in dirnames:
            if d in skip_dirs or d.startswith(".") or (cur / d).resolve() in ignored_dirs:
                continue
            if sub_excl:
                rel_child = (cur / d).relative_to(root).as_posix()
                if _is_dir_excluded_by_patterns(rel_child, sub_excl):
                    continue
            next_dirs.append(d)
        dirnames[:] = next_dirs
    result = sorted(nested)
    with _SUBPROJECT_ROOTS_LOCK:
        _SUBPROJECT_ROOTS_CACHE[root] = (sig, result)
    return list(result)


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
        if (cand / "system.adoc").is_file():
            cand_lower = cand.name.lower()
            ancestor_lowers = [p.lower() for p in cand.parts[:-1]]
            if cand_lower not in _NON_ROOT_SPEC_SUBDIRS and (
                cand_lower == "eidos"
                or (
                    "eidos" not in ancestor_lowers
                    and (not cand.parent or cand.parent.name.lower() not in _NON_ROOT_SPEC_SUBDIRS)
                )
            ):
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


def is_generated_or_vendored(
    repo_root: Path,
    rel_paths: Iterable[str] | str | Path,
    *,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> set[str]:
    """Return subset of rel_paths marked linguist-generated or linguist-vendored in .gitattributes."""
    paths_list = [str(rel_paths)] if isinstance(rel_paths, (str, Path)) else [str(p) for p in rel_paths]
    if not paths_list:
        return set()

    anchor_root = Path(git_repo_root).resolve() if git_repo_root is not None else Path(repo_root).resolve()
    git_root = find_git_root(anchor_root)
    if git_root is None:
        return set()

    if source_ref is not None and not is_safe_git_ref(source_ref):
        return set()

    use_git_root_cwd = source_ref is not None or git_repo_root is not None
    sub_prefix = ""
    if use_git_root_cwd and anchor_root != git_root and anchor_root.is_relative_to(git_root):
        sub_prefix = str(anchor_root.relative_to(git_root)).replace("\\", "/").strip("/")

    git_to_caller: dict[str, list[str]] = {}
    for raw_p in paths_list:
        if "\x00" in raw_p:
            continue
        norm_p = raw_p.replace("\\", "/")
        if not norm_p:
            continue
        if use_git_root_cwd:
            clean_rel = norm_p.lstrip("/")
            git_rel = f"{sub_prefix}/{clean_rel}" if sub_prefix else clean_rel
        else:
            git_rel = norm_p
        git_to_caller.setdefault(git_rel, []).append(norm_p)

    if not git_to_caller:
        return set()

    skipped: set[str] = set()
    try:
        input_data = "\0".join(git_to_caller.keys())
        base_tail = ["--stdin", "-z", "linguist-generated", "linguist-vendored"]
        cmd = ["git", "-c", "core.quotePath=false", "check-attr"]
        if source_ref is not None:
            cmd.append(f"--source={source_ref}")
        cmd.extend(base_tail)
        run_cwd = git_root if use_git_root_cwd else anchor_root
        res = subprocess.run(
            cmd,
            cwd=run_cwd,
            input=input_data,
            capture_output=True,
            text=True,
            check=False,
        )
        if source_ref is not None and res.returncode != 0:
            err_lower = (res.stderr or "").lower()
            if "unknown option" in err_lower or "usage:" in err_lower:
                res = subprocess.run(
                    ["git", "-c", "core.quotePath=false", "check-attr", *base_tail],
                    cwd=run_cwd,
                    input=input_data,
                    capture_output=True,
                    text=True,
                    check=False,
                )
        if res.returncode == 0 and res.stdout:
            tokens = res.stdout.split("\0")
            # Output format with -z: <path>\0<attr>\0<value>\0
            idx = 0
            while idx + 2 < len(tokens):
                path_str = tokens[idx]
                val_str = tokens[idx + 2].lower()
                if val_str in ("true", "set"):
                    for caller_p in git_to_caller.get(path_str, ()):
                        skipped.add(caller_p)
                idx += 3
    except OSError:
        pass

    return skipped


def _has_excluded_dir_part(rel_path: str, excluded: set[str] | frozenset[str] = STANDARD_EXCLUDED_DIRS) -> bool:
    """Return True if any directory component of rel_path is in excluded."""
    parts = rel_path.replace("\\", "/").split("/")
    return any(part in excluded for part in parts[:-1])


def get_tracked_files(
    repo_root: Path,
    include_untracked: bool = True,
    *,
    eidos_dir: Path | None = None,
    repo_config: EidosConfig | None = None,
) -> list[str]:
    """List repository files respecting .gitignore, .gitattributes generated/vendored attributes, workspace.exclude, and nested sub-project boundaries."""
    root = repo_root.resolve()
    if not root.exists():
        return []
    cfg = (
        repo_config if repo_config is not None else load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    nested_roots = discover_nested_subproject_roots(root, repo_config=cfg)
    nested_prefixes: tuple[str, ...] = tuple(
        f"{nr.relative_to(root).as_posix().strip('/')}/" for nr in nested_roots if nr.is_relative_to(root)
    )

    if find_git_root(root) is not None:
        files: set[str] = set()
        try:
            tracked = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
            )
            if tracked.returncode == 0:
                for item in tracked.stdout.split("\0"):
                    if not item or _has_excluded_dir_part(item, _GIT_TRACKED_EXCLUDED_DIRS):
                        continue
                    norm_item = item.replace("\\", "/")
                    if nested_prefixes and norm_item.startswith(nested_prefixes):
                        continue
                    if ws_exclude and is_excluded_by_config(norm_item, ws_exclude):
                        continue
                    if (root / item).is_file():
                        files.add(norm_item)

                if include_untracked:
                    untracked = subprocess.run(
                        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if untracked.returncode == 0:
                        for item in untracked.stdout.split("\0"):
                            if not item or _has_excluded_dir_part(item, STANDARD_EXCLUDED_DIRS):
                                continue
                            norm_item = item.replace("\\", "/")
                            if nested_prefixes and norm_item.startswith(nested_prefixes):
                                continue
                            if ws_exclude and is_excluded_by_config(norm_item, ws_exclude):
                                continue
                            if (root / item).is_file():
                                files.add(norm_item)

                if not files:
                    return []
                file_list = sorted(files)
                ignored_attrs = is_generated_or_vendored(root, file_list)
                return [f for f in file_list if f not in ignored_attrs]
        except OSError:
            pass

    # Fallback filesystem walk for non-git directories (e.g., temporary test fixtures)
    collected: list[str] = []
    nested_set = set(nested_roots)
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        next_dirs: list[str] = []
        for d in dirnames:
            child = cur / d
            if (
                d in STANDARD_EXCLUDED_DIRS
                or d.startswith(".")
                or child.resolve() in nested_set
                or is_dotnet_bin_dir(child)
            ):
                continue
            if ws_exclude:
                try:
                    rel_child = child.relative_to(root).as_posix()
                except ValueError:
                    rel_child = d
                if _is_dir_excluded_by_patterns(rel_child, ws_exclude):
                    continue
            next_dirs.append(d)
        dirnames[:] = next_dirs
        for fn in filenames:
            full = cur / fn
            try:
                rel = str(full.relative_to(root)).replace("\\", "/")
                if nested_prefixes and rel.startswith(nested_prefixes):
                    continue
                if ws_exclude and is_excluded_by_config(rel, ws_exclude):
                    continue
                collected.append(rel)
            except ValueError:
                continue
    return sorted(collected)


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
        target_p = candidate_p.resolve()
        try:
            rel_path = target_p.relative_to(effective_root)
        except ValueError:
            if not p.is_absolute():
                return False
            with contextlib.suppress(OSError):
                if p.is_symlink() and p.parent.resolve().is_relative_to(effective_root):
                    return False
            rel_path = p
    elif p.is_absolute():
        try:
            rel_path = p.resolve().relative_to(Path.cwd().resolve())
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


_PLACEHOLDER_PATHS = frozenset({"N/A", "TBD", "NONE"})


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


def _parse_first_brace_group(pat: str, start: int = 0) -> tuple[int, int, list[str]] | None:
    """Find the first valid '{a,b}' brace group starting at or after start; returns (open_idx, close_idx, options)."""
    n = len(pat)
    idx = start
    while idx < n:
        if pat[idx] == "{":
            depth = 1
            j = idx + 1
            parts: list[str] = []
            seg_start = j
            while j < n and depth > 0:
                ch = pat[j]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        parts.append(pat[seg_start:j])
                        break
                elif ch == "," and depth == 1:
                    parts.append(pat[seg_start:j])
                    seg_start = j + 1
                j += 1
            if depth == 0 and len(parts) >= 2:
                return idx, j, parts
        idx += 1
    return None


def has_brace_glob(pat: str) -> bool:
    """Return True if pat contains a valid '{a,b}' brace expansion group."""
    return _parse_first_brace_group(pat, 0) is not None


def expand_brace_globs(pattern: str, *, max_expansions: int = 256) -> list[str]:
    """Deterministically expand '{a,b}' brace expressions (including nested/multiple groups) with a hard expansion cap."""
    parsed = _parse_first_brace_group(pattern, 0)
    if parsed is None:
        return [pattern]
    cap = max(1, max_expansions)
    expanded: list[str] = []
    seen: set[str] = set()
    stack: list[str] = [pattern]
    while stack and len(expanded) < cap:
        cur = stack.pop()
        group = _parse_first_brace_group(cur, 0)
        if group is None:
            if cur not in seen:
                seen.add(cur)
                expanded.append(cur)
            continue
        open_idx, close_idx, options = group
        prefix = cur[:open_idx]
        suffix = cur[close_idx + 1 :]
        for opt in reversed(options):
            stack.append(f"{prefix}{opt}{suffix}")
    return expanded


def _is_glob_segment_or_pattern(pat: str) -> bool:
    return any(ch in pat for ch in ("*", "?", "[")) or has_brace_glob(pat)


def _escape_regex_char_class_body(cls_body: str) -> str:
    """Escape nested '[' and set-operator pairs inside '[...]' to prevent Python 3.14 FutureWarnings."""
    import re

    escaped = re.sub(r"(?<!\\)\[", r"\\[", cls_body)
    for pair in ("&&", "~~", "||", "--"):
        escaped = escaped.replace(pair, "\\" + pair)
    return escaped


def _glob_fragment_to_regex(glob_pat: str, *, literal_brackets: bool = False) -> str:
    """Convert a POSIX path glob fragment (supporting **, *, ?, [...], and {a,b}) into an unanchored regex."""
    import re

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


def match_path_pattern(rel_file: str, pattern: str) -> int:
    """Return specificity score (>0) if rel_file matches pattern, or 0 if no match.

    Higher scores indicate more specific ownership matches:
    - Exact file path match: 2000 + len(pattern)
    - Directory prefix or glob with leading directory prefix: 500 + len(leading_dir_prefix) + len(tail_literals)
    - Wildcard-only or root-level glob match (e.g. '**/*.css', '*.py'): 100 + len(tail_literals)
    """
    import re

    norm_file = _normalize_rel_path(rel_file)
    norm_pat = _normalize_rel_path(pattern)
    if not norm_file or not norm_pat:
        return 0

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
            # A single segment with no '/' has no directory prefix (it's a filename)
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

    if "[" in norm_pat and "[" in norm_file:
        lit_regex_str = _glob_to_anchored_regex(norm_pat, literal_brackets=True)
        try:
            lit_matched = bool(re.match(lit_regex_str, norm_file))
        except re.error:
            lit_matched = False
        if lit_matched:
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
