"""Git diff extraction, commit range resolution, and file classification (CMP-DRIFT-DETECTOR).

Handles deterministic merge-base resolution, fail-closed base Git reference checks,
polyglot test detection, changed files classification, and component mapping.
"""

from __future__ import annotations

import contextlib
import inspect
import os
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from eidos.core.workspace.config import CONFIG_FILENAME, EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project import (
    STANDARD_EXCLUDED_DIRS,
    _is_dir_excluded_by_patterns,
    discover_nested_subproject_roots,
    extract_entity_paths,
    find_git_root,
    get_tracked_files,
    is_dotnet_bin_dir,
    is_excluded_by_config,
    is_generated_or_vendored,
    is_polyglot_test_file,
    is_safe_git_ref,
    matches_owned_paths,
)


class GitResolutionError(RuntimeError):
    """Raised when an explicit base Git reference cannot be resolved or has no merge base."""


def _validate_git_ref(ref: str, *, label: str = "Git reference") -> str:
    """Validate that a Git revision argument is non-empty and free of leading '-', whitespace, and control chars."""
    if not is_safe_git_ref(ref):
        raise GitResolutionError(
            f"Invalid {label} '{ref}': must be non-empty without leading '-', whitespace, or control characters."
        )
    return ref


@dataclass
class ChangedFilesClassification:
    """Categorized files changed in a git diff or commit range."""

    code_files: list[str] = field(default_factory=list)
    spec_files: list[str] = field(default_factory=list)
    delta_files: list[str] = field(default_factory=list)
    memory_files: list[str] = field(default_factory=list)
    test_files: list[str] = field(default_factory=list)
    doc_files: list[str] = field(default_factory=list)
    other_files: list[str] = field(default_factory=list)
    onboarding_files: list[str] = field(default_factory=list)

    @property
    def total_changed(self) -> int:
        return (
            len(self.code_files)
            + len(self.spec_files)
            + len(self.delta_files)
            + len(self.memory_files)
            + len(self.test_files)
            + len(self.doc_files)
            + len(self.other_files)
        )


_CANDIDATE_BASE_REFS = ("origin/main", "main", "origin/master", "master", "HEAD~1")
_DOCS_STATIC_EXTENSIONS = frozenset(
    {
        ".md",
        ".adoc",
        ".rst",
        ".txt",
        ".html",
        ".css",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".svg",
        ".webp",
        ".ico",
        ".pdf",
        ".yml",
        ".yaml",
        ".toml",
        ".json",
    }
)
_PACKAGE_PATH_LINE_RE = re.compile(r"^source_path:[ \t]*[\"']?([^\"'\n#\[\]-][^\"'\n#]*)", re.MULTILINE)
_PACKAGE_PATH_BLOCK_RE = re.compile(
    r"^source_path:[ \t]*(.*?)$((?:\r?\n[ \t]+-[ \t]+.*$)*)",
    re.MULTILINE,
)


def _stdout_str(res: object) -> str:
    out = getattr(res, "stdout", None)
    if isinstance(out, bytes):
        return out.decode("utf-8", errors="replace").strip()
    if isinstance(out, str):
        return out.strip()
    return ""


def _is_shallow_repository(git_root: Path) -> bool:
    """Return True when git_root (standard checkout or linked Git worktree) is a shallow repository."""
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--is-shallow-repository"],
            cwd=git_root,
            capture_output=True,
            check=False,
        )
        if res.returncode == 0:
            return _stdout_str(res).lower() == "true"
    except OSError:
        pass
    dot_git = git_root / ".git"
    if dot_git.is_dir():
        return (dot_git / "shallow").is_file()
    if dot_git.is_file():
        with contextlib.suppress(OSError):
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                gitdir = Path(raw.split(":", 1)[1].strip())
                if not gitdir.is_absolute():
                    gitdir = (git_root / gitdir).resolve()
                if (gitdir / "shallow").is_file():
                    return True
                commondir_file = gitdir / "commondir"
                if commondir_file.is_file():
                    rel_common = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
                    return ((gitdir / rel_common).resolve() / "shallow").is_file()
    return False


