"""Git-native team operational memory lifecycle engine (CMP-MEMORY-ENGINE).

Manages ``type: agent/memory`` (``MEM-*``) files under ``eidos/memory/`` and
``eidos/memory/archive/``: collision-resistant IDs, strict Eidos Markdown
sanitization, calibrated BM25 / pre-computed Harrier overlap detection,
freshness verification, non-blocking auditing, archiving, and graduation into
formal ``DEC-*``, ``INV-*``, or ``POL-*`` specifications.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from typing import Any

import orjson

from eidos.core.index.context.globs import _expand_context_file_pattern, _has_glob_magic
from eidos.core.index.context.memories import (
    evaluate_memory_freshness,
    extract_memory_sections,
    resolve_memory_freshness_batch,
)
from eidos.core.index.graph.fts_query import execute_fts_query
from eidos.core.index.graph.storage import is_active_entity_status
from eidos.core.index.graph.traversal import resolve_symbol_or_path_in_db
from eidos.core.lifecycle.catalog import resolve_safe_archive_dest
from eidos.core.lifecycle.memory.format import (
    _ABBREV_END_RE as _ABBREV_END_RE,
)
from eidos.core.lifecycle.memory.format import (
    _BULLET_RE as _BULLET_RE,
)
from eidos.core.lifecycle.memory.format import (
    _MD_HEADING_RE as _MD_HEADING_RE,
)
from eidos.core.lifecycle.memory.format import (
    _ORDERED_LIST_RE as _ORDERED_LIST_RE,
)
from eidos.core.lifecycle.memory.format import (
    _PROMOTE_KIND_ENTITY_TYPE,
    _PROMOTE_KIND_PREFIX,
    VALID_MEMORY_CATEGORIES,
    VALID_MEMORY_PROMOTE_KINDS,
    VALID_MEMORY_STATUSES,
    _check_memory_write_dirs_not_symlink,
    _derive_memory_summary,
    _extract_raw_memory_sections,
    _iter_memory_files,
    _memory_dirs,
    _normalize_memory_path,
    _persist_validated_memory_doc,
    _render_memory_body,
    _render_memory_body_from_sections,
    _resolve_repo_root,
    _safe_target_lists,
    _sync_index_silently,
    _validate_iso_date,
    _validate_memory_fields,
    generate_memory_id,
)
from eidos.core.lifecycle.memory.format import (
    _SUMMARY_MAX_LEN as _SUMMARY_MAX_LEN,
)
from eidos.core.lifecycle.memory.format import (
    _VALID_LANG_RE as _VALID_LANG_RE,
)
from eidos.core.lifecycle.memory.format import (
    _first_sentence as _first_sentence,
)
from eidos.core.lifecycle.memory.format import (
    _has_symlink_component as _has_symlink_component,
)
from eidos.core.lifecycle.memory.format import (
    _normalize_code_lang as _normalize_code_lang,
)
from eidos.core.lifecycle.memory.format import (
    _truncate_word_boundary as _truncate_word_boundary,
)
from eidos.core.lifecycle.memory.format import (
    sanitize_memory_markdown_body as sanitize_memory_markdown_body,
)
from eidos.core.lifecycle.memory.overlaps import (
    DUP_MEMORY_BM25_THRESHOLD as DUP_MEMORY_BM25_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    DUP_MEMORY_LEXICAL_DICE_THRESHOLD as DUP_MEMORY_LEXICAL_DICE_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    DUP_MEMORY_SEMANTIC_THRESHOLD as DUP_MEMORY_SEMANTIC_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    SPEC_OVERLAP_BM25_THRESHOLD as SPEC_OVERLAP_BM25_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD as SPEC_OVERLAP_LEXICAL_COVERAGE_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD as SPEC_OVERLAP_LEXICAL_DICE_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    SPEC_OVERLAP_SEMANTIC_THRESHOLD as SPEC_OVERLAP_SEMANTIC_THRESHOLD,
)
from eidos.core.lifecycle.memory.overlaps import (
    _audit_overlaps_for_active_memories,
    detect_memory_overlaps,
)
from eidos.core.lifecycle.memory.overlaps import (
    _load_normalized_spec_embeddings as _load_normalized_spec_embeddings,
)
from eidos.core.lifecycle.memory.overlaps import (
    _scan_bm25_overlaps as _scan_bm25_overlaps,
)
from eidos.core.lifecycle.memory.overlaps import (
    _scan_precomputed_semantic_overlaps as _scan_precomputed_semantic_overlaps,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.workspace.project import (
    _safe_resolve_or_none,
    expand_brace_globs,
    read_git_head_sha,
)

_logger = logging.getLogger(__name__)


def infer_memory_entities_for_paths(eidos_dir: Path, paths: Sequence[str]) -> list[str]:
    """Deterministically infer owning ``CMP-*`` / ``CNT-*`` entity IDs for repository paths or globs via ``index.db``."""
    if not paths or not eidos_dir.is_dir():
        return []
    repo_root = _resolve_repo_root(eidos_dir)
    idx = _sync_index_silently(eidos_dir)
    conn = idx._get_connection()

    inferred: set[str] = set()
    owner_kinds = frozenset({"source_path", "package_path", "owned_path", "inferred_path"})

    for raw_p in paths:
        if not isinstance(raw_p, str) or not raw_p.strip():
            continue
        norm = _normalize_memory_path(raw_p).rstrip("/")
        if not norm or norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":") or ".." in norm.split("/"):
            continue

        candidates: list[str]
        if _has_glob_magic(norm):
            candidates = _expand_context_file_pattern(repo_root, conn, norm)
            if not candidates:
                # Fall back to the longest non-magic directory prefix of each brace variant.
                for var in expand_brace_globs(norm):
                    static_segs: list[str] = []
                    for seg in var.split("/"):
                        if not seg or seg == ".":
                            continue
                        if _has_glob_magic(seg):
                            break
                        static_segs.append(seg)
                    if static_segs:
                        prefix_path = "/".join(static_segs)
                        if prefix_path not in candidates:
                            candidates.append(prefix_path)
        else:
            candidates = [norm]

        # On broad globs (>200 files), check every exact indexed file/dir plus one representative per directory
        # so components sorting after index 200 are never silently dropped while staying sub-10ms.
        if len(candidates) > 200:
            known_exact = {
                str(r[0]).replace("\\", "/").rstrip("/")
                for r in conn.execute(
                    "SELECT DISTINCT symbol FROM symbol_mappings WHERE kind IN ('source_path', 'package_path', 'owned_path', 'inferred_path');"
                ).fetchall()
                if r[0]
            }
            sampled: list[str] = []
            seen_dirs: set[str] = set()
            for cand in candidates:
                parent_dir = cand.rsplit("/", 1)[0] if "/" in cand else ""
                if cand in known_exact or parent_dir not in seen_dirs:
                    seen_dirs.add(parent_dir)
                    sampled.append(cand)
            candidates = sampled

        for cand in candidates:
            matches = resolve_symbol_or_path_in_db(conn, cand)
            owner_matches = [
                m
                for m in matches
                if m.get("type") in ("tech/component", "tech/container")
                and m.get("kind") in owner_kinds
                and is_active_entity_status((m.get("data") or {}).get("status"))
            ]
            if not owner_matches:
                continue
            comp_ids = [str(m["entity_id"]).upper() for m in owner_matches if m.get("type") == "tech/component"]
            if comp_ids:
                inferred.update(comp_ids)
            else:
                inferred.update(str(m["entity_id"]).upper() for m in owner_matches if m.get("type") == "tech/container")

    return sorted(inferred)


def find_memory_by_id_or_path(
    eidos_dir: Path,
    target: str,
    *,
    include_archived: bool = True,
) -> Path:
    """Resolve a ``MEM-*`` ID, unambiguous prefix, filename, or contained path under ``eidos/memory/``."""
    raw = (target or "").strip()
    if not raw:
        raise ValueError("Memory identifier or path cannot be empty.")

    mem_dir, arch_dir = _memory_dirs(eidos_dir)
    mem_root = mem_dir.resolve()
    arch_root = arch_dir.resolve()
    repo_root = _resolve_repo_root(eidos_dir)

    def _validate_contained(cand: Path) -> Path:
        if mem_dir.is_symlink() or cand.is_symlink() or _has_symlink_component(cand, mem_dir):
            raise ValueError(f"Memory path '{target}' cannot traverse symlinks (not 'agent/memory').")
        resolved = cand.resolve()
        if not resolved.is_relative_to(mem_root):
            raise ValueError(f"'{target}' resolves outside '{mem_dir}' and is not 'agent/memory'.")
        if not include_archived and resolved.is_relative_to(arch_root):
            raise ValueError(f"Memory '{target}' is archived under '{arch_dir}'. Pass --include-archived to inspect.")
        return resolved

    cand = Path(raw)
    if cand.is_absolute():
        if cand.is_symlink() or cand.is_file():
            return _validate_contained(cand)
    else:
        bases: list[Path] = [mem_dir]
        if include_archived:
            bases.append(arch_dir)
        for base in (eidos_dir, repo_root, eidos_dir.parent):
            if base not in bases:
                bases.append(base)
        outside_candidate: Path | None = None
        for base in bases:
            rel_cand = base / raw
            if rel_cand.is_symlink() or rel_cand.is_file():
                if rel_cand.is_symlink():
                    parent_res = _safe_resolve_or_none(rel_cand.parent)
                    if parent_res is not None and parent_res.is_relative_to(mem_root):
                        return _validate_contained(rel_cand)
                    if outside_candidate is None:
                        outside_candidate = rel_cand
                    continue
                rel_res = _safe_resolve_or_none(rel_cand)
                if rel_res is not None and rel_res.is_relative_to(mem_root):
                    return _validate_contained(rel_cand)
                if outside_candidate is None:
                    outside_candidate = rel_cand
        if cand.is_symlink() or cand.is_file():
            return _validate_contained(cand)
        if outside_candidate is not None:
            return _validate_contained(outside_candidate)

    upper = raw.upper()
    id_exact_matches: list[Path] = []
    name_exact_matches: list[Path] = []
    prefix_matches: list[tuple[str, Path]] = []
    for p, _is_arch in _iter_memory_files(eidos_dir, include_archived=include_archived):
        try:
            doc = parse_spec_file(p)
        except OSError:
            continue
        doc_id_upper = str(doc.doc_id).upper() if doc.doc_id else ""
        did = doc_id_upper or p.stem.upper()
        if doc_id_upper == upper:
            id_exact_matches.append(p)
        elif p.name.upper() == upper or p.stem.upper() == upper:
            name_exact_matches.append(p)
        elif did.startswith(upper):
            prefix_matches.append((did, p))

    exact_matches = id_exact_matches or name_exact_matches
    if len(exact_matches) == 1:
        return _validate_contained(exact_matches[0])
    if len(exact_matches) > 1:
        raise ValueError(f"Multiple memories match '{target}': {', '.join(str(p) for p in exact_matches)}")
    if len(prefix_matches) == 1:
        return _validate_contained(prefix_matches[0][1])
    if len(prefix_matches) > 1:
        ids = ", ".join(mid for mid, _ in prefix_matches[:5])
        raise ValueError(f"Ambiguous memory prefix '{target}' matched multiple memories: {ids}")
    raise ValueError(f"Memory '{target}' not found under '{eidos_dir / 'memory'}'.")


def resolve_promotion_target(
    eidos_dir: Path,
    spec_id: str,
    *,
    kind: str | None = None,
) -> dict[str, Any]:
    """Resolve a standalone (``POL-*``) or child (``INV-*``, embedded ``DEC-*``) promotion target."""
    tid = (spec_id or "").strip().upper()
    if not tid:
        raise ValueError("Promotion target --spec-id cannot be empty.")

    norm_kind: str | None = None
    if kind is not None:
        norm_kind = kind.strip().lower()
        if norm_kind not in VALID_MEMORY_PROMOTE_KINDS:
            raise ValueError(
                f"Invalid promotion kind '{kind}'. Expected one of: {', '.join(VALID_MEMORY_PROMOTE_KINDS)}."
            )
        expected_prefix = _PROMOTE_KIND_PREFIX[norm_kind]
        if not tid.startswith(expected_prefix):
            raise ValueError(f"Promotion kind '{norm_kind}' expects a '{expected_prefix}*' spec ID, got '{spec_id}'.")

    if not eidos_dir.is_dir():
        raise ValueError(
            f"Promotion target '{spec_id}' does not exist: specification directory '{eidos_dir}' not found."
        )

    idx = _sync_index_silently(eidos_dir)
    conn = idx._get_connection()

    if norm_kind != "decision":
        row = conn.execute(
            "SELECT id, type, title, status, file_path, data_json FROM entities WHERE UPPER(id) = ?;",
            (tid,),
        ).fetchone()
        if row is not None:
            row_type = str(row["type"] or "")
            allowed_types = (
                {_PROMOTE_KIND_ENTITY_TYPE[norm_kind]}
                if norm_kind in _PROMOTE_KIND_ENTITY_TYPE
                else {"product/policy", "invariant"}
            )
            if row_type in allowed_types:
                target_active = is_active_entity_status(row["status"])
                if target_active and row_type == "invariant":
                    try:
                        inv_data = orjson.loads(row["data_json"])
                    except (TypeError, ValueError):
                        inv_data = {}
                    parent_id = str(inv_data.get("source_id") or "").strip() if isinstance(inv_data, dict) else ""
                    if parent_id:
                        prow = conn.execute("SELECT status FROM entities WHERE id = ?;", (parent_id,)).fetchone()
                        if prow is not None and not is_active_entity_status(prow["status"]):
                            target_active = False
                if not target_active:
                    raise ValueError(
                        f"Promotion target '{spec_id}' is inactive (deprecated/retired/archived) and cannot accept promoted memories."
                    )
                return {
                    "id": str(row["id"]),
                    "kind": row_type,
                    "title": str(row["title"] or row["id"]),
                    "file_path": str(row["file_path"] or ""),
                }

    if tid.startswith("DEC-") and norm_kind in (None, "decision"):
        for erow in conn.execute(
            """
            SELECT id, type, file_path, data_json
            FROM entities
            WHERE type NOT IN ('delta/mutation', 'agent/memory')
              AND LOWER(COALESCE(status, 'active')) NOT IN ('deprecated', 'retired', 'archived', 'superseded', 'rejected')
              AND data_json LIKE ?;
            """,
            (f"%{tid}%",),
        ).fetchall():
            try:
                data = orjson.loads(erow["data_json"])
            except (TypeError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            for dec in data.get("decisions") or []:
                if (
                    isinstance(dec, dict)
                    and str(dec.get("id") or "").upper() == tid
                    and is_active_entity_status(dec.get("status"))
                ):
                    return {
                        "id": str(dec["id"]),
                        "kind": "decision",
                        "title": str(dec.get("title") or dec["id"]),
                        "owner_id": str(erow["id"]),
                        "file_path": str(erow["file_path"] or ""),
                    }

    raise ValueError(
        f"Promotion target '{spec_id}' does not exist in the living specification catalog. "
        "Record the DEC-*, INV-*, or POL-* in its owning spec first, then run 'eidos memory promote'."
    )


def add_memory(
    eidos_dir: Path,
    *,
    title: str,
    category: str = "feedback",
    summary: str | None = None,
    guidance: str = "",
    why: str = "",
    entities: Sequence[str] | None = None,
    paths: Sequence[str] | None = None,
    auto_entities: bool = True,
    expires_at: str | None = None,
    status: str = "active",
    use_semantic: bool = True,
    today: date | None = None,
) -> dict[str, Any]:
    """Create a schema-validated ``agent/memory`` file under ``eidos/memory/`` and report non-blocking overlap hints."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    val_title, val_cat, val_summary, val_status = _validate_memory_fields(
        title=title or "",
        category=category or "",
        summary=summary,
        status=status or "active",
        status_label="initial status",
    )
    assert val_title is not None and val_cat is not None and val_status is not None
    clean_title = val_title
    clean_cat = val_cat
    clean_status = val_status
    clean_summary = val_summary if val_summary is not None else _derive_memory_summary(clean_title, guidance)

    clean_expires: str | None = None
    if expires_at is not None:
        clean_expires = _validate_iso_date(expires_at, "--expires")

    explicit_entities = list(dict.fromkeys(e.strip().upper() for e in (entities or ()) if e and e.strip()))
    clean_paths = list(dict.fromkeys(_normalize_memory_path(p) for p in (paths or ()) if p and p.strip()))
    clean_paths = [p for p in clean_paths if p]
    inferred_entities = (
        infer_memory_entities_for_paths(eidos_dir, clean_paths) if (auto_entities and clean_paths) else []
    )
    clean_entities = list(dict.fromkeys([*explicit_entities, *inferred_entities]))

    # Check overlaps before writing so the newly written file does not self-match
    overlaps = detect_memory_overlaps(eidos_dir, clean_title, clean_summary, use_semantic=use_semantic)

    repo_root = _resolve_repo_root(eidos_dir)
    head_sha = read_git_head_sha(repo_root)
    verified_at = (today or date.today()).isoformat()
    mem_id, filename = generate_memory_id(clean_title, eidos_dir)

    fm: dict[str, Any] = {
        "type": "agent/memory",
        "id": mem_id,
        "title": clean_title,
        "category": clean_cat,
        "status": clean_status,
        "summary": clean_summary,
    }
    targets: dict[str, list[str]] = {}
    if clean_entities:
        targets["entities"] = clean_entities
    if clean_paths:
        targets["paths"] = clean_paths
    if targets:
        fm["targets"] = targets
    fm["verified_at"] = verified_at
    if head_sha:
        fm["verified_commit"] = head_sha
    if clean_expires:
        fm["expires_at"] = clean_expires

    body = _render_memory_body(clean_title, guidance, why)
    mem_dir, _ = _memory_dirs(eidos_dir)
    target_file = mem_dir / filename

    _idx, _repo_root, rel_path = _persist_validated_memory_doc(
        eidos_dir,
        target_file,
        fm,
        body,
        doc_id=mem_id,
        error_prefix="Memory failed agent/memory schema validation",
    )

    return {
        "id": mem_id,
        "title": clean_title,
        "category": clean_cat,
        "status": clean_status,
        "summary": clean_summary,
        "targets": targets,
        "inferred_entities": inferred_entities,
        "verified_at": verified_at,
        "verified_commit": head_sha or None,
        "expires_at": clean_expires,
        "path": str(target_file),
        "relative_path": rel_path,
        "warnings": overlaps,
    }


