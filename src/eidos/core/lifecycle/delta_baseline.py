"""Git-baseline resolution and mutation target path lookup for SpecDeltas (CMP-DELTA-ENGINE)."""

from __future__ import annotations

import contextlib
import hashlib
import posixpath
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.lifecycle.catalog import find_spec_by_id_or_path
from eidos.core.spec.models import InvariantModel, resolve_entity_prefix_meta
from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.project import (
    _safe_is_file,
    _safe_resolve_or_none,
    find_git_root,
    is_safe_git_ref,
    is_shallow_git_repository,
    normalize_rel_path,
    read_git_head_sha,
)

SUPPORTED_MUTATION_OPERATIONS: frozenset[str] = frozenset({"add", "modify", "remove", "deprecate"})


@dataclass
class MutationVerificationItem:
    """Status of an individual mutation verified against the living specification catalog."""

    action: str
    target: str
    verified: bool
    status: str  # "FOUND", "MISSING", "ABSENT_AS_EXPECTED", "STILL_PRESENT", "DEPRECATED", "ACTIVE_NOT_DEPRECATED"
    details: str = ""
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "target": self.target,
            "verified": self.verified,
            "status": self.status,
            "details": self.details,
            "failure_reason": self.failure_reason,
        }


@dataclass
class DeltaVerificationReport:
    """Consolidated verification report for all mutations declared in a SpecDelta."""

    delta_id: str
    delta_file: Path
    total_mutations: int
    verified_count: int
    is_verified: bool
    mutations: list[MutationVerificationItem] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "delta_id": self.delta_id,
            "delta_file": str(self.delta_file),
            "total_mutations": self.total_mutations,
            "verified_count": self.verified_count,
            "is_verified": self.is_verified,
            "mutations": [m.to_dict() for m in self.mutations],
        }


def _extract_mutation_target(m: dict[str, Any]) -> str:
    """Extract primary target identifier or path from a composable mutation dictionary."""
    direct_target = m.get("target")
    if direct_target and isinstance(direct_target, str) and direct_target.strip():
        return direct_target.strip()
    return "unspecified_target"


def normalize_delta_mutation(m: dict[str, Any]) -> dict[str, Any]:
    """Normalize a composable SpecDelta mutation dictionary (operation + target)."""
    if not isinstance(m, dict):
        return {}
    norm: dict[str, Any] = dict(m)
    raw_op = str(norm.get("operation") or "").strip().lower()
    raw_target = str(norm.get("target") or "").strip()

    if raw_op:
        norm["operation"] = raw_op
    if raw_target:
        norm["target"] = raw_target

    if raw_target:
        t_meta = resolve_entity_prefix_meta(raw_target)
        if t_meta is not None:
            norm["entity_type"] = t_meta[1]

    return norm


