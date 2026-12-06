"""Lossless two-tier SpecDelta and Exploration archive partitioning (CMP-DELTA-ENGINE)."""

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eidos.core.index.storage import get_cached_spec_document
from eidos.core.lifecycle.catalog import (
    _render_spec,
    _single_line,
    resolve_safe_archive_dest,
)
from eidos.core.spec.parser import _parse_spec_content, extract_asciidoc_section_summary
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import atomic_write_bytes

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
    import contextlib
    import tempfile

    stop_ancestors: set[Path] = set()
    for base in (Path(tempfile.gettempdir()), Path.cwd(), Path.home()):
        stop_ancestors.add(base)
        with contextlib.suppress(OSError):
            stop_ancestors.add(base.resolve())
    for anc in eidos_dir.parents:
        if anc.parent == Path(anc.anchor) and anc.name in ("tmp", "var", "etc"):
            break
        if anc.is_symlink():
            raise ValueError(f"Parent directory '{anc}' of '{eidos_dir}' cannot be a symbolic link (symlink).")
        if anc in stop_ancestors or anc.absolute() in stop_ancestors or (anc / ".git").exists():
            break

    eidos_resolved = eidos_dir.resolve()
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

    for _, p, doc in to_archive:
        fm = dict(doc.frontmatter or {})
        doc_id = str(doc.doc_id or p.stem.upper())
        title = str(fm.get("title") or doc.title or doc_id)
        orig_size = p.stat().st_size

        slim_content = render_slim_fn(fm, doc_id, title, doc)
        slim_size = len(slim_content.encode("utf-8"))

        dest_p = _resolve_safe_archive_dest(archive_dir, p.name, doc_id, create_dir=not dry_run)
        if not dry_run:
            assert validator is not None
            slim_doc = _parse_spec_content(dest_p, slim_content)
            errors = validator.validate_document(slim_doc)
            if errors:
                raise ValueError(
                    f"Archived {entity_error_label} '{doc_id}' failed schema validation: {'; '.join(errors)}"
                )
            atomic_write_bytes(dest_p, slim_content.encode("utf-8"), root=archive_dir, error_cls=ValueError)
            p.unlink()

        bytes_before += orig_size
        bytes_after += slim_size
        archived_ids.append(doc_id)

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