def update_memory(
    eidos_dir: Path,
    target: str,
    *,
    title: str | None = None,
    category: str | None = None,
    summary: str | None = None,
    guidance: str | None = None,
    why: str | None = None,
    entities: Sequence[str] | None = None,
    paths: Sequence[str] | None = None,
    replace_targets: bool = False,
    auto_entities: bool = True,
    expires_at: str | None = None,
    clear_expires: bool = False,
    status: str | None = None,
    use_semantic: bool = True,
    today: date | None = None,
) -> dict[str, Any]:
    """Update an active or draft ``agent/memory`` entry in place, re-stamp verification, and report overlaps."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    if clear_expires and expires_at is not None:
        raise ValueError("Cannot combine --clear-expires with --expires.")

    mem_path = find_memory_by_id_or_path(eidos_dir, target, include_archived=True)
    doc = parse_spec_file(mem_path)
    fm = dict(doc.frontmatter or {})
    if doc.doc_type != "agent/memory":
        raise ValueError(f"'{target}' is type '{doc.doc_type}', not 'agent/memory'.")

    _, arch_dir = _memory_dirs(eidos_dir)
    cur_status = str(fm.get("status") or "active").strip().lower()
    if mem_path.resolve().is_relative_to(arch_dir.resolve()) or cur_status in ("archived", "promoted"):
        raise ValueError(f"Cannot update archived or promoted memory '{doc.doc_id or target}' (status: {cur_status}).")

    mem_id = str(fm.get("id") or doc.doc_id or mem_path.stem)
    val_title, val_cat, val_summary, val_status = _validate_memory_fields(
        title=title,
        category=category,
        summary=summary,
        status=status,
    )
    if val_title is not None:
        fm["title"] = val_title
        clean_title = val_title
    else:
        clean_title = " ".join(str(fm.get("title") or mem_id).split()).strip()

    if val_cat is not None:
        fm["category"] = val_cat
        clean_cat = val_cat
    else:
        clean_cat = str(fm.get("category") or "feedback").strip().lower()

    if val_status is not None:
        fm["status"] = val_status
        clean_status = val_status
    else:
        clean_status = cur_status

    if val_summary is not None:
        fm["summary"] = val_summary
        clean_summary = val_summary
    else:
        clean_summary = str(fm.get("summary") or "").strip()

    if clear_expires:
        fm.pop("expires_at", None)
    elif expires_at is not None:
        fm["expires_at"] = _validate_iso_date(expires_at, "--expires")

    cur_entities, cur_paths = _safe_target_lists(fm)
    norm_cur_paths = [p for p in (_normalize_memory_path(p) for p in cur_paths) if p]
    new_entities = (
        list(dict.fromkeys(e.strip().upper() for e in entities if e and e.strip())) if entities is not None else []
    )
    new_paths = (
        [p for p in dict.fromkeys(_normalize_memory_path(p) for p in paths if p and p.strip()) if p]
        if paths is not None
        else []
    )
    if replace_targets:
        eff_entities = new_entities if entities is not None else []
        eff_paths = new_paths if paths is not None else []
    else:
        eff_entities = list(dict.fromkeys([*(e.upper() for e in cur_entities), *new_entities]))
        eff_paths = list(dict.fromkeys([*norm_cur_paths, *new_paths]))

    inferred_entities: list[str] = []
    if auto_entities and eff_paths and (paths is not None or replace_targets):
        inferred_entities = infer_memory_entities_for_paths(eidos_dir, eff_paths)
        eff_entities = list(dict.fromkeys([*eff_entities, *inferred_entities]))

    targets: dict[str, list[str]] = {}
    if eff_entities:
        targets["entities"] = eff_entities
    if eff_paths:
        targets["paths"] = eff_paths
    if targets:
        fm["targets"] = targets
    else:
        fm.pop("targets", None)

    cur_preamble, cur_guidance_raw, cur_why_raw, cur_why_heading, extra_sections = _extract_raw_memory_sections(
        doc.body or ""
    )
    eff_guidance = sanitize_memory_markdown_body(guidance) if guidance is not None else cur_guidance_raw
    eff_why = sanitize_memory_markdown_body(why) if why is not None else cur_why_raw
    eff_why_heading = cur_why_heading if why is None else (cur_why_heading if cur_why_raw else "Why")
    body = _render_memory_body_from_sections(
        clean_title,
        eff_guidance,
        eff_why,
        extra_sections,
        preamble=cur_preamble,
        why_heading=eff_why_heading,
    )

    effective_today = today or date.today()
    repo_root = _resolve_repo_root(eidos_dir)
    head_sha = read_git_head_sha(repo_root)
    fm["verified_at"] = effective_today.isoformat()
    if head_sha:
        fm["verified_commit"] = head_sha
    else:
        fm.pop("verified_commit", None)

    overlaps = detect_memory_overlaps(
        eidos_dir,
        clean_title,
        clean_summary,
        exclude_id=mem_id,
        use_semantic=use_semantic,
    )

    idx, repo_root, rel_path = _persist_validated_memory_doc(
        eidos_dir,
        mem_path,
        fm,
        body,
        doc_id=mem_id,
        error_prefix="Updated memory failed schema validation",
    )
    conn = idx._get_connection()
    catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
    fresh, reason = (
        ("draft", "")
        if clean_status == "draft"
        else evaluate_memory_freshness(
            repo_root, fm, catalog_ids, today=effective_today, head_sha=head_sha, eidos_dir=eidos_dir
        )
    )

    return {
        "id": mem_id,
        "title": clean_title,
        "category": clean_cat,
        "status": clean_status,
        "summary": clean_summary,
        "targets": targets,
        "inferred_entities": inferred_entities,
        "verified_at": fm["verified_at"],
        "verified_commit": fm.get("verified_commit"),
        "expires_at": fm.get("expires_at"),
        "freshness": fresh,
        "freshness_reason": reason,
        "path": str(mem_path),
        "relative_path": rel_path,
        "warnings": overlaps,
    }


def list_memories(
    eidos_dir: Path,
    *,
    category: str | None = None,
    status: str | None = None,
    entity: str | None = None,
    include_archived: bool = False,
    include_freshness: bool = True,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """List team operational memories with optional category/status/entity filters and computed freshness."""
    cat_filter = category.strip().lower() if category else None
    if cat_filter and cat_filter not in VALID_MEMORY_CATEGORIES:
        raise ValueError(
            f"Invalid category filter '{category}'. Expected one of: {', '.join(VALID_MEMORY_CATEGORIES)}."
        )
    status_filter = status.strip().lower() if status else None
    if status_filter and status_filter not in VALID_MEMORY_STATUSES:
        raise ValueError(f"Invalid status filter '{status}'. Expected one of: {', '.join(VALID_MEMORY_STATUSES)}.")
    entity_filter = entity.strip().upper() if entity else None

    repo_root = _resolve_repo_root(eidos_dir)
    eff_include_archived = include_archived or status_filter in ("archived", "promoted")
    files = _iter_memory_files(eidos_dir, include_archived=eff_include_archived)
    if not files:
        return []

    parsed: list[tuple[Path, bool, dict[str, Any], str]] = []
    for p, is_arch in files:
        try:
            doc = parse_spec_file(p)
        except OSError:
            continue
        fm = doc.frontmatter or {}
        if doc.doc_type != "agent/memory":
            continue
        mem_status = str(fm.get("status") or "active").strip().lower()
        if not eff_include_archived and mem_status in ("archived", "promoted"):
            continue
        mem_cat = str(fm.get("category") or "feedback").strip().lower()
        if cat_filter and mem_cat != cat_filter:
            continue
        if status_filter and mem_status != status_filter:
            continue
        raw_entities, _ = _safe_target_lists(fm)
        t_entities = [e.upper() for e in raw_entities]
        if entity_filter and entity_filter not in t_entities:
            continue
        mem_id = str(doc.doc_id or p.stem)
        parsed.append((p, is_arch, fm, mem_id))

    freshness_map: dict[str, tuple[str, str]] = {}
    if include_freshness and parsed:
        active_batch = [
            (mid, fm)
            for _p, is_arch, fm, mid in parsed
            if not is_arch and str(fm.get("status") or "").strip().lower() == "active"
        ]
        if active_batch:
            idx = _sync_index_silently(eidos_dir)
            conn = idx._get_connection()
            catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
            freshness_map = resolve_memory_freshness_batch(
                repo_root,
                active_batch,
                catalog_ids,
                conn=conn,
                eidos_dir=eidos_dir,
                db_path=getattr(idx, "db_path", None),
                today=today,
            )

    out: list[dict[str, Any]] = []
    for p, is_arch, fm, mem_id in parsed:
        try:
            rel_path = p.resolve().relative_to(repo_root.resolve()).as_posix()
        except ValueError:
            rel_path = p.as_posix()
        mem_status = str(fm.get("status") or "active").strip().lower()
        default_fresh = "archived" if is_arch else (mem_status if mem_status != "active" else "fresh")
        fresh, reason = freshness_map.get(mem_id, (default_fresh, ""))
        t_entities, t_paths = _safe_target_lists(fm)
        out.append(
            {
                "id": mem_id,
                "title": str(fm.get("title") or mem_id),
                "category": str(fm.get("category") or "feedback"),
                "status": mem_status,
                "summary": str(fm.get("summary") or ""),
                "targets": {
                    "entities": t_entities,
                    "paths": t_paths,
                },
                "verified_at": str(fm.get("verified_at") or ""),
                "verified_commit": fm.get("verified_commit"),
                "expires_at": fm.get("expires_at"),
                "promoted_to": fm.get("promoted_to"),
                "freshness": fresh,
                "freshness_reason": reason,
                "is_archived": is_arch,
                "path": str(p),
                "relative_path": rel_path,
            }
        )
    return out


def search_memories(
    eidos_dir: Path,
    query: str,
    *,
    limit: int = 10,
    use_semantic: bool = True,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """Search active team memories via FTS5 BM25 (with optional Harrier Hybrid RRF fusion)."""
    q = (query or "").strip()
    if not q or not eidos_dir.is_dir():
        return []
    repo_root = _resolve_repo_root(eidos_dir)
    idx = _sync_index_silently(eidos_dir)
    conn = idx._get_connection()

    hits = execute_fts_query(
        conn,
        text=q,
        limit=max(1, limit),
        include_types=("agent/memory",),
        use_semantic=use_semantic,
        eidos_dir=eidos_dir,
    )
    if not hits:
        return []

    batch_inputs: list[tuple[str, dict[str, Any]]] = []
    for h in hits:
        raw_data = h.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        batch_inputs.append((str(h["id"]), data))
    catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
    freshness_map = resolve_memory_freshness_batch(
        repo_root,
        batch_inputs,
        catalog_ids,
        conn=conn,
        eidos_dir=eidos_dir,
        db_path=getattr(idx, "db_path", None),
        today=today,
    )

    results: list[dict[str, Any]] = []
    for h in hits:
        mid = str(h["id"])
        raw_data = h.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        fresh, reason = freshness_map.get(mid, ("fresh", ""))
        results.append(
            {
                "id": mid,
                "title": str(h.get("title") or mid),
                "category": str(data.get("category") or "feedback"),
                "status": str(data.get("status") or "active"),
                "summary": str(data.get("summary") or ""),
                "freshness": fresh,
                "freshness_reason": reason,
                "file_path": str(h.get("file_path") or ""),
                "provenance": str(h.get("provenance") or "fts_bm25"),
                "confidence": str(h.get("confidence") or "observed"),
                "rank": round(float(h.get("rank") or 0.0), 4),
            }
        )
    return results


def show_memory(eidos_dir: Path, target: str, *, today: date | None = None) -> dict[str, Any]:
    """Load full frontmatter, computed freshness, and Markdown body of a team memory."""
    mem_path = find_memory_by_id_or_path(eidos_dir, target, include_archived=True)
    doc = parse_spec_file(mem_path)
    fm = doc.frontmatter or {}
    if doc.doc_type != "agent/memory":
        raise ValueError(f"'{target}' is type '{doc.doc_type}', not 'agent/memory'.")

    repo_root = _resolve_repo_root(eidos_dir)
    _, arch_dir = _memory_dirs(eidos_dir)
    is_archived = mem_path.resolve().is_relative_to(arch_dir.resolve())
    mem_id = str(doc.doc_id or mem_path.stem)
    mem_status = str(fm.get("status") or "active").strip().lower()

    fresh = "archived" if is_archived else (mem_status if mem_status != "active" else "fresh")
    reason = ""
    if not is_archived and mem_status == "active":
        idx = _sync_index_silently(eidos_dir)
        conn = idx._get_connection()
        catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
        fresh, reason = resolve_memory_freshness_batch(
            repo_root,
            [(mem_id, fm)],
            catalog_ids,
            conn=conn,
            eidos_dir=eidos_dir,
            db_path=getattr(idx, "db_path", None),
            today=today,
        ).get(mem_id, ("fresh", ""))

    sections = extract_memory_sections(doc.body or "")
    try:
        rel_path = mem_path.resolve().relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        rel_path = mem_path.as_posix()

    t_entities, t_paths = _safe_target_lists(fm)
    return {
        "id": mem_id,
        "title": str(fm.get("title") or mem_id),
        "category": str(fm.get("category") or "feedback"),
        "status": mem_status,
        "summary": str(fm.get("summary") or ""),
        "targets": {"entities": t_entities, "paths": t_paths},
        "verified_at": str(fm.get("verified_at") or ""),
        "verified_commit": fm.get("verified_commit"),
        "expires_at": fm.get("expires_at"),
        "promoted_to": fm.get("promoted_to"),
        "freshness": fresh,
        "freshness_reason": reason,
        "is_archived": is_archived,
        "path": str(mem_path),
        "relative_path": rel_path,
        "guidance": sections.get("guidance", ""),
        "why": sections.get("why", ""),
        "body": doc.body or "",
    }


def _unique_archive_dest(arch_dir: Path, mem_path: Path) -> Path:
    """Resolve an archive destination path inside ``arch_dir`` without overwriting a distinct file or following symlinks."""
    return resolve_safe_archive_dest(
        arch_dir,
        mem_path.name,
        create_dir=True,
        src_path=mem_path,
        strict_primary_symlink=False,
        filename_label="memory",
    )


def verify_memory(
    eidos_dir: Path,
    target: str,
    *,
    expires_at: str | None = None,
    clear_expires: bool = False,
    today: date | None = None,
) -> dict[str, Any]:
    """Refresh ``verified_at`` and ``verified_commit`` on a memory after re-confirming it against live code."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    if clear_expires and expires_at is not None:
        raise ValueError("Cannot combine --clear-expires with --expires.")

    mem_path = find_memory_by_id_or_path(eidos_dir, target, include_archived=True)
    doc = parse_spec_file(mem_path)
    fm = dict(doc.frontmatter or {})
    if doc.doc_type != "agent/memory":
        raise ValueError(f"'{target}' is type '{doc.doc_type}', not 'agent/memory'.")

    _, arch_dir = _memory_dirs(eidos_dir)
    mem_status = str(fm.get("status") or "active").strip().lower()
    if mem_path.resolve().is_relative_to(arch_dir.resolve()) or mem_status in ("archived", "promoted"):
        raise ValueError(f"Cannot verify archived or promoted memory '{doc.doc_id or target}' (status: {mem_status}).")

    effective_today = today or date.today()
    repo_root = _resolve_repo_root(eidos_dir)
    head_sha = read_git_head_sha(repo_root)

    fm["verified_at"] = effective_today.isoformat()
    if head_sha:
        fm["verified_commit"] = head_sha
    else:
        fm.pop("verified_commit", None)

    if clear_expires:
        fm.pop("expires_at", None)
    elif expires_at is not None:
        fm["expires_at"] = _validate_iso_date(expires_at, "--expires")

    doc_id = str(fm.get("id") or doc.doc_id)
    idx, repo_root, rel_path = _persist_validated_memory_doc(
        eidos_dir,
        mem_path,
        fm,
        doc.body,
        doc_id=doc_id,
        error_prefix="Updated memory failed schema validation",
    )
    conn = idx._get_connection()
    catalog_ids = {str(r[0]) for r in conn.execute("SELECT id FROM entities;").fetchall()}
    fresh, reason = (
        ("draft", "")
        if mem_status == "draft"
        else evaluate_memory_freshness(
            repo_root, fm, catalog_ids, today=effective_today, head_sha=head_sha, eidos_dir=eidos_dir
        )
    )

    return {
        "id": doc_id,
        "verified_at": fm["verified_at"],
        "verified_commit": fm.get("verified_commit"),
        "expires_at": fm.get("expires_at"),
        "freshness": fresh,
        "freshness_reason": reason,
        "path": str(mem_path),
        "relative_path": rel_path,
    }


