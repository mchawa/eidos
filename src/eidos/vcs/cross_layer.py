"""Advisory 1-hop cross-layer specification ripple detection for ``eidos drift`` (CMP-DRIFT-DETECTOR).

When a ``CMP-*``, ``CNT-*``, or ``CTR-*`` living specification changes ``status``,
bumps ``version``, alters contract bindings, or adds/modifies/removes a ``DEC-*``
decision, resolves untouched 1-hop architectural neighbors in the synced SQLite graph
(explicit ``DEC-*``/entity references, linked ``CTR-*`` contracts, shared-contract
siblings, owning ``CNT-*`` container, and bound ``CAP-*`` capabilities) as strictly
non-blocking ``cross_layer_review`` nudges.
"""

from __future__ import annotations

import contextlib
import posixpath
import re
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

import orjson

from eidos.core.index.graph.storage import build_spec_path_resolver
from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.project import is_generated_or_vendored, normalize_rel_path

_TRIGGER_TYPES: frozenset[str] = frozenset({"tech/component", "tech/container", "tech/contract"})
_EXCLUDED_TARGET_TYPES: frozenset[str] = frozenset(
    {"delta/mutation", "agent/memory", "invariant", "product/exploration"}
)
_INACTIVE_STATUSES: frozenset[str] = frozenset({"deprecated", "retired", "archived"})
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

CROSS_LAYER_REL_PRIORITY: dict[str, int] = {
    "direct_reference": 0,
    "contract_neighbor": 1,
    "shared_contract_sibling": 2,
    "owning_container": 3,
    "bound_capability": 4,
}


@dataclass(frozen=True)
class _SpecTrigger:
    entity_id: str
    entity_type: str
    spec_path: str
    old_spec_path: str
    changes: tuple[str, ...]
    changed_dec_ids: tuple[str, ...]
    status_or_version_changed: bool
    fallback_owner_ref: str = ""
    fallback_contract_refs: tuple[str, ...] = ()


def _norm_str(val: Any) -> str:
    if val is None:
        return ""
    return str(val).strip()


def _extract_decisions_map(fm: dict[str, Any]) -> dict[str, tuple[str, str, str, tuple[tuple[str, str], ...]]]:
    """Return a deterministic normalized map of DEC-* ID -> content signature for diffing."""
    raw_decs = fm.get("decisions")
    if not isinstance(raw_decs, list):
        return {}
    out: dict[str, tuple[str, str, str, tuple[tuple[str, str], ...]]] = {}
    for item in raw_decs:
        if not isinstance(item, dict):
            continue
        dec_id = _norm_str(item.get("id"))
        if not dec_id:
            continue
        raw_alts = item.get("rejected_alternatives")
        alts: list[tuple[str, str]] = []
        if isinstance(raw_alts, list):
            for alt in raw_alts:
                if isinstance(alt, dict):
                    alts.append((_norm_str(alt.get("option")), _norm_str(alt.get("reason_rejected"))))
                elif isinstance(alt, str) and alt.strip():
                    alts.append((alt.strip(), ""))
        out[dec_id] = (
            _norm_str(item.get("title")),
            _norm_str(item.get("decision")),
            _norm_str(item.get("rationale")),
            tuple(alts),
        )
    return out


def _extract_container_contracts(fm: dict[str, Any]) -> tuple[frozenset[str], frozenset[str]]:
    """Return normalized (provides, consumes) sets for a tech/container spec."""
    raw_c = fm.get("contracts")
    if not isinstance(raw_c, dict):
        return frozenset(), frozenset()
    prov = raw_c.get("provides")
    cons = raw_c.get("consumes")
    prov_set = frozenset(_norm_str(x) for x in prov if _norm_str(x)) if isinstance(prov, list) else frozenset()
    cons_set = frozenset(_norm_str(x) for x in cons if _norm_str(x)) if isinstance(cons, list) else frozenset()
    return prov_set, cons_set


def _parse_frontmatter_dict(text: str | None) -> dict[str, Any] | None:
    """Return parsed frontmatter dict when ``text`` contains valid non-empty YAML frontmatter."""
    if text is None:
        return None
    fm, _, _ = extract_frontmatter(text)
    if not isinstance(fm, dict) or not fm:
        return None
    return fm


