"""Declarative architectural import boundary & monotonic ratchet evaluator (CMP-ARCHITECTURE-BOUNDARY-VALIDATOR)."""

import contextlib
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import is_active_entity_status
from eidos.core.spec.models import SpecDocument, ValidationReport
from eidos.core.workspace.project import _safe_resolve_or_none, normalize_rel_path, resolve_spec_and_repo_roots


def format_evidence_preview(
    ev_items: list[Any],
    *,
    max_items: int,
    total_evidence: int | None = None,
    sep: str = "; ",
) -> str:
    """Format a bounded evidence preview with an explicit truncation notice when items are omitted."""
    items = [str(e) for e in ev_items if e is not None and str(e) != ""]
    if not items:
        return ""
    cap = max(1, int(max_items))
    total = max(len(items), int(total_evidence)) if total_evidence is not None else len(items)
    shown = items[:cap]
    joined = sep.join(shown)
    remaining = total - len(shown)
    if remaining > 0:
        return f"{joined}{sep}... and {remaining} more ({total} total)"
    return joined


def format_boundary_violation_message(violation: dict[str, Any], *, max_evidence: int = 3) -> str:
    """Format a single-line import boundary violation message with explicit evidence truncation."""
    ev_preview = format_evidence_preview(
        violation.get("evidence") or [],
        max_items=max_evidence,
        total_evidence=violation.get("total_evidence"),
    )
    ev_sample = f" (e.g. {ev_preview})" if ev_preview else ""
    max_imp = int(violation.get("max_imports") or 0)
    obs_imp = int(violation.get("observed_imports") or 0)
    limit_str = (
        f"observed {obs_imp} > ratchet max_imports {max_imp}" if max_imp > 0 else f"{obs_imp} forbidden coupling(s)"
    )
    return f"Import boundary violation [{violation['rule']}]: {violation['source']} -> {violation['target']} ({limit_str}){ev_sample}"


def validate_import_boundary_declarations(
    report: ValidationReport,
    root_dir: Path,
    schema_error_key_fn: Any,
) -> None:
    """Validate disjoint allow/deny sets and resolved tier slugs on import_boundary / import_boundaries."""
    spec_root, repo_root = resolve_spec_and_repo_roots(root_dir)
    path_to_id = _build_doc_path_to_id_map(report.documents, repo_root, spec_root=spec_root)
    resolved_doc_map = _build_resolved_doc_path_to_id_map(report.documents)
    valid_tiers: set[str] = {"presentation", "service", "core", "persistence", "extensibility"}
    for doc in report.documents:
        if doc.doc_type == "tech/container" and doc.model.tier and is_active_entity_status(doc.model.status):
            valid_tiers.add(doc.model.tier.strip())

    declared_rule_tiers: set[str] = set()
    for doc in report.documents:
        err_key = schema_error_key_fn(doc.file_path, root_dir=root_dir, repo_root=repo_root)

        def _record_decl_err(msg: str, _doc: SpecDocument = doc, _key: str = err_key) -> None:
            if msg not in _doc.errors:
                _doc.errors.append(msg)
            bucket = report.schema_errors.setdefault(_key, [])
            if msg not in bucket:
                bucket.append(msg)

        ib = doc.model.import_boundary
        if ib is not None and doc.doc_type in ("tech/container", "tech/component"):
            allow_set = {
                _resolve_boundary_ref(
                    x,
                    declaring_doc_path=doc.file_path,
                    spec_root=spec_root,
                    repo_root=repo_root,
                    resolved_map=resolved_doc_map,
                    string_map=path_to_id,
                )
                for x in ib.allow
                if x
            }
            deny_set = {
                _resolve_boundary_ref(
                    x,
                    declaring_doc_path=doc.file_path,
                    spec_root=spec_root,
                    repo_root=repo_root,
                    resolved_map=resolved_doc_map,
                    string_map=path_to_id,
                )
                for x in ib.deny
                if x
            }
            overlap = sorted(allow_set & deny_set)
            if overlap:
                _record_decl_err(f"import_boundary has overlapping allow and deny targets: {', '.join(overlap)}")
        ibs = doc.model.import_boundaries
        if ibs is not None and doc.doc_type == "tech/architecture":
            is_arch_active = is_active_entity_status(doc.model.status)
            for src_tier, rule in ibs.tier_rules.items():
                if is_arch_active:
                    declared_rule_tiers.add(src_tier)
                    declared_rule_tiers.update(rule.allow)
                    declared_rule_tiers.update(rule.deny)
                if src_tier not in valid_tiers:
                    _record_decl_err(f"import_boundaries.tier_rules references unresolved tier '{src_tier}'")
                t_overlap = sorted(set(rule.allow) & set(rule.deny))
                if t_overlap:
                    _record_decl_err(
                        f"import_boundaries.tier_rules.{src_tier} has overlapping allow and deny tiers: {', '.join(t_overlap)}"
                    )
                for target_t in (*rule.allow, *rule.deny):
                    if target_t not in valid_tiers:
                        _record_decl_err(
                            f"import_boundaries.tier_rules.{src_tier} references unresolved tier '{target_t}'"
                        )

    if declared_rule_tiers:
        known_tiers_str = ", ".join(sorted(declared_rule_tiers))
        for doc in report.documents:
            if doc.doc_type != "tech/container":
                continue
            if (doc.model.status or "active").strip().lower() != "active":
                continue
            tier_slug = (doc.model.tier or "").strip()
            if tier_slug and tier_slug not in declared_rule_tiers:
                warn = (
                    f"Undeclared tier warning in {doc.file_path.name}: "
                    f"active container '{doc.doc_id}' declares tier '{tier_slug}' which is not referenced in "
                    f"ARCH-*.import_boundaries.tier_rules (known tiers: {known_tiers_str})"
                )
                if warn not in report.warnings:
                    report.warnings.append(warn)


