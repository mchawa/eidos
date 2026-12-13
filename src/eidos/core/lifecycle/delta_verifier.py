"""Stateless Git-baseline and declarative expect: post-condition verifier for SpecDeltas (CMP-DELTA-ENGINE)."""

import contextlib
import hashlib
import logging
import posixpath
import sqlite3
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import orjson

from eidos.core.lifecycle.catalog import (
    _build_spec_catalog_with_invariants,
    find_spec_by_id_or_path,
)
from eidos.core.spec.models import InvariantModel, resolve_entity_prefix_meta
from eidos.core.spec.parser import (
    extract_frontmatter,
    parse_spec_file,
    split_frontmatter_and_body,
    strip_asciidoc_comments,
)
from eidos.core.workspace.project import (
    _safe_is_file,
    _safe_resolve_or_none,
    find_git_root,
    find_repo_root,
    is_safe_git_ref,
    is_shallow_git_repository,
    normalize_rel_path,
    read_git_head_sha,
    resolve_spec_and_repo_roots,
)

_logger = logging.getLogger(__name__)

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
_EIDOS_ROOT_SPEC_FILES: frozenset[str] = frozenset({"system.adoc", "architecture.adoc"})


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
    if "/" not in raw_posix and not raw_posix.lower().endswith((".adoc", ".json", ".yaml", ".yml")):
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
    """Return canonical eidos-relative POSIX path for a non-existent relative ``.adoc`` target if contained in ``eidos_dir``."""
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
    """Resolve a mutation target (entity ID or relative/eidos-prefixed/doc-relative .adoc path) to (catalog_id, resolved_path, exists)."""
    if target in specs_by_id:
        p = specs_by_id[target][0]
        exists = _safe_is_file(p)
        resolved_p = _safe_resolve_or_none(p)
        return target, (resolved_p if (exists and resolved_p is not None) else p), exists
    if "/" in target or "\\" in target or target.endswith(".adoc"):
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


_PROSE_EXPECT_FIELDS: frozenset[str] = frozenset(
    {
        "rule",
        "description",
        "motivation",
        "summary",
        "title",
        "details",
        "decision",
        "rationale",
    }
)


def _resolve_frontmatter_path(target_dict: dict[str, Any], key_path: str) -> tuple[bool, Any]:
    """Resolve an exact or dot-separated key path across nested dicts and lists of dicts."""
    if not isinstance(target_dict, dict):
        return False, None
    if key_path in target_dict:
        return True, target_dict[key_path]
    if "." not in key_path:
        return False, None
    segments = key_path.split(".")
    if len(segments) < 2 or any(not seg for seg in segments):
        return False, None
    current: Any = target_dict
    for seg in segments:
        if isinstance(current, dict):
            if seg not in current:
                return False, None
            current = current[seg]
        elif isinstance(current, list):
            if not current:
                return False, []
            projected: list[Any] = []
            found_any = False
            for elem in current:
                if isinstance(elem, dict) and seg in elem:
                    found_any = True
                    val = elem[seg]
                    if isinstance(val, list):
                        projected.extend(val)
                    else:
                        projected.append(val)
            if not found_any:
                return False, None
            current = projected
        else:
            return False, None
    return True, current


def _strip_spec_comments(raw_text: str) -> str:
    """Strip YAML frontmatter '#' comment lines and AsciiDoc '//' comment lines/blocks."""
    raw_yaml, body = split_frontmatter_and_body(raw_text)
    if raw_yaml is not None:
        fm_lines = [ln for ln in raw_yaml.splitlines() if not ln.strip().startswith("#")]
        fm_out = ["---", *fm_lines, "---"]
        body_clean = strip_asciidoc_comments(body)
        if body_clean:
            return "\n".join(fm_out) + "\n" + body_clean
        return "\n".join(fm_out)
    cleaned_no_bom = raw_text.lstrip("\ufeff")
    lines = cleaned_no_bom.splitlines()
    if lines and lines[0].strip() == "---":
        fm_unclosed = [lines[0], *[ln for ln in lines[1:] if not ln.strip().startswith("#")]]
        return "\n".join(fm_unclosed)
    return strip_asciidoc_comments(raw_text)


