"""Lossless two-tier SpecDelta and Exploration archive partitioning (CMP-DELTA-ENGINE)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import get_cached_spec_document
from eidos.core.lifecycle.catalog import (
    _render_spec,
    _single_line,
    resolve_safe_archive_dest,
)
from eidos.core.spec.parser import _parse_spec_content, extract_asciidoc_section_summary
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import _safe_resolve_or_none, resolve_spec_and_repo_roots
from eidos.core.workspace.safe_fs import safe_mkdir, safe_unlink, safe_write_text

_resolve_safe_archive_dest = resolve_safe_archive_dest


def _extract_exploration_section(body: str, heading_pattern: str, inline_label_pattern: str) -> str:
    """Extract full multi-line AsciiDoc section content (preserving paragraphs, bullets, and '===' subsections)."""
    return extract_asciidoc_section_summary(
        body,
        heading_pattern,
        bullet_label_pattern=inline_label_pattern,
        first_paragraph_only=False,
    )


def _sequence_sort_key(doc_id: str, prefix: str) -> tuple[int, int, str]:
    """Return a deterministic (year, seq, doc_id) sort key for DLT-YYYY-NNN or EXP-YYYY-NNN IDs."""
    cleaned = str(doc_id or "").strip().upper()
    m = re.match(rf"^{re.escape(prefix.upper())}-(\d{{4}})-(\d+)(?:-[A-Z0-9_-]+)?$", cleaned)
    if m:
        return int(m.group(1)), int(m.group(2)), cleaned
    return 0, 0, cleaned


def _empty_archive_summary() -> dict[str, Any]:
    return {
        "archived_count": 0,
        "retained_terminal_count": 0,
        "active_retained_count": 0,
        "bytes_before": 0,
        "bytes_after": 0,
        "bytes_saved": 0,
        "archived_ids": [],
        "retained_ids": [],
    }


def _rewrite_adoc_path_ref(
    val: str,
    *,
    source_file: Path,
    new_source_file: Path,
    moved_map: dict[Path, Path],
    spec_root: Path,
    repo_root: Path,
) -> str:
    """Rewrite a single ``.adoc`` frontmatter path reference after archiving spec files."""
    if not val.endswith(".adoc") or any(ch.isspace() for ch in val):
        return val
    norm_val = val.replace("\\", "/")
    candidates: list[tuple[str, Path]] = [
        ("repo", repo_root / norm_val),
        ("spec", spec_root / norm_val),
        ("doc", source_file.parent / norm_val),
    ]
    matched_kind: str | None = None
    target_abs: Path | None = None
    for kind, cand in candidates:
        res = cand.resolve(strict=False)
        if res in moved_map:
            matched_kind = kind
            target_abs = moved_map[res]
            break
    if target_abs is None and source_file != new_source_file:
        if (
            os.path.isabs(val)
            or os.path.isabs(norm_val)
            or bool(Path(val).anchor)
            or (len(norm_val) >= 2 and norm_val[0].isalpha() and norm_val[1] == ":")
        ):
            return val
        # Archived spec itself moved one directory deeper: update its doc-relative refs that didn't move
        # (including deleted target specs from applied removal SpecDeltas whose path stays inside spec_root/repo_root).
        spec_res = spec_root.resolve(strict=False)
        repo_res = repo_root.resolve(strict=False)
        if norm_val.startswith("../"):
            doc_res = (source_file.parent / norm_val).resolve(strict=False)
            if doc_res.is_file() or doc_res.is_relative_to(spec_res) or doc_res.is_relative_to(repo_res):
                try:
                    return Path(os.path.relpath(doc_res, new_source_file.parent)).as_posix()
                except ValueError:
                    return val
        else:
            stripped_rel = norm_val[2:] if norm_val.startswith("./") else norm_val
            first_seg = stripped_rel.split("/", 1)[0].lower()
            is_repo_or_spec_live = (repo_res / stripped_rel).is_file() or (spec_res / stripped_rel).is_file()
            root_prefixes = {
                spec_res.name.lower(),
                "eidos",
                "architecture",
                "domains",
                "policies",
                "personas",
                "design",
                "explorations",
                "deltas",
                "memory",
            }
            if not is_repo_or_spec_live and first_seg not in root_prefixes:
                doc_res = (source_file.parent / norm_val).resolve(strict=False)
                if doc_res.is_file() or (
                    norm_val.startswith("./") and (doc_res.is_relative_to(spec_res) or doc_res.is_relative_to(repo_res))
                ):
                    try:
                        return Path(os.path.relpath(doc_res, new_source_file.parent)).as_posix()
                    except ValueError:
                        return val
        return val
    if target_abs is None or matched_kind is None:
        return val
    if matched_kind == "repo":
        try:
            return target_abs.relative_to(repo_root).as_posix()
        except ValueError:
            return val
    if matched_kind == "spec":
        try:
            return target_abs.relative_to(spec_root).as_posix()
        except ValueError:
            return val
    try:
        return Path(os.path.relpath(target_abs, new_source_file.parent)).as_posix()
    except ValueError:
        return val


def _rewrite_frontmatter_adoc_refs(
    obj: Any,
    *,
    source_file: Path,
    new_source_file: Path,
    moved_map: dict[Path, Path],
    spec_root: Path,
    repo_root: Path,
) -> tuple[Any, bool]:
    """Recursively rewrite moved ``.adoc`` references inside a frontmatter mapping."""
    if isinstance(obj, str):
        rewritten = _rewrite_adoc_path_ref(
            obj,
            source_file=source_file,
            new_source_file=new_source_file,
            moved_map=moved_map,
            spec_root=spec_root,
            repo_root=repo_root,
        )
        return rewritten, rewritten != obj
    if isinstance(obj, list):
        changed = False
        out_list = []
        for item in obj:
            new_item, item_changed = _rewrite_frontmatter_adoc_refs(
                item,
                source_file=source_file,
                new_source_file=new_source_file,
                moved_map=moved_map,
                spec_root=spec_root,
                repo_root=repo_root,
            )
            if item_changed:
                changed = True
            out_list.append(new_item)
        return out_list, changed
    if isinstance(obj, dict):
        changed = False
        out_dict: dict[Any, Any] = {}
        for k, v in obj.items():
            new_v, v_changed = _rewrite_frontmatter_adoc_refs(
                v,
                source_file=source_file,
                new_source_file=new_source_file,
                moved_map=moved_map,
                spec_root=spec_root,
                repo_root=repo_root,
            )
            if v_changed:
                changed = True
            out_dict[k] = new_v
        return out_dict, changed
    return obj, False


def _update_referencing_specs_after_archive(
    eidos_resolved: Path,
    moved_map: dict[Path, Path],
) -> None:
    """Update ``.adoc`` frontmatter path references in remaining specs pointing at archived files."""
    if not moved_map:
        return
    spec_root, repo_root = resolve_spec_and_repo_roots(eidos_resolved)
    moved_old_names = {old_p.name for old_p in moved_map}
    for spec_fp in sorted(eidos_resolved.rglob("*.adoc")):
        if not spec_fp.is_file() or spec_fp.is_symlink():
            continue
        try:
            raw_text = spec_fp.read_text(encoding="utf-8")
        except OSError:
            continue
        if not any(name in raw_text for name in moved_old_names):
            continue
        parsed = _parse_spec_content(spec_fp, raw_text)
        if not parsed.frontmatter:
            continue
        new_fm, changed = _rewrite_frontmatter_adoc_refs(
            parsed.frontmatter,
            source_file=spec_fp.resolve(),
            new_source_file=spec_fp.resolve(),
            moved_map=moved_map,
            spec_root=spec_root,
            repo_root=repo_root,
        )
        if not changed:
            continue
        updated = _render_spec(new_fm, parsed.body)
        safe_write_text(spec_fp, updated, root=eidos_resolved, error_cls=ValueError)


def _archive_spec_collection(
    eidos_dir: Path,
    *,
    subdir: str,
    dir_label: str,
    doc_type: str,
    id_prefix: str,
    terminal_statuses: tuple[str, ...],
    keep_recent: int,
    dry_run: bool,
    render_slim_fn: Callable[[dict[str, Any], str, str, Any], str],
    entity_error_label: str,
) -> dict[str, Any]:
    """Shared lossless archive pipeline for concluded Explorations and reconciled SpecDeltas."""
    if keep_recent < 0:
        raise ValueError("keep_recent must be >= 0")
    if eidos_dir.is_symlink():
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be a symbolic link.")
    import tempfile

    raw_abs = eidos_dir if eidos_dir.is_absolute() else (Path.cwd() / eidos_dir)
    stop_ancestors: set[Path] = set()
    cwd_res = _safe_resolve_or_none(Path.cwd())
    for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
        stop_ancestors.add(base)
        resolved_base = _safe_resolve_or_none(base)
        if resolved_base is not None:
            stop_ancestors.add(resolved_base)
    pwd_env = os.environ.get("PWD")
    if pwd_env and cwd_res is not None:
        pwd_p = Path(pwd_env)
        if _safe_resolve_or_none(pwd_p) == cwd_res:
            stop_ancestors.add(pwd_p)
    for anc in raw_abs.parents:
        if anc in stop_ancestors or anc.absolute() in stop_ancestors:
            break
        if anc.is_absolute() and anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
            break
        if anc.is_symlink():
            raise ValueError(f"Parent directory '{anc}' of '{eidos_dir}' cannot be a symbolic link (symlink).")
        if (anc / ".git").exists():
            break

    eidos_resolved = _safe_resolve_or_none(eidos_dir)
    if eidos_resolved is None:
        raise ValueError(f"Specifications directory '{eidos_dir}' cannot be resolved safely.")
    col_dir = eidos_dir / subdir
    if col_dir.is_symlink():
        raise ValueError(f"{dir_label} directory '{col_dir}' cannot be a symbolic link.")
    archive_dir = col_dir / "archive"
    if archive_dir.is_symlink():
        raise ValueError(f"Archive directory '{archive_dir}' cannot be a symbolic link.")
    if not archive_dir.resolve(strict=False).is_relative_to(eidos_resolved):
        raise ValueError(f"Archive directory '{archive_dir}' resolves outside '{eidos_dir}'.")
    if not col_dir.exists():
        return _empty_archive_summary()

    terminal_items: list[tuple[tuple[int, int, str], Path, Any]] = []
    active_retained_count = 0
    for p in sorted(col_dir.glob("*.adoc")):
        if not p.is_file() or p.is_symlink():
            continue
        doc, _, _ = get_cached_spec_document(p)
        if doc is None or doc.doc_type != doc_type:
            continue
        status = str((doc.frontmatter or {}).get("status", "proposed")).strip().lower()
        doc_id = str(doc.doc_id or p.stem.upper())
        if status in terminal_statuses:
            terminal_items.append((_sequence_sort_key(doc_id, id_prefix), p, doc))
        else:
            active_retained_count += 1

    terminal_items.sort(key=lambda item: item[0])
    if keep_recent == 0:
        to_archive = terminal_items
        retained = []
    elif len(terminal_items) > keep_recent:
        to_archive = terminal_items[:-keep_recent]
        retained = terminal_items[-keep_recent:]
    else:
        to_archive = []
        retained = terminal_items

    bytes_before = 0
    bytes_after = 0
    archived_ids: list[str] = []
    validator = SpecValidator() if (to_archive and not dry_run) else None
    spec_root, repo_root = resolve_spec_and_repo_roots(eidos_resolved)
    planned_moves: list[tuple[Path, Path, dict[str, Any], str, str, Any]] = []
    moved_map: dict[Path, Path] = {}
    reserved_dests: set[Path] = set()

    for _, p, doc in to_archive:
        fm = dict(doc.frontmatter or {})
        doc_id = str(doc.doc_id or p.stem.upper())
        title = str(fm.get("title") or doc.title or doc_id)
        dest_p = _resolve_safe_archive_dest(
            archive_dir,
            p.name,
            doc_id,
            create_dir=False,
            reserved_dests=reserved_dests,
        )
        dest_res = dest_p.resolve(strict=False)
        reserved_dests.add(dest_res)
        planned_moves.append((p, dest_p, fm, doc_id, title, doc))
        moved_map[p.resolve()] = dest_res

    validated_writes: list[tuple[Path, Path, str, int, int, str]] = []
    for p, dest_p, fm, doc_id, title, doc in planned_moves:
        orig_size = p.stat().st_size
        rewritten_fm, _ = _rewrite_frontmatter_adoc_refs(
            fm,
            source_file=p.resolve(),
            new_source_file=dest_p.resolve(strict=False),
            moved_map=moved_map,
            spec_root=spec_root,
            repo_root=repo_root,
        )
        slim_content = render_slim_fn(rewritten_fm, doc_id, title, doc)
        slim_size = len(slim_content.encode("utf-8"))

        if not dry_run:
            assert validator is not None
            slim_doc = _parse_spec_content(dest_p, slim_content)
            errors = validator.validate_document(slim_doc)
            if errors:
                raise ValueError(
                    f"Archived {entity_error_label} '{doc_id}' failed schema validation: {'; '.join(errors)}"
                )

        validated_writes.append((p, dest_p, slim_content, orig_size, slim_size, doc_id))

    if not dry_run and validated_writes:
        if archive_dir.is_symlink():
            raise ValueError(f"Archive directory '{archive_dir}' cannot be a symbolic link.")
        safe_mkdir(archive_dir, root=eidos_resolved, error_cls=ValueError)
        for _p, dest_p, slim_content, _orig_size, _slim_size, _doc_id in validated_writes:
            safe_write_text(dest_p, slim_content, root=archive_dir, error_cls=ValueError)
        for p, _dest_p, _slim_content, _orig_size, _slim_size, _doc_id in validated_writes:
            safe_unlink(p, root=eidos_resolved, missing_ok=False, error_cls=ValueError)

    for _p, _dest_p, _slim_content, orig_size, slim_size, doc_id in validated_writes:
        bytes_before += orig_size
        bytes_after += slim_size
        archived_ids.append(doc_id)

    if not dry_run and moved_map:
        _update_referencing_specs_after_archive(eidos_resolved, moved_map)

    return {
        "archived_count": len(archived_ids),
        "retained_terminal_count": len(retained),
        "active_retained_count": active_retained_count,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "bytes_saved": max(0, bytes_before - bytes_after),
        "archived_ids": archived_ids,
        "retained_ids": [str(it[2].doc_id or it[1].stem.upper()) for it in retained],
    }


def _render_slim_exploration(fm: dict[str, Any], doc_id: str, title: str, doc: Any) -> str:
    raw_body = doc.body or ""
    hypothesis = _extract_exploration_section(raw_body, r"Hypothesis", r"Hypothesis")
    findings = _extract_exploration_section(
        raw_body,
        r"Findings|Outcome|Learnings|Results|Conclusion",
        r"(?:Findings|Outcome|Learnings)",
    )
    slim_fm: dict[str, Any] = {
        "type": "product/exploration",
        "id": doc_id,
        "title": title,
        "status": str(fm.get("status", "adopted")).strip().lower(),
    }
    if isinstance(fm.get("decision"), dict) and fm["decision"]:
        dec_clean = {k: v for k, v in fm["decision"].items() if k in ("outcome", "resulting_deltas")}
        if dec_clean:
            slim_fm["decision"] = dec_clean

    body_lines = [f"= Exploration: {_single_line(title)}", ""]
    if hypothesis:
        body_lines.extend(["== Core Hypothesis", hypothesis, ""])
    if findings:
        body_lines.extend(["== Findings & Learnings", findings, ""])
    slim_body = "\n".join(body_lines).rstrip() + "\n"
    return _render_spec(slim_fm, slim_body)


def _render_slim_delta(fm: dict[str, Any], doc_id: str, title: str, _doc: Any) -> str:
    slim_muts = [
        {k: v for k, v in m.items() if k not in ("expect", "details")}
        for m in (fm.get("mutations") or [])
        if isinstance(m, dict)
    ]
    slim_fm: dict[str, Any] = {
        "type": "delta/mutation",
        "id": doc_id,
        "title": title,
        "status": str(fm.get("status", "applied")).strip().lower(),
        "intent": fm.get("intent") or {"kind": "feature", "motivation": title},
    }
    for opt_key in ("graduated_from", "tombstone", "decisions"):
        if fm.get(opt_key):
            slim_fm[opt_key] = fm[opt_key]
    if isinstance(fm.get("vcs"), dict) and fm["vcs"]:
        slim_fm["vcs"] = dict(fm["vcs"])
    slim_fm["mutations"] = slim_muts
    return _render_spec(slim_fm, f"= SpecDelta: {_single_line(title)}\n")


def archive_explorations(
    eidos_dir: Path,
    keep_recent: int = 15,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Move and slim concluded Explorations (adopted/discarded) beyond the last keep_recent items into eidos/explorations/archive/."""
    return _archive_spec_collection(
        eidos_dir,
        subdir="explorations",
        dir_label="Explorations",
        doc_type="product/exploration",
        id_prefix="EXP",
        terminal_statuses=("adopted", "discarded"),
        keep_recent=keep_recent,
        dry_run=dry_run,
        render_slim_fn=_render_slim_exploration,
        entity_error_label="exploration",
    )


def archive_deltas(
    eidos_dir: Path,
    keep_recent: int = 15,
    include_explorations: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Move and slim reconciled SpecDeltas (applied/rejected) beyond the last keep_recent items into eidos/deltas/archive/."""
    delta_report = _archive_spec_collection(
        eidos_dir,
        subdir="deltas",
        dir_label="Deltas",
        doc_type="delta/mutation",
        id_prefix="DLT",
        terminal_statuses=("applied", "rejected"),
        keep_recent=keep_recent,
        dry_run=dry_run,
        render_slim_fn=_render_slim_delta,
        entity_error_label="SpecDelta",
    )
    exp_report = (
        archive_explorations(eidos_dir, keep_recent=keep_recent, dry_run=dry_run)
        if include_explorations
        else _empty_archive_summary()
    )
    total_before = delta_report["bytes_before"] + exp_report["bytes_before"]
    total_after = delta_report["bytes_after"] + exp_report["bytes_after"]
    return {
        "keep_recent": keep_recent,
        "dry_run": dry_run,
        "deltas": delta_report,
        "explorations": exp_report,
        "total_bytes_saved": max(0, total_before - total_after),
    }