def _extract_identity(fm: dict[str, Any] | None) -> tuple[str, str] | None:
    """Return ``(doc_type, entity_id)`` when ``fm`` identifies a triggerable living spec."""
    if not fm:
        return None
    doc_type = _norm_str(fm.get("type")).lower()
    entity_id = _norm_str(fm.get("id"))
    if doc_type not in _TRIGGER_TYPES or not entity_id:
        return None
    return (doc_type, entity_id)


def _pair_spec_versions(
    spec_files: list[str],
    fetch_versions: Callable[[str], tuple[str | None, str | None]],
) -> list[tuple[str, str, str | None, str | None]]:
    """Collect ``(new_spec_path, old_spec_path, old_text, new_text)`` pairs by canonical entity identity.

    Handles normal edits, pure/edited file renames, path-reuse swaps (where a moved entity's old path
    is reused by another spec in the same diff), and in-place ``id``/``type`` changes without falsely
    treating malformed YAML as a deletion.
    """
    paired: list[tuple[str, str, str | None, str | None]] = []
    unmatched_old: dict[tuple[str, str], tuple[str, str]] = {}
    unmatched_new: dict[tuple[str, str], tuple[str, str]] = {}

    for sf in sorted(dict.fromkeys(spec_files)):
        old_t, new_t = fetch_versions(sf)
        old_fm = _parse_frontmatter_dict(old_t)
        new_fm = _parse_frontmatter_dict(new_t)
        old_ident = _extract_identity(old_fm)
        new_ident = _extract_identity(new_fm)

        if old_ident is not None and new_t is not None and new_fm is None:
            # Modified spec with malformed/empty new YAML: skip rather than emitting a false removal
            continue

        if old_ident is not None and old_ident == new_ident:
            paired.append((sf, sf, old_t, new_t))
            continue

        if old_ident is not None and old_t is not None and old_ident not in unmatched_old:
            unmatched_old[old_ident] = (sf, old_t)
        if new_ident is not None and new_t is not None and new_ident not in unmatched_new:
            unmatched_new[new_ident] = (sf, new_t)

    for ident in sorted(unmatched_old):
        old_sf, old_t = unmatched_old[ident]
        if ident in unmatched_new:
            new_sf, new_t = unmatched_new[ident]
            paired.append((new_sf, old_sf, old_t, new_t))
        else:
            paired.append((old_sf, old_sf, old_t, None))
    return paired