def _normalize_expect_spec(
    expect: dict[str, Any] | None,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Normalize structured (body/frontmatter) expect assertions into (contains, not_contains, frontmatter)."""
    contains_items: list[str] = []
    not_contains_items: list[str] = []
    fm_expectations: dict[str, Any] = {}
    if not isinstance(expect, dict) or not expect:
        return contains_items, not_contains_items, fm_expectations

    def _extend_str_list(dest: list[str], raw_val: Any) -> None:
        if isinstance(raw_val, list):
            for item in raw_val:
                if item is not None:
                    dest.append(str(item))
        elif raw_val is not None:
            dest.append(str(raw_val))

    body_block = expect.get("body")
    if isinstance(body_block, dict):
        if "contains" in body_block:
            _extend_str_list(contains_items, body_block["contains"])
        if "not_contains" in body_block:
            _extend_str_list(not_contains_items, body_block["not_contains"])

    fm_block = expect.get("frontmatter")
    if isinstance(fm_block, dict):
        for fk, fv in fm_block.items():
            if fk == "custom" and isinstance(fv, dict):
                fm_expectations.update(fv)
            else:
                fm_expectations[fk] = fv

    return contains_items, not_contains_items, fm_expectations


def _evaluate_declarative_postcondition(
    m: dict[str, Any],
    target: str,
    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]],
    invariant_map: dict[str, tuple[Path, dict[str, Any]]],
    target_file: Path | None = None,
    diagnostics: list[str] | None = None,
) -> bool | None:
    """Evaluate declarative expect block if present on a mutation.

    Returns True if satisfied, False if unsatisfied, or None if no declarative post-condition is specified.
    """
    expect = m.get("expect")
    if isinstance(expect, dict) and expect:
        unsupported_top = [k for k in expect if k not in ("body", "frontmatter")]
        if unsupported_top:
            if diagnostics is not None:
                diagnostics.append(
                    f"expect contains unsupported top-level keys {unsupported_top} (expected 'body' and/or 'frontmatter')"
                )
            return False

        body_block = expect.get("body")
        if body_block is not None:
            if not isinstance(body_block, dict):
                if diagnostics is not None:
                    diagnostics.append("expect.body must be a mapping")
                return False
            unsupported_body = [k for k in body_block if k not in ("contains", "not_contains")]
            if unsupported_body:
                if diagnostics is not None:
                    diagnostics.append(
                        f"expect.body contains unsupported keys {unsupported_body} (expected 'contains' and/or 'not_contains')"
                    )
                return False

        fm_block = expect.get("frontmatter")
        if fm_block is not None and not isinstance(fm_block, dict):
            if diagnostics is not None:
                diagnostics.append("expect.frontmatter must be a mapping")
            return False

        contains_items, not_contains_items, fm_expectations = _normalize_expect_spec(expect)
        contains_items = [item for item in contains_items if item]
        not_contains_items = [item for item in not_contains_items if item]
        if not contains_items and not not_contains_items and not fm_expectations:
            return None

        target_dict: dict[str, Any] = {}
        raw_text = ""
        if target in invariant_map:
            inv_path, inv_data = invariant_map[target]
            target_dict = inv_data
            if inv_path.exists():
                raw_text = inv_path.read_text(encoding="utf-8")
        elif target in specs_by_id:
            spec_path, _, spec_fm = specs_by_id[target]
            target_dict = spec_fm or {}
            if spec_path.exists():
                raw_text = spec_path.read_text(encoding="utf-8")
        elif target_file is not None and target_file.exists():
            raw_text = target_file.read_text(encoding="utf-8")
            parsed_fm, _, _ = extract_frontmatter(raw_text)
            if isinstance(parsed_fm, dict):
                target_dict = parsed_fm

        uncommented_body = ""
        if raw_text:
            fm_dict, extracted_body, fm_err = extract_frontmatter(raw_text)
            if fm_dict is not None and fm_err is None:
                uncommented_body = strip_asciidoc_comments(extracted_body) if extracted_body else ""
            else:
                uncommented_body = _strip_spec_comments(raw_text)

        for needle in contains_items:
            if needle not in uncommented_body:
                if diagnostics is not None:
                    diagnostics.append(f"body.contains missing '{needle}'")
                return False

        for forbidden in not_contains_items:
            if forbidden and forbidden in uncommented_body:
                if diagnostics is not None:
                    diagnostics.append(f"body.not_contains matched forbidden '{forbidden}'")
                return False

        for k, exp_v in fm_expectations.items():
            if "." in k:
                segs = k.split(".")
                if len(segs) < 2 or any(not seg for seg in segs):
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} has malformed dotted key path")
                    return False
            found_key, actual = _resolve_frontmatter_path(target_dict, k)
            leaf_key = k.rsplit(".", 1)[-1]
            is_prose = leaf_key in _PROSE_EXPECT_FIELDS
            if exp_v is None:
                if found_key and actual is not None:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} expected None (absent/deleted), got {actual!r}")
                    return False
                continue
            if not found_key:
                if isinstance(actual, list) and isinstance(exp_v, list) and not exp_v:
                    continue
                if diagnostics is not None:
                    diagnostics.append(f"frontmatter.{k} expected {exp_v!r}, got None")
                return False
            if isinstance(exp_v, str) and isinstance(actual, str):
                if is_prose:
                    matched_prose = (
                        (actual.strip() == "") if not exp_v.strip() else (exp_v in actual or actual == exp_v)
                    )
                    if not matched_prose:
                        if diagnostics is not None:
                            diagnostics.append(f"frontmatter.{k} expected '{exp_v}', got '{actual}'")
                        return False
                elif actual.strip() != exp_v.strip():
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} expected '{exp_v}', got '{actual}'")
                    return False
            elif isinstance(actual, list) and isinstance(exp_v, list):
                if not exp_v:
                    if actual:
                        if diagnostics is not None:
                            diagnostics.append(f"frontmatter.{k} expected empty list [], got {actual}")
                        return False
                    continue
                missing_items = [
                    item
                    for item in exp_v
                    if item not in actual
                    and not (
                        is_prose
                        and isinstance(item, str)
                        and bool(item.strip())
                        and any(isinstance(a, str) and item in a for a in actual)
                    )
                ]
                if missing_items:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing expected list items {missing_items} in {actual}")
                    return False
            elif isinstance(actual, list) and not isinstance(exp_v, list):
                matched_in_list = exp_v in actual or (
                    is_prose
                    and isinstance(exp_v, str)
                    and bool(exp_v.strip())
                    and any(isinstance(a, str) and exp_v in a for a in actual)
                )
                if not matched_in_list:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing '{exp_v}' in {actual}")
                    return False
            elif isinstance(actual, str) and isinstance(exp_v, list) and exp_v:
                missing_items = [
                    item
                    for item in exp_v
                    if not (
                        isinstance(item, str)
                        and (
                            ((actual.strip() == "") if not item.strip() else (item in actual or actual == item))
                            if is_prose
                            else actual.strip() == item.strip()
                        )
                    )
                ]
                if missing_items:
                    if diagnostics is not None:
                        diagnostics.append(f"frontmatter.{k} missing expected list items {missing_items} in {actual!r}")
                    return False
            elif actual != exp_v:
                if diagnostics is not None:
                    diagnostics.append(f"frontmatter.{k} expected {exp_v!r}, got {actual!r}")
                return False
        return True

    return None


def _is_shallow_committed_delta(
    eidos_dir: Path,
    delta_file: Path,
    *,
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] | None = None,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
) -> bool:
    """Return True if delta_file is committed in a shallow Git clone whose pre-delta parent commit is grafted away."""
    repo_root = git_repo_root.resolve() if git_repo_root is not None else _resolve_git_repo_root(eidos_dir)
    if repo_root is None or not _is_shallow_git_repo(repo_root):
        return False
    rel_delta = _git_rel_path(delta_file, repo_root, snapshot_root=snapshot_root, git_sub_prefix=git_sub_prefix)
    if rel_delta is None:
        return False
    delta_in_head, _earliest, has_parent = _inspect_delta_git_creation(
        repo_root,
        rel_delta,
        check_in_head=True,
        head_ref=head_ref,
        creation_cache=creation_cache,
    )
    return bool(delta_in_head and not has_parent)


def _extract_decision_ids(raw_decisions: Any) -> set[str]:
    """Extract non-empty DEC-* identifiers from a frontmatter decisions list."""
    ids: set[str] = set()
    if isinstance(raw_decisions, list):
        for entry in raw_decisions:
            if isinstance(entry, dict):
                dec_id = str(entry.get("id") or "").strip()
                if dec_id:
                    ids.add(dec_id)
    return ids


def _extract_expected_decision_ids(mutation: dict[str, Any]) -> set[str]:
    """Extract expected DEC-* IDs declared under mutation.expect.frontmatter (including custom)."""
    expect = mutation.get("expect")
    if not isinstance(expect, dict):
        return set()
    exp_fm = expect.get("frontmatter")
    if not isinstance(exp_fm, dict):
        return set()
    ids: set[str] = set()
    mappings: list[dict[str, Any]] = [exp_fm]
    custom_fm = exp_fm.get("custom")
    if isinstance(custom_fm, dict):
        mappings.append(custom_fm)
    for mapping in mappings:
        raw_dec_ids = mapping.get("decisions.id")
        if isinstance(raw_dec_ids, str) and raw_dec_ids.strip():
            ids.add(raw_dec_ids.strip())
        elif isinstance(raw_dec_ids, list):
            for item in raw_dec_ids:
                if isinstance(item, str) and item.strip():
                    ids.add(item.strip())
        ids.update(_extract_decision_ids(mapping.get("decisions")))
    return ids


def _verify_modify_target_digest(
    *,
    cur_sha: str,
    decl_ok: bool | None,
    diag: list[str],
    delta_status: str,
    shallow_committed: bool,
    target_label: str,
    lookup_target: str,
    eidos_dir: Path,
    delta_file: Path,
    target_file: Path,
    rev_cache: dict[Path, list[str]],
    blob_cache: dict[tuple[str, str], tuple[bytes | None, dict[str, Any] | None]],
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]],
    git_repo_root: Path | None,
    snapshot_root: Path | None,
    git_sub_prefix: str,
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> tuple[bool, str, str | None]:
    """Evaluate post-condition + pre-delta Git baseline digest comparison for ``op == 'modify'``."""
    unchanged_msg = f"{target_label} '{lookup_target}' digest matches pre-delta baseline (no modification detected)."
    if decl_ok is not None:
        if not decl_ok:
            return False, "UNMODIFIED", ("; ".join(diag) if diag else "Declarative expect post-condition failed.")
        if delta_status == "applied":
            return True, "FOUND", None
        base_sha = _resolve_git_baseline_sha(
            eidos_dir,
            delta_file,
            lookup_target,
            target_file,
            rev_cache=rev_cache,
            blob_cache=blob_cache,
            creation_cache=creation_cache,
            git_repo_root=git_repo_root,
            snapshot_root=snapshot_root,
            git_sub_prefix=git_sub_prefix,
            head_ref=head_ref,
            base_ref=base_ref,
        )
        if base_sha is not None and cur_sha == base_sha:
            return False, "UNMODIFIED", unchanged_msg
        return True, "MODIFIED", None

    base_sha = _resolve_git_baseline_sha(
        eidos_dir,
        delta_file,
        lookup_target,
        target_file,
        rev_cache=rev_cache,
        blob_cache=blob_cache,
        creation_cache=creation_cache,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
        base_ref=base_ref,
    )
    mod_ok = (cur_sha != base_sha) if base_sha is not None else (delta_status == "applied" or shallow_committed)
    status = ("FOUND" if delta_status == "applied" else "MODIFIED") if mod_ok else "UNMODIFIED"
    return mod_ok, status, (None if mod_ok else unchanged_msg)


def verify_delta_mutations(
    eidos_dir: Path,
    delta_id_or_path: str,
    *,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> tuple[bool, str, DeltaVerificationReport | None]:
    """Verify that all composable semantic mutations declared in a SpecDelta are fulfilled in living specifications."""
    file_path, amb_err = _resolve_delta_lookup(eidos_dir, delta_id_or_path)
    if amb_err:
        return False, amb_err, None

    if not file_path or not file_path.exists():
        return False, f"SpecDelta '{delta_id_or_path}' not found.", None

    doc = parse_spec_file(file_path)
    if doc.doc_type != "delta/mutation":
        return False, f"Document at '{file_path}' is not a SpecDelta (type: {doc.doc_type}).", None

    raw_mutations = doc.frontmatter.get("mutations", [])
    if not isinstance(raw_mutations, list):
        raw_mutations = []
    if not raw_mutations:
        empty_report = DeltaVerificationReport(
            delta_id=doc.doc_id,
            delta_file=file_path,
            total_mutations=0,
            verified_count=0,
            is_verified=False,
            mutations=[],
        )
        return False, f"SpecDelta '{doc.doc_id}' declares zero mutations (mutations: []).", empty_report

    delta_status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] = {}
    shallow_committed = _is_shallow_committed_delta(
        eidos_dir,
        file_path,
        creation_cache=creation_cache,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
    )
    specs_by_id, invariant_map = _build_spec_catalog_with_invariants(eidos_dir)
    invariants = set(invariant_map.keys())
    rev_cache: dict[Path, list[str]] = {}
    blob_cache: dict[tuple[str, str], tuple[bytes | None, dict[str, Any] | None]] = {}

    delta_decision_ids = _extract_decision_ids(doc.frontmatter.get("decisions"))

    items: list[MutationVerificationItem] = []
    for raw_m in raw_mutations:
        m = normalize_delta_mutation(raw_m) if isinstance(raw_m, dict) else {}
        op = str(m.get("operation", "")).strip().lower()
        target = _extract_mutation_target(m)
        details = str(m.get("details", "")).strip()

        verified = False
        status = "UNKNOWN"
        failure_reason: str | None = None
        diag: list[str] = []

        lookup_target, target_path_resolved, target_path_exists = _resolve_target_path_and_id(
            target, eidos_dir, specs_by_id, delta_file=file_path
        )
        t_meta = resolve_entity_prefix_meta(lookup_target) or resolve_entity_prefix_meta(target)
        entity_kind = t_meta[1] if t_meta else None

        overlapping_decisions = sorted(delta_decision_ids & _extract_expected_decision_ids(m))
        if overlapping_decisions:
            verified = False
            status = "DUPLICATE_DECISION"
            failure_reason = (
                f"Duplicate decision ID(s) {', '.join(overlapping_decisions)} declared in both this SpecDelta's "
                f"'decisions' frontmatter and mutation '{target}' expect.frontmatter.decisions.id. "
                "Record planned DEC-* decisions solely on the owning CNT-*/CMP-* specification."
            )

        elif op not in SUPPORTED_MUTATION_OPERATIONS:
            verified = False
            status = "UNSUPPORTED_ACTION"
            failure_reason = f"Unsupported mutation operation '{op}'."

        elif op == "deprecate" and entity_kind == "invariant":
            verified = False
            status = "UNSUPPORTED_ACTION"
            failure_reason = f"Operation 'deprecate' is not supported for invariant targets (got '{target}')."

        # 1. Removal / Deprecation Operations
        elif op == "remove" and entity_kind == "invariant":
            if lookup_target not in invariants:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                verified = False
                status = "STILL_PRESENT"
                failure_reason = f"Invariant '{lookup_target}' is still present."

        elif op == "deprecate":
            if lookup_target not in specs_by_id and not target_path_exists:
                verified = False
                status = "MISSING"
                failure_reason = (
                    f"Target '{lookup_target}' not found in living specifications "
                    "(operation 'deprecate' requires an existing specification with status 'deprecated' or 'retired')."
                )
            else:
                doc_fm = specs_by_id[lookup_target][2] if lookup_target in specs_by_id else {}
                if not doc_fm and target_path_resolved and target_path_resolved.exists():
                    doc_fm = parse_spec_file(target_path_resolved).frontmatter or {}
                if str(doc_fm.get("status", "")).lower() in ("deprecated", "retired"):
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_path_resolved,
                        diagnostics=diag,
                    )
                    if decl_ok is False:
                        verified = False
                        status = "UNMODIFIED"
                        failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                    else:
                        verified = True
                        status = "DEPRECATED"
                else:
                    verified = False
                    status = "ACTIVE_NOT_DEPRECATED"
                    failure_reason = (
                        f"Target '{lookup_target}' has status '{doc_fm.get('status')}', expected deprecated/retired."
                    )

        elif op == "remove" and entity_kind in ("capability", "policy"):
            if lookup_target not in specs_by_id and not target_path_exists:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, target_file=target_path_resolved, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                doc_fm = specs_by_id[lookup_target][2] if lookup_target in specs_by_id else {}
                if not doc_fm and target_path_resolved and target_path_resolved.exists():
                    doc_fm = parse_spec_file(target_path_resolved).frontmatter or {}
                if str(doc_fm.get("status", "")).lower() in ("deprecated", "retired"):
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_path_resolved,
                        diagnostics=diag,
                    )
                    if decl_ok is False:
                        verified = False
                        status = "UNMODIFIED"
                        failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                    else:
                        verified = True
                        status = "DEPRECATED"
                else:
                    verified = False
                    status = "ACTIVE_NOT_DEPRECATED"
                    failure_reason = (
                        f"Target '{lookup_target}' has status '{doc_fm.get('status')}', expected deprecated/retired."
                    )

        elif op == "remove":
            still_present = lookup_target in specs_by_id or target_path_exists
            if not still_present:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, target_file=target_path_resolved, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                verified = False
                status = "STILL_PRESENT"
                failure_reason = f"Target '{lookup_target}' is still present in living specifications."

        # 2. Addition Operations
        elif op == "add" and entity_kind == "invariant":
            if lookup_target in invariants:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "FOUND"
            else:
                verified = False
                status = "MISSING"
                failure_reason = f"Invariant '{lookup_target}' not found on parent specification."

        elif op == "add":
            found = lookup_target in specs_by_id or target_path_exists
            if found:
                decl_ok = _evaluate_declarative_postcondition(
                    m,
                    lookup_target,
                    specs_by_id,
                    invariant_map,
                    target_file=target_path_resolved,
                    diagnostics=diag,
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "FOUND"
            else:
                verified = False
                status = "MISSING"
                failure_reason = f"Target '{lookup_target}' not found."

        # 3. Modification Operations
        elif op == "modify" and entity_kind == "invariant":
            if lookup_target not in invariant_map:
                verified = False
                status = "MISSING"
                failure_reason = f"Invariant '{lookup_target}' not found on parent specification."
            else:
                inv_file, inv_dict = invariant_map[lookup_target]
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                verified, status, failure_reason = _verify_modify_target_digest(
                    cur_sha=_digest_dict(inv_dict),
                    decl_ok=decl_ok,
                    diag=diag,
                    delta_status=delta_status,
                    shallow_committed=shallow_committed,
                    target_label="Invariant",
                    lookup_target=lookup_target,
                    eidos_dir=eidos_dir,
                    delta_file=file_path,
                    target_file=inv_file,
                    rev_cache=rev_cache,
                    blob_cache=blob_cache,
                    creation_cache=creation_cache,
                    git_repo_root=git_repo_root,
                    snapshot_root=snapshot_root,
                    git_sub_prefix=git_sub_prefix,
                    head_ref=head_ref,
                    base_ref=base_ref,
                )

        elif op == "modify":
            target_file: Path | None = None
            if lookup_target in specs_by_id:
                target_file = specs_by_id[lookup_target][0]
            elif target_path_resolved is not None:
                target_file = target_path_resolved
            elif entity_kind == "architecture":
                for arch_id, (p, d_type, _) in specs_by_id.items():
                    if d_type == "tech/architecture":
                        target_file = p
                        lookup_target = arch_id
                        break
            elif entity_kind == "system":
                for sys_id, (p, d_type, _) in specs_by_id.items():
                    if d_type == "product/system":
                        target_file = p
                        lookup_target = sys_id
                        break

            if target_file is None or not target_file.exists():
                verified = False
                status = "MISSING"
                failure_reason = f"Target specification '{lookup_target}' not found."
            else:
                decl_ok = _evaluate_declarative_postcondition(
                    m,
                    lookup_target,
                    specs_by_id,
                    invariant_map,
                    target_file=target_file,
                    diagnostics=diag,
                )
                verified, status, failure_reason = _verify_modify_target_digest(
                    cur_sha=_digest_normalized_bytes(target_file.read_bytes()),
                    decl_ok=decl_ok,
                    diag=diag,
                    delta_status=delta_status,
                    shallow_committed=shallow_committed,
                    target_label="Target",
                    lookup_target=lookup_target,
                    eidos_dir=eidos_dir,
                    delta_file=file_path,
                    target_file=target_file,
                    rev_cache=rev_cache,
                    blob_cache=blob_cache,
                    creation_cache=creation_cache,
                    git_repo_root=git_repo_root,
                    snapshot_root=snapshot_root,
                    git_sub_prefix=git_sub_prefix,
                    head_ref=head_ref,
                    base_ref=base_ref,
                )

        items.append(
            MutationVerificationItem(
                action=op,
                target=target,
                verified=verified,
                status=status,
                details=details,
                failure_reason=failure_reason,
            )
        )

    verified_count = sum(1 for it in items if it.verified)
    total_mutations = len(items)
    is_verified = verified_count == total_mutations

    report = DeltaVerificationReport(
        delta_id=doc.doc_id,
        delta_file=file_path,
        total_mutations=total_mutations,
        verified_count=verified_count,
        is_verified=is_verified,
        mutations=items,
    )

    msg = (
        f"All {total_mutations} mutation(s) verified for SpecDelta '{doc.doc_id}'."
        if is_verified
        else f"{verified_count}/{total_mutations} mutation(s) verified for SpecDelta '{doc.doc_id}' ({total_mutations - verified_count} unfulfilled)."
    )
    return is_verified, msg, report


def is_delta_ready_to_apply(
    eidos_dir: Path,
    delta_id_or_path: str,
    *,
    delta_rel_path: str = "",
    delta_status: str = "proposed",
    schema_error_paths: list[str] | set[str] | tuple[str, ...] | None = None,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> dict[str, Any] | None:
    """Return ready-to-apply metadata when an open SpecDelta satisfies all apply_delta preconditions, else None.

    Enforces active non-archived status, zero schema validation errors on the delta document,
    non-empty mutations, and 100% verified mutation post-conditions.
    """
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.project import normalize_rel_path

    norm_status = (delta_status or "proposed").strip().lower()
    if norm_status not in ("proposed", "in_review", "approved"):
        return None
    check_rel = delta_rel_path or str(delta_id_or_path)
    if not Path(check_rel).is_absolute() and "archive" in Path(check_rel).parts:
        return None

    if schema_error_paths is not None:
        err_keys = {normalize_rel_path(str(k)).lower() for k in schema_error_paths}
        cand_keys = {normalize_rel_path(check_rel).lower()}
        if delta_id_or_path:
            cand_keys.add(normalize_rel_path(str(delta_id_or_path)).lower())
            p_cand = Path(str(delta_id_or_path))
            if p_cand.is_absolute():
                p_cand_res = _safe_resolve_or_none(p_cand)
                eidos_res = _safe_resolve_or_none(eidos_dir)
                if p_cand_res is not None and eidos_res is not None:
                    with contextlib.suppress(ValueError):
                        cand_keys.add(normalize_rel_path(p_cand_res.relative_to(eidos_res.parent).as_posix()).lower())
                    with contextlib.suppress(ValueError):
                        cand_keys.add(normalize_rel_path(p_cand_res.relative_to(eidos_res).as_posix()).lower())
        if cand_keys & err_keys:
            return None

    ok_ver, _, ver_rep = verify_delta_mutations(
        eidos_dir,
        delta_id_or_path,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
        base_ref=base_ref,
    )
    if not ok_ver or ver_rep is None or ver_rep.total_mutations <= 0 or not ver_rep.is_verified:
        return None

    resolved_eidos = _safe_resolve_or_none(eidos_dir) or eidos_dir
    resolved_delta = _safe_resolve_or_none(ver_rep.delta_file) or ver_rep.delta_file
    try:
        rel_delta_to_eidos = resolved_delta.relative_to(resolved_eidos)
        rel_delta_parts = rel_delta_to_eidos.parts
    except ValueError:
        rel_delta_to_eidos = None
        rel_delta_parts = resolved_delta.parts
    if any(pt.lower() == "archive" for pt in rel_delta_parts[:-1]):
        return None

    actual_doc = parse_spec_file(ver_rep.delta_file) if _safe_is_file(ver_rep.delta_file) else None
    effective_status = norm_status
    if actual_doc is not None and isinstance(actual_doc.frontmatter, dict):
        raw_actual_status = actual_doc.frontmatter.get("status")
        if raw_actual_status is not None and str(raw_actual_status).strip():
            effective_status = str(raw_actual_status).strip().lower()
            if effective_status not in ("proposed", "in_review", "approved"):
                return None

    if schema_error_paths is not None:
        err_entries = [str(k) for k in schema_error_paths if str(k).strip()]
        err_keys = {normalize_rel_path(e).lower() for e in err_entries}
        base_roots: list[Path] = [resolved_eidos, resolved_eidos.parent]
        with contextlib.suppress(OSError, ValueError):
            _, spec_repo_root = resolve_spec_and_repo_roots(resolved_eidos)
            base_roots.append(spec_repo_root)
        with contextlib.suppress(OSError, ValueError):
            base_roots.append(find_repo_root(resolved_eidos))
        git_root_found = find_git_root(resolved_eidos)
        if git_root_found is not None:
            base_roots.append(git_root_found)
        for extra_root in (git_repo_root, snapshot_root, Path.cwd()):
            if extra_root is not None:
                base_roots.append(extra_root)

        resolved_cand_keys = {
            normalize_rel_path(resolved_delta.as_posix()).lower(),
            normalize_rel_path(ver_rep.delta_file.as_posix()).lower(),
        }
        for b_root in base_roots:
            b_res = _safe_resolve_or_none(b_root)
            if b_res is not None and resolved_delta.is_relative_to(b_res):
                resolved_cand_keys.add(normalize_rel_path(resolved_delta.relative_to(b_res).as_posix()).lower())
        if resolved_cand_keys & err_keys:
            return None

        delta_parts_low = tuple(p.lower() for p in resolved_delta.parts)
        min_suffix_len = len(rel_delta_to_eidos.parts) if rel_delta_to_eidos is not None else 2
        for raw_err in err_entries:
            err_p = Path(raw_err)
            if err_p.is_absolute():
                err_res = _safe_resolve_or_none(err_p)
                if err_res is not None and err_res == resolved_delta:
                    return None
                continue
            norm_err = normalize_rel_path(raw_err)
            err_parts_low = tuple(p.lower() for p in Path(norm_err).parts)
            if (
                len(err_parts_low) >= max(2, min_suffix_len)
                and len(delta_parts_low) >= len(err_parts_low)
                and delta_parts_low[-len(err_parts_low) :] == err_parts_low
            ):
                return None

    if schema_error_paths is None and actual_doc is not None and SpecValidator().validate_document(actual_doc):
        return None

    return {
        "id": ver_rep.delta_id or str(delta_id_or_path),
        "path": delta_rel_path or str(ver_rep.delta_file),
        "status": effective_status,
        "verified_mutations": ver_rep.verified_count,
        "total_mutations": ver_rep.total_mutations,
    }


def detect_delta_conflicts(
    eidos_dir: Path,
    *,
    include_blast_radius: bool = True,
) -> dict[str, Any]:
    """Detect direct target collisions and 1-hop blast-radius overlaps across open SpecDeltas (DLT-2026-156)."""
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

    deltas_dir = eidos_dir / "deltas"
    active_statuses = {"proposed", "in_review", "approved"}
    specs_by_id, _ = _build_spec_catalog_with_invariants(eidos_dir)

    active_records: list[dict[str, Any]] = []
    if deltas_dir.is_dir():
        for fp in sorted(deltas_dir.glob("*.adoc")):
            if not fp.is_file() or fp.is_symlink() or fp.name.lower() == "readme.adoc":
                continue
            doc = parse_spec_file(fp)
            if doc.doc_type != "delta/mutation":
                continue
            status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
            if status not in active_statuses:
                continue
            raw_muts = doc.frontmatter.get("mutations") or []
            if not isinstance(raw_muts, list):
                raw_muts = []
            targets_ops: dict[str, set[str]] = {}
            for raw_m in raw_muts:
                if not isinstance(raw_m, dict):
                    continue
                m = normalize_delta_mutation(raw_m)
                op = str(m.get("operation", "")).strip().lower()
                raw_t = _extract_mutation_target(m)
                if not raw_t:
                    continue
                canon_t, _, target_exists = _resolve_target_path_and_id(raw_t, eidos_dir, specs_by_id, delta_file=fp)
                if (
                    not target_exists
                    and canon_t == raw_t
                    and ("/" in raw_t or "\\" in raw_t or raw_t.endswith(".adoc"))
                ):
                    lex_rel = _lexical_eidos_rel_path(raw_t, eidos_dir, delta_file=fp)
                    if lex_rel is not None:
                        canon_t = lex_rel
                targets_ops.setdefault(canon_t, set()).add(op or "modify")
            active_records.append(
                {
                    "id": doc.doc_id,
                    "title": doc.title,
                    "status": status,
                    "file": fp.name,
                    "targets": targets_ops,
                    "neighbors": set(),
                }
            )

    active_records.sort(key=lambda r: r["id"])

    if include_blast_radius and len(active_records) >= 2:
        from eidos.core.index.graph.graph_index import get_architectural_index

        spec_root, repo_root = resolve_spec_and_repo_roots(eidos_dir)
        idx = get_architectural_index(repo_root=repo_root, eidos_dir=spec_root)
        excluded_neighbor_types = {
            "delta/mutation",
            "product/exploration",
            "product/policy",
            "product/persona",
            "agent/memory",
        }
        for rec in active_records:
            t_ids = sorted(rec["targets"].keys())
            if not t_ids:
                continue
            try:
                neighbors = idx.get_k_hop_neighborhood(t_ids, max_depth=1, min_confidence="derived")
                rec["neighbors"] = {
                    str(n["id"])
                    for n in neighbors
                    if n.get("id")
                    and str(n["id"]) not in rec["targets"]
                    and str(n.get("type") or "") not in excluded_neighbor_types
                }
            except (sqlite3.Error, OSError, RuntimeError) as exc:
                _logger.debug("Skipping 1-hop neighborhood expansion for %s: %s", t_ids, exc)

    destructive_ops = {"remove", "deprecate"}
    direct_conflicts: list[dict[str, Any]] = []
    blast_overlaps: list[dict[str, Any]] = []

    for i in range(len(active_records)):
        rec_a = active_records[i]
        targets_a = set(rec_a["targets"].keys())
        for j in range(i + 1, len(active_records)):
            rec_b = active_records[j]
            targets_b = set(rec_b["targets"].keys())
            shared_targets = sorted(targets_a & targets_b)
            for tgt in shared_targets:
                ops_a = sorted(rec_a["targets"][tgt])
                ops_b = sorted(rec_b["targets"][tgt])
                is_high = bool((set(ops_a) & destructive_ops) or (set(ops_b) & destructive_ops))
                severity = "high" if is_high else "medium"
                reason = (
                    f"Incompatible operations ({'/'.join(ops_a)} vs {'/'.join(ops_b)}) on '{tgt}'"
                    if is_high
                    else f"Concurrent {'/'.join(ops_a)} and {'/'.join(ops_b)} on '{tgt}'"
                )
                direct_conflicts.append(
                    {
                        "delta_a": rec_a["id"],
                        "delta_b": rec_b["id"],
                        "target": tgt,
                        "operations_a": ops_a,
                        "operations_b": ops_b,
                        "severity": severity,
                        "reason": reason,
                    }
                )

            if include_blast_radius:
                shared_neighbors = sorted(
                    ((rec_a["neighbors"] | targets_a) & (rec_b["neighbors"] | targets_b)) - set(shared_targets)
                )
                if shared_neighbors:
                    blast_overlaps.append(
                        {
                            "delta_a": rec_a["id"],
                            "delta_b": rec_b["id"],
                            "shared_entities": shared_neighbors,
                            "severity": "info",
                        }
                    )

    return {
        "active_deltas_scanned": len(active_records),
        "include_blast_radius": include_blast_radius,
        "has_direct_conflicts": bool(direct_conflicts),
        "direct_target_conflicts": direct_conflicts,
        "blast_radius_overlaps": blast_overlaps,
        "summary": {
            "high": sum(1 for c in direct_conflicts if c["severity"] == "high"),
            "medium": sum(1 for c in direct_conflicts if c["severity"] == "medium"),
            "blast_radius_overlaps": len(blast_overlaps),
        },
    }