def _git_commit_count(repo: Path, rev: str = "HEAD") -> int | None:
    """Return reachable commit count for rev via `git rev-list --count`, or None on failure."""
    if not is_safe_git_ref(rev):
        return None
    try:
        res = subprocess.run(
            ["git", "rev-list", "--count", "--end-of-options", rev, "--"],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if res.returncode == 0:
            out = _stdout_str(res)
            if out.isdigit():
                return int(out)
    except OSError:
        pass
    return None


def _query_merge_base(repo: Path, base_ref: str, head_ref: str = "HEAD") -> str | None:
    """Run git merge-base query for base_ref and head_ref."""
    if not is_safe_git_ref(base_ref) or not is_safe_git_ref(head_ref):
        return None
    try:
        check = subprocess.run(
            ["git", "merge-base", "--end-of-options", base_ref, head_ref],
            cwd=repo,
            capture_output=True,
            text=True,
            check=False,
        )
        if check.returncode == 0:
            sha = _stdout_str(check)
            if sha:
                return sha
    except OSError:
        pass
    return None


def _resolve_merge_base(repo: Path, base_ref: str, head_ref: str = "HEAD", fail_loudly: bool = False) -> str | None:
    """Resolve the merge-base commit SHA between base_ref and head_ref (DLT-2026-053)."""
    if fail_loudly:
        _validate_git_ref(base_ref, label="base Git reference")
        _validate_git_ref(head_ref, label="head Git reference")
    elif not is_safe_git_ref(base_ref) or not is_safe_git_ref(head_ref):
        return None
    sha = _query_merge_base(repo, base_ref, head_ref)
    if sha:
        return sha
    if fail_loudly:
        raise GitResolutionError(
            f"Cannot find merge base between '{base_ref}' and '{head_ref}'. Ensure commits share a common ancestor."
        )
    return None


def _candidate_base_refs(
    repo: Path,
    *,
    repo_config: EidosConfig | None = None,
    eidos_dir: Path | None = None,
) -> tuple[str, ...]:
    """Return ordered candidate base refs, prepending drift.base_ref from eidos/eidos.yaml when configured."""
    cfg = (
        repo_config if repo_config is not None else load_repo_config_with_errors(eidos_dir=eidos_dir, repo_root=repo)[0]
    )
    if cfg.drift.base_ref:
        return tuple(dict.fromkeys([cfg.drift.base_ref, *_CANDIDATE_BASE_REFS]))
    return _CANDIDATE_BASE_REFS


def _resolve_base_ref(
    repo: Path,
    base_ref: str | None = None,
    *,
    head_ref: str = "HEAD",
    candidate_refs: tuple[str, ...] | None = None,
    repo_config: EidosConfig | None = None,
    eidos_dir: Path | None = None,
) -> str | None:
    """Resolve the candidate base Git commit reference once per drift run (DLT-2026-052, DLT-2026-053)."""
    _validate_git_ref(head_ref, label="head Git reference")
    if base_ref is not None:
        _validate_git_ref(base_ref, label="base Git reference")
        check = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", base_ref],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if check.returncode == 0:
            return base_ref
        raise GitResolutionError(
            f"Cannot resolve base Git reference '{base_ref}'. Ensure the reference exists and is fetched (e.g. git fetch origin <branch>)."
        )

    head_check = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", head_ref],
        cwd=repo,
        capture_output=True,
        check=False,
    )
    head_sha = _stdout_str(head_check) if head_check.returncode == 0 else ""
    parent_ref = f"{head_ref}~1" if head_ref != "HEAD" else "HEAD~1"
    raw_candidates = (
        candidate_refs
        if candidate_refs is not None
        else _candidate_base_refs(repo, repo_config=repo_config, eidos_dir=eidos_dir)
    )
    eff_candidates = tuple(dict.fromkeys(parent_ref if c == "HEAD~1" else c for c in raw_candidates))

    for candidate in eff_candidates:
        _validate_git_ref(candidate, label="base Git reference")
        check = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", candidate],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if check.returncode == 0:
            cand_sha = _stdout_str(check)
            if candidate != parent_ref and head_sha and cand_sha == head_sha:
                prev_check = subprocess.run(
                    ["git", "rev-parse", "--verify", "--end-of-options", parent_ref],
                    cwd=repo,
                    capture_output=True,
                    check=False,
                )
                if prev_check.returncode == 0 and _resolve_merge_base(repo, parent_ref, head_ref, fail_loudly=False):
                    continue
                git_root = find_git_root(repo) or repo
                if _is_shallow_repository(git_root):
                    raise GitResolutionError(
                        "Cannot resolve base Git reference in a shallow clone (--is-shallow-repository detected; "
                        f"'{candidate}' points to '{head_ref}' with fetch-depth: 1). "
                        "Fetch full history (fetch-depth: 0) or pass --uncommitted."
                    )
                if _git_commit_count(repo, head_ref) != 1:
                    continue
            return candidate
    return None