def _digest_dict(data: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest for a frontmatter sub-dictionary."""
    return hashlib.sha256(
        orjson.dumps(data, option=orjson.OPT_SORT_KEYS | orjson.OPT_NON_STR_KEYS, default=str)
    ).hexdigest()


def _resolve_git_repo_root(eidos_dir: Path) -> Path | None:
    """Return the enclosing Git repository root for eidos_dir across ancestor directories (including monorepo sub-projects)."""
    resolved = eidos_dir.resolve()
    start = resolved if resolved.exists() else resolved.parent
    return find_git_root(start)


def _resolve_git_head_sha(eidos_dir: Path) -> str | None:
    """Resolve the current Git HEAD commit SHA for eidos_dir, or None if not in a Git repository with commits."""
    repo_root = _resolve_git_repo_root(eidos_dir)
    return read_git_head_sha(repo_root) if repo_root is not None else None


def _resolve_delta_lookup(eidos_dir: Path, target: str) -> tuple[Path | None, str | None]:
    """Resolve a SpecDelta target across deltas/ and eidos_dir, capturing ambiguity errors cleanly."""
    target_clean = target.strip()
    has_path_sep = "/" in target_clean or "\\" in target_clean
    search_order = (eidos_dir, eidos_dir / "deltas") if has_path_sep else (eidos_dir / "deltas", eidos_dir)
    try:
        for search_dir in search_order:
            fp = find_spec_by_id_or_path(search_dir, target)
            if fp:
                return fp, None
        return None, None
    except ValueError as exc:
        return None, str(exc)


def _digest_normalized_bytes(raw_bytes: bytes) -> str:
    """Compute SHA-256 digest after normalizing CRLF line endings to LF."""
    return hashlib.sha256(raw_bytes.replace(b"\r\n", b"\n")).hexdigest()


def _is_shallow_git_repo(repo_root: Path) -> bool:
    """Return True if repo_root is a shallow Git repository (--depth / fetch-depth)."""
    return is_shallow_git_repository(repo_root)


def _inspect_delta_git_creation(
    repo_root: Path,
    rel_delta: str,
    *,
    check_in_head: bool,
    head_ref: str = "HEAD",
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] | None = None,
) -> tuple[bool, str | None, bool]:
    """Return cached ``(delta_in_head, earliest_commit, has_parent)`` for ``rel_delta`` at ``head_ref``."""
    eff_head = (head_ref or "HEAD").strip() or "HEAD"
    if not is_safe_git_ref(eff_head) or any(ch in rel_delta for ch in ("\x00", "\r", "\n")):
        return False, None, False
    cache_key = (repo_root, rel_delta, check_in_head, eff_head)
    if creation_cache is not None and cache_key in creation_cache:
        return creation_cache[cache_key]

    delta_in_head = False
    earliest_commit: str | None = None
    has_parent = False
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if check_in_head:
            cat_res = subprocess.run(
                ["git", "-C", str(repo_root), "cat-file", "-e", f"{eff_head}:{rel_delta}"],
                capture_output=True,
                timeout=5,
                check=False,
            )
            delta_in_head = cat_res.returncode == 0
        log_res = subprocess.run(
            [
                "git",
                "-C",
                str(repo_root),
                "log",
                "--diff-filter=A",
                "--format=%H",
                "--end-of-options",
                eff_head,
                "--",
                rel_delta,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        commits = [ln.strip() for ln in log_res.stdout.splitlines() if ln.strip()]
        probe_commit = commits[-1] if commits else (eff_head if check_in_head and delta_in_head else None)
        earliest_commit = commits[-1] if commits else None
        if probe_commit is not None:
            parent_res = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{probe_commit}~1"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            has_parent = parent_res.returncode == 0

    result = (delta_in_head, earliest_commit, has_parent)
    if creation_cache is not None:
        creation_cache[cache_key] = result
    return result


def _git_rel_path(
    path: Path,
    repo_root: Path,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
) -> str | None:
    """Resolve `path` relative to `repo_root` (remapping `snapshot_root` prefixes for commit-range drift snapshots)."""
    resolved = path.resolve()
    if snapshot_root is not None:
        try:
            sub_rel = resolved.relative_to(snapshot_root.resolve()).as_posix()
            return f"{git_sub_prefix}/{sub_rel}".strip("/") if git_sub_prefix else sub_rel
        except ValueError:
            pass
    try:
        return resolved.relative_to(repo_root).as_posix()
    except ValueError:
        return None


def _resolve_git_baseline_sha(
    eidos_dir: Path,
    delta_file: Path,
    target_key: str,
    target_file: Path | None,
    *,
    rev_cache: dict[Path, list[str]] | None = None,
    blob_cache: dict[tuple[str, str], tuple[bytes | None, dict[str, Any] | None]] | None = None,
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] | None = None,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> str | None:
    """Recover the pre-delta baseline SHA-256 of target_key from vcs.base_commit or Git history."""
    if target_file is None or not target_file.exists():
        return None

    repo_root = git_repo_root.resolve() if git_repo_root is not None else _resolve_git_repo_root(eidos_dir)
    if repo_root is None:
        return None

    rel_target = _git_rel_path(target_file, repo_root, snapshot_root=snapshot_root, git_sub_prefix=git_sub_prefix)
    if rel_target is None:
        return None

    eff_head_ref = (head_ref or "HEAD").strip() or "HEAD"
    eff_base_ref = base_ref.strip() if isinstance(base_ref, str) and base_ref.strip() else None
    if eff_base_ref is not None and not is_safe_git_ref(eff_base_ref):
        eff_base_ref = None

    def _compute_fallback_revs(
        *,
        head_ref: str = eff_head_ref,
        base_ref: str | None = eff_base_ref,
    ) -> list[str]:
        fb_revs: list[str] = []
        is_shallow = _is_shallow_git_repo(repo_root)
        delta_in_head = False
        safe_head = (head_ref or "HEAD").strip() or "HEAD"
        if not is_safe_git_ref(safe_head):
            return fb_revs
        safe_base = base_ref.strip() if isinstance(base_ref, str) and base_ref.strip() else None
        if safe_base is not None and not is_safe_git_ref(safe_base):
            safe_base = None

        def _add_fb(cand: str | None) -> None:
            if cand and is_safe_git_ref(cand) and cand not in fb_revs:
                fb_revs.append(cand)

        rel_delta = _git_rel_path(delta_file, repo_root, snapshot_root=snapshot_root, git_sub_prefix=git_sub_prefix)
        if rel_delta is not None:
            delta_in_head, first_commit, has_parent = _inspect_delta_git_creation(
                repo_root,
                rel_delta,
                check_in_head=is_shallow,
                head_ref=safe_head,
                creation_cache=creation_cache,
            )
            if first_commit is not None:
                if has_parent:
                    _add_fb(f"{first_commit}~1")
                    _add_fb(first_commit)
                elif not (is_shallow and delta_in_head):
                    _add_fb(first_commit)

        if not (is_shallow and delta_in_head):
            if not fb_revs:
                _add_fb(safe_base)
                with contextlib.suppress(OSError, subprocess.SubprocessError):
                    for base_branch in ("origin/main", "main", "origin/master", "master"):
                        mb_res = subprocess.run(
                            ["git", "-C", str(repo_root), "merge-base", "--end-of-options", safe_head, base_branch],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=5,
                            check=False,
                        )
                        if mb_res.returncode == 0 and mb_res.stdout.strip():
                            _add_fb(mb_res.stdout.strip())
                if safe_head == "HEAD" and snapshot_root is None:
                    _add_fb("HEAD")
                else:
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        parent_res = subprocess.run(
                            ["git", "-C", str(repo_root), "rev-parse", "--verify", "--quiet", f"{safe_head}~1"],
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=5,
                            check=False,
                        )
                        if parent_res.returncode == 0 and parent_res.stdout.strip():
                            _add_fb(parent_res.stdout.strip())
            elif safe_base is not None:
                _add_fb(safe_base)
        return fb_revs

    tried_fallback = False
    if rev_cache is not None and delta_file in rev_cache:
        revs = list(rev_cache[delta_file])
        tried_fallback = len(revs) > 1 or (bool(revs) and revs[0] == "HEAD")
    else:
        revs = []
        if delta_file.exists():
            with contextlib.suppress(OSError):
                dlt_fm, _, _ = extract_frontmatter(delta_file.read_text(encoding="utf-8"))
                if isinstance(dlt_fm, dict):
                    vcs_block = dlt_fm.get("vcs")
                    if isinstance(vcs_block, dict):
                        base_commit = vcs_block.get("base_commit")
                        if isinstance(base_commit, str) and is_safe_git_ref(base_commit.strip()):
                            revs.append(base_commit.strip())
        if not revs:
            revs = _compute_fallback_revs()
            tried_fallback = True
        if rev_cache is not None:
            rev_cache[delta_file] = list(revs)

    def _digest_from_rev(rev: str) -> tuple[bool, str | None]:
        """Return (blob_found, digest_or_none) for (rev, rel_target)."""
        if not rel_target or not is_safe_git_ref(rev) or any(ch in rel_target for ch in ("\x00", "\r", "\n")):
            return False, None
        cache_key = (rev, rel_target)
        raw_bytes: bytes | None = None
        hist_fm: dict[str, Any] | None = None
        if blob_cache is not None and cache_key in blob_cache:
            raw_bytes, hist_fm = blob_cache[cache_key]
        else:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                show_res = subprocess.run(
                    ["git", "-C", str(repo_root), "show", "--end-of-options", f"{rev}:{rel_target}", "--"],
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                if show_res.returncode == 0:
                    raw_bytes = show_res.stdout
            if blob_cache is not None:
                blob_cache[cache_key] = (raw_bytes, None)

        if raw_bytes is None:
            return False, None

        if target_key.startswith("INV-"):
            if hist_fm is None:
                parsed_fm, _, _ = extract_frontmatter(raw_bytes.decode("utf-8", errors="replace"))
                hist_fm = parsed_fm if isinstance(parsed_fm, dict) else {}
                if blob_cache is not None:
                    blob_cache[cache_key] = (raw_bytes, hist_fm)
            if hist_fm:
                invs = list(hist_fm.get("invariants", []) or [])
                tech = hist_fm.get("technical")
                if isinstance(tech, dict) and isinstance(tech.get("invariants"), list):
                    invs.extend(tech["invariants"])
                for inv in invs:
                    if isinstance(inv, dict) and str(inv.get("id") or "").strip() == target_key:
                        try:
                            norm_inv = InvariantModel.model_validate(inv).model_dump(exclude_none=True)
                        except Exception:
                            norm_inv = inv
                        return True, _digest_dict(norm_inv)
            return True, None
        return True, _digest_normalized_bytes(raw_bytes)

    for rev in revs:
        found, digest = _digest_from_rev(rev)
        if found:
            return digest

    if not tried_fallback:
        extra_revs = [r for r in _compute_fallback_revs() if r not in revs]
        if extra_revs:
            revs.extend(extra_revs)
            if rev_cache is not None:
                rev_cache[delta_file] = list(revs)
            for rev in extra_revs:
                found, digest = _digest_from_rev(rev)
                if found:
                    return digest

    return None


def _resolve_safe_spec_candidate(
    base_dir: Path,
    raw_rel: str,
    walk_bound: Path,
    resolved_eidos: Path,
) -> Path | None:
    """Resolve ``raw_rel`` from ``base_dir`` strictly within ``resolved_eidos``, rejecting symlinks and escapes."""
    cleaned = raw_rel.strip().replace("\\", "/")
    if (
        not cleaned
        or "\x00" in cleaned
        or cleaned.startswith("/")
        or Path(cleaned).is_absolute()
        or (len(cleaned) >= 2 and cleaned[1] == ":")
    ):
        return None
    base_res = _safe_resolve_or_none(base_dir)
    bound_res = _safe_resolve_or_none(walk_bound)
    if base_res is None or bound_res is None or not base_res.is_relative_to(bound_res):
        return None
    cur = base_res
    for seg in cleaned.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if cur == bound_res:
                return None
            cur = cur.parent
            if cur != bound_res and not cur.is_relative_to(bound_res):
                return None
            continue
        cur = cur / seg
        try:
            if cur.is_symlink():
                return None
        except OSError:
            return None
    if not _safe_is_file(cur) or not _safe_is_file(base_res / cleaned):
        return None
    resolved_cand = _safe_resolve_or_none(cur)
    if resolved_cand is None or not resolved_cand.is_relative_to(resolved_eidos):
        return None
    return resolved_cand


_EIDOS_TOP_DIRS: frozenset[str] = frozenset(
    {
        "architecture",
        "domains",
        "policies",
        "personas",
        "design",
        "deltas",
        "explorations",
        "memory",
    }
)
_EIDOS_ROOT_SPEC_FILES: frozenset[str] = frozenset({"system.md", "architecture.md", "security.md"})


def resolve_delta_target_path(
    raw_target: str,
    delta_rel_path: str,
    *,
    eidos_rel_prefix: str = "eidos",
) -> str | None:
    """Resolve a SpecDelta path target (including ``./`` or ``../``) to a normalized repo-relative POSIX path.

    Returns ``None`` for entity IDs (without path separators or spec/schema extensions) or any path escaping
    outside ``eidos_rel_prefix``. Joins only explicit ``./``- or ``../``-prefixed targets against the delta's
    directory so top-level or prefix-qualified paths collapse directly without prepending ``deltas/``.
    """
    clean = str(raw_target or "").strip().strip("'\"").strip()
    if not clean or "\x00" in clean:
        return None
    raw_posix = clean.replace("\\", "/")
    if raw_posix.startswith("/") or (len(raw_posix) >= 2 and raw_posix[1] == ":"):
        return None
    if "/" not in raw_posix and not raw_posix.lower().endswith((".md", ".json", ".yaml", ".yml")):
        return None

    pref = normalize_rel_path(eidos_rel_prefix).strip("/")
    if pref == ".":
        pref = ""
    pref_low = pref.lower()

    if raw_posix.startswith(("./", "../")):
        delta_posix = normalize_rel_path(str(delta_rel_path or "").replace("\\", "/"))
        base_dir = posixpath.dirname(delta_posix) if delta_posix else (f"{pref}/deltas" if pref else "deltas")
        if not base_dir:
            base_dir = f"{pref}/deltas" if pref else "deltas"
        elif pref:
            base_low = base_dir.lower()
            if base_low != pref_low and not base_low.startswith(f"{pref_low}/"):
                base_dir = f"{pref}/{base_dir}"
        joined = posixpath.normpath(posixpath.join(base_dir, raw_posix))
        if joined in ("", ".", "..") or joined.startswith("../"):
            return None
        norm = normalize_rel_path(joined)
        if pref:
            norm_low = norm.lower()
            if not norm_low.startswith(f"{pref_low}/"):
                return None
        return norm

    raw_low = raw_posix.lower()
    had_pref = bool(pref) and (raw_low == pref_low or raw_low.startswith(f"{pref_low}/"))
    norm_collapsed = posixpath.normpath(raw_posix)
    if norm_collapsed in ("", ".", "..") or norm_collapsed.startswith("../"):
        return None
    norm = normalize_rel_path(norm_collapsed)
    if pref:
        norm_low = norm.lower()
        if had_pref:
            if not norm_low.startswith(f"{pref_low}/"):
                return None
            return norm
        return f"{pref}/{norm}"
    return norm


def _lexical_eidos_rel_path(
    target: str,
    eidos_dir: Path,
    delta_file: Path | None = None,
) -> str | None:
    """Return canonical eidos-relative POSIX path for a non-existent relative ``.md`` target if contained in ``eidos_dir``."""
    clean_p = target.strip().strip("'\"").strip().replace("\\", "/")
    if (
        not clean_p
        or "\x00" in clean_p
        or clean_p.startswith("/")
        or Path(clean_p).is_absolute()
        or (len(clean_p) >= 2 and clean_p[1] == ":")
    ):
        return None
    resolved_eidos = _safe_resolve_or_none(eidos_dir)
    if resolved_eidos is None:
        return None
    eidos_name_prefix = f"{resolved_eidos.name}/"
    clean_rel = clean_p.removeprefix(eidos_name_prefix)
    if clean_rel == clean_p:
        clean_rel = clean_p.removeprefix("eidos/")
    has_eidos_prefix = clean_rel != clean_p
    raw_parts = clean_p.split("/")
    first_seg_low = next((seg.lower() for seg in raw_parts if seg and seg != "."), "")
    is_standard_eidos_rel = first_seg_low in _EIDOS_TOP_DIRS
    is_bare_non_root = "/" not in clean_p and clean_p.lower() not in _EIDOS_ROOT_SPEC_FILES
    is_explicit_doc_rel = (
        clean_p.startswith(("../", "./")) or clean_p in ("..", ".") or (".." in raw_parts) or is_bare_non_root
    )

    bases: list[tuple[Path, str]] = []
    if has_eidos_prefix:
        bases.append((resolved_eidos, clean_rel))
    elif is_standard_eidos_rel and not clean_p.startswith(("../", "./")):
        bases.append((resolved_eidos, clean_p))
    elif is_explicit_doc_rel:
        if delta_file is not None:
            delta_parent_res = _safe_resolve_or_none(delta_file.parent)
            if delta_parent_res is not None and delta_parent_res.is_relative_to(resolved_eidos):
                bases.append((delta_parent_res, clean_p))
        elif not clean_rel.startswith(".."):
            bases.append((resolved_eidos, clean_rel))
    else:
        bases.append((resolved_eidos, clean_rel))
    for base_d, rel_s in bases:
        cur = base_d
        ok = True
        for seg in rel_s.split("/"):
            if seg in ("", "."):
                continue
            if seg == "..":
                if cur == resolved_eidos:
                    ok = False
                    break
                cur = cur.parent
                if cur != resolved_eidos and not cur.is_relative_to(resolved_eidos):
                    ok = False
                    break
                continue
            cur = cur / seg
            try:
                if cur.is_symlink():
                    ok = False
                    break
            except OSError:
                ok = False
                break
        if ok and cur != resolved_eidos and cur.is_relative_to(resolved_eidos):
            return cur.relative_to(resolved_eidos).as_posix()
    return None


def _resolve_target_path_and_id(
    target: str,
    eidos_dir: Path,
    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]],
    delta_file: Path | None = None,
) -> tuple[str, Path | None, bool]:
    """Resolve a mutation target (entity ID or relative/eidos-prefixed/doc-relative .md path) to (catalog_id, resolved_path, exists)."""
    if target in specs_by_id:
        p = specs_by_id[target][0]
        exists = _safe_is_file(p)
        resolved_p = _safe_resolve_or_none(p)
        return target, (resolved_p if (exists and resolved_p is not None) else p), exists
    if "/" in target or "\\" in target or target.endswith(".md"):
        clean_p = target.strip("'\"").replace("\\", "/")
        resolved_eidos = _safe_resolve_or_none(eidos_dir)
        if resolved_eidos is None:
            return target, None, False
        eidos_name_prefix = f"{resolved_eidos.name}/"
        clean_rel = clean_p.removeprefix(eidos_name_prefix)
        if clean_rel == clean_p:
            clean_rel = clean_p.removeprefix("eidos/")
        candidate_specs: list[tuple[Path, str, Path]] = []
        if delta_file is not None:
            delta_parent_res = _safe_resolve_or_none(delta_file.parent)
            if delta_parent_res is not None and delta_parent_res.is_relative_to(resolved_eidos):
                candidate_specs.append((delta_parent_res, clean_p, resolved_eidos))
        candidate_specs.append((resolved_eidos, clean_p, resolved_eidos))
        if clean_rel != clean_p:
            candidate_specs.append((resolved_eidos, clean_rel, resolved_eidos))
        candidate_specs.append((resolved_eidos.parent, clean_p, resolved_eidos.parent))
        for base_d, rel_s, walk_bound in candidate_specs:
            resolved_cand = _resolve_safe_spec_candidate(base_d, rel_s, walk_bound, resolved_eidos)
            if resolved_cand is not None:
                for sid, (spath, _, _) in specs_by_id.items():
                    spath_res = _safe_resolve_or_none(spath)
                    if spath_res is not None and spath_res == resolved_cand:
                        return sid, resolved_cand, True
                return target, resolved_cand, True
    return target, None, False