def _detect_spec_trigger(
    spec_path: str,
    old_text: str | None,
    new_text: str | None,
    *,
    old_spec_path: str | None = None,
) -> _SpecTrigger | None:
    """Detect semantic frontmatter triggers on a modified, renamed, or removed CMP-*, CNT-*, or CTR-* spec."""
    old_fm = _parse_frontmatter_dict(old_text)
    old_ident = _extract_identity(old_fm)
    if old_fm is None or old_ident is None:
        return None

    is_deleted = new_text is None
    new_fm: dict[str, Any] | None = None
    if not is_deleted:
        new_fm = _parse_frontmatter_dict(new_text)
        if new_fm is None:
            return None
        new_ident = _extract_identity(new_fm)
        if new_ident != old_ident:
            # In-place id/type change on a single path: treat the previous entity as removed
            is_deleted = True
            new_fm = None

    doc_type, entity_id = old_ident
    old_decs = _extract_decisions_map(old_fm)
    old_status = _norm_str(old_fm.get("status") or "active").lower()

    changes: list[str] = []
    changed_decs: list[str] = []
    status_or_version_changed = False
    fallback_owner_ref = ""
    fallback_contract_refs: tuple[str, ...] = ()

    if is_deleted:
        changes.append(f"status:{old_status}->removed")
        status_or_version_changed = True
        for dec_id in sorted(old_decs):
            changes.append(f"decision_removed:{dec_id}")
            changed_decs.append(dec_id)
        if doc_type in ("tech/component", "tech/contract"):
            fallback_owner_ref = _norm_str(old_fm.get("container"))
        elif doc_type == "tech/container":
            old_prov, old_cons = _extract_container_contracts(old_fm)
            fallback_contract_refs = tuple(sorted(old_prov | old_cons))
    elif new_fm is not None:
        new_status = _norm_str(new_fm.get("status") or "active").lower()
        if new_status != old_status:
            changes.append(f"status:{old_status}->{new_status}")
            status_or_version_changed = True

        old_ver = _norm_str(old_fm.get("version"))
        new_ver = _norm_str(new_fm.get("version"))
        if new_ver != old_ver:
            changes.append(f"version:{old_ver or 'none'}->{new_ver or 'none'}")
            status_or_version_changed = True

        new_decs = _extract_decisions_map(new_fm)
        for dec_id in sorted(set(old_decs) | set(new_decs)):
            if dec_id not in old_decs:
                changes.append(f"decision_added:{dec_id}")
                changed_decs.append(dec_id)
            elif dec_id not in new_decs:
                changes.append(f"decision_removed:{dec_id}")
                changed_decs.append(dec_id)
            elif old_decs[dec_id] != new_decs[dec_id]:
                changes.append(f"decision_modified:{dec_id}")
                changed_decs.append(dec_id)

        if doc_type in ("tech/component", "tech/contract"):
            old_owner = _norm_str(old_fm.get("container"))
            new_owner = _norm_str(new_fm.get("container"))
            if old_owner != new_owner:
                changes.append(f"container:{old_owner or 'none'}->{new_owner or 'none'}")
                fallback_owner_ref = old_owner
        elif doc_type == "tech/container":
            old_prov, old_cons = _extract_container_contracts(old_fm)
            new_prov, new_cons = _extract_container_contracts(new_fm)
            if (old_prov, old_cons) != (new_prov, new_cons):
                changes.append("contracts_changed")
                removed_ctrs = (old_prov | old_cons) - (new_prov | new_cons)
                if removed_ctrs:
                    fallback_contract_refs = tuple(sorted(removed_ctrs))

    if not changes:
        return None

    norm_spec_path = normalize_rel_path(spec_path)
    norm_old_path = normalize_rel_path(old_spec_path) if old_spec_path else norm_spec_path
    return _SpecTrigger(
        entity_id=entity_id,
        entity_type=doc_type,
        spec_path=norm_spec_path,
        old_spec_path=norm_old_path,
        changes=tuple(changes),
        changed_dec_ids=tuple(changed_decs),
        status_or_version_changed=status_or_version_changed,
        fallback_owner_ref=fallback_owner_ref,
        fallback_contract_refs=fallback_contract_refs,
    )


def _whole_token_present(token: str, *haystacks: str) -> bool:
    pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])")
    return any(bool(h and pat.search(h)) for h in haystacks)


def _find_specs_referencing_token(
    conn: sqlite3.Connection,
    token: str,
    eligible_entities: dict[str, tuple[str, str, str]],
    *,
    include_frontmatter: bool = True,
) -> list[str]:
    """Return sorted eligible entity IDs whose indexed prose (and optionally frontmatter) mentions ``token`` as a whole token."""
    if not token or not _SAFE_ID_RE.fullmatch(token):
        return []
    hits: set[str] = set()
    try:
        rows = conn.execute(
            "SELECT entity_id, title, jtbd_or_rule, body_text FROM specs_fts WHERE specs_fts MATCH ?;",
            (f'"{token}"',),
        ).fetchall()
        for row in rows:
            eid = str(row["entity_id"] or "")
            if eid not in eligible_entities:
                continue
            _etype, _epath, data_json = eligible_entities[eid]
            haystacks: tuple[str, ...] = (
                str(row["title"] or ""),
                str(row["jtbd_or_rule"] or ""),
                str(row["body_text"] or ""),
                *((data_json,) if include_frontmatter else ()),
            )
            if _whole_token_present(token, *haystacks):
                hits.add(eid)
    except sqlite3.OperationalError:
        pass
    # Catch frontmatter-only references (e.g. graduated_from, decisions) not tokenized into specs_fts
    if include_frontmatter:
        for eid, (_etype, _epath, data_json) in eligible_entities.items():
            if eid not in hits and token in data_json and _whole_token_present(token, data_json):
                hits.add(eid)
    return sorted(hits)