def _resolve_base_and_merge_base(
    repo: Path,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    *,
    repo_config: EidosConfig | None = None,
    eidos_dir: Path | None = None,
) -> tuple[str | None, str | None, bool]:
    """Resolve (resolved_base, resolved_merge_base, fell_back_to_uncommitted) in a single pass."""
    _validate_git_ref(head_ref, label="head Git reference")
    git_root = find_git_root(repo) or repo
    if base_ref is not None:
        _validate_git_ref(base_ref, label="base Git reference")
        resolved_base = _resolve_base_ref(repo, base_ref)
        if not resolved_base:
            raise GitResolutionError(
                f"Cannot resolve base Git reference '{base_ref}'. Ensure the reference exists and is fetched (e.g. git fetch origin <branch>)."
            )
        if head_ref != "HEAD":
            head_check = subprocess.run(
                ["git", "rev-parse", "--verify", "--end-of-options", head_ref],
                cwd=repo,
                capture_output=True,
                check=False,
            )
            if head_check.returncode != 0:
                raise GitResolutionError(
                    f"Cannot resolve head Git reference '{head_ref}'. Ensure the reference exists and is fetched."
                )
        resolved_mb = _resolve_merge_base(repo, resolved_base, head_ref, fail_loudly=True)
        return resolved_base, resolved_mb, False

    head_sha = ""
    if head_ref != "HEAD":
        head_check = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", head_ref],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if head_check.returncode != 0:
            raise GitResolutionError(
                f"Cannot resolve head Git reference '{head_ref}'. Ensure the reference exists and is fetched."
            )
        head_sha = _stdout_str(head_check)

    parent_ref = f"{head_ref}~1" if head_ref != "HEAD" else "HEAD~1"
    raw_candidates = _candidate_base_refs(repo, repo_config=repo_config, eidos_dir=eidos_dir)
    eff_candidates = tuple(dict.fromkeys(parent_ref if c == "HEAD~1" else c for c in raw_candidates))
    resolve_params = inspect.signature(_resolve_base_ref).parameters
    if "candidate_refs" in resolve_params and "head_ref" in resolve_params:
        candidate = _resolve_base_ref(repo, None, head_ref=head_ref, candidate_refs=eff_candidates)
    elif "candidate_refs" in resolve_params:
        candidate = _resolve_base_ref(repo, None, candidate_refs=eff_candidates)
    else:
        candidate = _resolve_base_ref(repo, None)
    if not candidate:
        if _is_shallow_repository(git_root):
            raise GitResolutionError(
                "Cannot resolve base Git reference in a shallow clone (--is-shallow-repository detected). "
                "Fetch full history (fetch-depth: 0) or pass --uncommitted."
            )
        return None, None, True

    mb = _resolve_merge_base(repo, candidate, head_ref, fail_loudly=False)
    if mb:
        if head_ref != "HEAD" and head_sha and mb == head_sha and candidate != parent_ref:
            prev_check = subprocess.run(
                ["git", "rev-parse", "--verify", "--end-of-options", parent_ref],
                cwd=repo,
                capture_output=True,
                check=False,
            )
            if prev_check.returncode == 0 and _resolve_merge_base(repo, parent_ref, head_ref, fail_loudly=False):
                mb = None
            elif _is_shallow_repository(git_root):
                raise GitResolutionError(
                    "Cannot resolve base Git reference in a shallow clone (--is-shallow-repository detected; "
                    f"'{candidate}' points to '{head_ref}' with fetch-depth: 1). "
                    "Fetch full history (fetch-depth: 0) or pass --uncommitted."
                )
            elif _git_commit_count(repo, head_ref) != 1:
                mb = None
        if mb:
            return candidate, mb, False

    # Fallback scan if the initial candidate had no common ancestor with head_ref
    if not head_sha:
        head_check = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", head_ref],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        head_sha = _stdout_str(head_check) if head_check.returncode == 0 else ""
    start_idx = eff_candidates.index(candidate) + 1 if candidate in eff_candidates else 0
    for rem_cand in eff_candidates[start_idx:]:
        _validate_git_ref(rem_cand, label="base Git reference")
        check = subprocess.run(
            ["git", "rev-parse", "--verify", "--end-of-options", rem_cand],
            cwd=repo,
            capture_output=True,
            check=False,
        )
        if check.returncode == 0:
            cand_sha = _stdout_str(check)
            if rem_cand != parent_ref and head_sha and cand_sha == head_sha:
                prev_check = subprocess.run(
                    ["git", "rev-parse", "--verify", "--end-of-options", parent_ref],
                    cwd=repo,
                    capture_output=True,
                    check=False,
                )
                if prev_check.returncode == 0 and _resolve_merge_base(repo, parent_ref, head_ref, fail_loudly=False):
                    continue
                if _is_shallow_repository(git_root):
                    raise GitResolutionError(
                        "Cannot resolve merge base in a shallow clone (--is-shallow-repository detected; "
                        f"'{rem_cand}' points to '{head_ref}' with fetch-depth: 1). "
                        "Fetch full history (fetch-depth: 0) or pass --uncommitted."
                    )
                if _git_commit_count(repo, head_ref) != 1:
                    continue
            rem_mb = _resolve_merge_base(repo, rem_cand, head_ref, fail_loudly=False)
            if rem_mb:
                return rem_cand, rem_mb, False

    if _is_shallow_repository(git_root):
        raise GitResolutionError(
            "Cannot resolve merge base in a shallow clone (--is-shallow-repository detected). "
            "Fetch full history (fetch-depth: 0) or pass --uncommitted."
        )
    return None, None, True


