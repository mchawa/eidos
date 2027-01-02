"""Snapshot-isolated advisory security scope impact analysis for ``eidos drift`` (CMP-DRIFT-DETECTOR).

Strictly acyclic leaf module under ``eidos.vcs``: reuses canonical
``expand_security_scope_targets`` and ``match_security_boundaries`` from
``eidos.core.index.context.security`` and never imports ``eidos.vcs.drift``,
``eidos.vcs.drift_stages``, ``eidos.vcs.snapshot``, or ``eidos.vcs.structural``.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from eidos.core.index.context.security import expand_security_scope_targets, match_security_boundaries
from eidos.core.index.graph.storage import (
    INACTIVE_ENTITY_STATUSES,
    build_spec_path_resolver,
    has_active_entity_views,
    iter_sqlite_chunks,
    parse_json_dict,
)
from eidos.core.workspace.project import normalize_rel_path
from eidos.vcs.report import format_security_impact_lines as format_security_impact_lines

_logger = logging.getLogger(__name__)

_SECURITY_TARGET_ENTITY_TYPES: frozenset[str] = frozenset(
    {
        "product/system",
        "tech/architecture",
        "product/domain",
        "product/capability",
        "tech/container",
        "tech/component",
        "tech/contract",
        "design/system",
        "design/ui-component",
        "design/screen",
        "design/client",
        "design/flow",
    }
)

__all__ = [
    "aggregate_monorepo_security_impact",
    "compute_security_impact",
    "format_security_impact_lines",
]


def _active_entities_table(conn: sqlite3.Connection) -> str:
    """Return SQL table or filtered subquery expression for active indexed entities."""
    if has_active_entity_views(conn):
        return "active_entities"
    inactive_sql = ", ".join(f"'{s}'" for s in INACTIVE_ENTITY_STATUSES)
    return f"(SELECT * FROM entities WHERE LOWER(TRIM(COALESCE(status, 'active'))) NOT IN ({inactive_sql}))"


def _load_active_security_spec(conn: sqlite3.Connection) -> dict[str, Any] | None:
    """Fetch the active singleton ``tech/security`` entity from SQLite, or ``None`` if absent."""
    ent_tbl = _active_entities_table(conn)
    row = conn.execute(
        f"SELECT id, type, title, status, file_path, data_json FROM {ent_tbl} "
        "WHERE type = 'tech/security' ORDER BY id ASC LIMIT 1;"
    ).fetchone()
    if row is None:
        return None
    data = parse_json_dict(row["data_json"])
    data["id"] = str(row["id"] or data.get("id") or "")
    data["type"] = str(row["type"] or "tech/security")
    data["title"] = str(row["title"] or data.get("title") or data["id"])
    data["status"] = str(data.get("status") or row["status"] or "active").strip()
    data["file_path"] = str(row["file_path"] or data.get("file_path") or "")
    return data


def _canonical_security_spec_path(eidos_rel_prefix: str | None) -> str:
    """Return normalized repo-relative canonical path for singleton ``security.md``."""
    raw = "eidos" if eidos_rel_prefix is None else str(eidos_rel_prefix)
    prefix = normalize_rel_path(raw).strip("/")
    return "security.md" if prefix in ("", ".") else f"{prefix}/security.md"


def _normalize_changed_paths(
    paths: Iterable[str],
    remap_path: Callable[[str], str] | None,
) -> list[str]:
    """Normalize and deduplicate changed file paths, optionally remapping snapshot prefixes."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        remapped = remap_path(raw) if remap_path is not None else raw
        norm = normalize_rel_path(remapped).strip("/")
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
    return out


def _resolve_changed_spec_seed_ids(
    conn: sqlite3.Connection,
    ent_tbl: str,
    changed_spec_paths: list[str],
) -> set[str]:
    """Resolve active security-target entity IDs for modified Markdown specification files."""
    md_paths = [p for p in changed_spec_paths if p.lower().endswith(".md")]
    if not md_paths:
        return set()
    seeds: set[str] = set()
    for batch in iter_sqlite_chunks(md_paths):
        ph = ",".join("?" for _ in batch)
        for row in conn.execute(
            f"SELECT id, type FROM {ent_tbl} WHERE replace(file_path, '\\', '/') IN ({ph});",
            tuple(batch),
        ).fetchall():
            if str(row["type"] or "") in _SECURITY_TARGET_ENTITY_TYPES:
                eid = str(row["id"] or "").strip()
                if eid:
                    seeds.add(eid)
    return seeds