def _strip_dot_slash_prefix(ref: str) -> str:
    return normalize_rel_path(ref, strip_leading_slash=False, strip_trailing_slash=False)


def _build_resolved_doc_path_to_id_map(documents: list[SpecDocument]) -> dict[Path, str]:
    resolved_map: dict[Path, str] = {}
    for doc in documents:
        if not doc.doc_id:
            continue
        with contextlib.suppress(OSError):
            resolved_map[doc.file_path.resolve()] = doc.doc_id
    return resolved_map


def _build_doc_path_to_id_map(
    documents: list[SpecDocument],
    repo_root: Path,
    *,
    spec_root: Path | None = None,
) -> dict[str, str]:
    mapping: dict[str, str] = {}
    res_repo = _safe_resolve_or_none(repo_root) or repo_root
    res_spec = (_safe_resolve_or_none(spec_root) or spec_root) if spec_root is not None else None
    for doc in documents:
        if not doc.doc_id:
            continue
        mapping[doc.doc_id] = doc.doc_id
        with contextlib.suppress(ValueError, OSError):
            res_fp = doc.file_path.resolve()
            rel_repo = res_fp.relative_to(res_repo).as_posix()
            mapping[rel_repo] = doc.doc_id
            if rel_repo.startswith("eidos/"):
                mapping[rel_repo.removeprefix("eidos/")] = doc.doc_id
        if res_spec is not None:
            with contextlib.suppress(ValueError, OSError):
                rel_spec = doc.file_path.resolve().relative_to(res_spec).as_posix()
                mapping[rel_spec] = doc.doc_id
    return mapping


def _resolve_boundary_ref(
    raw_ref: str,
    *,
    declaring_doc_path: Path | None,
    spec_root: Path,
    repo_root: Path,
    resolved_map: dict[Path, str],
    string_map: dict[str, str],
) -> str:
    raw_clean = (raw_ref or "").strip()
    if not raw_clean:
        return ""
    if raw_clean in string_map:
        return string_map[raw_clean]
    posix_ref = raw_clean.replace("\\", "/")
    if posix_ref.endswith(".md") or "/" in posix_ref:
        bases: list[Path] = []
        if declaring_doc_path is not None:
            bases.append(declaring_doc_path.parent)
        bases.extend([spec_root, repo_root])
        for base in bases:
            with contextlib.suppress(OSError):
                cand = (base / posix_ref).resolve()
                if cand in resolved_map:
                    return resolved_map[cand]
    norm = _strip_dot_slash_prefix(posix_ref)
    return string_map.get(norm, norm)


def _rel_doc_path(fp: Path, spec_root: Path, repo_root: Path) -> str:
    res = fp.resolve()
    for base in (repo_root.resolve(), spec_root.resolve()):
        with contextlib.suppress(ValueError):
            return res.relative_to(base).as_posix()
    return res.as_posix()


