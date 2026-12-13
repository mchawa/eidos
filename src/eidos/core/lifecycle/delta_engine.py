"""SpecDelta engine: listing, status summaries, CRUD, apply_delta, and facade exports (CMP-DELTA-ENGINE)."""

import contextlib
import hashlib
import re
import subprocess
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import get_cached_spec_document
from eidos.core.lifecycle.archiver import (
    _extract_exploration_section as _extract_exploration_section,
)
from eidos.core.lifecycle.archiver import (
    _sequence_sort_key as _sequence_sort_key,
)
from eidos.core.lifecycle.archiver import (
    archive_deltas as archive_deltas,
)
from eidos.core.lifecycle.archiver import (
    archive_explorations as archive_explorations,
)
from eidos.core.lifecycle.catalog import (
    _render_spec,
    _set_frontmatter_scalar,
    _single_line,
    unlink_spec_with_ref_check_and_prune_parent,
)
from eidos.core.lifecycle.delta_verifier import (
    SUPPORTED_MUTATION_OPERATIONS as SUPPORTED_MUTATION_OPERATIONS,
)
from eidos.core.lifecycle.delta_verifier import (
    DeltaVerificationReport as DeltaVerificationReport,
)
from eidos.core.lifecycle.delta_verifier import (
    MutationVerificationItem as MutationVerificationItem,
)
from eidos.core.lifecycle.delta_verifier import (
    _digest_dict as _digest_dict,
)
from eidos.core.lifecycle.delta_verifier import (
    _digest_normalized_bytes as _digest_normalized_bytes,
)
from eidos.core.lifecycle.delta_verifier import (
    _evaluate_declarative_postcondition as _evaluate_declarative_postcondition,
)
from eidos.core.lifecycle.delta_verifier import (
    _extract_mutation_target as _extract_mutation_target,
)
from eidos.core.lifecycle.delta_verifier import (
    _git_rel_path as _git_rel_path,
)
from eidos.core.lifecycle.delta_verifier import (
    _is_shallow_committed_delta as _is_shallow_committed_delta,
)
from eidos.core.lifecycle.delta_verifier import (
    _is_shallow_git_repo as _is_shallow_git_repo,
)
from eidos.core.lifecycle.delta_verifier import (
    _normalize_expect_spec as _normalize_expect_spec,
)
from eidos.core.lifecycle.delta_verifier import (
    _resolve_delta_lookup,
    _resolve_git_head_sha,
    _resolve_git_repo_root,
)
from eidos.core.lifecycle.delta_verifier import (
    _resolve_frontmatter_path as _resolve_frontmatter_path,
)
from eidos.core.lifecycle.delta_verifier import (
    _resolve_git_baseline_sha as _resolve_git_baseline_sha,
)
from eidos.core.lifecycle.delta_verifier import (
    _resolve_target_path_and_id as _resolve_target_path_and_id,
)
from eidos.core.lifecycle.delta_verifier import (
    _strip_spec_comments as _strip_spec_comments,
)
from eidos.core.lifecycle.delta_verifier import (
    detect_delta_conflicts as detect_delta_conflicts,
)
from eidos.core.lifecycle.delta_verifier import (
    is_delta_ready_to_apply as is_delta_ready_to_apply,
)
from eidos.core.lifecycle.delta_verifier import (
    normalize_delta_mutation as normalize_delta_mutation,
)
from eidos.core.lifecycle.delta_verifier import (
    resolve_delta_target_path as resolve_delta_target_path,
)
from eidos.core.lifecycle.delta_verifier import (
    verify_delta_mutations as verify_delta_mutations,
)
from eidos.core.spec.parser import _parse_spec_content, extract_frontmatter, parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.assets import render_spec_template
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    atomic_write_bytes,
    check_not_symlink,
    find_git_root,
    resolve_git_dirs,
)
from eidos.core.workspace.safe_fs import safe_write_text

ACTIVE_DELTA_STATUSES: tuple[str, ...] = (
    "proposed",
    "in_review",
    "approved",
)


