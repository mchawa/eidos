"""Deterministic Git co-change coupling ingestion, edge projection, and sibling lookup (CMP-INCREMENTAL-SYNC-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import math
import sqlite3
import subprocess
import threading
import weakref
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import iter_sqlite_chunks, upsert_edge
from eidos.core.index.sync.code_graph import _CodeOwnershipResolver, _normalize_rel_path
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    discover_nested_subproject_prefixes,
    find_git_root,
    is_excluded_by_config,
    is_generated_or_vendored,
    is_polyglot_test_file,
    is_safe_git_ref,
    resolve_git_dirs,
    scope_git_paths_to_subproject,
)
from eidos.core.workspace.project import (
    read_git_head_sha as read_git_head_sha,
)

DEFAULT_COCHANGE_WINDOW_COMMITS = 500
DEFAULT_COCHANGE_MAX_FILES_PER_COMMIT = 30
DEFAULT_COCHANGE_HALF_LIFE_DAYS = 90
DEFAULT_COCHANGE_MIN_COMMITS = 5

COCHANGE_COMPONENT_MIN_SUPPORT = 3
COCHANGE_COMPONENT_MIN_CONFIDENCE = 0.50
COCHANGE_COMPONENT_MIN_LIFT = 1.5

COCHANGE_FILE_MIN_SUPPORT = 3
COCHANGE_FILE_MIN_CONFIDENCE = 0.65
COCHANGE_FILE_MIN_LIFT = 5.0

_IGNORED_BASENAMES = frozenset(
    {
        "uv.lock",
        "pnpm-lock.yaml",
        "package-lock.json",
        "yarn.lock",
        "poetry.lock",
        "cargo.lock",
        "go.sum",
        "skills-lock.json",
        ".gitkeep",
        "bundle.html.gz",
        "changelog.md",
    }
)
_IGNORED_EXTENSIONS = frozenset(
    {
        ".gz",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".svg",
        ".ico",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".lock",
        ".min.js",
        ".map",
    }
)
_IGNORED_PREFIXES = (
    "eidos/",
    ".agents/",
    "skills/",
)


def _is_hex_sha(value: str) -> bool:
    return len(value) in (40, 64) and all(ch in "0123456789abcdefABCDEF" for ch in value)


def _resolve_git_dirs(repo_root: Path) -> tuple[Path, Path, Path] | None:
    """Return ``(git_root, git_dir, common_dir)`` for a normal repo or linked Git worktree."""
    git_root = find_git_root(repo_root)
    dirs = resolve_git_dirs(git_root) if git_root is not None else None
    return (git_root, dirs[0], dirs[1]) if (git_root is not None and dirs is not None) else None


def _cochange_config_signature(
    *,
    enabled: bool,
    window_commits: int,
    max_files_per_commit: int,
    half_life_days: int,
) -> str:
    return f"enabled={int(bool(enabled))};window={int(window_commits)};cap={int(max_files_per_commit)};hl={int(half_life_days)}"


def _resolve_eidos_rel_prefix(repo_root: Path, eidos_dir: Path | None) -> str | None:
    """Return lowercased repo-relative POSIX prefix (ending with ``/``) when ``eidos_dir`` resides inside ``repo_root``."""
    if eidos_dir is None:
        return None
    root_res = _safe_resolve_or_none(repo_root)
    if root_res is None:
        return None
    cand = eidos_dir if eidos_dir.is_absolute() else (root_res / eidos_dir)
    eidos_res = _safe_resolve_or_none(cand)
    if eidos_res is None or eidos_res == root_res or not eidos_res.is_relative_to(root_res):
        return None
    rel = eidos_res.relative_to(root_res).as_posix().strip("/")
    return f"{rel.lower()}/" if rel else None


def _is_static_ignored_cochange_path(
    rel_path: str,
    repo_root: Path,
    *,
    eidos_dir: Path | None,
    repo_config: Any,
    ws_exclude: tuple[str, ...],
    nested_prefixes: tuple[str, ...],
    eidos_rel_prefix: str | None = None,
) -> bool:
    norm = _normalize_rel_path(rel_path)
    if not norm:
        return True
    lower = norm.lower()
    name = lower.rsplit("/", 1)[-1]
    if name in _IGNORED_BASENAMES:
        return True
    if any(lower.endswith(ext) for ext in _IGNORED_EXTENSIONS):
        return True
    if any(lower.startswith(pref) for pref in _IGNORED_PREFIXES):
        return True
    eff_eidos_prefix = (
        eidos_rel_prefix if eidos_rel_prefix is not None else _resolve_eidos_rel_prefix(repo_root, eidos_dir)
    )
    if eff_eidos_prefix and lower.startswith(eff_eidos_prefix):
        return True
    if any(
        norm == pref.rstrip("/") or norm.startswith(f"{pref.rstrip('/')}/")
        for pref in nested_prefixes
        if pref.strip("/")
    ):
        return True
    if ws_exclude and is_excluded_by_config(norm, ws_exclude):
        return True
    return is_polyglot_test_file(norm, repo_root=repo_root, eidos_dir=eidos_dir, repo_config=repo_config)


def _read_state_map(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = conn.execute("SELECT key, value FROM git_cochange_state;").fetchall()
    except sqlite3.Error:
        return {}
    return {str(r[0]): str(r[1]) for r in rows}


_COCHANGE_GIT_SOURCE_LOCK = threading.Lock()
_COCHANGE_GIT_SOURCES: weakref.WeakKeyDictionary[Any, tuple[Path | None, str | None]] = weakref.WeakKeyDictionary()


def _bind_index_cochange_git_source(
    index: Any,
    *,
    git_repo_root: Path | None = None,
    head_ref: str | None = None,
) -> None:
    """Bind an explicit Git repository root and head ref to an ``ArchitecturalIndex`` (e.g. snapshot index)."""
    with _COCHANGE_GIT_SOURCE_LOCK:
        try:
            if git_repo_root is None and head_ref is None:
                _COCHANGE_GIT_SOURCES.pop(index, None)
            else:
                _COCHANGE_GIT_SOURCES[index] = (git_repo_root, head_ref)
        except TypeError:
            pass


def _get_index_cochange_git_source(index: Any) -> tuple[Path | None, str | None]:
    """Return any bound ``(git_repo_root, head_ref)`` override for ``index``."""
    with _COCHANGE_GIT_SOURCE_LOCK:
        try:
            return _COCHANGE_GIT_SOURCES.get(index, (None, None))
        except TypeError:
            return (None, None)


def _resolve_git_commit_sha(git_root: Path, head_ref: str) -> str | None:
    """Resolve a validated Git ref to its full lowercase commit SHA inside ``git_root``."""
    if not is_safe_git_ref(head_ref):
        return None
    target_rev = f"{head_ref}^{{commit}}"
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "--end-of-options", target_rev],
            cwd=git_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 129:
            res = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", target_rev],
                cwd=git_root,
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
    sha = res.stdout.strip()
    return sha.lower() if _is_hex_sha(sha) else None


def _read_git_shallow_signature(repo_root: Path) -> str:
    """Return a deterministic signature of ``.git/shallow`` (empty when not shallow)."""
    git_root = find_git_root(repo_root)
    dirs = resolve_git_dirs(git_root) if git_root is not None else None
    if dirs is None:
        return ""
    git_dir, common_dir = dirs
    candidates = [git_dir / "shallow"]
    if common_dir != git_dir:
        candidates.append(common_dir / "shallow")
    parts: list[str] = []
    for p in candidates:
        try:
            st = p.stat()
        except OSError:
            continue
        if not p.is_file():
            continue
        digest = ""
        if st.st_size <= 65536:
            try:
                digest = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
            except OSError:
                digest = f"{st.st_mtime_ns}"
        else:
            digest = f"{st.st_mtime_ns}"
        parts.append(f"{st.st_size}:{digest}")
    return "|".join(parts)


def _hash_attr_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()[:16]


def _digest_working_attr_file(path: Path, *, containment_root: Path | None = None) -> str | None:
    try:
        if path.is_symlink():
            return None
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    if containment_root is not None:
        resolved = _safe_resolve_or_none(path)
        if resolved is None or not resolved.is_relative_to(containment_root):
            return None
    if st.st_size <= 1_048_576:
        try:
            return _hash_attr_bytes(path.read_bytes())
        except OSError:
            return f"mtime:{st.st_size}:{st.st_mtime_ns}"
    return f"mtime:{st.st_size}:{st.st_mtime_ns}"


def _gitattributes_ancestor_paths(subproject_prefix: str) -> list[str]:
    paths = [".gitattributes"]
    if not subproject_prefix:
        return paths
    cur = ""
    for part in subproject_prefix.split("/"):
        if not part:
            continue
        cur = f"{cur}/{part}" if cur else part
        paths.append(f"{cur}/.gitattributes")
    return paths


def _is_gitattributes_in_scope(git_rel_path: str, subproject_prefix: str) -> bool:
    if git_rel_path != ".gitattributes" and not git_rel_path.endswith("/.gitattributes"):
        return False
    if not subproject_prefix:
        return True
    if git_rel_path in _gitattributes_ancestor_paths(subproject_prefix):
        return True
    return git_rel_path.startswith(f"{subproject_prefix}/")


def _git_subproject_prefix(git_root: Path, git_source_root: Path) -> tuple[Path, str]:
    git_root_res = _safe_resolve_or_none(git_root) or git_root
    git_source_res = _safe_resolve_or_none(git_source_root) or git_source_root
    try:
        sub_rel = git_source_res.relative_to(git_root_res).as_posix()
        return git_root_res, ("" if sub_rel == "." else sub_rel)
    except ValueError:
        return git_root_res, ""


def _read_gitattributes_signature(
    conn: sqlite3.Connection | None,
    git_root: Path,
    git_source_root: Path,
    *,
    head_sha: str | None = None,
    prev_sig: str = "",
    extra_rel_files: Iterable[str] = (),
) -> str:
    """Return a deterministic signature over in-scope ``.gitattributes`` and ``.git/info/attributes`` files."""
    git_root_res, subproject_prefix = _git_subproject_prefix(git_root, git_source_root)

    entries: dict[str, str] = {}

    dirs = resolve_git_dirs(git_root_res)
    if dirs is not None:
        git_dir, common_dir = dirs
        info_candidates: list[tuple[str, Path]] = [("<git:info/attributes>", git_dir / "info" / "attributes")]
        if common_dir != git_dir:
            info_candidates.append(("<git:common/info/attributes>", common_dir / "info" / "attributes"))
        for key, cand in info_candidates:
            sig = _digest_working_attr_file(cand)
            if sig is not None:
                entries[key] = sig

    if head_sha is not None:
        try:
            ls_res = subprocess.run(
                ["git", "-c", "core.quotepath=false", "ls-tree", "-r", "-z", head_sha],
                cwd=git_root_res,
                capture_output=True,
                check=False,
            )
        except OSError:
            ls_res = None
        if ls_res is not None and ls_res.returncode == 0 and ls_res.stdout:
            for rec in ls_res.stdout.split(b"\x00"):
                if not rec or b"\t" not in rec:
                    continue
                meta_b, path_b = rec.split(b"\t", 1)
                meta_parts = meta_b.decode("ascii", errors="ignore").split()
                if len(meta_parts) < 3 or meta_parts[1] != "blob" or meta_parts[0] == "120000":
                    continue
                blob_sha = meta_parts[2]
                rel_p = path_b.decode("utf-8", errors="replace").replace("\\", "/").lstrip("/")
                if not _is_gitattributes_in_scope(rel_p, subproject_prefix) or not _is_hex_sha(blob_sha):
                    continue
                try:
                    blob_res = subprocess.run(
                        ["git", "cat-file", "blob", blob_sha],
                        cwd=git_root_res,
                        capture_output=True,
                        check=False,
                    )
                except OSError:
                    blob_res = None
                if blob_res is not None and blob_res.returncode == 0:
                    entries[rel_p] = _hash_attr_bytes(blob_res.stdout)
                else:
                    entries[rel_p] = f"blob:{blob_sha}"
    else:
        cand_rel_paths: set[str] = set(_gitattributes_ancestor_paths(subproject_prefix))
        for line in prev_sig.splitlines():
            if "\t" not in line:
                continue
            recorded_path, _ = line.rsplit("\t", 1)
            if not recorded_path.startswith("<git:") and _is_gitattributes_in_scope(recorded_path, subproject_prefix):
                cand_rel_paths.add(recorded_path)

        tracked_files: list[str] = list(extra_rel_files)
        if conn is not None:
            with contextlib.suppress(sqlite3.Error):
                tracked_files.extend(
                    str(r[0]) for r in conn.execute("SELECT file_path FROM git_file_commits;").fetchall() if r[0]
                )
                row_wd = conn.execute(
                    "SELECT value FROM git_cochange_state WHERE key = 'gitattributes_watched_dirs';"
                ).fetchone()
                if row_wd and row_wd[0]:
                    for watched_dir in str(row_wd[0]).splitlines():
                        if watched_dir and _is_gitattributes_in_scope(
                            f"{watched_dir}/.gitattributes", subproject_prefix
                        ):
                            cand_rel_paths.add(f"{watched_dir}/.gitattributes")
        pref_slash = f"{subproject_prefix}/" if subproject_prefix else ""
        for rel_f in tracked_files:
            norm_f = _normalize_rel_path(rel_f)
            if not norm_f:
                continue
            full_f = f"{pref_slash}{norm_f}"
            cur_dir = ""
            for seg in full_f.split("/")[:-1]:
                cur_dir = f"{cur_dir}/{seg}" if cur_dir else seg
                cand_rel_paths.add(f"{cur_dir}/.gitattributes")

        for rel_p in sorted(cand_rel_paths):
            sig = _digest_working_attr_file(git_root_res / rel_p, containment_root=git_root_res)
            if sig is not None:
                entries[rel_p] = sig

    return "\n".join(f"{k}\t{entries[k]}" for k in sorted(entries))


def is_cochange_dirty(
    conn: sqlite3.Connection,
    repo_root: Path,
    *,
    enabled: bool = True,
    window_commits: int = DEFAULT_COCHANGE_WINDOW_COMMITS,
    max_files_per_commit: int = DEFAULT_COCHANGE_MAX_FILES_PER_COMMIT,
    half_life_days: int = DEFAULT_COCHANGE_HALF_LIFE_DAYS,
    git_repo_root: Path | None = None,
    head_ref: str | None = None,
) -> bool:
    """Return True when Git ``HEAD``, shallow boundary, ``.gitattributes``, or co-change settings differ from SQLite state."""
    state = _read_state_map(conn)
    expected_sig = _cochange_config_signature(
        enabled=enabled,
        window_commits=window_commits,
        max_files_per_commit=max_files_per_commit,
        half_life_days=half_life_days,
    )
    if state.get("config_sig") != expected_sig:
        return True
    if not enabled:
        return state.get("status") != "disabled"
    if git_repo_root is None and head_ref is None:
        git_source_root = repo_root
        git_root = find_git_root(git_source_root)
        head_sha = read_git_head_sha(repo_root)
    else:
        git_source_root = Path(git_repo_root).resolve() if git_repo_root is not None else repo_root.resolve()
        git_root = find_git_root(git_source_root)
        if git_root is None:
            head_sha = None
        elif head_ref is not None:
            head_sha = _resolve_git_commit_sha(git_root, head_ref)
        else:
            head_sha = read_git_head_sha(git_source_root)
    if git_root is None or head_sha is None:
        return state.get("status") != "non_git"
    if state.get("last_head_sha") != head_sha:
        return True
    current_shallow_sig = _read_git_shallow_signature(git_source_root)
    if state.get("shallow_sig", "") != current_shallow_sig:
        return True
    prev_gitattrs_sig = state.get("gitattributes_sig", "")
    current_gitattrs_sig = _read_gitattributes_signature(
        conn,
        git_root,
        git_source_root,
        head_sha=head_sha if head_ref is not None else None,
        prev_sig=prev_gitattrs_sig,
    )
    return prev_gitattrs_sig != current_gitattrs_sig


def _parse_git_log_name_only(stdout: str, *, subproject_prefix: str = "") -> list[tuple[str, int, list[str]]]:
    commits: list[tuple[str, int, list[str]]] = []
    cur_sha = ""
    cur_ts = 0
    cur_files: list[str] = []
    pref_slash = f"{subproject_prefix}/" if subproject_prefix else ""
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("COMMIT "):
            parts = line.split()
            if len(parts) == 3 and _is_hex_sha(parts[1]) and parts[2].removeprefix("-").isdigit():
                if cur_sha:
                    commits.append((cur_sha, cur_ts, list(dict.fromkeys(cur_files))))
                cur_sha = parts[1].lower()
                cur_ts = int(parts[2])
                cur_files = []
                continue
        norm = _normalize_rel_path(line)
        if not norm:
            continue
        if pref_slash:
            if not norm.startswith(pref_slash):
                continue
            norm = norm[len(pref_slash) :]
        if norm:
            cur_files.append(norm)
    if cur_sha:
        commits.append((cur_sha, cur_ts, list(dict.fromkeys(cur_files))))
    return commits


def project_component_cochange_edges(
    conn: sqlite3.Connection,
    *,
    repo_root: Path | None = None,
    ws_exclude: tuple[str, ...] = (),
    min_support: int = COCHANGE_COMPONENT_MIN_SUPPORT,
    min_conf: float = COCHANGE_COMPONENT_MIN_CONFIDENCE,
    min_lift: float = COCHANGE_COMPONENT_MIN_LIFT,
) -> int:
    """Project calibrated ``co_changed_with`` edges (``provenance='git_cochange'``) onto ``edges``.

    Maps files from ``git_cochange_pairs`` and ``git_file_commits`` to owning ``CMP-*`` / ``CNT-*``
    entities via ``_CodeOwnershipResolver`` (covering both AST and non-AST governed files such as
    docs and YAML schemas), deduplicates against all existing non-``git_cochange`` edges, and keeps
    confidence strictly bounded in ``(0, 1]`` by selecting the strongest qualifying file-pair bridge
    for each component pair.
    """
    conn.execute("DELETE FROM edges WHERE provenance = 'git_cochange';")
    state = _read_state_map(conn)
    if state.get("status") != "ok":
        return 0
    try:
        total_w = float(state.get("total_weighted_commits", "0.0"))
    except ValueError:
        total_w = 0.0
    if total_w <= 0.0:
        return 0

    file_weights: dict[str, float] = {}
    for row in conn.execute("SELECT file_path, weighted_commits FROM git_file_commits;").fetchall():
        fp = str(row[0] or "")
        w = float(row[1] or 0.0)
        if fp and w > 0.0:
            if ws_exclude and is_excluded_by_config(fp, ws_exclude):
                continue
            if repo_root is not None and not (repo_root / fp).is_file():
                continue
            file_weights[fp] = w
    if not file_weights:
        return 0

    resolver = _CodeOwnershipResolver(conn)
    file_owner: dict[str, str] = {}
    for fp in file_weights:
        owner = resolver.resolve(fp)
        if owner:
            file_owner[fp] = owner
    if not file_owner:
        return 0

    valid_entities = {
        str(r[0])
        for r in conn.execute("SELECT id FROM entities WHERE type IN ('tech/component', 'tech/container');").fetchall()
        if r[0]
    }
    existing_static_pairs: set[tuple[str, str]] = set()
    for s, t in conn.execute("SELECT source_id, target_id FROM edges WHERE provenance != 'git_cochange';").fetchall():
        if s and t:
            existing_static_pairs.add((str(s), str(t)))
            existing_static_pairs.add((str(t), str(s)))

    # Select strongest qualifying directional file-pair bridge per unordered component pair
    best_by_pair: dict[tuple[str, str], tuple[float, int, float, float, str, str]] = {}
    pair_rows = conn.execute(
        """
        SELECT file_a, file_b, cochange_count, weighted_score
        FROM git_cochange_pairs
        WHERE cochange_count >= ?;
        """,
        (int(min_support),),
    ).fetchall()
    for raw_a, raw_b, raw_cnt, raw_wab in pair_rows:
        fa = str(raw_a or "")
        fb = str(raw_b or "")
        ca = file_owner.get(fa)
        cb = file_owner.get(fb)
        if not ca or not cb or ca == cb:
            continue
        if ca not in valid_entities or cb not in valid_entities:
            continue
        if (ca, cb) in existing_static_pairs:
            continue
        wa = file_weights.get(fa, 0.0)
        wb = file_weights.get(fb, 0.0)
        wab = float(raw_wab or 0.0)
        cnt = int(raw_cnt or 0)
        if wa <= 0.0 or wb <= 0.0 or wab <= 0.0:
            continue
        undirected = (ca, cb) if ca < cb else (cb, ca)
        for src_c, dst_c, ws, wd in ((ca, cb, wa, wb), (cb, ca, wb, wa)):
            conf = min(1.0, wab / ws)
            p_dst = wd / total_w
            lift = conf / p_dst if p_dst > 0.0 else 0.0
            if conf >= min_conf and lift >= min_lift:
                score = conf * math.log1p(lift)
                prev = best_by_pair.get(undirected)
                if prev is None or (score, cnt, conf) > (prev[0], prev[1], prev[2]):
                    best_by_pair[undirected] = (score, cnt, conf, lift, src_c, dst_c)

    projected = 0
    for _key, (_score, cnt, conf, lift, src_c, dst_c) in sorted(best_by_pair.items()):
        evidence = f"cochange:count={cnt},conf={conf:.2f},lift={lift:.1f}"
        upsert_edge(conn, src_c, dst_c, "co_changed_with", provenance="git_cochange", evidence=evidence)
        projected += 1
    return projected


def sync_git_cochange(
    conn: sqlite3.Connection,
    repo_root: Path,
    *,
    eidos_dir: Path | None = None,
    enabled: bool = True,
    window_commits: int = DEFAULT_COCHANGE_WINDOW_COMMITS,
    max_files_per_commit: int = DEFAULT_COCHANGE_MAX_FILES_PER_COMMIT,
    half_life_days: int = DEFAULT_COCHANGE_HALF_LIFE_DAYS,
    min_commits_floor: int = DEFAULT_COCHANGE_MIN_COMMITS,
    force: bool = False,
    ws_exclude: tuple[str, ...] = (),
    repo_config: Any = None,
    reproject_edges: bool = False,
    git_repo_root: Path | None = None,
    head_ref: str | None = None,
) -> dict[str, Any]:
    """Incrementally synchronize Git co-change statistics and component ``co_changed_with`` edges.

    Executes SQL statements directly on ``conn`` so callers can compose it atomically inside an
    existing ``_immediate_write_transaction`` under ``_advisory_db_lock``.
    """
    config_sig = _cochange_config_signature(
        enabled=enabled,
        window_commits=window_commits,
        max_files_per_commit=max_files_per_commit,
        half_life_days=half_life_days,
    )

    if not enabled:
        conn.execute("DELETE FROM git_file_commits;")
        conn.execute("DELETE FROM git_cochange_pairs;")
        conn.execute("DELETE FROM edges WHERE provenance = 'git_cochange';")
        conn.executemany(
            "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
            [
                ("last_head_sha", ""),
                ("status", "disabled"),
                ("config_sig", config_sig),
                ("shallow_sig", ""),
                ("gitattributes_sig", ""),
                ("window_commits", str(window_commits)),
                ("max_files_per_commit", str(max_files_per_commit)),
                ("half_life_days", str(half_life_days)),
                ("commits_ingested", "0"),
                ("total_weighted_commits", "0.0"),
                ("anchor_ts", "0"),
            ],
        )
        return {"mode": "disabled", "commits_scanned": 0, "projected_edges": 0}

    resolved_root = repo_root.resolve()
    git_source_root = Path(git_repo_root).resolve() if git_repo_root is not None else resolved_root
    git_root = find_git_root(git_source_root)
    if git_root is None:
        head_sha = None
    elif head_ref is not None:
        head_sha = _resolve_git_commit_sha(git_root, head_ref)
    else:
        head_sha = read_git_head_sha(git_source_root)
    if git_root is None or head_sha is None:
        conn.execute("DELETE FROM git_file_commits;")
        conn.execute("DELETE FROM git_cochange_pairs;")
        conn.execute("DELETE FROM edges WHERE provenance = 'git_cochange';")
        conn.executemany(
            "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
            [
                ("last_head_sha", ""),
                ("status", "non_git"),
                ("config_sig", config_sig),
                ("shallow_sig", ""),
                ("gitattributes_sig", ""),
                ("window_commits", str(window_commits)),
                ("max_files_per_commit", str(max_files_per_commit)),
                ("half_life_days", str(half_life_days)),
                ("commits_ingested", "0"),
                ("total_weighted_commits", "0.0"),
                ("anchor_ts", "0"),
            ],
        )
        return {"mode": "non_git", "commits_scanned": 0, "projected_edges": 0}

    state = _read_state_map(conn)
    last_head = state.get("last_head_sha", "")
    same_cfg = state.get("config_sig") == config_sig
    current_shallow_sig = _read_git_shallow_signature(git_source_root)
    same_shallow = state.get("shallow_sig", "") == current_shallow_sig
    prev_gitattrs_sig = state.get("gitattributes_sig", "")
    current_gitattrs_sig = _read_gitattributes_signature(
        conn,
        git_root,
        git_source_root,
        head_sha=head_sha if head_ref is not None else None,
        prev_sig=prev_gitattrs_sig,
    )
    same_gitattrs = prev_gitattrs_sig == current_gitattrs_sig
    prev_status = state.get("status", "")
    if (
        not force
        and same_cfg
        and same_shallow
        and same_gitattrs
        and last_head == head_sha
        and prev_status != "git_error"
    ):
        projected = (
            project_component_cochange_edges(conn, repo_root=resolved_root, ws_exclude=ws_exclude)
            if reproject_edges
            else int(conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0])
        )
        return {"mode": "clean_head_skip", "commits_scanned": 0, "projected_edges": projected}

    incremental = False
    prev_anchor_ts = 0
    prev_total_w = 0.0
    prev_ingested = 0
    if not force and same_cfg and same_shallow and same_gitattrs and last_head and prev_status == "ok":
        try:
            prev_anchor_ts = int(state.get("anchor_ts", "0"))
            prev_total_w = float(state.get("total_weighted_commits", "0.0"))
            prev_ingested = int(state.get("commits_ingested", "0"))
            state_valid = True
        except ValueError:
            state_valid = False
        if state_valid:
            try:
                anc = subprocess.run(
                    ["git", "merge-base", "--is-ancestor", last_head, head_sha],
                    cwd=git_root,
                    capture_output=True,
                    check=False,
                )
                incremental = anc.returncode == 0
            except OSError:
                incremental = False
    if not incremental:
        prev_anchor_ts = 0
        prev_total_w = 0.0
        prev_ingested = 0

    try:
        sub_rel = git_source_root.relative_to(git_root.resolve()).as_posix()
        subproject_prefix = "" if sub_rel == "." else sub_rel
    except ValueError:
        subproject_prefix = ""

    log_cwd = git_source_root if git_source_root.is_dir() else git_root
    log_pathspec = "." if log_cwd == git_source_root else (subproject_prefix or ".")

    def _run_git_log(range_spec: str) -> tuple[subprocess.CompletedProcess[str] | None, bool]:
        cmd = [
            "git",
            "-c",
            "core.quotepath=false",
            "-c",
            "diff.relative=false",
            "log",
            "--no-merges",
            "--reverse",
            f"--max-count={int(window_commits)}",
            "--format=COMMIT %H %ct",
            "--name-only",
            range_spec,
            "--",
            log_pathspec,
        ]
        try:
            proc = subprocess.run(
                cmd,
                cwd=log_cwd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            return proc, proc.returncode != 0
        except OSError:
            return None, True

    res, git_failed = _run_git_log(f"{last_head}..{head_sha}" if incremental else head_sha)
    if not git_failed and res is not None:
        commits = _parse_git_log_name_only(res.stdout, subproject_prefix=subproject_prefix)
        if incremental and any(
            f == ".gitattributes" or f.endswith("/.gitattributes") for _, _, raw_files in commits for f in raw_files
        ):
            incremental = False
            prev_anchor_ts = 0
            prev_total_w = 0.0
            prev_ingested = 0
            res, git_failed = _run_git_log(head_sha)
            if not git_failed and res is not None:
                commits = _parse_git_log_name_only(res.stdout, subproject_prefix=subproject_prefix)
    else:
        commits = []

    if git_failed or res is None:
        if force or not incremental or not same_cfg or not same_gitattrs:
            conn.execute("DELETE FROM git_file_commits;")
            conn.execute("DELETE FROM git_cochange_pairs;")
            conn.execute("DELETE FROM edges WHERE provenance = 'git_cochange';")
            err_ingested, err_total_w, err_anchor = "0", "0.0", "0"
        else:
            err_ingested = str(prev_ingested)
            err_total_w = repr(prev_total_w)
            err_anchor = str(prev_anchor_ts)
        conn.executemany(
            "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
            [
                ("last_head_sha", head_sha),
                ("status", "git_error"),
                ("config_sig", config_sig),
                ("shallow_sig", current_shallow_sig),
                ("gitattributes_sig", current_gitattrs_sig),
                ("window_commits", str(window_commits)),
                ("max_files_per_commit", str(max_files_per_commit)),
                ("half_life_days", str(half_life_days)),
                ("commits_ingested", err_ingested),
                ("total_weighted_commits", err_total_w),
                ("anchor_ts", err_anchor),
            ],
        )
        return {"mode": "git_error", "commits_scanned": 0, "projected_edges": 0}

    # When an incremental range already saturates window_commits, commits holds the full latest
    # sliding window; switch to full rebuild so stale pre-window state is pruned.
    if incremental and len(commits) >= window_commits:
        incremental = False
        prev_anchor_ts = 0
        prev_total_w = 0.0
        prev_ingested = 0

    max_commit_ts = max((ts for _, ts, _ in commits), default=0)

    if not incremental and len(commits) < min_commits_floor:
        conn.execute("DELETE FROM git_file_commits;")
        conn.execute("DELETE FROM git_cochange_pairs;")
        conn.execute("DELETE FROM edges WHERE provenance = 'git_cochange';")
        conn.executemany(
            "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
            [
                ("last_head_sha", head_sha),
                ("status", "shallow_or_young"),
                ("config_sig", config_sig),
                ("shallow_sig", current_shallow_sig),
                ("gitattributes_sig", current_gitattrs_sig),
                ("window_commits", str(window_commits)),
                ("max_files_per_commit", str(max_files_per_commit)),
                ("half_life_days", str(half_life_days)),
                ("commits_ingested", str(len(commits))),
                ("total_weighted_commits", "0.0"),
                ("anchor_ts", str(max_commit_ts)),
            ],
        )
        return {"mode": "shallow_skip", "commits_scanned": len(commits), "projected_edges": 0}

    nested_prefixes_t = discover_nested_subproject_prefixes(resolved_root, repo_config=repo_config)

    tau_sec = float(max(1, half_life_days)) * 86400.0
    new_anchor_ts = max(prev_anchor_ts, max_commit_ts) if commits else prev_anchor_ts
    decay_existing = 1.0
    if incremental and prev_anchor_ts > 0 and new_anchor_ts > prev_anchor_ts:
        decay_existing = math.exp(-(new_anchor_ts - prev_anchor_ts) / tau_sec)
        prev_total_w *= decay_existing

    file_count: dict[str, int] = defaultdict(int)
    file_weight: dict[str, float] = defaultdict(float)
    file_last_ts: dict[str, int] = defaultdict(int)
    pair_count: dict[tuple[str, str], int] = defaultdict(int)
    pair_weight: dict[tuple[str, str], float] = defaultdict(float)
    pair_last_ts: dict[tuple[str, str], int] = defaultdict(int)

    # Batch-evaluate subproject scoping, static ignore rules, and linguist-generated/vendored attributes once per unique path
    unique_raw_files = scope_git_paths_to_subproject(
        (f for _sha, _ts, raw_files in commits for f in raw_files),
        git_root=None,
        repo_root=resolved_root,
        nested_prefixes=nested_prefixes_t,
        repo_config=repo_config,
    )
    eidos_rel_prefix = _resolve_eidos_rel_prefix(resolved_root, eidos_dir) or ""
    non_ignored_candidates = [
        f
        for f in unique_raw_files
        if not _is_static_ignored_cochange_path(
            f,
            resolved_root,
            eidos_dir=eidos_dir,
            repo_config=repo_config,
            ws_exclude=ws_exclude,
            nested_prefixes=nested_prefixes_t,
            eidos_rel_prefix=eidos_rel_prefix,
        )
    ]
    generated_set = (
        is_generated_or_vendored(
            resolved_root,
            non_ignored_candidates,
            git_repo_root=git_source_root if git_repo_root is not None else None,
            source_ref=head_ref,
        )
        if non_ignored_candidates
        else set()
    )
    allowed_files = {f for f in non_ignored_candidates if f not in generated_set}

    added_w = 0.0
    ingested_commits = 0
    for _sha, ts, raw_files in commits:
        filtered = sorted({f for f in raw_files if f in allowed_files})
        if not (1 <= len(filtered) <= max_files_per_commit):
            continue
        ingested_commits += 1
        w = math.exp(-(new_anchor_ts - ts) / tau_sec) if new_anchor_ts >= ts else 1.0
        added_w += w
        for f in filtered:
            file_count[f] += 1
            file_weight[f] += w
            if ts > file_last_ts[f]:
                file_last_ts[f] = ts
        for i in range(len(filtered)):
            fa = filtered[i]
            for j in range(i + 1, len(filtered)):
                fb = filtered[j]
                key = (fa, fb)
                pair_count[key] += 1
                pair_weight[key] += w
                if ts > pair_last_ts[key]:
                    pair_last_ts[key] = ts

    if not incremental:
        conn.execute("DELETE FROM git_file_commits;")
        conn.execute("DELETE FROM git_cochange_pairs;")
    elif decay_existing != 1.0:
        conn.execute("UPDATE git_file_commits SET weighted_commits = weighted_commits * ?;", (decay_existing,))
        conn.execute("UPDATE git_cochange_pairs SET weighted_score = weighted_score * ?;", (decay_existing,))

    if file_count:
        conn.executemany(
            """
            INSERT INTO git_file_commits (file_path, commit_count, weighted_commits, last_commit_ts)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                commit_count = git_file_commits.commit_count + excluded.commit_count,
                weighted_commits = git_file_commits.weighted_commits + excluded.weighted_commits,
                last_commit_ts = MAX(git_file_commits.last_commit_ts, excluded.last_commit_ts);
            """,
            [(f, file_count[f], file_weight[f], file_last_ts[f]) for f in file_count],
        )

    if pair_count:
        # Retain count-1 pairs on both full rebuilds and incremental updates so pairs first seen
        # once before a sync still accumulate to min_support on subsequent commits without edge loss.
        pair_rows = [(a, b, cnt, pair_weight[(a, b)], pair_last_ts[(a, b)]) for (a, b), cnt in pair_count.items()]
        conn.executemany(
            """
            INSERT INTO git_cochange_pairs (file_a, file_b, cochange_count, weighted_score, last_commit_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(file_a, file_b) DO UPDATE SET
                cochange_count = git_cochange_pairs.cochange_count + excluded.cochange_count,
                weighted_score = git_cochange_pairs.weighted_score + excluded.weighted_score,
                last_commit_ts = MAX(git_cochange_pairs.last_commit_ts, excluded.last_commit_ts);
            """,
            pair_rows,
        )

    _, subproject_prefix = _git_subproject_prefix(git_root, git_source_root)
    pref_slash = f"{subproject_prefix}/" if subproject_prefix else ""
    watched_dirs: set[str] = (
        {d for d in state.get("gitattributes_watched_dirs", "").splitlines() if d} if incremental else set()
    )
    for rel_f in non_ignored_candidates:
        norm_f = _normalize_rel_path(rel_f)
        if not norm_f:
            continue
        cur_dir = ""
        for seg in f"{pref_slash}{norm_f}".split("/")[:-1]:
            cur_dir = f"{cur_dir}/{seg}" if cur_dir else seg
            watched_dirs.add(cur_dir)
    watched_dirs_val = "\n".join(sorted(watched_dirs))

    final_gitattrs_sig = (
        current_gitattrs_sig
        if head_ref is not None
        else _read_gitattributes_signature(
            conn,
            git_root,
            git_source_root,
            head_sha=None,
            prev_sig=current_gitattrs_sig,
            extra_rel_files=non_ignored_candidates,
        )
    )
    conn.executemany(
        "INSERT OR REPLACE INTO git_cochange_state (key, value) VALUES (?, ?);",
        [
            ("last_head_sha", head_sha),
            ("status", "ok"),
            ("config_sig", config_sig),
            ("shallow_sig", current_shallow_sig),
            ("gitattributes_sig", final_gitattrs_sig),
            ("gitattributes_watched_dirs", watched_dirs_val),
            ("window_commits", str(window_commits)),
            ("max_files_per_commit", str(max_files_per_commit)),
            ("half_life_days", str(half_life_days)),
            ("commits_ingested", str(prev_ingested + ingested_commits)),
            ("total_weighted_commits", repr(prev_total_w + added_w)),
            ("anchor_ts", str(new_anchor_ts)),
        ],
    )

    projected = project_component_cochange_edges(conn, repo_root=resolved_root, ws_exclude=ws_exclude)
    return {
        "mode": "incremental" if incremental else "full_rebuild",
        "commits_scanned": len(commits),
        "commits_ingested": prev_ingested + ingested_commits,
        "projected_edges": projected,
    }


def query_cochanged_files(
    conn: sqlite3.Connection,
    files: Sequence[str] | Iterable[str],
    *,
    repo_root: Path | None = None,
    limit: int = 5,
    min_support: int = COCHANGE_FILE_MIN_SUPPORT,
    min_conf: float = COCHANGE_FILE_MIN_CONFIDENCE,
    min_lift: float = COCHANGE_FILE_MIN_LIFT,
    ws_exclude: tuple[str, ...] = (),
) -> list[dict[str, Any]]:
    """Query top calibrated non-import sibling files historically co-changed with ``files``."""
    if limit <= 0:
        return []
    clean_inputs = list(dict.fromkeys(norm for f in files if (norm := _normalize_rel_path(str(f)))))
    if not clean_inputs:
        return []
    input_set = set(clean_inputs)

    state = _read_state_map(conn)
    if state.get("status") != "ok":
        return []
    try:
        total_w = float(state.get("total_weighted_commits", "0.0"))
    except ValueError:
        total_w = 0.0
    if total_w <= 0.0:
        return []

    static_couplings: set[tuple[str, str]] = set()
    for src_f, tgt_f in conn.execute("SELECT src_file, target_ref FROM code_couplings;").fetchall():
        ns = _normalize_rel_path(str(src_f or ""))
        nt = _normalize_rel_path(str(tgt_f or ""))
        if ns and nt and ns != nt:
            static_couplings.add((ns, nt))
            static_couplings.add((nt, ns))

    src_weights: dict[str, float] = {}
    for chunk in iter_sqlite_chunks(clean_inputs):
        ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT file_path, weighted_commits FROM git_file_commits WHERE file_path IN ({ph});",
            tuple(chunk),
        ).fetchall():
            if r[0] and float(r[1] or 0.0) > 0.0:
                src_weights[str(r[0])] = float(r[1])
    if not src_weights:
        return []

    raw_rows: list[tuple[Any, Any, Any, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for chunk in iter_sqlite_chunks(clean_inputs):
        ph = ",".join("?" for _ in chunk)
        for row in conn.execute(
            f"""
            SELECT file_a, file_b, cochange_count, weighted_score
            FROM git_cochange_pairs
            WHERE cochange_count >= ?
              AND (file_a IN ({ph}) OR file_b IN ({ph}));
            """,
            (int(min_support), *chunk, *chunk),
        ).fetchall():
            pair_key = (str(row[0]), str(row[1]))
            if pair_key not in seen_pairs:
                seen_pairs.add(pair_key)
                raw_rows.append((row[0], row[1], row[2], row[3]))
    if not raw_rows:
        return []

    cand_files: set[str] = set()
    edges_to_eval: list[tuple[str, str, int, float]] = []
    for fa_raw, fb_raw, cnt_raw, wab_raw in raw_rows:
        fa, fb = str(fa_raw), str(fb_raw)
        cnt, wab = int(cnt_raw), float(wab_raw)
        if fa in input_set and fb not in input_set:
            edges_to_eval.append((fa, fb, cnt, wab))
            cand_files.add(fb)
        if fb in input_set and fa not in input_set:
            edges_to_eval.append((fb, fa, cnt, wab))
            cand_files.add(fa)

    if not cand_files:
        return []

    dst_weights: dict[str, float] = {}
    for chunk in iter_sqlite_chunks(sorted(cand_files)):
        c_ph = ",".join("?" for _ in chunk)
        for r in conn.execute(
            f"SELECT file_path, weighted_commits FROM git_file_commits WHERE file_path IN ({c_ph});",
            tuple(chunk),
        ).fetchall():
            if r[0] and float(r[1] or 0.0) > 0.0:
                dst_weights[str(r[0])] = float(r[1])

    best_by_dst: dict[str, tuple[float, dict[str, Any]]] = {}
    for src, dst, cnt, wab in edges_to_eval:
        if (src, dst) in static_couplings:
            continue
        if ws_exclude and is_excluded_by_config(dst, ws_exclude):
            continue
        if repo_root is not None and not (repo_root / dst).is_file():
            continue
        ws = src_weights.get(src, 0.0)
        wd = dst_weights.get(dst, 0.0)
        if ws <= 0.0 or wd <= 0.0:
            continue
        conf = min(1.0, wab / ws)
        p_dst = wd / total_w
        lift = conf / p_dst if p_dst > 0.0 else 0.0
        if conf < min_conf or lift < min_lift:
            continue
        score = conf * math.log1p(lift)
        entry = {
            "file": dst,
            "source_file": src,
            "count": cnt,
            "confidence": round(conf, 2),
            "lift": round(lift, 1),
            "provenance": "git_cochange",
        }
        prev = best_by_dst.get(dst)
        if prev is None or (score, cnt, conf) > (prev[0], prev[1]["count"], prev[1]["confidence"]):
            best_by_dst[dst] = (score, entry)

    ranked = sorted(best_by_dst.values(), key=lambda item: (-item[0], -item[1]["count"], item[1]["file"]))
    return [item[1] for item in ranked[:limit]]


def get_git_cochange_status(conn: sqlite3.Connection) -> dict[str, Any]:
    """Return read-only telemetry for the persisted Git co-change coupling tables."""
    state = _read_state_map(conn)
    try:
        tracked_files = int(conn.execute("SELECT COUNT(*) FROM git_file_commits;").fetchone()[0])
        stored_pairs = int(conn.execute("SELECT COUNT(*) FROM git_cochange_pairs;").fetchone()[0])
        projected_edges = int(
            conn.execute("SELECT COUNT(*) FROM edges WHERE provenance = 'git_cochange';").fetchone()[0]
        )
    except sqlite3.Error:
        tracked_files = 0
        stored_pairs = 0
        projected_edges = 0

    def _int(key: str, default: int) -> int:
        try:
            return int(state.get(key, str(default)))
        except ValueError:
            return default

    return {
        "status": state.get("status", "not_synced"),
        "last_head_sha": state.get("last_head_sha", ""),
        "commits_ingested": _int("commits_ingested", 0),
        "tracked_files": tracked_files,
        "stored_pairs": stored_pairs,
        "projected_edges": projected_edges,
        "window_commits": _int("window_commits", DEFAULT_COCHANGE_WINDOW_COMMITS),
        "max_files_per_commit": _int("max_files_per_commit", DEFAULT_COCHANGE_MAX_FILES_PER_COMMIT),
        "half_life_days": _int("half_life_days", DEFAULT_COCHANGE_HALF_LIFE_DAYS),
    }