def _row_field(row: Any, key: str, default: Any = "") -> Any:
    """Read a field from either a Mapping or a sqlite3.Row, returning ``default`` for missing or None."""
    val = row.get(key, default) if isinstance(row, Mapping) else row[key]
    return default if val is None else val


def _extract_boundary_rule(raw_rule: Any) -> tuple[set[str], set[str], str]:
    """Normalize an allow/deny boundary rule from a Mapping or ImportBoundaryRuleModel."""
    if isinstance(raw_rule, Mapping):
        allow_raw, deny_raw = raw_rule.get("allow") or (), raw_rule.get("deny") or ()
        spec_path = str(raw_rule.get("spec_path") or "")
    else:
        allow_raw, deny_raw = getattr(raw_rule, "allow", ()) or (), getattr(raw_rule, "deny", ()) or ()
        spec_path = str(getattr(raw_rule, "spec_path", "") or "")
    allow_ids = {str(x).strip() for x in allow_raw if x and str(x).strip()}
    deny_ids = {str(x).strip() for x in deny_raw if x and str(x).strip()}
    return allow_ids, deny_ids, spec_path


def _add_ratchet_entries(
    ratchet_map: dict[tuple[str, str], tuple[int, str, str]],
    raw_entries: Sequence[Any] | Mapping[tuple[str, str], Any] | None,
    *,
    default_spec_path: str,
) -> None:
    """Merge ratchet_baseline entries (sequence of dicts/models or pair->ceiling mapping) into ``ratchet_map``."""
    if not raw_entries:
        return
    if isinstance(raw_entries, Mapping):
        for (r_src_raw, r_dst_raw), ceiling in raw_entries.items():
            r_src, r_dst = str(r_src_raw or "").strip(), str(r_dst_raw or "").strip()
            if r_src and r_dst:
                is_map = isinstance(ceiling, Mapping)
                max_imp = int(ceiling.get("max_imports") or 0) if is_map else int(ceiling or 0)
                reason = str(ceiling.get("reason") or "") if is_map else ""
                spec_p = str(ceiling.get("spec_path") or default_spec_path) if is_map else default_spec_path
                ratchet_map[(r_src, r_dst)] = (max_imp, reason, spec_p)
        return
    for rb in raw_entries:
        is_map = isinstance(rb, Mapping)
        r_src = str(_row_field(rb, "source") if is_map else (getattr(rb, "source", "") or "")).strip()
        r_dst = str(_row_field(rb, "target") if is_map else (getattr(rb, "target", "") or "")).strip()
        if r_src and r_dst:
            raw_max = _row_field(rb, "max_imports", 0) if is_map else getattr(rb, "max_imports", 0)
            reason = str(_row_field(rb, "reason") if is_map else (getattr(rb, "reason", "") or ""))
            spec_p = (
                str(_row_field(rb, "spec_path") if is_map else (getattr(rb, "spec_path", "") or ""))
                or default_spec_path
            )
            ratchet_map[(r_src, r_dst)] = (int(raw_max or 0), reason, spec_p)