def find_cross_layer_review(
    *,
    idx: Any,
    spec_files: list[str],
    fetch_versions: Callable[[str], tuple[str | None, str | None]],
    all_changed_files: Iterable[str] = (),
    remap_path: Callable[[str], str] | None = None,
    max_items: int = 25,
) -> list[dict[str, Any]]:
    """Resolve deterministic, non-blocking 1-hop cross-layer review nudges for semantically changed specs.

    Returns a priority-sorted advisory list of dicts:
    ``{target_id, target_type, target_path, relationship, reason, triggers}``.
    """
    if idx is None or not spec_files:
        return []

    triggers: list[_SpecTrigger] = []
    for new_sf, old_sf, old_text, new_text in _pair_spec_versions(spec_files, fetch_versions):
        trig = _detect_spec_trigger(new_sf, old_text, new_text, old_spec_path=old_sf)
        if trig is not None:
            triggers.append(trig)

    if not triggers:
        return []
    triggers.sort(key=lambda t: (t.entity_id, t.spec_path))

    excluded_paths: set[str] = {
        normalize_rel_path(str(p)) for p in (*spec_files, *all_changed_files) if p and str(p).strip()
    }
    trigger_ids: set[str] = {t.entity_id for t in triggers}

    try:
        conn = idx._get_connection()
        entity_rows = conn.execute("SELECT id, type, status, file_path, data_json FROM entities;").fetchall()
        edge_rows = conn.execute(
            "SELECT source_id, target_id, rel_type FROM edges "
            "WHERE rel_type IN ('provides', 'consumes', 'owned_by', 'part_of', 'contains_component', 'implements');"
        ).fetchall()
        resolve_ref = build_spec_path_resolver(conn)
    except (sqlite3.Error, OSError):
        return []

    # Map eligible untouched active/draft living specs: entity_id -> (type, normalized_file_path, data_json)
    eligible_entities: dict[str, tuple[str, str, str]] = {}
    for row in entity_rows:
        eid = str(row["id"] or "").strip()
        etype = str(row["type"] or "").strip().lower()
        estatus = str(row["status"] or "active").strip().lower()
        epath = normalize_rel_path(str(row["file_path"] or ""))
        if not eid or not epath:
            continue
        if etype in _EXCLUDED_TARGET_TYPES or estatus in _INACTIVE_STATUSES:
            continue
        if eid in trigger_ids or epath in excluded_paths:
            continue
        eligible_entities[eid] = (etype, epath, str(row["data_json"] or ""))

    if not eligible_entities:
        return []

    # Build lightweight adjacency lookups from synced edges
    contracts_of: dict[str, set[str]] = {}
    parties_of_contract: dict[str, set[str]] = {}
    owner_cnt_of: dict[str, set[str]] = {}
    caps_implementing: dict[str, set[str]] = {}

    for row in edge_rows:
        s_id = str(row["source_id"] or "").strip()
        t_id = str(row["target_id"] or "").strip()
        rel = str(row["rel_type"] or "").strip()
        if not s_id or not t_id:
            continue
        if rel in ("provides", "consumes") and t_id.startswith("CTR-"):
            contracts_of.setdefault(s_id, set()).add(t_id)
            parties_of_contract.setdefault(t_id, set()).add(s_id)
        elif rel == "owned_by" and s_id.startswith("CTR-"):
            contracts_of.setdefault(t_id, set()).add(s_id)
            parties_of_contract.setdefault(s_id, set()).add(t_id)
            owner_cnt_of.setdefault(s_id, set()).add(t_id)
        elif rel == "part_of" and t_id.startswith("CNT-"):
            owner_cnt_of.setdefault(s_id, set()).add(t_id)
        elif rel == "contains_component" and s_id.startswith("CNT-"):
            owner_cnt_of.setdefault(t_id, set()).add(s_id)
        elif rel == "implements" and s_id.startswith("CAP-"):
            caps_implementing.setdefault(t_id, set()).add(s_id)

    # Seed fallback edges for deleted specs, reparented owners, and removed contract bindings
    deleted_trigger_ids: set[str] = set()
    deleted_path_to_id: dict[str, str] = {}
    deleted_match_tokens_low: set[str] = set()
    for trig in triggers:
        if any(c.endswith("->removed") for c in trig.changes):
            deleted_trigger_ids.add(trig.entity_id)
            deleted_match_tokens_low.add(trig.entity_id.lower())
            for raw_dp in (trig.old_spec_path, trig.spec_path):
                clean_dp = normalize_rel_path(raw_dp).lower()
                if not clean_dp:
                    continue
                deleted_path_to_id[clean_dp] = trig.entity_id
                deleted_match_tokens_low.add(clean_dp)
                base_dp = posixpath.basename(clean_dp)
                if base_dp:
                    deleted_match_tokens_low.add(base_dp)
                if clean_dp.startswith("eidos/"):
                    deleted_path_to_id[clean_dp[6:]] = trig.entity_id
                else:
                    deleted_path_to_id[f"eidos/{clean_dp}"] = trig.entity_id
        if trig.fallback_owner_ref:
            owner_id = str(resolve_ref(trig.fallback_owner_ref, source_file_path=trig.old_spec_path) or "").strip()
            if owner_id.startswith("CNT-"):
                owner_cnt_of.setdefault(trig.entity_id, set()).add(owner_id)
                if trig.entity_type == "tech/contract":
                    contracts_of.setdefault(owner_id, set()).add(trig.entity_id)
                    parties_of_contract.setdefault(trig.entity_id, set()).add(owner_id)
        for raw_ctr in trig.fallback_contract_refs:
            ctr_id = str(resolve_ref(raw_ctr, source_file_path=trig.old_spec_path) or "").strip()
            if ctr_id.startswith("CTR-"):
                contracts_of.setdefault(trig.entity_id, set()).add(ctr_id)
                parties_of_contract.setdefault(ctr_id, set()).add(trig.entity_id)

    def _resolve_deleted_ref(raw_val: Any, *, source_file_path: str) -> str:
        val = str(raw_val or "").strip()
        if not val:
            return ""
        if val in deleted_trigger_ids:
            return val
        raw_slash = val.replace("\\", "/")
        is_explicit_rel = raw_slash.startswith(("./", "../")) or ".." in raw_slash.split("/")
        norm = normalize_rel_path(val).lower()
        if source_file_path and ("/" in norm or norm.endswith(".md")):
            base_dir = posixpath.dirname(normalize_rel_path(source_file_path).lower())
            joined = posixpath.normpath(posixpath.join(base_dir, norm)) if base_dir else posixpath.normpath(norm)
            if joined in deleted_path_to_id:
                return deleted_path_to_id[joined]
            if is_explicit_rel:
                return ""
        if norm in deleted_path_to_id:
            return deleted_path_to_id[norm]
        if norm and ("/" in norm or norm.endswith(".md")):
            matched_ids = {
                cid for cpath, cid in deleted_path_to_id.items() if cpath == norm or cpath.endswith(f"/{norm}")
            }
            if len(matched_ids) == 1:
                return next(iter(matched_ids))
        return str(resolve_ref(raw_val, source_file_path=source_file_path) or "").strip()

    # Restore incoming container-contract and capability-implements edges pruned when a target spec was deleted
    if deleted_trigger_ids:
        for eid, (etype, epath, data_json) in eligible_entities.items():
            if not data_json:
                continue
            data_low = data_json.lower()
            if not any(tok in data_low for tok in deleted_match_tokens_low):
                continue
            try:
                parsed_meta = orjson.loads(data_json)
            except (ValueError, TypeError):
                continue
            if not isinstance(parsed_meta, dict):
                continue
            if etype == "tech/container":
                prov_set, cons_set = _extract_container_contracts(parsed_meta)
                for raw_ctr in prov_set | cons_set:
                    ctr_id = _resolve_deleted_ref(raw_ctr, source_file_path=epath)
                    if ctr_id in deleted_trigger_ids:
                        contracts_of.setdefault(eid, set()).add(ctr_id)
                        parties_of_contract.setdefault(ctr_id, set()).add(eid)
            elif etype == "tech/contract":
                cnt_id = _resolve_deleted_ref(parsed_meta.get("container"), source_file_path=epath)
                if cnt_id in deleted_trigger_ids:
                    contracts_of.setdefault(cnt_id, set()).add(eid)
                    parties_of_contract.setdefault(eid, set()).add(cnt_id)
            elif etype == "product/capability":
                tech = parsed_meta.get("technical")
                if isinstance(tech, dict):
                    for key in ("containers", "components", "contracts"):
                        raw_refs = tech.get(key)
                        if not isinstance(raw_refs, list):
                            continue
                        for raw_ref in raw_refs:
                            tid = _resolve_deleted_ref(raw_ref, source_file_path=epath)
                            if tid in deleted_trigger_ids:
                                caps_implementing.setdefault(tid, set()).add(eid)

    # Accumulate deduplicated candidate reviews keyed by target_id
    # value: (best_rank, relationship, reason, triggers_by_src_id)
    candidates: dict[str, tuple[int, str, str, dict[str, dict[str, Any]]]] = {}

    def _add_candidate(target_id: str, relationship: str, reason: str, trig: _SpecTrigger) -> None:
        if target_id not in eligible_entities or target_id == trig.entity_id:
            return
        rank = CROSS_LAYER_REL_PRIORITY.get(relationship, 99)
        src_path_out = remap_path(trig.spec_path) if remap_path is not None else trig.spec_path
        trig_entry = {
            "entity_id": trig.entity_id,
            "spec_path": src_path_out,
            "changes": list(trig.changes),
        }
        existing = candidates.get(target_id)
        if existing is None:
            candidates[target_id] = (rank, relationship, reason, {trig.entity_id: trig_entry})
            return
        cur_rank, _cur_rel, _cur_reason, trig_map = existing
        trig_map.setdefault(trig.entity_id, trig_entry)
        if rank < cur_rank:
            candidates[target_id] = (rank, relationship, reason, trig_map)

    for trig in triggers:
        src_id = trig.entity_id

        # 1. Direct DEC-* and entity references
        for dec_id in trig.changed_dec_ids:
            for ref_eid in _find_specs_referencing_token(conn, dec_id, eligible_entities, include_frontmatter=True):
                _add_candidate(ref_eid, "direct_reference", f"references changed decision {dec_id}", trig)
        if trig.status_or_version_changed:
            kind_label = trig.entity_type.split("/")[-1]
            for ref_eid in _find_specs_referencing_token(conn, src_id, eligible_entities, include_frontmatter=False):
                _add_candidate(ref_eid, "direct_reference", f"references changed {kind_label} {src_id}", trig)

        # 2. Direct contract neighbors & shared-contract siblings
        if trig.entity_type == "tech/contract":
            for party_id in sorted(parties_of_contract.get(src_id, ())):
                _add_candidate(party_id, "contract_neighbor", f"provides or consumes {src_id}", trig)
        else:
            direct_ctrs = sorted(contracts_of.get(src_id, ()))
            for ctr_id in direct_ctrs:
                _add_candidate(ctr_id, "contract_neighbor", f"contract linked to {src_id}", trig)
                for sibling_id in sorted(parties_of_contract.get(ctr_id, ())):
                    if sibling_id != src_id:
                        _add_candidate(
                            sibling_id,
                            "shared_contract_sibling",
                            f"shares contract {ctr_id} with {src_id}",
                            trig,
                        )

            # For CMP-* triggers, also surface contracts linked to its owning CNT-* and their contract parties
            if trig.entity_type == "tech/component":
                for owner_cnt in sorted(owner_cnt_of.get(src_id, ())):
                    for ctr_id in sorted(contracts_of.get(owner_cnt, ())):
                        _add_candidate(
                            ctr_id,
                            "contract_neighbor",
                            f"contract on owning container {owner_cnt} of {src_id}",
                            trig,
                        )
                        for sibling_id in sorted(parties_of_contract.get(ctr_id, ())):
                            if sibling_id not in (src_id, owner_cnt):
                                _add_candidate(
                                    sibling_id,
                                    "shared_contract_sibling",
                                    f"shares contract {ctr_id} via {owner_cnt}",
                                    trig,
                                )

        # 3. Owning CNT-* container
        for owner_cnt in sorted(owner_cnt_of.get(src_id, ())):
            _add_candidate(owner_cnt, "owning_container", f"owns {src_id}", trig)

        # 4. Directly bound CAP-* capabilities
        for cap_id in sorted(caps_implementing.get(src_id, ())):
            _add_candidate(cap_id, "bound_capability", f"implemented by {src_id}", trig)

    ranked = sorted(candidates.items(), key=lambda kv: (kv[1][0], kv[0]))
    out: list[dict[str, Any]] = []
    for target_id, (_rank, relationship, reason, trig_map) in ranked[: max(0, max_items)]:
        target_type, target_path, _data_json = eligible_entities[target_id]
        out.append(
            {
                "target_id": target_id,
                "target_type": target_type,
                "target_path": remap_path(target_path) if remap_path is not None else target_path,
                "relationship": relationship,
                "reason": reason,
                "triggers": [trig_map[k] for k in sorted(trig_map)],
            }
        )
    return out