def get_delta_status_summary(eidos_dir: Path, include_archived: bool = False) -> dict[str, Any]:
    """Get count and listing breakdown of deltas grouped by lifecycle status."""
    deltas = list_deltas(eidos_dir, include_archived=include_archived)
    by_status: dict[str, list[dict]] = {
        "proposed": [],
        "in_review": [],
        "approved": [],
        "applied": [],
        "rejected": [],
    }
    for d in deltas:
        st = str(d.get("status", "proposed")).lower().strip()
        if st not in by_status:
            by_status[st] = []
        by_status[st].append(d)

    active_count = sum(len(by_status.get(s, [])) for s in ACTIVE_DELTA_STATUSES)
    archive_dir = eidos_dir / "deltas" / "archive"
    archived_count = (
        sum(1 for d in deltas if d.get("is_archived"))
        if include_archived
        else (len(list(archive_dir.glob("*.adoc"))) if archive_dir.is_dir() else 0)
    )

    return {
        "total": len(deltas),
        "active_count": active_count,
        "archived_count": archived_count,
        "by_status": by_status,
    }


def list_deltas(
    eidos_dir: Path,
    status_filter: str | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """List SpecDeltas from eidos/deltas/ (excluding eidos/deltas/archive/ unless include_archived=True)."""
    deltas_dir = eidos_dir / "deltas"
    results = []
    if not deltas_dir.exists():
        return results

    status_filter_clean = status_filter.lower().strip() if status_filter else None
    candidate_paths = sorted(deltas_dir.rglob("*.adoc") if include_archived else deltas_dir.glob("*.adoc"))

    for p in candidate_paths:
        if not p.is_file() or p.is_symlink():
            continue
        doc, _, _ = get_cached_spec_document(p)
        if doc is None or doc.doc_type != "delta/mutation":
            continue

        status = str(doc.frontmatter.get("status", "proposed")).lower().strip()
        is_active = status in ACTIVE_DELTA_STATUSES
        rel_to_deltas = p.relative_to(deltas_dir) if p.is_relative_to(deltas_dir) else Path(p.name)
        is_archived = "archive" in rel_to_deltas.parts

        if status_filter_clean and (
            (status_filter_clean == "active" and not is_active)
            or (status_filter_clean != "active" and status != status_filter_clean)
        ):
            continue

        intent = doc.frontmatter.get("intent", {})
        kind = intent.get("kind", "feature") if isinstance(intent, dict) else "feature"

        results.append(
            {
                "id": doc.doc_id,
                "title": doc.title or "Untitled",
                "status": status,
                "kind": kind,
                "is_active": is_active,
                "is_archived": is_archived,
                "path": p.resolve(),
                "relative_path": p.relative_to(eidos_dir) if p.is_relative_to(eidos_dir) else p,
            }
        )

    return results


def _resolve_git_branch(eidos_dir: Path) -> str | None:
    """Resolve the current Git branch name for eidos_dir, or None if detached HEAD or not in a Git repository."""
    repo_root = _resolve_git_repo_root(eidos_dir)
    if repo_root is None:
        return None
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        res = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if res.returncode == 0:
            branch_name = res.stdout.strip()
            if branch_name and branch_name != "HEAD":
                return branch_name
    return None


def _collect_other_git_branch_delta_stems(eidos_dir: Path) -> list[str]:
    """Collect SpecDelta stems from non-HEAD local/remote Git branches without spawning Git on single-branch repos."""
    repo_root = find_git_root(eidos_dir)
    if repo_root is None:
        return []
    dirs = resolve_git_dirs(repo_root)
    if dirs is None:
        return []
    wt_git_dir, common_dir = dirs

    head_ref = ""
    head_file = wt_git_dir / "HEAD"
    if head_file.is_file():
        with contextlib.suppress(OSError):
            head_txt = head_file.read_text(encoding="utf-8").strip()
            if head_txt.startswith("ref:"):
                head_ref = head_txt.partition(":")[2].strip()

    discovered_refs: set[str] = set()
    for base_git_dir in dict.fromkeys((common_dir, wt_git_dir)):
        for sub in ("refs/heads", "refs/remotes"):
            ref_base = base_git_dir / sub
            if ref_base.is_dir():
                for rf in ref_base.rglob("*"):
                    if rf.is_file() and rf.name != "HEAD":
                        with contextlib.suppress(ValueError):
                            rel_ref = f"{sub}/{rf.relative_to(ref_base).as_posix()}"
                            discovered_refs.add(rel_ref)
        packed_refs = base_git_dir / "packed-refs"
        if packed_refs.is_file():
            with contextlib.suppress(OSError):
                for ln in packed_refs.read_text(encoding="utf-8", errors="replace").splitlines():
                    stripped = ln.strip()
                    if not stripped or stripped.startswith(("#", "^")):
                        continue
                    parts = stripped.split()
                    if (
                        len(parts) >= 2
                        and parts[1].startswith(("refs/heads/", "refs/remotes/"))
                        and not parts[1].endswith("/HEAD")
                    ):
                        discovered_refs.add(parts[1])

    other_refs = sorted(r for r in discovered_refs if r != head_ref)
    if not other_refs:
        return []

    try:
        rel_deltas = (eidos_dir / "deltas").resolve().relative_to(repo_root).as_posix()
    except ValueError:
        rel_deltas = "eidos/deltas"

    stems: list[str] = []
    for ref in other_refs:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            res = subprocess.run(
                [
                    "git",
                    "-C",
                    str(repo_root),
                    "-c",
                    "core.quotePath=false",
                    "ls-tree",
                    "-r",
                    "--name-only",
                    ref,
                    "--",
                    rel_deltas,
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                for ln in res.stdout.splitlines():
                    p_str = ln.strip()
                    if p_str.lower().endswith(".adoc"):
                        stems.append(Path(p_str).stem)
    return stems


def generate_collision_free_delta_id(
    eidos_dir: Path,
    raw_id: str | None = None,
    title: str = "",
    slug_suffix: bool = False,
) -> str:
    """Generate a collision-free SpecDelta ID (DLT-YYYY-NNN-<SLUG>-<4HEX>) across local deltas and visible Git branches."""
    import datetime

    from eidos.core.lifecycle.catalog import normalize_id

    deltas_dir = eidos_dir / "deltas"
    existing_ids: set[str] = set()
    existing_seq_prefixes: set[str] = set()
    max_seq_by_year: dict[int, int] = {}
    seq_re = re.compile(r"^DLT-(\d{4})-(\d{3,})(?:-[A-Z0-9_-]+)?$", re.IGNORECASE)

    def _record_candidate(stem_or_id: str) -> None:
        norm = stem_or_id.strip().upper().replace("_", "-")
        if not norm.startswith("DLT-"):
            return
        existing_ids.add(norm)
        m = seq_re.match(norm)
        if m:
            yr, seq = int(m.group(1)), int(m.group(2))
            existing_seq_prefixes.add(f"DLT-{yr}-{seq:03d}")
            if seq > max_seq_by_year.get(yr, 0):
                max_seq_by_year[yr] = seq

    if deltas_dir.exists():
        for p in deltas_dir.rglob("*.adoc"):
            _record_candidate(p.stem)
            with contextlib.suppress(OSError):
                fm_cand, _, _ = extract_frontmatter(p.read_text(encoding="utf-8"))
                if isinstance(fm_cand, dict) and isinstance(fm_cand.get("id"), str):
                    _record_candidate(fm_cand["id"])

    for branch_stem in _collect_other_git_branch_delta_stems(eidos_dir):
        _record_candidate(branch_stem)

    cleaned_raw = (raw_id or "").strip()
    use_extended_slug = bool(slug_suffix or cleaned_raw.lower() == "auto-slug")
    is_auto = cleaned_raw.lower() in ("", "auto", "auto-slug")

    year = datetime.datetime.now(datetime.UTC).year
    if is_auto:
        next_seq = max_seq_by_year.get(year, 0) + 1
        while f"DLT-{year}-{next_seq:03d}" in existing_seq_prefixes:
            next_seq += 1
        base_id = f"DLT-{year}-{next_seq:03d}"
    else:
        base_id = normalize_id("delta", cleaned_raw).replace("_", "-")
        if re.match(r"^DLT-(?:\d{4}-\d+|\d+)-[A-Z0-9-]+-[0-9A-F]{4}$", base_id):
            base_id = base_id[:-5]

    max_tokens = 4 if use_extended_slug else 2
    slug_tokens = [tok for tok in re.split(r"[^A-Za-z0-9]+", title.upper()) if len(tok) >= 2][:max_tokens]
    title_slug = "-".join(slug_tokens) if slug_tokens else "DELTA"
    has_alpha_slug = bool(re.match(r"^DLT-(?:\d{4}-\d+|\d+)-[A-Z][A-Z0-9-]*$", base_id))
    if has_alpha_slug and (not use_extended_slug or base_id.endswith(f"-{title_slug}")):
        base_with_slug = base_id
    else:
        base_with_slug = f"{base_id}-{title_slug}"

    attempt = 0
    while True:
        hash_input = f"{base_with_slug}:{title}" if attempt == 0 else f"{base_with_slug}:{title}:{attempt}"
        short_hash = hashlib.sha256(hash_input.encode("utf-8")).hexdigest()[:4].upper()
        candidate_id = f"{base_with_slug}-{short_hash}"
        if candidate_id not in existing_ids:
            return candidate_id
        attempt += 1


def _validate_raw_delta_id(raw_id: str) -> None:
    """Reject path separators, traversal sequences, and control characters in a SpecDelta identifier."""
    raw_str = str(raw_id or "")
    if (
        any(sep in raw_str for sep in ("/", "\\", "\x00"))
        or ".." in raw_str
        or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_str)
    ):
        raise ValueError(
            f"Invalid SpecDelta identifier '{raw_id}': must not contain path separators, '..', or control characters."
        )


def _check_delta_write_dirs_not_symlink(eidos_dir: Path) -> Path:
    """Reject symlinked ``eidos_dir`` (or symlinked ancestors) and ``eidos/deltas`` before write/mkdir operations."""
    import tempfile

    if eidos_dir.is_symlink():
        raise ValueError(f"Specification directory '{eidos_dir}' cannot be a symbolic link.")
    raw_abs = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    stop_ancestors: set[Path] = set()
    for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
        stop_ancestors.add(base)
        resolved_base = _safe_resolve_or_none(base)
        if resolved_base is not None:
            stop_ancestors.add(resolved_base)
    for anc in raw_abs.parents:
        if anc in stop_ancestors or anc.absolute() in stop_ancestors:
            break
        if anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
            break
        if anc.is_symlink():
            raise ValueError(f"Parent directory '{anc}' of '{eidos_dir}' cannot be a symbolic link (symlink).")
        if (anc / ".git").exists():
            break
    eidos_dir_resolved = _safe_resolve_or_none(eidos_dir)
    if eidos_dir_resolved is None:
        raise ValueError(f"Specification directory '{eidos_dir}' cannot be resolved safely.")
    dest_dir = eidos_dir / "deltas"
    check_not_symlink(dest_dir, root=eidos_dir, error_cls=ValueError)
    return eidos_dir_resolved


def create_delta(
    eidos_dir: Path,
    raw_id: str = "auto",
    title: str = "Untitled SpecDelta",
    kind: str = "feature",
    slug_suffix: bool = False,
) -> Path:
    """Create a SpecDelta blueprint with automatic collision-free ID resolution and Git branch/base_commit capture."""
    _validate_raw_delta_id(raw_id)
    eidos_dir_resolved = _check_delta_write_dirs_not_symlink(eidos_dir)

    doc_id = generate_collision_free_delta_id(
        eidos_dir,
        raw_id=raw_id,
        title=title,
        slug_suffix=slug_suffix,
    )
    if any(sep in doc_id for sep in ("/", "\\", "\x00")) or ".." in doc_id:
        raise ValueError(f"Invalid SpecDelta identifier '{doc_id}'.")
    slug = doc_id.lower().replace("_", "-")
    heading = _single_line(title)
    dest_dir = eidos_dir / "deltas"
    dest_file = dest_dir / f"{slug}.adoc"

    check_not_symlink(dest_dir, root=eidos_dir, error_cls=ValueError)
    check_not_symlink(dest_file, root=eidos_dir, error_cls=ValueError)
    dest_dir_resolved = _safe_resolve_or_none(dest_dir)
    dest_file_resolved = _safe_resolve_or_none(dest_file)
    if (
        dest_dir_resolved is None
        or not dest_dir_resolved.is_relative_to(eidos_dir_resolved)
        or dest_dir_resolved == eidos_dir_resolved
    ):
        raise ValueError(f"Destination directory '{dest_dir}' must be a subdirectory inside '{eidos_dir}'.")
    if dest_file_resolved is None or not dest_file_resolved.is_relative_to(dest_dir_resolved):
        raise ValueError(f"Destination file '{dest_file}' escapes '{dest_dir}'.")

    motivation = f"Proposed {kind} mutation for {heading}."

    fm: dict[str, Any] = {
        "type": "delta/mutation",
        "id": doc_id,
        "title": title,
        "status": "proposed",
        "intent": {"kind": kind, "motivation": motivation},
        "mutations": [],
    }
    branch_name = _resolve_git_branch(eidos_dir)
    head_sha = _resolve_git_head_sha(eidos_dir)
    vcs_dict: dict[str, Any] = {}
    if branch_name:
        vcs_dict["branch"] = branch_name
    if head_sha:
        vcs_dict["base_commit"] = head_sha
    if vcs_dict:
        fm["vcs"] = vcs_dict

    body = render_spec_template("delta/mutation", heading=heading, motivation=motivation)
    content = _render_spec(fm, body)
    archive_dir = dest_dir / "archive"
    archived_file = archive_dir / f"{slug}.adoc"
    archived_exists = not archive_dir.is_symlink() and not archived_file.is_symlink() and archived_file.exists()
    if dest_file.exists() or archived_exists:
        existing_target = archived_file if archived_exists else dest_file
        raise FileExistsError(f"SpecDelta document already exists at: {existing_target}")

    # Validate rendered SpecDelta in-memory BEFORE creating any directories or files on disk
    in_mem_doc = _parse_spec_content(dest_file, content)
    validator = SpecValidator()
    errors = validator.validate_document(in_mem_doc)
    if errors:
        err_msg = "; ".join(errors)
        raise ValueError(f"Generated SpecDelta failed validation: {err_msg}")

    atomic_write_bytes(
        dest_file,
        content.encode("utf-8"),
        root=eidos_dir,
        error_cls=ValueError,
    )
    return dest_file


def delete_delta(eidos_dir: Path, target: str, force: bool = False) -> tuple[bool, str, list[Path]]:
    """Safely delete a SpecDelta (DLT-*) document, rejecting non-delta living specifications."""
    file_path, amb_err = _resolve_delta_lookup(eidos_dir, target)
    if amb_err:
        return False, amb_err, []
    if not file_path or not file_path.exists():
        return False, f"SpecDelta '{target}' not found under '{eidos_dir}'.", []

    doc = parse_spec_file(file_path)
    doc_id = doc.doc_id or file_path.stem
    if doc.doc_type != "delta/mutation":
        return (
            False,
            f"Document '{doc_id}' is a living specification ({doc.doc_type}), not a SpecDelta. Use 'eidos spec delete {target}' instead.",
            [],
        )

    return unlink_spec_with_ref_check_and_prune_parent(
        eidos_dir,
        file_path,
        doc_id,
        entity_noun="SpecDelta",
        force=force,
    )


VALID_DELTA_STATUSES: tuple[str, ...] = (
    "proposed",
    "in_review",
    "approved",
    "applied",
    "rejected",
)


def _transition_delta_status(
    file_path: Path,
    new_status: str,
    *,
    validation_error_prefix: str,
) -> tuple[bool, str | None]:
    """Update ``status`` in ``file_path`` frontmatter, pre-validating against the schema before writing."""
    content = file_path.read_text(encoding="utf-8")
    fm, _body, err = extract_frontmatter(content)
    if err or not fm:
        return False, f"Failed to extract frontmatter: {err}"
    new_content = _set_frontmatter_scalar(content, "status", new_status)
    doc_updated = _parse_spec_content(file_path, new_content)
    errors = SpecValidator().validate_document(doc_updated)
    if errors:
        return False, f"{validation_error_prefix}: {'; '.join(errors)}"
    safe_write_text(file_path, new_content, root=file_path.parent, error_cls=ValueError)
    return True, None


def _is_archived_delta_path(eidos_dir: Path, file_path: Path) -> bool:
    """Return True when ``file_path`` resides inside an ``archive`` subdirectory relative to ``eidos_dir``."""
    resolved_fp = file_path.resolve()
    resolved_eidos = eidos_dir.resolve()
    rel_parts = (
        resolved_fp.relative_to(resolved_eidos).parts[:-1]
        if resolved_fp.is_relative_to(resolved_eidos)
        else resolved_fp.parts[:-1]
    )
    return any(part.lower() == "archive" for part in rel_parts)


def _check_delta_apply_preconditions(
    eidos_dir: Path,
    doc: Any,
    delta_id_or_path: str,
    *,
    current_status: str,
    verify: bool = True,
    failure_prefix: str = "Verification failed before apply",
) -> str | None:
    """Validate shared preconditions before transitioning a SpecDelta to ``applied``."""
    if current_status == "rejected":
        return (
            f"Cannot apply rejected SpecDelta '{doc.doc_id}'. "
            f"Re-open it with 'eidos delta status {doc.doc_id} proposed' first."
        )

    raw_mutations = doc.frontmatter.get("mutations", [])
    if not isinstance(raw_mutations, list) or not raw_mutations:
        return f"Cannot apply SpecDelta '{doc.doc_id}': SpecDelta declares zero mutations (mutations: [])."

    if verify:
        ver_ok, ver_msg, report = verify_delta_mutations(eidos_dir, delta_id_or_path)
        if not ver_ok:
            unfulfilled = [f"{m.action}:{m.target}" for m in (report.mutations if report else []) if not m.verified]
            return f"{failure_prefix}: {ver_msg} Unfulfilled: {', '.join(unfulfilled)}"

    return None


def set_delta_status(
    eidos_dir: Path,
    delta_id_or_path: str,
    new_status: str,
) -> tuple[bool, str, Path | None, str | None]:
    """Transition a SpecDelta's frontmatter status."""
    norm_status = new_status.strip().lower()
    if norm_status not in VALID_DELTA_STATUSES:
        allowed = ", ".join(VALID_DELTA_STATUSES)
        return False, f"Invalid SpecDelta status '{new_status}'. Allowed values: {allowed}.", None, None

    file_path, amb_err = _resolve_delta_lookup(eidos_dir, delta_id_or_path)
    if amb_err:
        return False, amb_err, None, None

    if not file_path or not file_path.exists():
        return False, f"SpecDelta '{delta_id_or_path}' not found.", None, None

    doc = parse_spec_file(file_path)
    if doc.doc_type != "delta/mutation":
        return False, f"Document at '{file_path}' is not a SpecDelta (type: {doc.doc_type}).", None, None

    old_status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
    if _is_archived_delta_path(eidos_dir, file_path):
        return (
            False,
            f"Cannot update status of archived SpecDelta '{doc.doc_id}' in '{file_path}'.",
            file_path,
            old_status,
        )
    if norm_status == "applied" and old_status != "applied":
        pre_err = _check_delta_apply_preconditions(
            eidos_dir,
            doc,
            delta_id_or_path,
            current_status=old_status,
            verify=True,
            failure_prefix=f"Cannot transition SpecDelta '{doc.doc_id}' to 'applied' with unverified mutations",
        )
        if pre_err is not None:
            return False, pre_err, file_path, old_status

    ok, err_msg = _transition_delta_status(
        file_path,
        norm_status,
        validation_error_prefix="Delta status update failed schema validation",
    )
    if not ok:
        return False, err_msg or "Delta status update failed schema validation", file_path, old_status

    return (
        True,
        f"Updated SpecDelta '{doc.doc_id}' status from '{old_status}' to '{norm_status}'.",
        file_path,
        old_status,
    )


def apply_delta(
    eidos_dir: Path,
    delta_id_or_path: str,
    verify: bool = True,
) -> tuple[bool, str, Path | None]:
    """Transition a SpecDelta to applied status in-place with pre-commit schema validation.

    Args:
        eidos_dir: Path to the eidos specifications root.
        delta_id_or_path: ID, filename, or Path of the delta to apply.
        verify: If True (default), verify that all mutations are fulfilled in living specs before applying.
    """
    file_path, amb_err = _resolve_delta_lookup(eidos_dir, delta_id_or_path)
    if amb_err:
        return False, amb_err, None

    if not file_path or not file_path.exists():
        return False, f"SpecDelta '{delta_id_or_path}' not found.", None

    doc = parse_spec_file(file_path)
    if doc.doc_type != "delta/mutation":
        return False, f"Document at '{file_path}' is not a SpecDelta (type: {doc.doc_type}).", None

    if _is_archived_delta_path(eidos_dir, file_path):
        return (
            False,
            f"Cannot apply archived SpecDelta '{doc.doc_id}' in '{file_path}'.",
            file_path,
        )

    current_status = str(doc.frontmatter.get("status", "proposed")).lower().strip()
    pre_err = _check_delta_apply_preconditions(
        eidos_dir,
        doc,
        delta_id_or_path,
        current_status=current_status,
        verify=verify,
        failure_prefix="Verification failed before apply",
    )
    if pre_err is not None:
        return False, pre_err, file_path

    if current_status == "applied":
        return True, f"SpecDelta '{doc.doc_id}' is already marked as applied.", file_path

    ok, err_msg = _transition_delta_status(
        file_path,
        "applied",
        validation_error_prefix="Delta updated to applied but failed validation",
    )
    if not ok:
        ret_path = None if (err_msg or "").startswith("Failed to extract frontmatter:") else file_path
        return False, err_msg or "Delta updated to applied but failed validation", ret_path

    return (
        True,
        f"Successfully applied SpecDelta '{doc.doc_id}' in-place -> {file_path.name}.",
        file_path,
    )