def evaluate_boundary_rules(
    couplings: Sequence[Any],
    *,
    container_boundaries: Mapping[str, Any] | None = None,
    component_boundaries: Mapping[str, Any] | None = None,
    container_tiers: Mapping[str, str] | None = None,
    component_to_container: Mapping[str, str] | None = None,
    tier_rules: Mapping[str, Any] | None = None,
    enforce_declared_containers: bool = False,
    declared_container_pairs: Collection[tuple[str, str]] | None = None,
    ratchet_baseline: Sequence[Any] | Mapping[tuple[str, str], Any] | None = None,
    arch_id: str = "ARCH-SYSTEM",
    arch_spec_path: str = "",
    arch_rules: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate allow/deny, tier_rules, enforce_declared_containers, and monotonic ratchet baselines purely in memory.

    Accepts in-memory coupling edge records (dicts or ``sqlite3.Row`` objects containing
    ``source_entity_id``, ``target_entity_id``, ``source_cnt_id``, ``target_cnt_id``,
    ``provenance``, ``src_file``, ``line_start``, ``target_ref``) with zero SQLite, Git,
    or filesystem I/O, returning ``(violations, shrink_candidates)``.
    """
    norm_cnt_bounds: dict[str, tuple[set[str], set[str], str]] = {}
    for cnt_id, raw_rule in (container_boundaries or {}).items():
        allow_ids, deny_ids, spec_p = _extract_boundary_rule(raw_rule)
        if allow_ids or deny_ids:
            norm_cnt_bounds[str(cnt_id)] = (allow_ids, deny_ids, spec_p)

    norm_cmp_bounds: dict[str, tuple[set[str], set[str], str]] = {}
    for cmp_id, raw_rule in (component_boundaries or {}).items():
        allow_ids, deny_ids, spec_p = _extract_boundary_rule(raw_rule)
        if allow_ids or deny_ids:
            norm_cmp_bounds[str(cmp_id)] = (allow_ids, deny_ids, spec_p)

    norm_arch_rules: list[tuple[str, str, dict[str, tuple[set[str], set[str]]], bool]] = []
    ratchet_map: dict[tuple[str, str], tuple[int, str, str]] = {}

    for arch_entry in arch_rules or ():
        a_id = str(arch_entry.get("arch_id") or arch_id)
        a_spec = str(arch_entry.get("spec_path") or "")
        a_tiers: dict[str, tuple[set[str], set[str]]] = {}
        for t_slug, raw_t_rule in (arch_entry.get("tier_rules") or {}).items():
            t_allow, t_deny, _ = _extract_boundary_rule(raw_t_rule)
            a_tiers[str(t_slug).strip()] = (t_allow, t_deny)
        a_enforce = bool(arch_entry.get("enforce_declared_containers", False))
        a_ratchets = arch_entry.get("ratchet_baseline")
        _add_ratchet_entries(ratchet_map, a_ratchets, default_spec_path=a_spec)
        if a_tiers or a_enforce or a_ratchets:
            norm_arch_rules.append((a_id, a_spec, a_tiers, a_enforce))

    if tier_rules or enforce_declared_containers or ratchet_baseline:
        standalone_tiers: dict[str, tuple[set[str], set[str]]] = {}
        for t_slug, raw_t_rule in (tier_rules or {}).items():
            t_allow, t_deny, _ = _extract_boundary_rule(raw_t_rule)
            standalone_tiers[str(t_slug).strip()] = (t_allow, t_deny)
        _add_ratchet_entries(ratchet_map, ratchet_baseline, default_spec_path=arch_spec_path)
        norm_arch_rules.append((arch_id, arch_spec_path, standalone_tiers, bool(enforce_declared_containers)))

    if not norm_arch_rules and not norm_cnt_bounds and not norm_cmp_bounds:
        return [], []

    cnt_tiers_norm = {
        str(k).strip(): str(v).strip() for k, v in (container_tiers or {}).items() if k and v and str(v).strip()
    }
    cmp_to_cnt_norm = {
        str(k).strip(): str(v).strip() for k, v in (component_to_container or {}).items() if k and v and str(v).strip()
    }
    declared_pairs_set = {(str(s), str(d)) for s, d in (declared_container_pairs or ()) if s and d}

    violations: list[dict[str, Any]] = []
    shrink_candidates: list[dict[str, Any]] = []
    handled_ratchet_pairs: set[tuple[str, str]] = set()

    def _evaluate_pair(
        src_id: str,
        dst_id: str,
        rule_name: str,
        spec_rel: str,
        ev_items: list[str],
    ) -> None:
        obs = len(ev_items)
        r_entry = ratchet_map.get((src_id, dst_id))
        handled_ratchet_pairs.add((src_id, dst_id))
        if r_entry is None:
            if obs > 0:
                violations.append(
                    {
                        "source": src_id,
                        "target": dst_id,
                        "rule": rule_name,
                        "observed_imports": obs,
                        "max_imports": 0,
                        "reason": "",
                        "spec_path": spec_rel,
                        "evidence": list(ev_items),
                        "total_evidence": len(ev_items),
                    }
                )
            return
        max_imp, r_reason, r_spec = r_entry
        if obs > max_imp:
            violations.append(
                {
                    "source": src_id,
                    "target": dst_id,
                    "rule": rule_name,
                    "observed_imports": obs,
                    "max_imports": max_imp,
                    "reason": r_reason,
                    "spec_path": r_spec,
                    "evidence": list(ev_items),
                    "total_evidence": len(ev_items),
                }
            )
        elif obs < max_imp:
            shrink_candidates.append(
                {
                    "source": src_id,
                    "target": dst_id,
                    "observed_imports": obs,
                    "max_imports": max_imp,
                    "suggested_max_imports": obs,
                    "action": "remove_entry" if obs == 0 else f"lower max_imports to {obs}",
                    "spec_path": r_spec,
                }
            )

    def _coupling_site_and_evidence(r: Any) -> tuple[tuple[str, int, str, str], str]:
        src_file = str(_row_field(r, "src_file", ""))
        line_start = int(_row_field(r, "line_start", 0) or 0)
        target_ref = str(_row_field(r, "target_ref", ""))
        provenance = str(_row_field(r, "provenance", ""))
        return (src_file, line_start, target_ref, provenance), f"{src_file}:{line_start} -> {target_ref}"

    pair_eval: dict[tuple[str, str], tuple[set[str], str, dict[tuple[str, int, str, str], str]]] = {}

    def _record_pair_eval(
        pair_key: tuple[str, str],
        rule_name: str,
        spec_rel: str,
        site_key: tuple[str, int, str, str] | None = None,
        ev: str | None = None,
    ) -> None:
        entry = pair_eval.get(pair_key)
        if entry is None:
            rule_set: set[str] = set()
            ev_map: dict[tuple[str, int, str, str], str] = {}
            pair_eval[pair_key] = (rule_set, spec_rel, ev_map)
        else:
            rule_set, _existing_spec, ev_map = entry
        rule_set.add(rule_name)
        if site_key is not None and ev is not None:
            ev_map[site_key] = ev

    couplings_by_src_ent: dict[str, list[Any]] = {}
    cnt_coupling_rows: dict[tuple[str, str], list[Any]] = {}
    for r in couplings:
        src_ent = str(_row_field(r, "source_entity_id", ""))
        if src_ent:
            couplings_by_src_ent.setdefault(src_ent, []).append(r)
        s_cnt = str(_row_field(r, "source_cnt_id", ""))
        d_cnt = str(_row_field(r, "target_cnt_id", ""))
        if s_cnt.startswith("CNT-") and d_cnt.startswith("CNT-") and s_cnt != d_cnt:
            cnt_coupling_rows.setdefault((s_cnt, d_cnt), []).append(r)

    # (a) Component-level CMP-*.import_boundary rules
    for src_cmp, (allow_ids, deny_ids, cmp_rel) in sorted(norm_cmp_bounds.items()):
        allow_has_cmp = any(x.startswith("CMP-") for x in allow_ids)
        src_parent_cnt = cmp_to_cnt_norm.get(src_cmp, "")
        for r in couplings_by_src_ent.get(src_cmp, ()):
            dst_ent = str(_row_field(r, "target_entity_id", ""))
            dst_cnt = str(_row_field(r, "target_cnt_id", ""))
            site_key, ev = _coupling_site_and_evidence(r)
            if dst_ent in deny_ids:
                if (src_cmp, dst_ent) in ratchet_map:
                    target_key = dst_ent
                elif dst_cnt and (src_cmp, dst_cnt) in ratchet_map:
                    target_key = dst_cnt
                else:
                    target_key = dst_ent
                _record_pair_eval((src_cmp, target_key), f"{src_cmp}.import_boundary.deny", cmp_rel, site_key, ev)
            elif dst_cnt and dst_cnt != src_parent_cnt and dst_cnt in deny_ids:
                if dst_ent and (src_cmp, dst_ent) in ratchet_map:
                    target_key = dst_ent
                elif (src_cmp, dst_cnt) in ratchet_map:
                    target_key = dst_cnt
                else:
                    target_key = dst_cnt
                _record_pair_eval((src_cmp, target_key), f"{src_cmp}.import_boundary.deny", cmp_rel, site_key, ev)
            elif allow_ids:
                same_cnt = bool(src_parent_cnt and dst_cnt == src_parent_cnt)
                if same_cnt and not allow_has_cmp:
                    continue
                if dst_ent not in allow_ids and (not dst_cnt or dst_cnt not in allow_ids):
                    if (src_cmp, dst_ent) in ratchet_map:
                        target_key = dst_ent
                    elif dst_cnt and (src_cmp, dst_cnt) in ratchet_map:
                        target_key = dst_cnt
                    else:
                        target_key = dst_ent if (allow_has_cmp or not dst_cnt) else dst_cnt
                    _record_pair_eval((src_cmp, target_key), f"{src_cmp}.import_boundary.allow", cmp_rel, site_key, ev)

    # (b), (c), (d) Cross-container rules: CNT-*.import_boundary -> ARCH-*.tier_rules -> enforce_declared_containers
    ratchet_cnt_pairs: set[tuple[str, str]] = set()
    for r_src, r_dst in ratchet_map:
        src_c = r_src if r_src.startswith("CNT-") else cmp_to_cnt_norm.get(r_src, "")
        dst_c = r_dst if r_dst.startswith("CNT-") else cmp_to_cnt_norm.get(r_dst, "")
        if src_c.startswith("CNT-") and dst_c.startswith("CNT-") and src_c != dst_c:
            ratchet_cnt_pairs.add((src_c, dst_c))

    candidate_cnt_pairs = sorted(set(cnt_coupling_rows) | ratchet_cnt_pairs)
    for s_cnt, d_cnt in candidate_cnt_pairs:
        violated_rule = ""
        violated_spec = ""
        if s_cnt in norm_cnt_bounds:
            c_allow, c_deny, c_rel = norm_cnt_bounds[s_cnt]
            if d_cnt in c_deny:
                violated_rule = f"{s_cnt}.import_boundary.deny"
                violated_spec = c_rel
            elif c_allow and d_cnt not in c_allow:
                violated_rule = f"{s_cnt}.import_boundary.allow"
                violated_spec = c_rel

        if not violated_rule:
            s_tier = cnt_tiers_norm.get(s_cnt, "")
            d_tier = cnt_tiers_norm.get(d_cnt, "")
            for a_id, a_spec, a_tiers, a_enforce in norm_arch_rules:
                if s_tier and d_tier and s_tier in a_tiers:
                    t_allow, t_deny = a_tiers[s_tier]
                    if d_tier in t_deny:
                        violated_rule = f"{a_id}.tier_rules.{s_tier}.deny({d_tier})"
                        violated_spec = a_spec
                        break
                    if t_allow and d_tier not in t_allow:
                        violated_rule = f"{a_id}.tier_rules.{s_tier}.allow({d_tier})"
                        violated_spec = a_spec
                        break
                if a_enforce and (s_cnt, d_cnt) not in declared_pairs_set:
                    violated_rule = f"{a_id}.enforce_declared_containers"
                    violated_spec = a_spec
                    break

        if violated_rule:
            # Pre-seed all ratchet entries spanning (s_cnt, d_cnt) so zero-import entries emit shrink candidates.
            for r_src, r_dst in ratchet_map:
                src_c = r_src if r_src.startswith("CNT-") else cmp_to_cnt_norm.get(r_src, "")
                dst_c = r_dst if r_dst.startswith("CNT-") else cmp_to_cnt_norm.get(r_dst, "")
                if src_c == s_cnt and dst_c == d_cnt:
                    _record_pair_eval((r_src, r_dst), violated_rule, violated_spec)

            # Partition coupling rows into the most specific matching ratchet bucket:
            # (src_cmp, dst_cmp) -> (src_cmp, d_cnt) -> (s_cnt, dst_cmp) -> (s_cnt, d_cnt).
            for r in cnt_coupling_rows.get((s_cnt, d_cnt), ()):
                src_ent = str(_row_field(r, "source_entity_id", ""))
                dst_ent = str(_row_field(r, "target_entity_id", ""))
                site_key, ev = _coupling_site_and_evidence(r)
                matched_key: tuple[str, str] | None = None
                for cand_key in (
                    (src_ent, dst_ent) if (src_ent and dst_ent) else None,
                    (src_ent, d_cnt) if src_ent else None,
                    (s_cnt, dst_ent) if dst_ent else None,
                    (s_cnt, d_cnt),
                ):
                    if cand_key is not None and cand_key in ratchet_map:
                        matched_key = cand_key
                        break
                bucket_key = matched_key or (s_cnt, d_cnt)
                _record_pair_eval(bucket_key, violated_rule, violated_spec, site_key, ev)

    for (b_src, b_dst), (rule_names, spec_rel, ev_by_site) in sorted(pair_eval.items()):
        if ev_by_site or (b_src, b_dst) in ratchet_map:
            ev_list = [ev for _, ev in sorted(ev_by_site.items())]
            _evaluate_pair(b_src, b_dst, ", ".join(sorted(rule_names)), spec_rel, ev_list)

    # Any ratchet_baseline entry absent from handled_ratchet_pairs has 0 active violating couplings
    # (entity retired/deleted, pair explicitly allowed, or forbidding rule removed) -> suggest removal.
    for (r_src, r_dst), (max_imp, _r_reason, r_spec) in sorted(ratchet_map.items()):
        if (r_src, r_dst) in handled_ratchet_pairs:
            continue
        shrink_candidates.append(
            {
                "source": r_src,
                "target": r_dst,
                "observed_imports": 0,
                "max_imports": max_imp,
                "suggested_max_imports": 0,
                "action": "remove_entry",
                "spec_path": r_spec,
            }
        )

    return violations, shrink_candidates


def evaluate_import_boundaries(
    eidos_dir: Path,
    *,
    repo_root: Path | None = None,
    documents: list[SpecDocument] | None = None,
    git_repo_root: Path | None = None,
    source_ref: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Evaluate ARCH-*.import_boundaries and CNT-*/CMP-*.import_boundary against synced AST/HTTP code_couplings."""
    spec_root, inferred_repo_root = resolve_spec_and_repo_roots(eidos_dir)
    eff_spec = (
        (_safe_resolve_or_none(Path(eidos_dir)) or Path(eidos_dir))
        if Path(eidos_dir).is_dir()
        else (_safe_resolve_or_none(spec_root) or spec_root)
    )
    eff_repo = (
        (_safe_resolve_or_none(Path(repo_root)) or Path(repo_root))
        if repo_root is not None
        else (_safe_resolve_or_none(inferred_repo_root) or inferred_repo_root)
    )
    if not eff_spec.is_dir():
        return [], []

    if documents is None:
        from eidos.core.index.graph.storage import get_cached_spec_document

        docs_loaded: list[SpecDocument] = []
        for fp in sorted(eff_spec.rglob("*.md")):
            if fp.name.lower() == "readme.md" or fp.name.startswith("_") or fp.is_symlink():
                continue
            doc, _, _ = get_cached_spec_document(fp)
            if doc is not None:
                docs_loaded.append(doc)
        documents = docs_loaded

    path_to_id = _build_doc_path_to_id_map(documents, eff_repo, spec_root=eff_spec)
    resolved_doc_map = _build_resolved_doc_path_to_id_map(documents)

    def _res_id(raw_ref: str, declaring_doc_path: Path | None = None) -> str:
        return _resolve_boundary_ref(
            raw_ref,
            declaring_doc_path=declaring_doc_path,
            spec_root=eff_spec,
            repo_root=eff_repo,
            resolved_map=resolved_doc_map,
            string_map=path_to_id,
        )

    arch_specs: list[tuple[str, str, Path, Any]] = []
    cnt_bounds: dict[str, dict[str, Any]] = {}
    cmp_bounds: dict[str, dict[str, Any]] = {}
    cnt_tiers: dict[str, str] = {}
    cmp_to_cnt: dict[str, str] = {}

    for doc in documents:
        if not is_active_entity_status(doc.model.status) or not doc.doc_id:
            continue
        rel_p = _rel_doc_path(doc.file_path, eff_spec, eff_repo)
        if doc.doc_type == "tech/architecture" and doc.model.import_boundaries is not None:
            ibs = doc.model.import_boundaries
            if ibs.tier_rules or ibs.enforce_declared_containers or ibs.ratchet_baseline:
                arch_specs.append((doc.doc_id, rel_p, doc.file_path, ibs))
        elif doc.doc_type == "tech/container":
            if doc.model.tier:
                cnt_tiers[doc.doc_id] = doc.model.tier.strip()
            if doc.model.import_boundary is not None and (
                doc.model.import_boundary.allow or doc.model.import_boundary.deny
            ):
                cnt_bounds[doc.doc_id] = {
                    "allow": {_res_id(x, doc.file_path) for x in doc.model.import_boundary.allow if x},
                    "deny": {_res_id(x, doc.file_path) for x in doc.model.import_boundary.deny if x},
                    "spec_path": rel_p,
                }
        elif doc.doc_type == "tech/component":
            if doc.model.container:
                cmp_to_cnt[doc.doc_id] = _res_id(doc.model.container, doc.file_path)
            if doc.model.import_boundary is not None and (
                doc.model.import_boundary.allow or doc.model.import_boundary.deny
            ):
                cmp_bounds[doc.doc_id] = {
                    "allow": {_res_id(x, doc.file_path) for x in doc.model.import_boundary.allow if x},
                    "deny": {_res_id(x, doc.file_path) for x in doc.model.import_boundary.deny if x},
                    "spec_path": rel_p,
                }

    if not arch_specs and not cnt_bounds and not cmp_bounds:
        return [], []

    from eidos.core.index.graph.graph_index import get_architectural_index
    from eidos.core.index.sync import sync_index

    idx = get_architectural_index(repo_root=eff_repo, eidos_dir=eff_spec)
    conn = idx._get_connection()
    pre_dv_row = conn.execute("PRAGMA data_version;").fetchone()
    pre_dv = int(pre_dv_row[0]) if pre_dv_row else 0
    has_entities = conn.execute("SELECT 1 FROM entities LIMIT 1;").fetchone() is not None
    dirty_state = idx.is_dirty()
    if not has_entities or dirty_state[0]:
        # Preserve strict freshness: wait via sync_index (with stderr lock-wait notice)
        # instead of evaluating code_couplings against a stale WAL snapshot.
        sync_index(
            idx,
            dirty_state=dirty_state if has_entities else None,
            _pre_data_version=pre_dv,
        )
    conn = idx._get_connection()

    declared_ctr_pairs: set[tuple[str, str]] = {
        (str(r[0]), str(r[1]))
        for r in conn.execute(
            """
            SELECT DISTINCT
                COALESCE(p_src.target_id, c_edge.source_id) AS src_cnt,
                COALESCE(p_prov.target_id, p_edge.source_id) AS dst_cnt
            FROM edges c_edge
            JOIN active_entities ae_ctr ON ae_ctr.id = c_edge.target_id
            JOIN active_entities ae_con ON ae_con.id = c_edge.source_id
            LEFT JOIN edges p_src ON p_src.source_id = c_edge.source_id AND p_src.rel_type = 'part_of'
            JOIN active_entities ae_src_cnt ON ae_src_cnt.id = COALESCE(p_src.target_id, c_edge.source_id)
            JOIN edges p_edge ON p_edge.target_id = c_edge.target_id AND p_edge.rel_type = 'provides'
            JOIN active_entities ae_prov ON ae_prov.id = p_edge.source_id
            LEFT JOIN edges p_prov ON p_prov.source_id = p_edge.source_id AND p_prov.rel_type = 'part_of'
            JOIN active_entities ae_dst_cnt ON ae_dst_cnt.id = COALESCE(p_prov.target_id, p_edge.source_id)
            WHERE c_edge.rel_type = 'consumes'
              AND c_edge.provenance = 'declared_spec';
            """
        ).fetchall()
        if r[0] and r[1]
    }

    coupling_rows = conn.execute(
        """
        SELECT source_entity_id, target_entity_id, source_cnt_id, target_cnt_id, provenance, src_file, line_start, target_ref
        FROM code_couplings
        ORDER BY src_file, line_start, target_ref;
        """
    ).fetchall()

    if coupling_rows:
        from eidos.core.workspace.project_paths import RepoFileFilter

        file_filter = RepoFileFilter.for_repo(
            eff_repo,
            eidos_dir=eff_spec,
            git_repo_root=git_repo_root,
            source_ref=source_ref,
        )
        unique_src = sorted(
            {norm_sf for r in coupling_rows if (norm_sf := normalize_rel_path(str(r["src_file"] or "")))}
        )
        if unique_src:
            excluded_src = file_filter.excluded_paths(unique_src)
            if excluded_src:
                coupling_rows = [
                    r for r in coupling_rows if normalize_rel_path(str(r["src_file"] or "")) not in excluded_src
                ]

    resolved_arch_rules: list[dict[str, Any]] = []
    for arch_id, arch_rel, arch_fp, ibs in arch_specs:
        resolved_ratchets = [
            {
                "source": r_src,
                "target": r_dst,
                "max_imports": int(rb.max_imports),
                "reason": str(rb.reason or ""),
                "spec_path": arch_rel,
            }
            for rb in ibs.ratchet_baseline
            if (r_src := _res_id(rb.source, arch_fp)) and (r_dst := _res_id(rb.target, arch_fp))
        ]
        resolved_arch_rules.append(
            {
                "arch_id": arch_id,
                "spec_path": arch_rel,
                "tier_rules": ibs.tier_rules,
                "enforce_declared_containers": bool(ibs.enforce_declared_containers),
                "ratchet_baseline": resolved_ratchets,
            }
        )

    return evaluate_boundary_rules(
        coupling_rows,
        container_boundaries=cnt_bounds,
        component_boundaries=cmp_bounds,
        container_tiers=cnt_tiers,
        component_to_container=cmp_to_cnt,
        declared_container_pairs=declared_ctr_pairs,
        arch_rules=resolved_arch_rules,
    )
