"""Team operational memory freshness evaluation and secondary budgeted context attachment (CMP-TIERED-CONTEXT-COMPRESSOR)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import sqlite3
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import _GLOB_EXCLUDED_DIRS
from eidos.core.index.graph.fts_query import execute_fts_query
from eidos.core.index.graph.storage import (
    _resolve_conn_db_path,
    is_conn_read_only,
    iter_sqlite_chunks,
    load_memory_freshness_cache,
    parse_json_dict,
    save_memory_freshness_cache,
)
from eidos.core.spec.parser import scan_markdown_h2_sections
from eidos.core.workspace.config import EidosConfig, load_repo_config_with_errors
from eidos.core.workspace.project import (
    _safe_rel_parts,
    _safe_resolve_or_none,
    expand_brace_globs,
    find_git_root,
    is_safe_git_ref,
    match_path_pattern,
    normalize_rel_path,
    read_git_head_sha,
    resolve_git_dirs,
)
from eidos.core.workspace.project_globs import (
    glob_with_literal_brackets as _glob_with_literal_brackets,
)
from eidos.core.workspace.project_globs import (
    has_glob_magic as _has_glob_magic,
)
from eidos.core.workspace.project_globs import (
    has_wildcard_glob as _has_wildcard_glob,
)
from eidos.core.workspace.project_globs import (
    is_char_class_bracket_segment as _is_char_class_bracket_segment,
)

DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD = 20

# Per-tier (max_anchored, max_global) caps calibrated in EXP-2026-012 Spike 2.
MEMORY_TIER_CAPS: dict[str, tuple[int, int]] = {
    "anchor": (2, 0),
    "guardrails": (3, 2),
    "deep": (5, 3),
}

_FRESHNESS_ORDER: dict[str, int] = {
    "fresh": 0,
    "unverifiable": 1,
    "stale": 2,
    "expired": 3,
}

_HEX_OID_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")
_FRONTMATTER_RE = re.compile(r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)

_scan_memory_h2_sections = scan_markdown_h2_sections


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", *args],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError:
        return subprocess.CompletedProcess(["git", *args], 127, "", "")


def _resolve_git_head_sha(repo_root: Path, *, head_ref: str = "HEAD") -> str:
    """Resolve repository Git commit SHA delegating to ``project.read_git_head_sha``."""
    return read_git_head_sha(repo_root, ref=head_ref) or ""


def _compute_memory_digest(
    frontmatter: dict[str, Any],
    *,
    commit_drift_threshold: int = DEFAULT_MEMORY_COMMIT_DRIFT_THRESHOLD,
) -> str:
    """Compute a stable SHA-256 digest over freshness-relevant memory frontmatter fields and threshold."""
    payload = {
        "freshness_algo": 3,
        "targets": frontmatter.get("targets") or {},
        "verified_at": frontmatter.get("verified_at"),
        "verified_commit": frontmatter.get("verified_commit"),
        "expires_at": frontmatter.get("expires_at"),
        "status": frontmatter.get("status"),
        "promoted_to": frontmatter.get("promoted_to"),
        "commit_drift_threshold": int(commit_drift_threshold),
    }
    raw = orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)
    return hashlib.sha256(raw).hexdigest()[:16]


def extract_memory_sections(raw_text: str) -> dict[str, str]:
    """Extract compact ``guidance`` and ``why`` sections from an ``agent/memory`` Markdown document."""
    if not raw_text:
        return {}
    body = _FRONTMATTER_RE.sub("", raw_text, count=1)
    scanned, has_h2 = _scan_memory_h2_sections(body)
    if not has_h2 or not scanned:
        return {}
    sections: dict[str, str] = {}
    for heading_orig, raw_content in scanned:
        heading = heading_orig.lower()
        content = re.sub(r"\s+", " ", raw_content).strip()
        if not content:
            continue
        if heading == "guidance" and "guidance" not in sections:
            sections["guidance"] = content
        elif heading in ("why", "rationale", "context") and "why" not in sections:
            sections["why"] = content
    return sections


def _normalize_target_path(raw: str) -> str:
    return normalize_rel_path(raw, strip_leading_slash=False, strip_trailing_slash=True)


def _is_unsafe_rel_path(norm: str) -> bool:
    return not norm or norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":") or ".." in norm.split("/")


def _extract_target_lists(frontmatter: dict[str, Any]) -> tuple[list[str], list[str]]:
    raw_targets = frontmatter.get("targets")
    targets = raw_targets if isinstance(raw_targets, dict) else {}
    raw_entities = targets.get("entities")
    raw_paths = targets.get("paths")
    entities = (
        [str(e).strip() for e in raw_entities if isinstance(e, str) and e.strip()]
        if isinstance(raw_entities, list)
        else []
    )
    paths = (
        [str(p).strip() for p in raw_paths if isinstance(p, str) and p.strip()] if isinstance(raw_paths, list) else []
    )
    return entities, paths


def _check_target_paths(repo_root: Path, raw_paths: list[str]) -> tuple[list[str], list[str]]:
    """Verify target paths/globs on disk and return ``(missing_paths, git_pathspecs)``."""
    resolved_root = repo_root.resolve()
    missing_paths: list[str] = []
    git_pathspecs: list[str] = []
    seen_specs: set[str] = set()

    for raw_pat in raw_paths:
        if not isinstance(raw_pat, str) or not raw_pat.strip():
            continue
        norm_pat = _normalize_target_path(raw_pat)
        if _is_unsafe_rel_path(norm_pat):
            missing_paths.append(raw_pat.strip())
            continue
        variants = expand_brace_globs(norm_pat)
        pat_matched = False
        for var in variants:
            if _is_unsafe_rel_path(var):
                continue
            target_abs = resolved_root / var
            resolved_target = _safe_resolve_or_none(target_abs)
            if (
                resolved_target is not None
                and resolved_target.exists()
                and (resolved_target == resolved_root or resolved_target.is_relative_to(resolved_root))
            ):
                pat_matched = True
                sp = f":(literal){var}" if _has_glob_magic(var) else var
                if sp not in seen_specs:
                    seen_specs.add(sp)
                    git_pathspecs.append(sp)
                continue
            if _has_wildcard_glob(var) or any(_is_char_class_bracket_segment(seg) for seg in var.split("/")):
                matched_any = False
                glob_candidates, eff_glob = _glob_with_literal_brackets(resolved_root, var)
                for candidate in glob_candidates:
                    rel_parts = _safe_rel_parts(candidate, resolved_root)
                    if not rel_parts or any(part in _GLOB_EXCLUDED_DIRS for part in rel_parts):
                        continue
                    matched_any = True
                    break
                if matched_any:
                    pat_matched = True
                    sp = f":(glob){eff_glob}"
                    if sp not in seen_specs:
                        seen_specs.add(sp)
                        git_pathspecs.append(sp)
        if not pat_matched:
            missing_paths.append(raw_pat.strip())

    return missing_paths, git_pathspecs


def _check_instant_freshness_with_pathspecs(
    repo_root: Path,
    frontmatter: dict[str, Any],
    catalog_ids: set[str],
    effective_today: date,
) -> tuple[tuple[str, str] | None, list[str]]:
    """Evaluate instant in-memory / stat freshness checks and return resolved ``git_pathspecs`` on a single filesystem pass."""
    expires_raw = frontmatter.get("expires_at")
    if isinstance(expires_raw, str) and expires_raw.strip():
        exp_str = expires_raw.strip()
        with contextlib.suppress(ValueError):
            if date.fromisoformat(exp_str) < effective_today:
                return ("expired", f"expired on {exp_str} (today is {effective_today.isoformat()})"), []

    target_entities, raw_paths = _extract_target_lists(frontmatter)
    missing_entities = [eid for eid in target_entities if eid not in catalog_ids]
    if missing_entities:
        return ("stale", f"missing target entity ID(s): {', '.join(missing_entities)}"), []

    if not raw_paths:
        return ("fresh", "no path anchors; entity anchors and TTL valid"), []

    missing_paths, git_pathspecs = _check_target_paths(repo_root, raw_paths)
    if missing_paths:
        return ("stale", f"missing target path(s): {', '.join(missing_paths)}"), []

    return None, git_pathspecs


def _compute_git_head_cache_key(git_cwd: Path, head_sha: str) -> str:
    """Return ``head_sha`` augmented with ``.git/shallow`` mtime/size when shallow so unshallowing invalidates cached verdicts."""
    if not head_sha:
        return ""
    git_root = find_git_root(git_cwd)
    if git_root is None:
        return head_sha
    git_entry = git_root / ".git"
    git_dir = git_entry
    if git_entry.is_file():
        with contextlib.suppress(OSError):
            lines = git_entry.read_text(encoding="utf-8", errors="ignore").splitlines()
            first_ln = lines[0].strip() if lines else ""
            if first_ln.lower().startswith("gitdir:"):
                raw_gd = first_ln.split(":", 1)[1].strip()
                git_dir = Path(raw_gd) if os.path.isabs(raw_gd) else (git_root / raw_gd).resolve()
    shallow_candidates = [git_dir / "shallow"]
    commondir_file = git_dir / "commondir"
    if commondir_file.is_file():
        with contextlib.suppress(OSError):
            raw_cd = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
            if raw_cd:
                common_dir = Path(raw_cd) if os.path.isabs(raw_cd) else (git_dir / raw_cd).resolve()
                shallow_candidates.insert(0, common_dir / "shallow")
    for shallow_file in shallow_candidates:
        try:
            st = shallow_file.stat()
            return f"{head_sha}|shallow:{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            continue
    return head_sha


def _resolve_memory_config(
    repo_root: Path,
    eidos_dir: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    db_path: Path | None = None,
) -> EidosConfig:
    """Resolve optional repository configuration for memory freshness thresholds and context caps."""
    effective_eidos = eidos_dir
    if effective_eidos is None:
        resolved_db = db_path
        if resolved_db is None and conn is not None:
            resolved_db = _resolve_conn_db_path(conn, None)
        if resolved_db is not None and resolved_db.parent.name == ".cache":
            effective_eidos = resolved_db.parent.parent
    cfg, _ = load_repo_config_with_errors(eidos_dir=effective_eidos, repo_root=repo_root)
    return cfg


def _read_shallow_roots(git_cwd: Path) -> set[str]:
    """Return lowercased shallow boundary commit OIDs from ``.git/shallow`` (standard or linked worktree)."""
    dirs = resolve_git_dirs(git_cwd)
    if dirs is None:
        return set()
    git_dir, common_dir = dirs
    roots: set[str] = set()
    for base_dir in dict.fromkeys((common_dir, git_dir)):
        shallow_file = base_dir / "shallow"
        if not shallow_file.is_file():
            continue
        with contextlib.suppress(OSError):
            for line in shallow_file.read_text(encoding="utf-8", errors="ignore").splitlines():
                oid = line.strip().lower()
                if _HEX_OID_RE.match(oid):
                    roots.add(oid)
    return roots


def _resolve_git_context_and_prefix(
    repo_root: Path,
    eidos_dir: Path | None,
    git_repo_root: Path | None,
) -> tuple[Path, str, bool]:
    """Return ``(git_cwd, subproject_rel_prefix, is_external_snapshot)`` for Git freshness commands."""
    raw_anchor = git_repo_root if git_repo_root is not None else repo_root
    actual_git = find_git_root(raw_anchor)
    git_cwd = actual_git if actual_git is not None else raw_anchor
    git_res = _safe_resolve_or_none(git_cwd)
    repo_res = _safe_resolve_or_none(repo_root)
    if git_res is None:
        return git_cwd, "", False

    if repo_res is not None:
        repo_parts = _safe_rel_parts(repo_res, git_res)
        if repo_parts is not None:
            return git_cwd, "/".join(repo_parts), False

    if git_repo_root is not None:
        gr_res = _safe_resolve_or_none(git_repo_root)
        if gr_res is not None:
            gr_parts = _safe_rel_parts(gr_res, git_res)
            if gr_parts:
                return git_cwd, "/".join(gr_parts), True

    if eidos_dir is not None and eidos_dir.is_absolute():
        ed_res = _safe_resolve_or_none(eidos_dir)
        if ed_res is not None:
            ed_parts = _safe_rel_parts(ed_res, git_res)
            if ed_parts and len(ed_parts) >= 2:
                return git_cwd, "/".join(ed_parts[:-1]), True

    return git_cwd, "", True


def _prefix_git_pathspec(pathspec: str, sub_prefix: str) -> str:
    """Prefix a subproject-relative Git pathspec with ``sub_prefix`` relative to the enclosing Git root."""
    clean_prefix = sub_prefix.strip("/")
    if not clean_prefix:
        return pathspec
    if pathspec.startswith(":(literal)"):
        return f":(literal){clean_prefix}/{pathspec[len(':(literal)') :]}"
    if pathspec.startswith(":(glob)"):
        esc_prefix = re.sub(r"([*?\[\]])", r"[\1]", clean_prefix)
        return f":(glob){esc_prefix}/{pathspec[len(':(glob)') :]}"
    joined = f"{clean_prefix}/{pathspec}"
    return f":(literal){joined}" if (_has_glob_magic(joined) or joined.startswith(":")) else joined


def _resolve_squash_merge_baseline_with_prefix(
    git_cwd: Path,
    repo_root: Path,
    eidos_dir: Path | None,
    v_commit: str,
    head_ref: str,
    *,
    sub_prefix: str = "",
    is_external_snapshot: bool = False,
) -> tuple[str | None, str]:
    """Resolve an unreachable ``verified_commit`` under ``eidos/memory/`` and return ``(intro_sha, eff_sub_prefix)``."""
    if not _HEX_OID_RE.match(v_commit) or not is_safe_git_ref(head_ref):
        return None, sub_prefix
    git_cwd_res = _safe_resolve_or_none(git_cwd)
    repo_res = _safe_resolve_or_none(repo_root)
    if eidos_dir is None:
        effective_eidos = repo_root / "eidos"
    elif eidos_dir.is_absolute():
        effective_eidos = eidos_dir
    else:
        repo_rel_cand = repo_root / eidos_dir
        cwd_res = _safe_resolve_or_none(eidos_dir)
        if (
            not repo_rel_cand.exists()
            and cwd_res is not None
            and repo_res is not None
            and _safe_rel_parts(cwd_res, repo_res)
        ):
            effective_eidos = cwd_res
        else:
            effective_eidos = repo_rel_cand
    mem_dir_res = _safe_resolve_or_none(effective_eidos / "memory")
    if mem_dir_res is None:
        return None, sub_prefix
    git_rel_parts = _safe_rel_parts(mem_dir_res, git_cwd_res) if git_cwd_res is not None else None
    if git_rel_parts:
        mem_dir_rel = "/".join(git_rel_parts)
    else:
        repo_rel_parts = _safe_rel_parts(mem_dir_res, repo_res) if repo_res is not None else None
        if not repo_rel_parts:
            return None, sub_prefix
        base_mem_rel = "/".join(repo_rel_parts)
        clean_sub = sub_prefix.strip("/")
        mem_dir_rel = f"{clean_sub}/{base_mem_rel}" if clean_sub else base_mem_rel

    mem_pathspec = (
        f":(literal){mem_dir_rel}" if (_has_glob_magic(mem_dir_rel) or mem_dir_rel.startswith(":")) else mem_dir_rel
    )

    def _query_intro(pathspec: str) -> str | None:
        res = _run_git(
            git_cwd,
            "log",
            "--no-show-signature",
            "--format=%H %P",
            "--reverse",
            "-i",
            f"-S{v_commit}",
            head_ref,
            "--",
            pathspec,
        )
        if res.returncode != 0:
            return None
        lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
        if not lines:
            return None
        parts = lines[0].split()
        intro_sha = parts[0].lower()
        has_parent = len(parts) >= 2
        if not has_parent or not _HEX_OID_RE.match(intro_sha):
            return None
        if intro_sha in _read_shallow_roots(git_cwd):
            return None
        return intro_sha

    intro_sha = _query_intro(mem_pathspec)
    if intro_sha is not None:
        return intro_sha, sub_prefix

    if is_external_snapshot and not sub_prefix.strip("/"):
        esc_mem = re.sub(r"([*?\[\]])", r"[\1]", mem_dir_rel)
        glob_spec = f":(glob)**/{esc_mem}/**"
        intro_sha = _query_intro(glob_spec)
        if intro_sha is not None:
            inferred_sub = ""
            show_res = _run_git(
                git_cwd,
                "-c",
                "core.quotePath=false",
                "show",
                "--no-show-signature",
                "--format=",
                "--name-only",
                "-i",
                f"-S{v_commit}",
                intro_sha,
                "--",
                glob_spec,
            )
            marker = f"/{mem_dir_rel}/"
            if show_res.returncode == 0:
                for raw_ln in show_res.stdout.splitlines():
                    ln = raw_ln.strip().replace("\\", "/")
                    pos = ln.find(marker)
                    if pos > 0:
                        inferred_sub = ln[:pos].strip("/")
                        break
            return intro_sha, inferred_sub
    return None, sub_prefix


def _resolve_squash_merge_baseline(
    git_cwd: Path,
    repo_root: Path,
    eidos_dir: Path | None,
    v_commit: str,
    head_ref: str,
    *,
    sub_prefix: str = "",
    is_external_snapshot: bool = False,
) -> str | None:
    """Resolve an unreachable ``verified_commit`` to the earliest reachable commit introducing it under ``eidos/memory/``.

    Handles squash-merged and rebased PRs whose ``verified_commit`` captured an ephemeral branch SHA.
    Rejects root commits and ``.git/shallow`` graft boundaries so shallow clones stay honestly ``unverifiable``.
    """
    intro_sha, _ = _resolve_squash_merge_baseline_with_prefix(
        git_cwd,
        repo_root,
        eidos_dir,
        v_commit,
        head_ref,
        sub_prefix=sub_prefix,
        is_external_snapshot=is_external_snapshot,
    )
    return intro_sha


def evaluate_memory_freshness(
    repo_root: Path,
    frontmatter: dict[str, Any],
    catalog_ids: set[str],
    *,
    today: date | None = None,
    head_sha: str | None = None,
    commit_drift_threshold: int | None = None,
    eidos_dir: Path | None = None,
    git_repo_root: Path | None = None,
    head_ref: str = "HEAD",
    _precomputed_pathspecs: list[str] | None = None,
) -> tuple[str, str]:
    """Deterministically evaluate freshness for a single ``agent/memory`` entry.

    Returns ``(freshness, reason)`` where ``freshness`` is one of
    ``'fresh'``, ``'stale'``, ``'expired'``, or ``'unverifiable'``.
    """
    effective_threshold = (
        commit_drift_threshold
        if commit_drift_threshold is not None
        else _resolve_memory_config(repo_root, eidos_dir).memory.commit_drift_threshold
    )
    effective_today = today or date.today()
    if _precomputed_pathspecs is not None:
        git_pathspecs = _precomputed_pathspecs
    else:
        instant, git_pathspecs = _check_instant_freshness_with_pathspecs(
            repo_root, frontmatter, catalog_ids, effective_today
        )
        if instant is not None:
            return instant

    v_commit_raw = frontmatter.get("verified_commit")
    v_commit = str(v_commit_raw).strip() if isinstance(v_commit_raw, str) and v_commit_raw.strip() else ""
    v_at = str(frontmatter.get("verified_at") or "").strip()

    git_cwd, sub_prefix, is_external_snapshot = _resolve_git_context_and_prefix(repo_root, eidos_dir, git_repo_root)
    effective_head = _resolve_git_head_sha(git_cwd, head_ref=head_ref) if head_sha is None else head_sha
    if not effective_head:
        return "unverifiable", f"no Git HEAD commit available (last verified {v_at})"

    if not v_commit or not is_safe_git_ref(v_commit) or not is_safe_git_ref(head_ref):
        return "unverifiable", f"verified_commit not recorded (last verified {v_at})"

    baseline_commit = v_commit
    resolved_suffix = ""
    anc_res = _run_git(git_cwd, "merge-base", "--is-ancestor", "--end-of-options", v_commit, head_ref)
    if anc_res.returncode != 0:
        fallback_sha, sub_prefix = _resolve_squash_merge_baseline_with_prefix(
            git_cwd,
            repo_root,
            eidos_dir,
            v_commit,
            head_ref,
            sub_prefix=sub_prefix,
            is_external_snapshot=is_external_snapshot,
        )
        if fallback_sha is None:
            return (
                "unverifiable",
                f"verified_commit {v_commit[:7]} unreachable from {head_ref} (shallow clone, squash-merge, or rebase); last verified {v_at}",
            )
        baseline_commit = fallback_sha
        resolved_suffix = f" (resolved from {v_commit[:7]})"

    prefixed_pathspecs = [_prefix_git_pathspec(sp, sub_prefix) for sp in git_pathspecs]
    cnt_res = _run_git(git_cwd, "rev-list", "--count", f"{baseline_commit}..{head_ref}", "--", *prefixed_pathspecs)
    if cnt_res.returncode == 0 and cnt_res.stdout.strip().isdigit():
        n_commits = int(cnt_res.stdout.strip())
        if n_commits >= effective_threshold:
            return (
                "stale",
                f"{n_commits} commits modified target path(s) since {baseline_commit[:7]}{resolved_suffix} (threshold {effective_threshold})",
            )
        return "fresh", f"{n_commits} commit(s) on target path(s) since {baseline_commit[:7]}{resolved_suffix}"

    return "unverifiable", f"could not compute commit distance from {baseline_commit[:7]}"


def resolve_memory_freshness_batch(
    repo_root: Path,
    memories: list[tuple[str, dict[str, Any]]],
    catalog_ids: set[str],
    *,
    conn: sqlite3.Connection | None = None,
    db_path: Path | None = None,
    today: date | None = None,
    commit_drift_threshold: int | None = None,
    eidos_dir: Path | None = None,
    git_repo_root: Path | None = None,
    head_ref: str = "HEAD",
    persist_cache: bool | None = None,
) -> dict[str, tuple[str, str]]:
    """Resolve freshness verdicts for a batch of memories backed by ``memory_freshness_cache``."""
    if not memories:
        return {}

    effective_db_path = (
        db_path if db_path is not None else (_resolve_conn_db_path(conn, None) if conn is not None else None)
    )
    effective_eidos = (
        eidos_dir
        if eidos_dir is not None
        else (
            effective_db_path.parent.parent
            if effective_db_path is not None and effective_db_path.parent.name == ".cache"
            else None
        )
    )
    effective_threshold = (
        commit_drift_threshold
        if commit_drift_threshold is not None
        else _resolve_memory_config(
            repo_root, effective_eidos, conn=conn, db_path=effective_db_path
        ).memory.commit_drift_threshold
    )
    effective_today = today or date.today()
    today_iso = effective_today.isoformat()
    results: dict[str, tuple[str, str]] = {}
    need_git_check: list[tuple[str, dict[str, Any], list[str]]] = []

    for mem_id, fm in memories:
        instant, git_pathspecs = _check_instant_freshness_with_pathspecs(repo_root, fm, catalog_ids, effective_today)
        if instant is not None:
            results[mem_id] = instant
        else:
            need_git_check.append((mem_id, fm, git_pathspecs))

    if not need_git_check:
        return results

    git_cwd, _sub_prefix, _is_ext = _resolve_git_context_and_prefix(repo_root, effective_eidos, git_repo_root)
    head_sha = _resolve_git_head_sha(git_cwd, head_ref=head_ref)
    cache_head_key = _compute_git_head_cache_key(git_cwd, head_sha)
    cached_rows: dict[str, tuple[str, str, str, str, str]] = {}
    if conn is not None:
        mem_ids = [mid for mid, _, _ in need_git_check]
        with contextlib.suppress(sqlite3.Error):
            for batch in iter_sqlite_chunks(mem_ids):
                ph = ",".join("?" for _ in batch)
                for row in conn.execute(
                    f"SELECT memory_id, head_sha, mem_sha256, freshness, reason, checked_at "
                    f"FROM memory_freshness_cache WHERE memory_id IN ({ph});",
                    tuple(batch),
                ):
                    cached_rows[str(row["memory_id"])] = (
                        str(row["head_sha"]),
                        str(row["mem_sha256"]),
                        str(row["freshness"]),
                        str(row["reason"]),
                        str(row["checked_at"]),
                    )
    elif effective_db_path is not None:
        cached_rows = load_memory_freshness_cache(effective_db_path)

    to_upsert: list[tuple[str, str, str, str, str, str]] = []
    for mem_id, fm, git_pathspecs in need_git_check:
        mem_sha = _compute_memory_digest(fm, commit_drift_threshold=effective_threshold)
        cached = cached_rows.get(mem_id)
        if (
            cached is not None
            and cache_head_key
            and cached[0] == cache_head_key
            and cached[1] == mem_sha
            and cached[4] == today_iso
            and not cached[3].startswith("missing target")
        ):
            results[mem_id] = (cached[2], cached[3])
            continue
        freshness, reason = evaluate_memory_freshness(
            repo_root,
            fm,
            catalog_ids,
            today=effective_today,
            head_sha=head_sha,
            commit_drift_threshold=effective_threshold,
            eidos_dir=effective_eidos,
            git_repo_root=git_repo_root,
            head_ref=head_ref,
            _precomputed_pathspecs=git_pathspecs,
        )
        results[mem_id] = (freshness, reason)
        if cache_head_key and not (freshness == "unverifiable" and reason.startswith("could not compute")):
            to_upsert.append((mem_id, cache_head_key, mem_sha, freshness, reason, today_iso))

    can_persist = (
        persist_cache is not False
        and effective_db_path is not None
        and not (conn is not None and is_conn_read_only(conn))
    )
    if to_upsert and can_persist and effective_db_path is not None:
        save_memory_freshness_cache(effective_db_path, to_upsert)

    return results


def _best_path_anchor_score(target_paths: list[str], candidate_files: list[str]) -> int:
    best = 0
    for raw_pat in target_paths:
        if not isinstance(raw_pat, str) or not raw_pat.strip():
            continue
        for var in expand_brace_globs(_normalize_target_path(raw_pat)):
            has_bracket = "[" in var
            is_literal_bracket_only = (
                has_bracket
                and not _has_wildcard_glob(var)
                and not any(_is_char_class_bracket_segment(seg) for seg in var.split("/"))
            )
            for fpath in candidate_files:
                if is_literal_bracket_only and fpath != var and not fpath.startswith(f"{var}/"):
                    continue
                score = match_path_pattern(fpath, var)
                if score > best:
                    best = score
    return best


def attach_context_memories(
    conn: sqlite3.Connection,
    repo_root: Path,
    *,
    tier: str = "guardrails",
    clean_files: list[str] | None = None,
    requested_files: list[str] | None = None,
    direct_entity_ids: set[str] | None = None,
    expanded_entity_ids: set[str] | None = None,
    task: str | None = None,
    has_explicit_query: bool = False,
    has_architectural_matches: bool = False,
    use_semantic: bool = True,
    eidos_dir: Path | None = None,
    db_path: Path | None = None,
    today: date | None = None,
    tier_caps: dict[str, tuple[int, int]] | None = None,
    commit_drift_threshold: int | None = None,
    query_embedding: Any | None = None,
    freshness_cache: dict[str, tuple[str, str]] | None = None,
    persist_cache: bool = True,
    allow_refresh: bool | None = None,
) -> list[dict[str, Any]]:
    """Select, rank, and freshness-annotate active team operational memories for a context slice."""
    rows = conn.execute(
        "SELECT id, title, file_path, data_json FROM entities WHERE type = 'agent/memory' AND status = 'active' ORDER BY id;"
    ).fetchall()
    if not rows:
        return []

    active_by_id: dict[str, tuple[str, str, dict[str, Any]]] = {}
    global_ids: list[str] = []
    for row in rows:
        rel_fp = str(row["file_path"] or "").replace("\\", "/")
        if "/memory/archive/" in f"/{rel_fp.lstrip('/')}":
            continue
        fm = parse_json_dict(row["data_json"])
        if not fm:
            continue
        mem_id = str(row["id"])
        title = str(row["title"] or mem_id)
        active_by_id[mem_id] = (title, rel_fp, fm)
        t_entities, t_paths = _extract_target_lists(fm)
        if not t_entities and not t_paths:
            global_ids.append(mem_id)

    if not active_by_id:
        return []

    if tier_caps is None or commit_drift_threshold is None:
        mem_cfg = _resolve_memory_config(repo_root, eidos_dir, conn=conn, db_path=db_path).memory
        effective_caps = tier_caps if tier_caps is not None else mem_cfg.tier_caps.as_dict()
        effective_threshold = (
            commit_drift_threshold if commit_drift_threshold is not None else mem_cfg.commit_drift_threshold
        )
    else:
        effective_caps = tier_caps
        effective_threshold = commit_drift_threshold

    max_anchored, max_global = effective_caps.get(tier, MEMORY_TIER_CAPS.get(tier, MEMORY_TIER_CAPS["guardrails"]))
    candidate_files = list(
        dict.fromkeys(
            f
            for f in (clean_files or ())
            if isinstance(f, str) and not _has_wildcard_glob(f) and not _is_unsafe_rel_path(_normalize_target_path(f))
        )
    )
    direct_ids = direct_entity_ids or set()
    expanded_ids = expanded_entity_ids or set()

    # anchored_hits maps mem_id -> (match_group, neg_specificity, scope, matched_by)
    anchored_hits: dict[str, tuple[int, int, str, str]] = {}
    task_fts_ranks: dict[str, int] = {}

    for mem_id, (_title, _rel_fp, fm) in active_by_id.items():
        t_entities, t_paths = _extract_target_lists(fm)
        if not t_entities and not t_paths:
            continue

        best_rank: tuple[int, int, str, str] | None = None
        if candidate_files and t_paths:
            path_score = _best_path_anchor_score(t_paths, candidate_files)
            if path_score > 0:
                best_rank = (0, -path_score, "anchored", "target path match")

        direct_overlap = [e for e in t_entities if e in direct_ids]
        if direct_overlap:
            cand_rank = (0, -1500, "anchored", f"anchored to {', '.join(direct_overlap[:2])}")
            if best_rank is None or cand_rank[:2] < best_rank[:2]:
                best_rank = cand_rank
        else:
            exp_overlap = [e for e in t_entities if e in expanded_ids]
            if exp_overlap:
                cand_rank = (1, -500, "anchored", f"anchored to {', '.join(exp_overlap[:2])}")
                if best_rank is None or cand_rank[:2] < best_rank[:2]:
                    best_rank = cand_rank

        if best_rank is not None:
            anchored_hits[mem_id] = best_rank

    eff_allow_refresh = persist_cache if allow_refresh is None else bool(allow_refresh)
    if task and task.strip():
        fts_hits = execute_fts_query(
            conn,
            text=task,
            limit=max_anchored + 2,
            include_types=("agent/memory",),
            use_semantic=use_semantic,
            eidos_dir=eidos_dir,
            query_embedding=query_embedding,
            allow_refresh=eff_allow_refresh,
        )
        for rank_idx, hit in enumerate(fts_hits):
            mid = str(hit.get("id") or "")
            if mid in active_by_id:
                task_fts_ranks.setdefault(mid, rank_idx)
                if mid not in anchored_hits:
                    anchored_hits[mid] = (2, rank_idx, "task_fts", "task FTS match")

    # Honest Empty Slices: never inject untargeted globals when an explicit query matched nothing.
    if has_explicit_query and not has_architectural_matches and not anchored_hits:
        return []

    def _verified_sort_key(fm: dict[str, Any]) -> str:
        return str(fm.get("verified_at") or "")

    def _neg_iso_date(iso_str: str) -> tuple[int, int, int]:
        try:
            d = date.fromisoformat(iso_str)
            return (-d.year, -d.month, -d.day)
        except ValueError:
            return (0, 0, 0)

    anchored_pool = sorted(
        anchored_hits.items(),
        key=lambda kv: (kv[1][0], kv[1][1], _neg_iso_date(_verified_sort_key(active_by_id[kv[0]][2])), kv[0]),
    )
    anchored_pool_ids = {mid for mid, _ in anchored_pool}
    all_global_ids = list(global_ids) if max_global > 0 else []

    batch_ids = list(dict.fromkeys([*anchored_pool_ids, *all_global_ids]))
    batch_inputs = [(mid, active_by_id[mid][2]) for mid in batch_ids]
    if not batch_inputs:
        return []

    if freshness_cache is not None:
        missing_inputs = [(mid, fm) for mid, fm in batch_inputs if mid not in freshness_cache]
        if missing_inputs:
            catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
            computed = resolve_memory_freshness_batch(
                repo_root,
                missing_inputs,
                catalog_ids,
                conn=conn,
                db_path=db_path,
                today=today,
                commit_drift_threshold=effective_threshold,
                eidos_dir=eidos_dir,
                persist_cache=persist_cache,
            )
            freshness_cache.update(computed)
        freshness_map = {mid: freshness_cache[mid] for mid, _ in batch_inputs if mid in freshness_cache}
    else:
        catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
        freshness_map = resolve_memory_freshness_batch(
            repo_root,
            batch_inputs,
            catalog_ids,
            conn=conn,
            db_path=db_path,
            today=today,
            commit_drift_threshold=effective_threshold,
            eidos_dir=eidos_dir,
            persist_cache=persist_cache,
        )

    ranked_anchored = sorted(
        anchored_pool,
        key=lambda kv: (
            kv[1][0],
            kv[1][1],
            _FRESHNESS_ORDER.get(freshness_map.get(kv[0], ("fresh", ""))[0], 9),
            _neg_iso_date(_verified_sort_key(active_by_id[kv[0]][2])),
            kv[0],
        ),
    )[:max_anchored]

    selected_anchored_ids = {mid for mid, _ in ranked_anchored}
    remaining_global_ids = [mid for mid in all_global_ids if mid not in selected_anchored_ids]

    ranked_globals = sorted(
        remaining_global_ids,
        key=lambda mid: (
            0 if mid in task_fts_ranks else 1,
            task_fts_ranks.get(mid, 9999),
            _FRESHNESS_ORDER.get(freshness_map.get(mid, ("fresh", ""))[0], 9),
            _neg_iso_date(_verified_sort_key(active_by_id[mid][2])),
            mid,
        ),
    )[:max_global]

    selected_specs: list[tuple[str, str, str]] = [(mid, meta[2], meta[3]) for mid, meta in ranked_anchored] + [
        (mid, "global", "global repository memory") for mid in ranked_globals
    ]

    output: list[dict[str, Any]] = []
    for mid, scope, matched_by in selected_specs:
        title, rel_fp, fm = active_by_id[mid]
        freshness, reason = freshness_map.get(mid, ("fresh", ""))
        entry: dict[str, Any] = {
            "id": mid,
            "title": title,
            "category": str(fm.get("category") or "feedback"),
            "summary": str(fm.get("summary") or title).strip(),
            "freshness": freshness,
            "freshness_reason": reason,
            "file_path": rel_fp,
            "verified_at": str(fm.get("verified_at") or ""),
            "match_scope": scope,
            "matched_by": matched_by,
        }
        if tier in ("guardrails", "deep") and rel_fp:
            with contextlib.suppress(OSError):
                sections = extract_memory_sections((repo_root / rel_fp).read_text(encoding="utf-8", errors="replace"))
                if sections.get("guidance"):
                    entry["guidance"] = sections["guidance"]
                if tier == "deep" and sections.get("why"):
                    entry["why"] = sections["why"]
        output.append(entry)

    return output
