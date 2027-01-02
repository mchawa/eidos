"""Local Git context resolution and 4-step Closest Merge-Base Snapshot Selection (CMP-REMOTE-SNAPSHOT-PULL).

Implements the snapshot fallback selection rules of the external ``eidos-factory`` ``api-index``
wire contract (``CTR-API-INDEX``), distinguishing schema-incompatible misses from vanished
schema-compatible candidate exhaustion.
"""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.remote.config import (
    _COMMIT_SHA_RE,
    _DEFAULT_BASE_REFS,
    _MAX_FIRST_PARENT_COMMITS,
    LocalGitContext,
    SnapshotSelection,
)
from eidos.core.workspace.project import (
    find_git_root,
    is_safe_git_ref,
    is_shallow_git_repository,
    read_git_head_sha,
    resolve_git_dirs,
)


def _run_git_stdout(git_root: Path, args: Sequence[str], *, timeout: float = 10.0) -> str | None:
    """Run a read-only Git command under ``git_root`` and return stripped stdout on exit 0, else ``None``."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        res = subprocess.run(
            ["git", "-C", str(git_root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    return None


def _read_shallow_graft_shas(git_root: Path) -> set[str]:
    """Read lowercased shallow boundary commit OIDs from ``.git/shallow`` (if present)."""
    dirs = resolve_git_dirs(git_root)
    if dirs is None:
        return set()
    roots: set[str] = set()
    for base_dir in dict.fromkeys(dirs):
        shallow_file = base_dir / "shallow"
        if not shallow_file.is_file():
            continue
        with contextlib.suppress(OSError):
            for line in shallow_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                tok = line.strip().lower()
                if _COMMIT_SHA_RE.fullmatch(tok):
                    roots.add(tok)
    return roots


def _git_commit_exists(git_root: Path, ref: str) -> bool:
    if not is_safe_git_ref(ref):
        return False
    peeled = ref if ref.endswith("^{commit}") else f"{ref}^{{commit}}"
    out = _run_git_stdout(git_root, ["rev-parse", "--verify", "--quiet", "--end-of-options", peeled])
    return bool(out and _COMMIT_SHA_RE.fullmatch(out))


def resolve_local_git_context(
    repo_root: Path,
    *,
    branch: str | None = None,
    base_ref_hint: str | None = None,
) -> LocalGitContext:
    """Resolve local ``merge_base``, default branch, first-parent ancestry, and shallow-clone status."""
    git_root = find_git_root(repo_root)
    if git_root is None:
        return LocalGitContext(
            git_root=None,
            default_branch=branch,
            base_ref=None,
            head_sha=None,
            merge_base=None,
            first_parent_ancestors=(),
            is_shallow=False,
            history_truncated=True,
        )

    is_shallow = is_shallow_git_repository(git_root)
    shallow_grafts = _read_shallow_graft_shas(git_root) if is_shallow else set()
    head_sha = read_git_head_sha(git_root)

    candidate_refs: list[str] = []
    detected_branch: str | None = branch
    if branch is not None:
        candidate_refs.extend((f"origin/{branch}", branch))
    else:
        origin_head = _run_git_stdout(git_root, ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"])
        if origin_head and is_safe_git_ref(origin_head):
            candidate_refs.append(origin_head)
            if origin_head.startswith("origin/"):
                detected_branch = origin_head[len("origin/") :]
        if base_ref_hint and is_safe_git_ref(base_ref_hint):
            candidate_refs.append(base_ref_hint)
        candidate_refs.extend(_DEFAULT_BASE_REFS)

    chosen_base_ref: str | None = None
    for cand in dict.fromkeys(candidate_refs):
        if _git_commit_exists(git_root, cand):
            chosen_base_ref = cand
            if detected_branch is None:
                detected_branch = cand[len("origin/") :] if cand.startswith("origin/") else cand
            break

    merge_base: str | None = None
    if chosen_base_ref is not None and head_sha is not None:
        mb_out = _run_git_stdout(git_root, ["merge-base", "--end-of-options", "HEAD", chosen_base_ref])
        if mb_out and _COMMIT_SHA_RE.fullmatch(mb_out):
            merge_base = mb_out.lower()

    ancestors: tuple[str, ...] = ()
    history_truncated = False
    if merge_base is not None:
        rev_out = _run_git_stdout(
            git_root,
            [
                "rev-list",
                "--first-parent",
                "--skip=1",
                f"--max-count={_MAX_FIRST_PARENT_COMMITS}",
                "--end-of-options",
                merge_base,
            ],
            timeout=15.0,
        )
        if rev_out:
            parsed_ancs = [
                line.strip().lower() for line in rev_out.splitlines() if _COMMIT_SHA_RE.fullmatch(line.strip())
            ]
            ancestors = tuple(parsed_ancs)
            if len(parsed_ancs) >= _MAX_FIRST_PARENT_COMMITS:
                history_truncated = True
        if is_shallow and (
            not ancestors or merge_base in shallow_grafts or (ancestors and ancestors[-1] in shallow_grafts)
        ):
            history_truncated = True
    elif is_shallow:
        history_truncated = True

    return LocalGitContext(
        git_root=git_root,
        default_branch=detected_branch,
        base_ref=chosen_base_ref,
        head_sha=head_sha,
        merge_base=merge_base,
        first_parent_ancestors=ancestors,
        is_shallow=is_shallow,
        history_truncated=history_truncated,
    )


def select_closest_snapshot(
    available_snapshots: Sequence[Mapping[str, Any]],
    *,
    schema_version: str,
    merge_base: str | None,
    first_parent_ancestors: Sequence[str] = (),
    is_shallow: bool = False,
    history_truncated: bool = False,
    exclude_shas: Sequence[str] = (),
) -> SnapshotSelection:
    """Select the closest compatible retained snapshot implementing the 4-step Closest Merge-Base Algorithm.

    Expects ``available_snapshots`` ordered newest -> oldest (matching external ``eidos-factory`` ``api-index``).
    Distinguishes zero schema-compatible candidates (``strategy="no_compatible_schema"``) from
    exhausted schema-compatible candidates that were excluded after failing with ``404``
    (``strategy="all_candidates_exhausted"``).
    """
    excluded = {s.strip().lower() for s in exclude_shas if isinstance(s, str) and s.strip()}
    compatible: list[dict[str, Any]] = []
    by_sha: dict[str, dict[str, Any]] = {}
    excluded_compatible_shas: set[str] = set()
    for entry in available_snapshots:
        if not isinstance(entry, Mapping):
            continue
        entry_schema = str(entry.get("schema_version") or "").strip()
        raw_sha = str(entry.get("commit_sha") or "").strip()
        if entry_schema != schema_version or not _COMMIT_SHA_RE.fullmatch(raw_sha):
            continue
        sha_lower = raw_sha.lower()
        if sha_lower in excluded:
            excluded_compatible_shas.add(sha_lower)
            continue
        if sha_lower in by_sha:
            continue
        item = dict(entry)
        item["commit_sha"] = sha_lower
        compatible.append(item)
        by_sha[sha_lower] = item

    total_candidates = len(available_snapshots)
    excluded_compatible = len(excluded_compatible_shas)
    if not compatible:
        strategy = "all_candidates_exhausted" if excluded_compatible > 0 else "no_compatible_schema"
        return SnapshotSelection(
            commit_sha=None,
            strategy=strategy,
            compatible_count=0,
            total_candidates=total_candidates,
            matched_snapshot=None,
            excluded_compatible_count=excluded_compatible,
        )

    norm_mb = merge_base.strip().lower() if isinstance(merge_base, str) and merge_base.strip() else None

    # 1. Exact merge_base match (applies even on shallow clones with truncated ancestry).
    if norm_mb is not None and norm_mb in by_sha:
        matched = by_sha[norm_mb]
        return SnapshotSelection(
            commit_sha=matched["commit_sha"],
            strategy="exact_match",
            compatible_count=len(compatible),
            total_candidates=total_candidates,
            matched_snapshot=matched,
            excluded_compatible_count=excluded_compatible,
        )

    # 2. Newest cached ancestor along first-parent history of merge_base.
    if norm_mb is not None and first_parent_ancestors:
        for anc in first_parent_ancestors:
            anc_lower = anc.strip().lower()
            if anc_lower in by_sha:
                matched = by_sha[anc_lower]
                return SnapshotSelection(
                    commit_sha=matched["commit_sha"],
                    strategy="newest_cached_ancestor",
                    compatible_count=len(compatible),
                    total_candidates=total_candidates,
                    matched_snapshot=matched,
                    excluded_compatible_count=excluded_compatible,
                )

    # 4. Shallow-clone / unavailable-history fallback: newest compatible retained snapshot.
    if norm_mb is None or (is_shallow and (not first_parent_ancestors or history_truncated)):
        newest = compatible[0]
        return SnapshotSelection(
            commit_sha=newest["commit_sha"],
            strategy="shallow_clone_fallback",
            compatible_count=len(compatible),
            total_candidates=total_candidates,
            matched_snapshot=newest,
            excluded_compatible_count=excluded_compatible,
        )

    # 3. Stale branch strictly older than all retained snapshots: oldest compatible retained snapshot.
    oldest = compatible[-1]
    return SnapshotSelection(
        commit_sha=oldest["commit_sha"],
        strategy="oldest_compatible_retained",
        compatible_count=len(compatible),
        total_candidates=total_candidates,
        matched_snapshot=oldest,
        excluded_compatible_count=excluded_compatible,
    )