def _boundary_ev_src_file(ev: str) -> str:
    """Extract normalized source file path from ``'<src_file>:<line> -> <target_ref>'`` evidence text."""
    lhs = ev.rsplit(" -> ", 1)[0] if " -> " in ev else ev
    return normalize_rel_path(lhs.rsplit(":", 1)[0] if ":" in lhs else lhs)


def _filter_generated_boundary_records(
    ctx: Any,
    documents: list[Any],
    violations: list[dict[str, Any]],
    shrinks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Exclude ``linguist-generated`` / ``linguist-vendored`` source files from boundary violations and ratchet counts."""
    from eidos.core.spec.boundary_validator import (
        _build_doc_path_to_id_map,
        _build_resolved_doc_path_to_id_map,
        _resolve_boundary_ref,
    )

    path_to_id = _build_doc_path_to_id_map(documents, ctx.eval_root, spec_root=ctx.eval_eidos)
    resolved_map = _build_resolved_doc_path_to_id_map(documents)
    eval_root_res = ctx.eval_root.resolve()
    ratchet_specs: dict[tuple[str, str], tuple[int, str]] = {}
    for doc in documents:
        if (
            doc.doc_type == "tech/architecture"
            and (doc.model.status or "active").strip().lower() not in ("deprecated", "retired")
            and doc.model.import_boundaries is not None
            and doc.model.import_boundaries.ratchet_baseline
        ):
            doc_res = doc.file_path.resolve()
            spec_rel = (
                doc_res.relative_to(eval_root_res).as_posix()
                if doc_res.is_relative_to(eval_root_res)
                else ctx.remap_path(str(doc.file_path))
            )
            for rb in doc.model.import_boundaries.ratchet_baseline:
                r_src = _resolve_boundary_ref(
                    rb.source,
                    declaring_doc_path=doc.file_path,
                    spec_root=ctx.eval_eidos,
                    repo_root=ctx.eval_root,
                    resolved_map=resolved_map,
                    string_map=path_to_id,
                )
                r_dst = _resolve_boundary_ref(
                    rb.target,
                    declaring_doc_path=doc.file_path,
                    spec_root=ctx.eval_eidos,
                    repo_root=ctx.eval_root,
                    resolved_map=resolved_map,
                    string_map=path_to_id,
                )
                if r_src and r_dst:
                    ratchet_specs[(r_src, r_dst)] = (int(rb.max_imports), spec_rel)

    if not violations and not ratchet_specs:
        return violations, shrinks

    cand_files: set[str] = set()
    for v in violations:
        for ev in v.get("evidence") or ():
            sf = _boundary_ev_src_file(str(ev))
            if sf:
                cand_files.add(sf)

    coupling_rows: list[Any] = []
    if ratchet_specs and ctx.idx is not None:
        with contextlib.suppress(sqlite3.Error, OSError):
            coupling_rows = (
                ctx.idx._get_connection()
                .execute(
                    """
                SELECT source_entity_id, target_entity_id, source_cnt_id, target_cnt_id,
                       provenance, src_file, line_start, target_ref
                FROM code_couplings;
                """
                )
                .fetchall()
            )
            for r in coupling_rows:
                sf = normalize_rel_path(str(r["src_file"] or ""))
                if sf:
                    cand_files.add(sf)

    if not cand_files:
        return violations, shrinks

    gen_files = {
        normalize_rel_path(p)
        for p in is_generated_or_vendored(
            ctx.eval_root,
            sorted(cand_files),
            git_repo_root=ctx.snap_git_root,
            source_ref=ctx.snap_source_ref,
        )
    }
    if not gen_files:
        return violations, shrinks

    filtered_violations: list[dict[str, Any]] = []
    shrink_by_pair: dict[tuple[str, str], dict[str, Any]] = {
        (str(s["source"]), str(s["target"])): dict(s) for s in shrinks
    }
    handled_pairs: set[tuple[str, str]] = set()
    for v in violations:
        pair = (str(v["source"]), str(v["target"]))
        ev_items = [str(ev) for ev in (v.get("evidence") or ())]
        kept_ev = [ev for ev in ev_items if _boundary_ev_src_file(ev) not in gen_files]
        new_obs = len(kept_ev)
        max_imp = int(v.get("max_imports") or 0)
        handled_pairs.add(pair)
        if max_imp > 0:
            if new_obs > max_imp:
                filtered_violations.append(
                    {**v, "observed_imports": new_obs, "evidence": kept_ev, "total_evidence": new_obs}
                )
            elif new_obs < max_imp:
                shrink_by_pair[pair] = {
                    "source": pair[0],
                    "target": pair[1],
                    "observed_imports": new_obs,
                    "max_imports": max_imp,
                    "suggested_max_imports": new_obs,
                    "action": "remove_entry" if new_obs == 0 else f"lower max_imports to {new_obs}",
                    "spec_path": str(v.get("spec_path") or ""),
                }
        elif new_obs > 0:
            filtered_violations.append(
                {**v, "observed_imports": new_obs, "evidence": kept_ev, "total_evidence": new_obs}
            )

    if ratchet_specs and coupling_rows:
        gen_sites_by_pair: dict[tuple[str, str], set[tuple[str, int, str, str]]] = {}
        non_gen_sites_by_pair: dict[tuple[str, str], set[tuple[str, int, str, str]]] = {}
        for r in coupling_rows:
            norm_src = normalize_rel_path(str(r["src_file"] or ""))
            src_ent = str(r["source_entity_id"] or "")
            dst_ent = str(r["target_entity_id"] or "")
            src_cnt = str(r["source_cnt_id"] or "")
            dst_cnt = str(r["target_cnt_id"] or "")
            site_key = (norm_src, int(r["line_start"] or 0), str(r["target_ref"] or ""), str(r["provenance"] or ""))
            for cand_key in (
                (src_ent, dst_ent) if (src_ent and dst_ent) else None,
                (src_ent, dst_cnt) if (src_ent and dst_cnt) else None,
                (src_cnt, dst_ent) if (src_cnt and dst_ent) else None,
                (src_cnt, dst_cnt) if (src_cnt and dst_cnt) else None,
            ):
                if cand_key is not None and cand_key in ratchet_specs:
                    target_map = gen_sites_by_pair if norm_src in gen_files else non_gen_sites_by_pair
                    target_map.setdefault(cand_key, set()).add(site_key)
                    break
        for pair, (max_imp, r_spec) in ratchet_specs.items():
            if pair in handled_pairs:
                continue
            gen_cnt = len(gen_sites_by_pair.get(pair, ()))
            if gen_cnt <= 0:
                continue
            if pair in shrink_by_pair:
                new_obs = max(0, int(shrink_by_pair[pair]["observed_imports"]) - gen_cnt)
            else:
                new_obs = len(non_gen_sites_by_pair.get(pair, ()))
            if new_obs < max_imp:
                shrink_by_pair[pair] = {
                    "source": pair[0],
                    "target": pair[1],
                    "observed_imports": new_obs,
                    "max_imports": max_imp,
                    "suggested_max_imports": new_obs,
                    "action": "remove_entry" if new_obs == 0 else f"lower max_imports to {new_obs}",
                    "spec_path": r_spec,
                }

    return filtered_violations, [shrink_by_pair[k] for k in sorted(shrink_by_pair)]


def _delta_targets_system_spec(ctx: Any, declared_delta_targets: set[str]) -> bool:
    """Return True when ``declared_delta_targets`` references any ``product/system`` or ``tech/architecture`` ID."""
    from eidos.core.index.graph.storage import get_cached_spec_document

    if not declared_delta_targets:
        return False
    sys_docs = (
        ctx.idx.get_entities()
        if ctx.idx is not None
        else [
            {"id": d.doc_id, "type": d.doc_type}
            for sp in ctx.system_spec_paths
            if (ctx.eval_root / sp).is_file() and (d := get_cached_spec_document(ctx.eval_root / sp)[0]) is not None
        ]
    )
    return any(
        str(e.get("id", "")).strip().lower() in declared_delta_targets
        for e in sys_docs
        if str(e.get("type", "")).strip().lower() in ("product/system", "tech/architecture")
    )
