"""Git root/ref/HEAD resolution, nested sub-project discovery, and tracked-file enumeration (CMP-PROJECT-RESOLVER)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import stat
import subprocess
import tempfile
import threading
from collections.abc import Iterable
from pathlib import Path

from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project_paths import (
    _REPO_MARKERS,
    _SPEC_SUBDIRS,
    STANDARD_EXCLUDED_DIRS,
    _has_eidos_spec_frontmatter,
    _has_excluded_dir_part,
    _is_dir_excluded_by_patterns,
    _is_symlink_or_junction,
    _is_symlink_or_junction_entry,
    _safe_is_dir,
    _safe_is_file,
    _safe_resolve_or_none,
    _text_has_eidos_spec_frontmatter,
    discover_container_package_paths,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_polyglot_test_file,
    normalize_rel_path,
)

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
_SUBPROJECT_ROOTS_CACHE: dict[
    tuple[Path, bool],
    tuple[tuple[tuple[tuple[str, int, int, bytes], ...], tuple[str, ...]], list[Path]],
] = {}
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


def _has_eidos_markers(cand: Path) -> bool:
    """Return True if cand is an initialized Eidos specification directory (ignoring cache-only directories)."""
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


def _safe_exists(path: Path) -> bool:
    """Return ``path.exists()`` while suppressing ``OSError`` and ``ValueError``."""
    with contextlib.suppress(OSError, ValueError):
        return path.exists()
    return False


def find_git_root(start_dir: Path | None = None) -> Path | None:
    """Find the enclosing Git worktree root (.git) across ancestor directories, or None if not in a Git repo."""
    raw = start_dir or Path.cwd()
    cwd = (
        (_safe_resolve_or_none(raw) or raw) if _safe_exists(raw) else (_safe_resolve_or_none(raw.parent) or raw.parent)
    )
    if _safe_is_file(cwd):
        cwd = cwd.parent

    for parent in (cwd, *cwd.parents):
        if _safe_exists(parent / ".git"):
            return parent

    return None


def _infer_enclosing_repo_root_for_plugin_check(resolved_path: Path) -> Path | None:
    """Find an enclosing Git or project root so ancestor '.agents' folders above repo_root are ignored."""
    git_root = find_git_root(resolved_path)
    if git_root is not None:
        return git_root

    candidates = [resolved_path, *resolved_path.parents] if _safe_is_dir(resolved_path) else list(resolved_path.parents)
    for anc in reversed(candidates):
        if any(_safe_exists(anc / marker) for marker in _REPO_MARKERS) or _safe_is_dir(anc / "src"):
            return anc
        eidos_dir = anc / "eidos"
        if anc.name != ".agents" and _has_eidos_markers(eidos_dir):
            return anc
    return None


def _is_inside_plugin_or_assets(path: Path, repo_root: Path | None = None) -> bool:
    """Return True if path is inside a repository-relative .agents, plugins, or assets bundle directory."""
    resolved_path = _safe_resolve_or_none(path) or path
    effective_root = (
        (_safe_resolve_or_none(repo_root) or repo_root)
        if repo_root is not None
        else _infer_enclosing_repo_root_for_plugin_check(resolved_path)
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
            if part == "assets" and idx + 1 < len(parts) and parts[idx + 1] in ("onboarding", "schemas", "templates"):
                return True
        return False

    parts = resolved_path.parts
    for idx, part in enumerate(parts):
        if part == ".agents" and idx + 1 < len(parts) and parts[idx + 1] in _AGENT_BUNDLE_SUBDIRS:
            return True
        if part == "plugins" and idx > 0 and parts[idx - 1] in (".agents", ".claude", ".cursor"):
            return True
        if part == "assets" and idx + 1 < len(parts) and parts[idx + 1] in ("onboarding", "schemas", "templates"):
            return True
    return False


def _is_hex_git_oid(value: str) -> bool:
    return len(value) in (40, 64) and all(ch in "0123456789abcdefABCDEF" for ch in value)


def resolve_git_dirs(repo_root: Path) -> tuple[Path, Path] | None:
    """Resolve ``(git_dir, common_dir)`` for a standard checkout or linked Git worktree, or ``None``."""
    git_root = find_git_root(repo_root)
    if git_root is None:
        return None
    dot_git = git_root / ".git"
    if _safe_is_dir(dot_git):
        resolved_dg = _safe_resolve_or_none(dot_git)
        return (resolved_dg, resolved_dg) if resolved_dg is not None else None
    if not _safe_is_file(dot_git):
        return None
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return None
    if not raw.startswith("gitdir:"):
        return None
    raw_dir = raw.split(":", 1)[1].strip()
    if not raw_dir or "\x00" in raw_dir:
        return None
    cand_git = Path(raw_dir)
    git_dir = _safe_resolve_or_none(cand_git if cand_git.is_absolute() else (git_root / cand_git))
    if git_dir is None:
        return None
    common_dir = git_dir
    commondir_file = git_dir / "commondir"
    if _safe_is_file(commondir_file):
        try:
            common_raw = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            common_raw = ""
        if common_raw:
            if "\x00" in common_raw:
                return None
            cand_common = Path(common_raw)
            resolved_common = _safe_resolve_or_none(
                cand_common if cand_common.is_absolute() else (git_dir / cand_common)
            )
            if resolved_common is None:
                return None
            common_dir = resolved_common
    return git_dir, common_dir


def read_git_head_sha(repo_root: Path, *, ref: str = "HEAD") -> str | None:
    """Resolve ``ref`` (zero-subprocess loose/packed-ref fast path for ``HEAD``) to a lowercased 40/64-hex OID."""
    if not is_safe_git_ref(ref):
        return None
    git_root = find_git_root(repo_root)
    if git_root is None:
        return None
    dirs = resolve_git_dirs(git_root)
    if dirs is None:
        return None

    if ref == "HEAD":
        git_dir, common_dir = dirs
        cur_ref_file: Path | None = git_dir / "HEAD"
        cur_ref_name: str | None = None
        for _ in range(8):
            txt = ""
            if cur_ref_file is not None and cur_ref_file.is_file():
                try:
                    txt = cur_ref_file.read_text(encoding="utf-8", errors="ignore").strip()
                except OSError:
                    txt = ""
            elif cur_ref_name is not None:
                for base_dir in dict.fromkeys((git_dir, common_dir)):
                    cand_ref = base_dir / cur_ref_name
                    if cand_ref.is_file():
                        try:
                            txt = cand_ref.read_text(encoding="utf-8", errors="ignore").strip()
                        except OSError:
                            txt = ""
                        if txt:
                            break
            if not txt:
                if cur_ref_name is not None:
                    for base_dir in dict.fromkeys((common_dir, git_dir)):
                        packed_refs = base_dir / "packed-refs"
                        if not packed_refs.is_file():
                            continue
                        try:
                            for line in packed_refs.read_text(encoding="utf-8", errors="ignore").splitlines():
                                if not line or line.startswith(("#", "^")):
                                    continue
                                parts = line.split()
                                if len(parts) >= 2 and parts[1] == cur_ref_name and _is_hex_git_oid(parts[0]):
                                    return parts[0].lower()
                        except OSError:
                            continue
                break
            if _is_hex_git_oid(txt):
                return txt.lower()
            if not txt.startswith("ref:"):
                break
            nxt_ref = txt.split(":", 1)[1].strip()
            if not nxt_ref.startswith("refs/") or "\\" in nxt_ref or ".." in Path(nxt_ref).parts:
                break
            cur_ref_file = None
            cur_ref_name = nxt_ref

    rev_arg = ref if ref.endswith("^{commit}") else f"{ref}^{{commit}}"
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        res = subprocess.run(
            ["git", "-C", str(git_root), "rev-parse", "--verify", "--quiet", "--end-of-options", rev_arg],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            sha = res.stdout.strip()
            if _is_hex_git_oid(sha):
                return sha.lower()
    return None


def is_shallow_git_repository(repo_root: Path) -> bool:
    """Return True when ``repo_root`` (standard checkout or linked Git worktree) is a shallow repository."""
    dirs = resolve_git_dirs(repo_root)
    if dirs is None:
        return False
    git_dir, common_dir = dirs
    return (git_dir / "shallow").is_file() or (common_dir / "shallow").is_file()


def _subproject_cache_signature(root: Path, skip_dirs: set[str]) -> tuple[tuple[str, int, int, bytes], ...]:
    """Build a lightweight directory and .gitignore signature resilient to coarse filesystem mtime granularity."""
    sig: list[tuple[str, int, int, bytes]] = []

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
                    st = entry.stat(follow_symlinks=False)
                    digest = b""
                    if not _is_symlink_or_junction_entry(entry) and stat.S_ISREG(st.st_mode) and st.st_size <= 65536:
                        with contextlib.suppress(OSError):
                            digest = hashlib.blake2b(Path(entry.path).read_bytes(), digest_size=8).digest()
                    sig.append((key, st.st_mtime_ns, st.st_size, digest))
                continue
            try:
                is_dir = not _is_symlink_or_junction_entry(entry) and entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if not is_dir:
                continue
            if entry.name == "eidos" and rel_prefix:
                with contextlib.suppress(OSError):
                    est = entry.stat(follow_symlinks=False)
                    sig.append((f"{rel_prefix}/eidos", est.st_mtime_ns, est.st_size, b""))
                    with os.scandir(entry.path) as eidos_it:
                        for child in sorted(eidos_it, key=lambda e: e.name):
                            if child.name.startswith("."):
                                continue
                            with contextlib.suppress(OSError):
                                cst = child.stat(follow_symlinks=False)
                                sig.append((f"{rel_prefix}/eidos/{child.name}", cst.st_mtime_ns, cst.st_size, b""))
                continue
            if entry.name in skip_dirs or entry.name.startswith("."):
                continue
            child_rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            child_p = Path(entry.path)
            with contextlib.suppress(OSError):
                dst = entry.stat(follow_symlinks=False)
                sig.append((child_rel, dst.st_mtime_ns, dst.st_size, b""))
            if _safe_exists(child_p / ".git"):
                with contextlib.suppress(OSError):
                    gst = (child_p / ".git").stat()
                    sig.append((f"{child_rel}/.git", gst.st_mtime_ns, gst.st_size, b""))
                continue
            if depth < 16:
                _scan_dir(child_p, child_rel, depth + 1)

    with contextlib.suppress(OSError):
        rst = root.stat()
        sig.append((".", rst.st_mtime_ns, rst.st_size, b""))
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
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            ignored: set[Path] = set()
            for item in res.stdout.split("\0"):
                if not item.strip():
                    continue
                cand = root / item.rstrip("/")
                resolved = _safe_resolve_or_none(cand)
                ignored.add(resolved if resolved is not None else Path(os.path.normpath(str(cand))))
            return ignored
    except OSError:
        pass
    return set()


def discover_nested_subproject_roots(
    repo_root: Path,
    *,
    repo_config: EidosConfig | None = None,
    recursive: bool = False,
) -> list[Path]:
    """Return resolved child directories under repo_root that contain their own independent eidos/ specification root."""
    root = repo_root.resolve()
    if not root.is_dir():
        return []
    cfg = repo_config if repo_config is not None else load_repo_config_with_errors(repo_root=root)[0]
    sub_excl = cfg.workspace.subprojects_exclude
    skip_dirs = STANDARD_EXCLUDED_DIRS | {"eidos", "assets", "docs", "tests", "test", "__tests__"}
    sig = (_subproject_cache_signature(root, skip_dirs), sub_excl)
    cache_key = (root, bool(recursive))
    with _SUBPROJECT_ROOTS_LOCK:
        cached = _SUBPROJECT_ROOTS_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig and all(_has_eidos_markers(p / "eidos") for p in cached[1]):
        return list(cached[1])

    ignored_dirs = _list_gitignored_dirs(root)
    nested: list[Path] = []
    for dirpath, dirnames, _filenames in os.walk(root):
        cur = Path(dirpath)
        if cur != root:
            rel_cur = cur.relative_to(root).as_posix()
            is_sub_excluded = bool(
                sub_excl
                and (is_excluded_by_config(rel_cur, sub_excl) or is_excluded_by_config(f"{rel_cur}/eidos", sub_excl))
            )
            if is_sub_excluded:
                if _is_dir_excluded_by_patterns(rel_cur, sub_excl):
                    dirnames[:] = []
                    continue
            else:
                eidos_cand = cur / "eidos"
                cur_res = _safe_resolve_or_none(cur)
                eidos_res = _safe_resolve_or_none(eidos_cand) if not _is_symlink_or_junction(eidos_cand) else None
                if (
                    cur_res is not None
                    and eidos_res is not None
                    and eidos_res.is_relative_to(cur_res)
                    and eidos_res != (root / "eidos")
                    and _has_eidos_markers(eidos_cand)
                    and not _is_inside_plugin_or_assets(eidos_cand, repo_root=root)
                ):
                    nested.append(cur_res)
                    if not recursive:
                        dirnames[:] = []
                        continue
        next_dirs: list[str] = []
        for d in dirnames:
            if d in skip_dirs or d.startswith("."):
                continue
            child_d = cur / d
            if _is_symlink_or_junction(child_d) or _safe_exists(child_d / ".git"):
                continue
            resolved_d = _safe_resolve_or_none(child_d)
            if resolved_d is None or resolved_d in ignored_dirs:
                continue
            if sub_excl:
                rel_child = child_d.relative_to(root).as_posix()
                if _is_dir_excluded_by_patterns(rel_child, sub_excl):
                    continue
            next_dirs.append(d)
        dirnames[:] = next_dirs
    result = sorted(nested)
    with _SUBPROJECT_ROOTS_LOCK:
        _SUBPROJECT_ROOTS_CACHE[cache_key] = (sig, result)
    return list(result)


def discover_nested_subproject_prefixes(
    repo_root: Path,
    *,
    repo_config: EidosConfig | None = None,
) -> tuple[str, ...]:
    """Return trailing-slash POSIX prefixes (e.g. ``('services/billing/',)``) for nested sub-projects."""
    root = repo_root.resolve()
    nested_roots = discover_nested_subproject_roots(root, repo_config=repo_config)
    return tuple(f"{nr.relative_to(root).as_posix().strip('/')}/" for nr in nested_roots if nr.is_relative_to(root))


def _discover_eidos_dirs_at_ref(
    start_dir: Path,
    head_ref: str,
    *,
    repo_config: EidosConfig | None = None,
) -> list[Path] | None:
    """Discover root and arbitrarily nested ``<subproj>/eidos`` dirs strictly from Git tree ``head_ref``.

    Returns ``None`` when ``start_dir`` is outside Git or ``head_ref`` cannot be listed (letting callers fall back).
    Honors ``repo_config.workspace.subprojects_exclude`` and ignores submodules (``160000`` / ``.git``) and symlinks.
    """
    base = start_dir.resolve()
    git_root = find_git_root(base)
    if git_root is None or not is_safe_git_ref(head_ref):
        return None
    git_res = _safe_resolve_or_none(git_root) or git_root
    if base != git_res and not base.is_relative_to(git_res):
        return None
    sub_rel = base.relative_to(git_res).as_posix().strip("/") if base != git_res else ""
    tree_spec = f"{head_ref}:{sub_rel}" if sub_rel else f"{head_ref}^{{tree}}"
    try:
        res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "ls-tree", "-r", "-z", "--end-of-options", tree_spec],
            cwd=git_res,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return None
    if res.returncode != 0:
        return None

    skip_dirs = STANDARD_EXCLUDED_DIRS | {"eidos", "assets", "docs", "tests", "test", "__tests__"}
    confirmed_subs: set[str] = set()
    md_candidates: dict[str, list[str]] = {}
    for rec in res.stdout.split("\0"):
        if not rec or "\t" not in rec:
            continue
        meta, entry_path = rec.split("\t", 1)
        meta_parts = meta.split()
        if len(meta_parts) < 3:
            continue
        mode, osha = meta_parts[0], meta_parts[2]
        # Skip submodules (160000 gitlinks — ls-tree -r never descends into them) and symlinks (120000).
        if mode not in ("100644", "100755"):
            continue
        norm_entry = entry_path.replace("\\", "/").strip("/")
        if not norm_entry:
            continue
        parts = norm_entry.split("/")
        if "eidos" not in parts[:-1]:
            continue
        eidx = parts[:-1].index("eidos")
        anc = parts[:eidx]
        if any(seg in skip_dirs or seg.startswith(".") for seg in anc):
            continue
        rel_sub = "/".join(anc)
        after = parts[eidx + 1 :]
        if after == ["system.md"] or (len(after) >= 2 and after[0] in _SPEC_SUBDIRS):
            confirmed_subs.add(rel_sub)
        elif (
            len(after) == 1
            and after[0].lower().endswith(".md")
            and not after[0].startswith("_")
            and after[0].lower() != "readme.md"
        ):
            md_candidates.setdefault(rel_sub, []).append(osha)

    for rel_sub, shas in md_candidates.items():
        if rel_sub in confirmed_subs:
            continue
        for osha in shas:
            try:
                blob_res = subprocess.run(
                    ["git", "cat-file", "-p", osha],
                    cwd=git_res,
                    capture_output=True,
                    check=False,
                )
            except OSError:
                break
            if blob_res.returncode == 0 and _text_has_eidos_spec_frontmatter(
                blob_res.stdout[:2048].decode("utf-8", errors="ignore")
            ):
                confirmed_subs.add(rel_sub)
                break

    sub_excl = repo_config.workspace.subprojects_exclude if repo_config is not None else ()
    found: list[Path] = []
    if "" in confirmed_subs:
        found.append(base / "eidos")
    for rel_sub in sorted(s for s in confirmed_subs if s):
        anc_parts = rel_sub.split("/")
        if sub_excl and (
            is_excluded_by_config(rel_sub, sub_excl)
            or is_excluded_by_config(f"{rel_sub}/eidos", sub_excl)
            or any(
                _is_dir_excluded_by_patterns("/".join(anc_parts[:k]), sub_excl) for k in range(1, len(anc_parts) + 1)
            )
        ):
            continue
        found.append(base / rel_sub / "eidos")
    return found


def _check_attr_from_source_ref_index(
    run_cwd: Path,
    source_ref: str,
    base_tail: list[str],
    input_data: str,
) -> subprocess.CompletedProcess[str] | None:
    """Evaluate ``.gitattributes`` strictly from ``source_ref`` via a temporary index (Git < 2.40 fallback)."""
    if not is_safe_git_ref(source_ref):
        return None
    tree_arg = source_ref if source_ref.endswith("^{tree}") else f"{source_ref}^{{tree}}"
    rev_res = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", tree_arg],
        cwd=run_cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if rev_res.returncode == 129:
        rev_res = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", tree_arg],
            cwd=run_cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    tree_sha = rev_res.stdout.strip() if rev_res.returncode == 0 else ""
    if not _is_hex_git_oid(tree_sha):
        return None
    with tempfile.TemporaryDirectory(prefix="eidos_gitattr_") as idx_tmp:
        # Target index file must not pre-exist before `git read-tree` initializes it.
        idx_env = {**os.environ, "GIT_INDEX_FILE": str(Path(idx_tmp) / "index")}
        read_res = subprocess.run(
            ["git", "-c", "core.sparseCheckout=false", "read-tree", "--", tree_sha],
            cwd=run_cwd,
            env=idx_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if read_res.returncode != 0:
            return None
        return subprocess.run(
            ["git", "-c", "core.quotePath=false", "check-attr", "--cached", *base_tail],
            cwd=run_cwd,
            env=idx_env,
            input=input_data,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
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
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if source_ref is not None and res.returncode != 0:
            err_lower = (res.stderr or "").lower()
            if res.returncode == 129 or "unknown option" in err_lower or "usage:" in err_lower:
                fallback_res = _check_attr_from_source_ref_index(run_cwd, source_ref, base_tail, input_data)
                if fallback_res is None:
                    return skipped
                res = fallback_res
        if res.returncode == 0 and res.stdout:
            tokens = res.stdout.split("\0")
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


def scope_git_paths_to_subproject(
    raw_paths: Iterable[str],
    *,
    git_root: Path | None,
    repo_root: Path,
    nested_prefixes: tuple[str, ...] | None = None,
    repo_config: EidosConfig | None = None,
) -> list[str]:
    """Filter worktree-relative Git paths to ``repo_root``, strip its subproject prefix, and exclude nested subprojects."""
    resolved_repo = repo_root.resolve()
    resolved_git = git_root.resolve() if git_root is not None else None
    eff_nested = (
        discover_nested_subproject_prefixes(resolved_repo, repo_config=repo_config)
        if nested_prefixes is None
        else tuple(f"{p.strip('/')}/" for p in nested_prefixes if p.strip("/"))
    )

    prefix_with_slash = ""
    if resolved_git is not None and resolved_repo != resolved_git and resolved_repo.is_relative_to(resolved_git):
        rel_prefix = resolved_repo.relative_to(resolved_git).as_posix().strip("/")
        if rel_prefix:
            prefix_with_slash = f"{rel_prefix}/"

    scoped: set[str] = set()
    for raw in raw_paths:
        norm = raw.strip("\r\n").replace("\\", "/")
        if not norm:
            continue
        if prefix_with_slash:
            if not norm.startswith(prefix_with_slash):
                continue
            norm = norm[len(prefix_with_slash) :]
        if not norm or (eff_nested and norm.startswith(eff_nested)):
            continue
        scoped.add(norm)
    return sorted(scoped)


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
    nested_prefixes = tuple(
        f"{nr.relative_to(root).as_posix().strip('/')}/" for nr in nested_roots if nr.is_relative_to(root)
    )

    def _is_contained_non_nested_file(full_path: Path) -> bool:
        if not _safe_is_file(full_path):
            return False
        res = _safe_resolve_or_none(full_path)
        if res is None or res == root or not res.is_relative_to(root):
            return False
        res_rel = res.relative_to(root).as_posix()
        if nested_prefixes and res_rel.startswith(nested_prefixes):
            return False
        return not (ws_exclude and is_excluded_by_config(res_rel, ws_exclude))

    if find_git_root(root) is not None:
        files: set[str] = set()
        try:
            tracked = subprocess.run(
                ["git", "ls-files", "-z"],
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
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
                    if _is_contained_non_nested_file(root / item):
                        files.add(norm_item)

                if include_untracked:
                    untracked = subprocess.run(
                        ["git", "ls-files", "--others", "--exclude-standard", "-z"],
                        cwd=root,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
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
                            if _is_contained_non_nested_file(root / item):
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
                or _is_symlink_or_junction(child)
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
            if not _is_contained_non_nested_file(full):
                continue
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


def discover_polyglot_test_files(
    repo_root: Path,
    *,
    eidos_dir: Path | None = None,
    package_paths: Iterable[str] | None = None,
    repo_config: EidosConfig | None = None,
) -> dict[str, Path]:
    """Discover polyglot test files under ``repo_root`` returning ``{rel_posix_path: abs_path}``."""
    root = repo_root.resolve()
    if not root.exists():
        return {}

    eff_eidos = (
        (root / eidos_dir).resolve()
        if (eidos_dir is not None and not eidos_dir.is_absolute())
        else (eidos_dir.resolve() if eidos_dir is not None else (root / "eidos"))
    )
    cfg = (
        repo_config if repo_config is not None else load_repo_config_with_errors(eidos_dir=eff_eidos, repo_root=root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    pkg_paths = (
        list(package_paths)
        if package_paths is not None
        else (discover_container_package_paths(eff_eidos) if eff_eidos.is_dir() else None)
    )

    nested_roots_list = discover_nested_subproject_roots(root, repo_config=cfg)
    nested_roots = set(nested_roots_list)
    nested_prefixes = tuple(
        f"{nr.relative_to(root).as_posix().strip('/')}/" for nr in nested_roots_list if nr.is_relative_to(root)
    )

    def _is_contained_non_nested_test(file_path: Path) -> bool:
        if not _safe_is_file(file_path):
            return False
        res = _safe_resolve_or_none(file_path)
        if res is None or res == root or not res.is_relative_to(root):
            return False
        res_rel = res.relative_to(root).as_posix()
        if nested_prefixes and res_rel.startswith(nested_prefixes):
            return False
        return not (ws_exclude and is_excluded_by_config(res_rel, ws_exclude))

    found: dict[str, Path] = {}
    if find_git_root(root) is not None:
        tracked_rels = get_tracked_files(root, eidos_dir=eff_eidos, repo_config=cfg)
        for rel in tracked_rels:
            norm_rel = normalize_rel_path(rel)
            if nested_prefixes and norm_rel.startswith(nested_prefixes):
                continue
            rel_parts = Path(norm_rel).parts
            if any(d in STANDARD_EXCLUDED_DIRS or d.startswith(".") for d in rel_parts[:-1]):
                continue
            abs_p = root / norm_rel
            if not _is_contained_non_nested_test(abs_p):
                continue
            if is_polyglot_test_file(
                Path(norm_rel),
                repo_root=root,
                package_paths=pkg_paths,
                eidos_dir=eff_eidos,
                repo_config=cfg,
            ):
                found[norm_rel] = abs_p
        return dict(sorted(found.items()))

    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        next_dirs: list[str] = []
        for d in sorted(dirnames):
            if d in STANDARD_EXCLUDED_DIRS or d.startswith("."):
                continue
            child = cur / d
            if _is_symlink_or_junction(child):
                continue
            resolved_child = _safe_resolve_or_none(child)
            if resolved_child is None or resolved_child in nested_roots or is_dotnet_bin_dir(child):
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

        for fn in sorted(filenames):
            file_path = cur / fn
            if not _is_contained_non_nested_test(file_path):
                continue
            try:
                norm_rel = file_path.relative_to(root).as_posix()
            except ValueError:
                continue
            if nested_prefixes and norm_rel.startswith(nested_prefixes):
                continue
            if ws_exclude and is_excluded_by_config(norm_rel, ws_exclude):
                continue
            if is_polyglot_test_file(
                Path(norm_rel),
                repo_root=root,
                package_paths=pkg_paths,
                eidos_dir=eff_eidos,
                repo_config=cfg,
            ):
                found[norm_rel] = file_path
    return dict(sorted(found.items()))