def compute_security_impact(
    *,
    idx: Any,
    eval_eidos: Path,
    eidos_rel_prefix: str = "eidos",
    touched_components: Iterable[str] = (),
    changed_spec_files: Iterable[str] = (),
    all_changed_files: Iterable[str] = (),
    unanalyzed_owned_files: Iterable[Mapping[str, Any]] = (),
    remap_path: Callable[[str], str] | None = None,
) -> dict[str, Any] | None:
    """Compute strictly non-blocking advisory ``security_impact`` isolated to ``eval_eidos`` / ``idx``.

    Returns:
    - ``None`` when no active ``tech/security`` spec exists in ``eval_eidos`` and ``security.md``
      was not deleted in the diff.
    - ``{"security_spec": None, "security_spec_path": "<rel>", "security_spec_modified": True,
      "crossed_boundaries": []}`` when the diff deletes ``<eidos_rel_prefix>/security.md``.
    - ``{"security_spec": "<SEC-ID>", "security_spec_path": "<rel>", "security_spec_modified": bool,
      "crossed_boundaries": [{"id", "title", "matched_targets", "controls"}]}`` when a
      ``tech/security`` spec exists in ``eval_eidos``.
    """
    canonical_sec_path = _canonical_security_spec_path(eidos_rel_prefix)
    norm_spec_paths = _normalize_changed_paths(changed_spec_files, remap_path)
    norm_all_paths = _normalize_changed_paths((*changed_spec_files, *all_changed_files), remap_path)
    changed_lower = {p.lower() for p in norm_all_paths}

    conn: sqlite3.Connection | None = None
    sec_doc: dict[str, Any] | None = None
    if idx is not None:
        try:
            conn = idx._get_connection()
            sec_doc = _load_active_security_spec(conn)
        except (sqlite3.Error, OSError) as exc:
            _logger.debug("Skipping index-backed security impact lookup: %s", exc)
            conn = None
            sec_doc = None

    if sec_doc is None or conn is None:
        sec_disk = eval_eidos / "security.md"
        sec_disk_missing = not sec_disk.exists() and not sec_disk.is_symlink()
        if canonical_sec_path.lower() in changed_lower and sec_disk_missing:
            return {
                "security_spec": None,
                "security_spec_path": canonical_sec_path,
                "security_spec_modified": True,
                "crossed_boundaries": [],
            }
        return None

    sec_id = str(sec_doc.get("id") or "").strip()
    raw_sec_fp = str(sec_doc.get("file_path") or "").strip()
    sec_path = (
        normalize_rel_path(remap_path(raw_sec_fp) if remap_path is not None else raw_sec_fp).strip("/")
        if raw_sec_fp
        else canonical_sec_path
    )
    if not sec_path:
        sec_path = canonical_sec_path
    sec_doc["file_path"] = sec_path

    security_spec_modified = sec_path.lower() in changed_lower or canonical_sec_path.lower() in changed_lower

    seed_ids: set[str] = set()
    for cid in touched_components:
        val = str(cid or "").strip()
        if val and not val.upper().startswith("SEC-"):
            seed_ids.add(val)
    for item in unanalyzed_owned_files:
        if isinstance(item, Mapping):
            owner_id = str(item.get("owner_id") or "").strip()
            if owner_id and not owner_id.upper().startswith("SEC-"):
                seed_ids.add(owner_id)
    if norm_spec_paths:
        ent_tbl = _active_entities_table(conn)
        seed_ids |= _resolve_changed_spec_seed_ids(conn, ent_tbl, norm_spec_paths)

    crossed_projected: list[dict[str, Any]] = []
    if seed_ids:
        expanded_targets = expand_security_scope_targets(conn, seed_ids)
        if expanded_targets:
            resolve_ref = build_spec_path_resolver(conn)
            crossed_full, _ = match_security_boundaries(
                sec_doc,
                expanded_targets,
                resolve_ref=resolve_ref,
            )
            crossed_projected = [
                {
                    "id": b["id"],
                    "title": b["title"],
                    "matched_targets": list(b["matched_targets"]),
                    "controls": b["controls"],
                }
                for b in crossed_full
            ]

    return {
        "security_spec": sec_id,
        "security_spec_path": sec_path,
        "security_spec_modified": security_spec_modified,
        "crossed_boundaries": crossed_projected,
    }


def _default_prefix_path(rel_prefix: str, path_val: str) -> str:
    if rel_prefix in ("", "."):
        return path_val
    return f"{rel_prefix}/{path_val}"


def aggregate_monorepo_security_impact(
    project_entries: Iterable[Mapping[str, Any]],
    *,
    prefix_path: Callable[[str, str], str] | None = None,
) -> dict[str, Any] | None:
    """Aggregate per-project ``security_impact`` dicts across monorepo sub-projects.

    Returns ``None`` if every project has ``security_impact is None``, else
    ``{"security_spec_modified": bool, "crossed_boundaries": [...]}`` with each
    crossed boundary annotated with ``project_root`` and path-prefixed
    ``security_spec_path`` in deterministic ``(project_root, id)`` order.
    """
    pfx = prefix_path or _default_prefix_path
    any_present = False
    any_modified = False
    crossed: list[dict[str, Any]] = []

    for entry in project_entries:
        if not isinstance(entry, Mapping):
            continue
        si = entry.get("security_impact")
        if not isinstance(si, Mapping):
            continue
        any_present = True
        proj_root = str(entry.get("project_root") or "")
        if si.get("security_spec_modified"):
            any_modified = True
        raw_spec_path = str(si.get("security_spec_path") or "").strip()
        prefixed_spec_path = pfx(proj_root, raw_spec_path) if raw_spec_path else None
        spec_id = si.get("security_spec")
        for boundary in si.get("crossed_boundaries") or []:
            if not isinstance(boundary, Mapping):
                continue
            item = dict(boundary)
            item["project_root"] = proj_root
            if spec_id is not None:
                item["security_spec"] = spec_id
            if prefixed_spec_path is not None:
                item["security_spec_path"] = prefixed_spec_path
            crossed.append(item)

    if not any_present:
        return None

    crossed.sort(key=lambda b: (str(b.get("project_root") or ""), str(b.get("id") or "")))
    return {
        "security_spec_modified": any_modified,
        "crossed_boundaries": crossed,
    }