def _scope_git_paths_to_subproject(
    raw_paths: Iterable[str],
    repo: Path,
    git_root: Path | None,
    nested_prefixes: tuple[str, ...],
) -> list[str]:
    """Filter worktree-relative Git paths to ``repo`` and strip the sub-project prefix."""
    prefix_with_slash = ""
    if git_root is not None and repo != git_root and repo.is_relative_to(git_root):
        rel_prefix = str(repo.relative_to(git_root)).replace("\\", "/").strip("/")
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
        if not norm or (nested_prefixes and norm.startswith(nested_prefixes)):
            continue
        scoped.add(norm)
    return sorted(scoped)


def _parse_porcelain_v1_z(raw_output: str) -> list[str]:
    """Parse NUL-delimited `git status --porcelain=v1 -z` entries (including R/C rename/copy pairs)."""
    paths: list[str] = []
    tokens = raw_output.split("\0")
    idx = 0
    n = len(tokens)
    while idx < n:
        entry = tokens[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        path = entry[3:]
        if path:
            paths.append(path)
        if ("R" in xy or "C" in xy) and idx < n:
            orig_path = tokens[idx]
            idx += 1
            if orig_path:
                paths.append(orig_path)
    return paths


def _split_git_name_only_output(raw_output: str) -> list[str]:
    """Split `git diff --name-only -z` output (falling back to lines if non-NUL mocked output is provided)."""
    if "\0" in raw_output:
        return [entry for entry in raw_output.split("\0") if entry]
    return [line.strip() for line in raw_output.splitlines() if line.strip()]


def get_git_diff_files(
    repo_root: Path,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    *,
    merge_base: str | None = None,
    repo_config: EidosConfig | None = None,
    eidos_dir: Path | None = None,
    snapshot_root: Path | None = None,
) -> list[str]:
    """Retrieve list of modified and added files using NUL-delimited Git output, scoped to repo_root."""
    repo = repo_root.resolve()
    git_root = find_git_root(repo)
    scan_root = snapshot_root.resolve() if snapshot_root is not None else repo
    nested_roots = discover_nested_subproject_roots(scan_root, repo_config=repo_config)
    nested_prefixes: tuple[str, ...] = tuple(
        f"{nr.relative_to(scan_root).as_posix().strip('/')}/" for nr in nested_roots if nr.is_relative_to(scan_root)
    )

    if uncommitted:
        # Check uncommitted changes (working tree + staging + untracked) via NUL-delimited Git plumbing
        files: set[str] = set()
        try:
            diff_res = subprocess.run(
                ["git", "-c", "core.quotePath=false", "diff", "--name-only", "-z", "--no-renames"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            if diff_res.returncode == 0:
                files.update(_split_git_name_only_output(diff_res.stdout))

            staged_res = subprocess.run(
                ["git", "-c", "core.quotePath=false", "diff", "--cached", "--name-only", "-z", "--no-renames"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            if staged_res.returncode == 0:
                files.update(_split_git_name_only_output(staged_res.stdout))

            status_res = subprocess.run(
                ["git", "-c", "core.quotePath=false", "status", "--porcelain=v1", "-z", "-uall"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
            )
            if status_res.returncode == 0:
                files.update(_parse_porcelain_v1_z(status_res.stdout))
        except OSError:
            pass
        return _scope_git_paths_to_subproject(files, repo, git_root, nested_prefixes)

    _validate_git_ref(head_ref, label="head Git reference")
    if base_ref is not None:
        _validate_git_ref(base_ref, label="base Git reference")
    if merge_base is not None:
        if merge_base != "" or base_ref is None:
            _validate_git_ref(merge_base, label="merge-base Git reference")
        resolved_mb: str | None = merge_base
        resolved_base: str | None = base_ref or merge_base
    else:
        resolved_base, resolved_mb, fell_back = _resolve_base_and_merge_base(
            repo,
            base_ref,
            head_ref,
            repo_config=repo_config,
            eidos_dir=eidos_dir,
        )
        if fell_back or not resolved_base:
            return get_git_diff_files(repo_root, uncommitted=True, repo_config=repo_config, eidos_dir=eidos_dir)

    try:
        diff_base = resolved_mb or f"{resolved_base}...{head_ref}"
        if resolved_mb:
            cmd = [
                "git",
                "-c",
                "core.quotePath=false",
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                "--end-of-options",
                resolved_mb,
                head_ref,
                "--",
            ]
        else:
            _validate_git_ref(resolved_base, label="base Git reference")
            cmd = [
                "git",
                "-c",
                "core.quotePath=false",
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                "--end-of-options",
                f"{resolved_base}...{head_ref}",
                "--",
            ]

        res = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False)
        if res.returncode == 0:
            lines = _split_git_name_only_output(res.stdout)
            return _scope_git_paths_to_subproject(lines, repo, git_root, nested_prefixes)

        if base_ref:
            raise GitResolutionError(f"Failed to execute git diff against '{diff_base}': {res.stderr.strip()}")
    except OSError as err:
        if base_ref:
            raise GitResolutionError(f"Failed to execute git diff: {err}") from err

    return get_git_diff_files(repo_root, uncommitted=True, repo_config=repo_config, eidos_dir=eidos_dir)


def _has_structural_ast_change(
    old_content: str | None,
    new_content: str | None,
    file_path: Path | str,
) -> bool:
    """Return True if (old_content, new_content) for file_path has structural AST symbol changes."""
    from eidos.core.index.ast_diff import has_structural_changes

    is_structural, _ = has_structural_changes(old_content, new_content, file_path)
    return is_structural


POLYGLOT_TEST_PATTERNS = [
    # Python
    "test_*.py",
    "*_test.py",
    # TypeScript / JavaScript
    "*.test.ts",
    "*.spec.ts",
    "*.test.js",
    "*.spec.js",
    "*.test.tsx",
    "*.spec.tsx",
    # Go
    "*_test.go",
    # Rust
    "*_test.rs",
    # Java / Kotlin
    "*Test.java",
    "*Tests.java",
    "*Test.kt",
    "*Tests.kt",
    "*Spec.kt",
    # C# / .NET
    "*Tests.cs",
    "*Test.cs",
    "*_Tests.cs",
    "*_Test.cs",
]


def collect_polyglot_test_files(
    repo_root: Path,
    *,
    eidos_dir: Path | None = None,
    repo_config: EidosConfig | None = None,
) -> dict[str, str]:
    """Scan the repository for test files across Python, TS/JS, Go, Rust, Java/Kotlin, and .NET/C#."""
    all_tests_content: dict[str, str] = {}
    root = repo_root.resolve()

    if not root.exists():
        return all_tests_content

    eff_eidos = eidos_dir.resolve() if eidos_dir is not None else (root / "eidos")
    cfg = (
        repo_config if repo_config is not None else load_repo_config_with_errors(eidos_dir=eff_eidos, repo_root=root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    pkg_paths = _discover_container_package_paths(eff_eidos) if eff_eidos.is_dir() else None

    if find_git_root(root) is not None:
        tracked_rels = get_tracked_files(root, eidos_dir=eff_eidos, repo_config=cfg)
        if tracked_rels:
            for rel in tracked_rels:
                rel_parts = Path(rel).parts
                if any(d in STANDARD_EXCLUDED_DIRS or d.startswith(".") for d in rel_parts[:-1]):
                    continue
                if is_polyglot_test_file(
                    Path(rel),
                    repo_root=root,
                    package_paths=pkg_paths,
                    eidos_dir=eff_eidos,
                    repo_config=cfg,
                ):
                    try:
                        all_tests_content[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
            return all_tests_content

    nested_roots = set(discover_nested_subproject_roots(root, repo_config=cfg))
    for dirpath, dirnames, filenames in os.walk(root):
        cur = Path(dirpath)
        next_dirs: list[str] = []
        for d in dirnames:
            child = cur / d
            if (
                d in STANDARD_EXCLUDED_DIRS
                or d.startswith(".")
                or child.resolve() in nested_roots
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
            file_path = cur / fn
            rel = str(file_path.relative_to(root))
            norm_rel = rel.replace("\\", "/")
            if ws_exclude and is_excluded_by_config(norm_rel, ws_exclude):
                continue
            if is_polyglot_test_file(
                Path(rel),
                repo_root=root,
                package_paths=pkg_paths,
                eidos_dir=eff_eidos,
                repo_config=cfg,
            ):
                try:
                    all_tests_content[rel] = file_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue

    return all_tests_content


def _discover_container_package_paths(eidos_dir: Path) -> list[str]:
    """Fast scan of container specs for declared package_path prefixes."""
    cnt_dir = eidos_dir / "architecture" / "containers"
    if not cnt_dir.is_dir():
        return []
    pkg_paths: list[str] = []
    for adoc in cnt_dir.glob("*.adoc"):
        with contextlib.suppress(OSError):
            content = adoc.read_text(encoding="utf-8", errors="replace")
            for m in _PACKAGE_PATH_BLOCK_RE.finditer(content):
                inline_val = m.group(1).split("#", 1)[0].strip()
                block_items = m.group(2)
                candidates: list[str] = []
                if inline_val:
                    if inline_val.startswith("[") and inline_val.endswith("]"):
                        candidates.extend(inline_val[1:-1].split(","))
                    else:
                        candidates.append(inline_val)
                if block_items:
                    for line in block_items.splitlines():
                        stripped = line.split("#", 1)[0].strip()
                        if stripped.startswith("-"):
                            candidates.append(stripped[1:].strip())
                for cand in candidates:
                    val = cand.strip().strip("\"'").strip().rstrip("/")
                    if val and val not in pkg_paths:
                        pkg_paths.append(val)
    return pkg_paths


def _is_onboarding_governance_file(parts: list[str]) -> bool:
    """Return True if repo-relative lowercased path parts match an Eidos onboarding governance artifact."""
    if not parts:
        return False
    if len(parts) == 1 and parts[0] in ("agents.md", "claude.md", ".aider.conf.yml"):
        return True
    return (
        len(parts) >= 3
        and parts[0] in (".agents", ".claude", ".aider")
        and parts[1] == "skills"
        and parts[-1] == "skill.md"
    )


def classify_changed_files(
    files: list[str],
    repo_root: Path | None = None,
    eidos_dir: Path | None = None,
    package_paths: Iterable[str] | None = None,
    *,
    repo_config: EidosConfig | None = None,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> ChangedFilesClassification:
    """Classify file paths into code, living specs, deltas, tests, docs, and other."""
    classification = ChangedFilesClassification()

    code_extensions = {
        ".py",
        ".ts",
        ".tsx",
        ".mts",
        ".cts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".css",
        ".scss",
        ".sass",
        ".less",
        ".html",
        ".vue",
        ".svelte",
        ".go",
        ".rs",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".hpp",
        ".cs",
        ".rb",
        ".php",
        ".swift",
        ".kt",
        ".kts",
    }

    effective_root = (repo_root or Path.cwd()).resolve()
    if eidos_dir is not None:
        resolved_eidos = (effective_root / eidos_dir).resolve() if not eidos_dir.is_absolute() else eidos_dir.resolve()
        try:
            eff_eidos = resolved_eidos.relative_to(effective_root)
            eidos_rel_parts = [p.lower() for p in eff_eidos.parts if p not in ("", ".")]
        except ValueError:
            eidos_rel_parts = [p.lower() for p in eidos_dir.parts if p not in ("", ".")]
    else:
        resolved_eidos = (effective_root / "eidos").resolve()
        eidos_rel_parts = ["eidos"]
    prefix_len = len(eidos_rel_parts)

    cfg = (
        repo_config
        if repo_config is not None
        else load_repo_config_with_errors(eidos_dir=resolved_eidos, repo_root=effective_root)[0]
    )
    ws_exclude = cfg.workspace.exclude
    ignore_paths = cfg.drift.ignore_paths

    eff_pkg_paths = (
        list(package_paths) if package_paths is not None else _discover_container_package_paths(resolved_eidos)
    )

    candidate_code_paths: list[str] = []
    parsed_files: list[tuple[str, Path, Path, list[str], bool, list[str], bool, bool, bool, bool]] = []
    for f_str in files:
        norm_f_str = f_str.replace("\\", "/")
        f = Path(norm_f_str)
        if f.is_absolute():
            try:
                rel_f = f.resolve().relative_to(effective_root)
            except ValueError:
                rel_f = f
        else:
            rel_f = f
        rel_str_norm = str(rel_f).replace("\\", "/")
        parts = [p.lower() for p in rel_f.parts]
        sfx = f.suffix.lower()
        if _is_onboarding_governance_file(parts):
            classification.onboarding_files.append(f_str)
        is_in_eidos = prefix_len > 0 and len(parts) >= prefix_len and parts[:prefix_len] == eidos_rel_parts
        sub_parts = parts[prefix_len:] if is_in_eidos else []
        is_repo_config = is_in_eidos and sub_parts == [CONFIG_FILENAME]
        is_eidos_ignored = (
            is_repo_config or f.name == ".gitkeep" or (is_in_eidos and any(p.startswith(".") for p in sub_parts))
        )
        is_eidos_spec = is_in_eidos and not is_repo_config and sfx in {".adoc", ".json", ".yaml", ".yml"}
        is_ws_excluded = bool(ws_exclude and not is_in_eidos and is_excluded_by_config(rel_str_norm, ws_exclude))
        is_test = (
            False
            if is_ws_excluded
            else is_polyglot_test_file(
                rel_f,
                repo_root=effective_root,
                package_paths=eff_pkg_paths,
                eidos_dir=resolved_eidos,
                repo_config=cfg,
            )
        )
        is_doc = sfx in {".md", ".rst"} or (bool(parts and parts[0] == "docs") and sfx in _DOCS_STATIC_EXTENSIONS)
        parsed_files.append(
            (f_str, f, rel_f, parts, is_in_eidos, sub_parts, is_repo_config, is_ws_excluded, is_test, is_doc)
        )

        if (
            not is_eidos_ignored
            and not is_eidos_spec
            and not is_ws_excluded
            and not is_test
            and not is_doc
            and sfx in code_extensions
            and not any(skip in STANDARD_EXCLUDED_DIRS for skip in parts[:-1])
            and not (ignore_paths and is_excluded_by_config(rel_str_norm, ignore_paths))
        ):
            candidate_code_paths.append(rel_str_norm)

    if candidate_code_paths:
        if git_repo_root is not None or source_ref is not None:
            vendored_paths = is_generated_or_vendored(
                effective_root,
                candidate_code_paths,
                git_repo_root=git_repo_root,
                source_ref=source_ref,
            )
        else:
            vendored_paths = is_generated_or_vendored(effective_root, candidate_code_paths)
    else:
        vendored_paths = set()

    for f_str, f, rel_f, parts, is_in_eidos, sub_parts, is_repo_config, is_ws_excluded, is_test, is_doc in parsed_files:
        sfx = f.suffix.lower()
        if is_repo_config or f.name == ".gitkeep" or (is_in_eidos and any(p.startswith(".") for p in sub_parts)):
            classification.other_files.append(f_str)
            continue

        if is_in_eidos and sfx in {".adoc", ".json", ".yaml", ".yml"}:
            if sub_parts and sub_parts[0] == "deltas":
                classification.delta_files.append(f_str)
            elif sub_parts and sub_parts[0] == "memory":
                classification.memory_files.append(f_str)
            else:
                classification.spec_files.append(f_str)
            continue

        if is_ws_excluded:
            classification.other_files.append(f_str)
            continue

        if is_test:
            classification.test_files.append(f_str)
            continue

        if is_doc:
            classification.doc_files.append(f_str)
            continue

        rel_str_norm = str(rel_f).replace("\\", "/")
        if (
            sfx in code_extensions
            and not any(skip in STANDARD_EXCLUDED_DIRS for skip in parts[:-1])
            and not (ignore_paths and is_excluded_by_config(rel_str_norm, ignore_paths))
            and rel_str_norm not in vendored_paths
            and str(rel_f) not in vendored_paths
        ):
            classification.code_files.append(f_str)
            continue

        classification.other_files.append(f_str)

    return classification


def map_code_to_components(
    eidos_dir: Path, code_files: list[str], repo_root: Path | None = None
) -> list[tuple[str, str, str]]:
    """Map changed code files to living component specifications (returns list of (code_file, cmp_id, cmp_spec_path))."""
    if not eidos_dir.exists():
        return []

    from eidos.core.index.graph_index import get_architectural_index

    idx = get_architectural_index(repo_root=repo_root, eidos_dir=eidos_dir)
    components = idx.get_components()

    mappings: list[tuple[str, str, str]] = []
    for cf in code_files:
        matched = False
        matches = idx.resolve_symbol_or_path(cf)
        for m in matches:
            if m.get("type") in ("tech/container", "tech/component"):
                mappings.append((cf, m["entity_id"], m["file_path"]))
                matched = True
                break

        if not matched:
            best_score = 0
            best_match: tuple[str, str, str] | None = None
            for c in components:
                cid = c.get("id", "")
                path = c.get("file_path", "")
                owned = extract_entity_paths(c)
                if owned:
                    is_match, score = matches_owned_paths(cf, owned)
                    if is_match and score > best_score:
                        best_score = score
                        best_match = (cf, cid, str(path))
            if best_match is not None:
                mappings.append(best_match)

    return mappings


def batch_read_git_blobs(
    repo_root: Path,
    object_specs: Iterable[tuple[str, str]],
) -> dict[tuple[str, str], str | None]:
    """Read multiple (ref, rel_path) blobs in a single `git cat-file --batch` pipe."""
    repo = repo_root.resolve()
    git_root = find_git_root(repo)
    rel_prefix = ""
    if git_root is not None and repo != git_root and repo.is_relative_to(git_root):
        rel_prefix = str(repo.relative_to(git_root)).replace("\\", "/").strip("/")

    unique_specs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    results: dict[tuple[str, str], str | None] = {}
    for ref, raw_path in object_specs:
        if not isinstance(ref, str) or not isinstance(raw_path, str):
            continue
        if not is_safe_git_ref(ref) or any(ch in raw_path for ch in ("\n", "\r", "\x00")):
            results[(ref, raw_path)] = None
            continue
        norm_rel = raw_path.replace("\\", "/")
        key = (ref, norm_rel)
        results.setdefault(key, None)
        if norm_rel and key not in seen:
            seen.add(key)
            unique_specs.append(key)

    if not unique_specs:
        return results

    def _to_git_rel(rel: str) -> str:
        clean = rel.lstrip("/")
        if rel_prefix:
            return f"{rel_prefix}/{clean}"
        return clean

    stdin_bytes = "".join(f"{ref}:{_to_git_rel(rel)}\n" for ref, rel in unique_specs).encode("utf-8")
    try:
        res = subprocess.run(
            ["git", "-c", "core.quotePath=false", "cat-file", "--batch"],
            cwd=git_root or repo,
            input=stdin_bytes,
            capture_output=True,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return results
        out = res.stdout
        pos = 0
        out_len = len(out)
        for key in unique_specs:
            if pos >= out_len:
                break
            nl_idx = out.find(b"\n", pos)
            if nl_idx == -1:
                break
            header = out[pos:nl_idx].decode("utf-8", errors="replace")
            pos = nl_idx + 1
            if header.endswith((" missing", " ambiguous", " excluded")) or not header:
                continue
            parts = header.rsplit(" ", 2)
            if len(parts) < 3 or not parts[2].isdigit():
                continue
            obj_type = parts[1]
            size = int(parts[2])
            blob_bytes = out[pos : pos + size]
            pos += size + 1
            if obj_type == "blob":
                results[key] = blob_bytes.decode("utf-8", errors="replace")
    except OSError:
        pass
    return results


def _get_files_versions_batch(
    repo_root: Path,
    rel_paths: Iterable[str],
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    merge_base: str | None = None,
) -> dict[str, tuple[str | None, str | None]]:
    """Retrieve {rel_path: (old_content, new_content)} for multiple files in a single git cat-file --batch pass."""
    path_list = list(dict.fromkeys(rel_paths))
    if not path_list:
        return {}
    repo = repo_root.resolve()
    norm_map = {rp: rp.replace("\\", "/") for rp in path_list}

    if uncommitted:
        blobs = batch_read_git_blobs(repo, [("HEAD", norm_rel) for norm_rel in norm_map.values()])
        out: dict[str, tuple[str | None, str | None]] = {}
        for rp, norm_rel in norm_map.items():
            old_content = blobs.get(("HEAD", norm_rel))
            abs_p = repo / norm_rel
            new_content = None
            if abs_p.exists() and abs_p.is_file():
                with contextlib.suppress(OSError):
                    new_content = abs_p.read_text(encoding="utf-8", errors="replace")
            out[rp] = (old_content, new_content)
        return out

    _validate_git_ref(head_ref, label="head Git reference")
    if base_ref is not None:
        _validate_git_ref(base_ref, label="base Git reference")
    if merge_base is not None and (merge_base != "" or base_ref is None):
        _validate_git_ref(merge_base, label="merge-base Git reference")

    baseline_ref = merge_base
    if not baseline_ref:
        if base_ref:
            baseline_ref = _resolve_merge_base(repo, base_ref, head_ref, fail_loudly=True)
        else:
            _, baseline_ref, fell_back = _resolve_base_and_merge_base(repo, None, head_ref)
            if fell_back or not baseline_ref:
                return dict.fromkeys(path_list, (None, None))

    if not baseline_ref:
        return dict.fromkeys(path_list, (None, None))

    requests: list[tuple[str, str]] = []
    for norm_rel in norm_map.values():
        requests.append((baseline_ref, norm_rel))
        requests.append((head_ref, norm_rel))
    blobs = batch_read_git_blobs(repo, requests)
    return {
        rp: (blobs.get((baseline_ref, norm_rel)), blobs.get((head_ref, norm_rel))) for rp, norm_rel in norm_map.items()
    }


def _get_file_versions(
    repo_root: Path,
    rel_path: str,
    base_ref: str | None = None,
    head_ref: str = "HEAD",
    uncommitted: bool = False,
    merge_base: str | None = None,
) -> tuple[str | None, str | None]:
    """Retrieve (old_content, new_content) for a modified file to evaluate structural AST diffs."""
    return _get_files_versions_batch(
        repo_root,
        [rel_path],
        base_ref=base_ref,
        head_ref=head_ref,
        uncommitted=uncommitted,
        merge_base=merge_base,
    ).get(rel_path, (None, None))