def archive_memory(
    eidos_dir: Path,
    target: str,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """Transition a team memory to ``status: archived`` and move it into ``eidos/memory/archive/``."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    mem_path = find_memory_by_id_or_path(eidos_dir, target, include_archived=True)
    doc = parse_spec_file(mem_path)
    fm = dict(doc.frontmatter or {})
    if doc.doc_type != "agent/memory":
        raise ValueError(f"'{target}' is type '{doc.doc_type}', not 'agent/memory'.")

    if str(fm.get("status") or "").strip().lower() == "promoted":
        raise ValueError(
            f"Memory '{doc.doc_id or target}' is already promoted to '{fm.get('promoted_to')}'. "
            "Keep its promoted status rather than overwriting it with archived."
        )

    fm["status"] = "archived"
    body = doc.body or ""
    if reason and reason.strip():
        clean_reason = sanitize_memory_markdown_body(reason.strip())
        if clean_reason:
            if re.search(r"^##[ \t]+Archive Note\s*$", body, re.MULTILINE):
                body = body.rstrip() + f"\n\n{clean_reason}\n"
            else:
                body = body.rstrip() + f"\n\n## Archive Note\n\n{clean_reason}\n"

    _, arch_dir = _memory_dirs(eidos_dir)
    dest_path = _unique_archive_dest(arch_dir, mem_path)
    doc_id = str(fm.get("id") or doc.doc_id)
    was_moved = mem_path.resolve() != dest_path
    _idx, _repo_root, rel_path = _persist_validated_memory_doc(
        eidos_dir,
        dest_path,
        fm,
        body,
        doc_id=doc_id,
        error_prefix="Archived memory failed schema validation",
        unlink_source=mem_path,
    )

    return {
        "id": doc_id,
        "status": "archived",
        "path": str(dest_path),
        "relative_path": rel_path,
        "moved": was_moved,
    }


def promote_memory(
    eidos_dir: Path,
    target: str,
    *,
    to_kind: str,
    spec_id: str,
    archive: bool = True,
) -> dict[str, Any]:
    """Mark a team memory ``status: promoted`` linked to a verified ``DEC-*``, ``INV-*``, or ``POL-*`` spec."""
    _check_memory_write_dirs_not_symlink(eidos_dir)
    resolved_target = resolve_promotion_target(eidos_dir, spec_id, kind=to_kind)
    mem_path = find_memory_by_id_or_path(eidos_dir, target, include_archived=True)
    doc = parse_spec_file(mem_path)
    fm = dict(doc.frontmatter or {})
    if doc.doc_type != "agent/memory":
        raise ValueError(f"'{target}' is type '{doc.doc_type}', not 'agent/memory'.")

    fm["status"] = "promoted"
    fm["promoted_to"] = resolved_target["id"]

    _, arch_dir = _memory_dirs(eidos_dir)
    dest_path = _unique_archive_dest(arch_dir, mem_path) if archive else mem_path.resolve()
    doc_id = str(fm.get("id") or doc.doc_id)
    _idx, _repo_root, rel_path = _persist_validated_memory_doc(
        eidos_dir,
        dest_path,
        fm,
        doc.body,
        doc_id=doc_id,
        error_prefix="Promoted memory failed schema validation",
        unlink_source=mem_path,
    )

    return {
        "id": doc_id,
        "status": "promoted",
        "promoted_to": resolved_target["id"],
        "target": resolved_target,
        "archived": dest_path.is_relative_to(arch_dir.resolve()),
        "path": str(dest_path),
        "relative_path": rel_path,
    }


def _has_memory_targets(entry: dict[str, Any]) -> bool:
    """Return True when a memory entry declares at least one non-empty entity or path anchor."""
    raw_targets = entry.get("targets")
    if not isinstance(raw_targets, dict):
        return False
    entities = raw_targets.get("entities")
    paths = raw_targets.get("paths")
    has_entities = isinstance(entities, list) and any(isinstance(x, str) and x.strip() for x in entities)
    has_paths = isinstance(paths, list) and any(isinstance(x, str) and x.strip() for x in paths)
    return has_entities or has_paths


def audit_memories(
    eidos_dir: Path,
    *,
    check_overlaps: bool = True,
    use_semantic: bool = False,
    today: date | None = None,
    entries: list[dict[str, Any]] | None = None,
    conn: Any = None,
) -> dict[str, Any]:
    """Run a deterministic, strictly non-blocking freshness, targeting, duplicate, and spec-overlap audit over ``eidos/memory/``."""
    resolved_entries = (
        list(entries)
        if entries is not None
        else list_memories(eidos_dir, include_archived=True, include_freshness=True, today=today)
    )
    active_entries = [e for e in resolved_entries if not e["is_archived"] and e["status"] == "active"]

    stale_list = [
        {"id": e["id"], "title": e["title"], "reason": e["freshness_reason"], "relative_path": e["relative_path"]}
        for e in active_entries
        if e["freshness"] == "stale"
    ]
    expired_list = [
        {"id": e["id"], "title": e["title"], "reason": e["freshness_reason"], "relative_path": e["relative_path"]}
        for e in active_entries
        if e["freshness"] == "expired"
    ]
    unverifiable_list = [
        {"id": e["id"], "title": e["title"], "reason": e["freshness_reason"], "relative_path": e["relative_path"]}
        for e in active_entries
        if e["freshness"] == "unverifiable"
    ]
    untargeted_list = [
        {
            "id": e["id"],
            "title": e["title"],
            "reason": (
                "no targets.entities or targets.paths "
                "(global-only; skipped by 'eidos drift' and subject to global context cap)"
            ),
            "relative_path": e["relative_path"],
        }
        for e in active_entries
        if not _has_memory_targets(e)
    ]

    dup_pairs: list[dict[str, Any]] = []
    spec_overlaps: list[dict[str, Any]] = []
    if check_overlaps and active_entries:
        active_conn = conn
        if active_conn is None:
            idx = _sync_index_silently(eidos_dir)
            active_conn = idx._get_connection()
        dup_pairs, spec_overlaps = _audit_overlaps_for_active_memories(
            active_conn,
            active_entries,
            use_semantic=use_semantic,
        )

    promoted_count = sum(1 for e in resolved_entries if e["status"] == "promoted")
    draft_count = sum(1 for e in resolved_entries if e["status"] == "draft")
    archived_count = sum(
        1
        for e in resolved_entries
        if e["status"] == "archived" or (e["is_archived"] and e["status"] not in ("promoted", "draft"))
    )

    return {
        "total": len(resolved_entries),
        "active": len(active_entries),
        "draft": draft_count,
        "promoted": promoted_count,
        "archived": archived_count,
        "fresh": sum(1 for e in active_entries if e["freshness"] == "fresh"),
        "stale": len(stale_list),
        "expired": len(expired_list),
        "unverifiable": len(unverifiable_list),
        "untargeted": len(untargeted_list),
        "stale_memories": stale_list,
        "expired_memories": expired_list,
        "unverifiable_memories": unverifiable_list,
        "untargeted_memories": untargeted_list,
        "duplicate_pairs": dup_pairs,
        "spec_overlaps": spec_overlaps,
    }
