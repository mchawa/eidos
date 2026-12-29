"""Typed pipeline stages for drift detection bound to an immutable DriftEvalContext."""

from __future__ import annotations

import contextlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.ast_diff import DESIGN_EXTS, STYLE_EXTS, classify_design_changes, has_structural_changes
from eidos.core.index.graph.storage import get_cached_spec_document, is_active_entity_status
from eidos.core.lifecycle.delta_engine import is_delta_ready_to_apply, verify_delta_mutations
from eidos.core.lifecycle.delta_verifier import _evaluate_declarative_postcondition
from eidos.core.spec.boundary_validator import evaluate_import_boundaries, format_boundary_violation_message
from eidos.core.spec.models import FrontmatterModel, ValidationReport
from eidos.core.spec.parser import extract_frontmatter
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project import normalize_rel_path
from eidos.vcs.cross_layer import _delta_targets_system_spec
from eidos.vcs.diff import ChangedFilesClassification, map_code_to_components
from eidos.vcs.invariants import (
    InvariantTrace,
    _load_or_update_test_binding_cache,
    detect_orphan_invariants,
    extract_invariants_and_verify,
)
from eidos.vcs.report import _record_historical_replay_delta_warning, _record_unfulfilled_delta_errors
from eidos.vcs.snapshot import (
    DriftEvalContext,
    _canonicalize_delta_target,
    _cleanup_snapshot_tmpdir,
    _find_delta_apply_commit,
    _is_git_ancestor,
    _resolve_range_commit_order,
    _validate_onboarding_governance,
    _verify_delta_at_apply_commit,
)
from eidos.vcs.structural import (
    _collect_1hop_spec_targets,
    _collect_design_subgraph,
    _filter_sibling_relocated_symbols,
    _has_effective_structural_diff,
    _is_system_level_spec,
    _pair_moved_files,
    _path_in,
    _resolve_bound_design_ids,
    _spec_coverage_verdict,
    _SpecDiffInspector,
    _structural_addition_for,
    _StructuralAddition,
    _SymbolMapCache,
)

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_VER_FAIL_RE = re.compile(r"^frontmatter\.version expected '([^']+)', got '([^']+)'$")


@dataclass(frozen=True)
class _CodeClassificationStageResult:
    """Outputs of Stage 1: structural/body-only diff classification, design categorization, and component mapping."""

    structural_code_files: list[str]
    body_only_code_files: list[str]
    structural_additions: dict[str, _StructuralAddition]
    symbol_diffs: dict[str, Any]
    design_changes: dict[str, tuple[str, list[str]]]
    versions: dict[str, tuple[str | None, str | None]]
    smap: _SymbolMapCache
    all_comp_mappings: list[tuple[str, str, str]]
    touched_components: list[str]
    comp_mappings: list[tuple[str, str, str]]
    body_comp_mappings: list[tuple[str, str, str]]


@dataclass(frozen=True)
class _ActiveDeltaTargetsStageResult:
    """Outputs of Stage 2: active, pre-apply, newly applied, and open SpecDelta classification."""

    declared_delta_targets: set[str]
    declared_delta_paths: set[str]
    active_delta_files: list[str]
    pre_apply_delta_files: list[str]
    newly_applied_deltas: list[tuple[str, str, str | None]]
    open_deltas_in_diff: list[tuple[str, str, str, str | None]]
    covers_unmapped_code: bool = False


@dataclass(frozen=True)
class _SpecCoverageStageResult:
    """Outputs of Stage 3: 1-hop spec coverage, unmapped code drift, and design subgraph drift."""

    uncovered_components: list[tuple[str, str, str]]
    uncovered_direct_components: list[tuple[str, str, str]]
    uncovered_unmapped_code: list[str]
    unmapped_drift: bool
    uncovered_design: list[tuple[str, str, list[str], list[str]]]
    design_drift: bool
    frontend_code_files: list[str]
    trivial_records: list[dict[str, Any]]


@dataclass(frozen=True)
class _ValidationAndDeltasStageResult:
    """Outputs of Stage 4: spec validation, import boundaries, applied delta verification, and onboarding."""

    validation_report: ValidationReport
    boundary_violations: list[dict[str, Any]]
    ratchet_shrink_candidates: list[dict[str, Any]]
    boundary_drift: bool
    applied_delta_drift: bool
    ready_to_apply_deltas: list[dict[str, Any]]
    onboarding_drift: bool


@dataclass(frozen=True)
class _InvariantTraceabilityStageResult:
    """Outputs of Stage 5: invariant test binding verification and orphan invariant detection."""

    invariants: list[InvariantTrace]
    uncovered_invariants: list[InvariantTrace]
    orphan_invariants: list[tuple[str, str]]


def _classify_structural_and_design_code_files(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
) -> _CodeClassificationStageResult:
    """Stage 1: Split code files into structural vs body-only edits, detect design changes, and map components."""
    structural_code_files: list[str] = []
    body_only_code_files: list[str] = []
    structural_additions: dict[str, _StructuralAddition] = {}
    symbol_diffs: dict[str, Any] = {}
    design_changes: dict[str, tuple[str, list[str]]] = {}
    versions = {cf: ctx.fetch_versions(cf) for cf in classification.code_files}
    smap = _SymbolMapCache(versions, repo_root=ctx.eval_root)
    moved_from = _pair_moved_files(versions, smap)

    for cf in classification.code_files:
        old_c, new_c = versions[cf]
        if old_c is not None and new_c is not None and old_c == new_c:
            continue
        symbol_diff = None
        if old_c is not None and new_c is not None:
            if smap.supports(cf):
                symbol_diff = smap.diff(cf)
                symbol_diffs[cf] = symbol_diff
                is_structural = _has_effective_structural_diff(cf, smap, symbol_diff)
            else:
                is_structural, _ = has_structural_changes(old_c, new_c, cf)
        else:
            is_structural = True

        is_style = Path(cf).suffix.lower() in STYLE_EXTS
        design_cat, design_reasons = classify_design_changes(old_c, new_c, cf)
        if design_cat != "none":
            if is_style:
                is_structural = design_cat != "body_only"
            if design_cat in ("token", "ui_contract"):
                design_changes[cf] = (design_cat, design_reasons)

        if is_structural:
            structural_code_files.append(cf)
            addition = _structural_addition_for(cf, smap, symbol_diff=symbol_diff, moved_from=moved_from.get(cf))
            if addition is not None:
                structural_additions[cf] = addition
        else:
            body_only_code_files.append(cf)

    effective_code_files = [*structural_code_files, *body_only_code_files]
    raw_comp_mappings = (
        map_code_to_components(ctx.eval_eidos, effective_code_files, repo_root=ctx.eval_root)
        if not ctx.eidos_symlink_or_escape
        else []
    )
    all_comp_mappings = [(cf, cid, ctx.remap_path(str(spath))) for cf, cid, spath in raw_comp_mappings]
    touched_components = sorted({cid for _, cid, _ in all_comp_mappings})
    structural_set = set(structural_code_files)
    body_set = set(body_only_code_files)
    comp_mappings = [m for m in all_comp_mappings if m[0] in structural_set]
    body_comp_mappings = [m for m in all_comp_mappings if m[0] in body_set]

    return _CodeClassificationStageResult(
        structural_code_files=structural_code_files,
        body_only_code_files=body_only_code_files,
        structural_additions=structural_additions,
        symbol_diffs=symbol_diffs,
        design_changes=design_changes,
        versions=versions,
        smap=smap,
        all_comp_mappings=all_comp_mappings,
        touched_components=touched_components,
        comp_mappings=comp_mappings,
        body_comp_mappings=body_comp_mappings,
    )


def _collect_active_delta_targets(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
) -> _ActiveDeltaTargetsStageResult:
    """Stage 2: Extract declared mutation targets from active deltas while excluding rejected/pre-applied ones."""
    if ctx.eidos_symlink_or_escape:
        return _ActiveDeltaTargetsStageResult(set(), set(), [], [], [], [])
    preexisting_applied_ids: set[str] = set()
    pref_low_d = ctx.eidos_rel_prefix.lower().strip("/")
    deltas_prefix_low = f"{pref_low_d}/deltas/" if pref_low_d else "deltas/"
    preexisting_candidates = [
        df
        for df in classification.delta_files
        if not (
            Path(str(df).replace("\\", "/")).name.lower() == "readme.md"
            or Path(str(df).replace("\\", "/")).name.startswith("_")
            or not Path(str(df).replace("\\", "/")).name.lower().endswith(".md")
        )
    ] + [
        p
        for p in classification.other_files
        if str(p).replace("\\", "/").lower().startswith(deltas_prefix_low) and str(p).lower().endswith(".adoc")
    ]
    for df in preexisting_candidates:
        old_pre, new_pre = ctx.fetch_versions(df)
        if str(df).lower().endswith(".adoc") and new_pre is not None:
            continue
        if old_pre is not None:
            old_fm_pre, _, _ = extract_frontmatter(old_pre)
            if isinstance(old_fm_pre, dict) and str(old_fm_pre.get("status", "")).strip().lower() == "applied":
                old_id = str(old_fm_pre.get("id", "")).strip().lower()
                if old_id:
                    preexisting_applied_ids.add(old_id)

    declared_delta_targets: set[str] = set()
    declared_delta_paths: set[str] = set()
    active_delta_files: list[str] = []
    pre_apply_delta_files: list[str] = []
    newly_applied_deltas: list[tuple[str, str, str | None]] = []
    open_deltas_in_diff: list[tuple[str, str, str, str | None]] = []
    covers_unmapped_code = False

    for df in classification.delta_files:
        try:
            delta_rel = (
                Path(df).resolve().relative_to(ctx.repo_root).as_posix()
                if Path(df).is_absolute() and Path(df).resolve().is_relative_to(ctx.repo_root)
                else str(df).replace("\\", "/")
            )
            delta_name = Path(delta_rel).name
            if (
                delta_name.lower() == "readme.md"
                or delta_name.startswith("_")
                or not delta_name.lower().endswith(".md")
            ):
                continue
            delta_file = (
                (ctx.eval_root / delta_rel) if not Path(df).is_absolute() or ctx.snap_root is not None else Path(df)
            )
            model = None
            old_dc, new_dc = ctx.fetch_versions(df)
            if old_dc is not None and new_dc is None:
                continue
            if new_dc is not None:
                fm_head, _, _ = extract_frontmatter(new_dc)
                if isinstance(fm_head, dict):
                    with contextlib.suppress(ValueError, TypeError):
                        model = FrontmatterModel.model_validate(fm_head)
            if model is None and delta_file.exists():
                doc, _, _ = get_cached_spec_document(delta_file)
                if doc is not None:
                    model = doc.model
            if model is None or model.type != "delta/mutation":
                continue
            status = str(model.status or "proposed").strip().lower()
            if status in ("rejected", "deprecated", "superseded", "archived"):
                continue
            doc_id_str = str(model.id or "").strip()
            if status == "applied":
                if old_dc is not None:
                    old_fm, _, _ = extract_frontmatter(old_dc)
                    if isinstance(old_fm, dict) and str(old_fm.get("status", "")).strip().lower() == "applied":
                        continue
                if doc_id_str and doc_id_str.lower() in preexisting_applied_ids:
                    continue
                active_delta_files.append(df)
                newly_applied_deltas.append((delta_rel, doc_id_str or delta_rel, new_dc))
                continue

            if "archive" in Path(delta_rel).parts:
                continue
            active_delta_files.append(df)
            pre_apply_delta_files.append(df)
            if status in ("proposed", "in_review", "approved") and model.mutations:
                open_deltas_in_diff.append((delta_rel, doc_id_str or delta_rel, status, new_dc))
            from eidos.core.lifecycle.delta_verifier import resolve_delta_target_path

            for m in model.mutations:
                val = m.target
                if not val:
                    continue
                val_str = str(val).strip()
                if not val_str:
                    continue
                op = str(m.operation or "").strip().lower()
                declared_delta_targets.add(val_str.lower())
                if op == "add" and val_str.upper().startswith(("CNT-", "CMP-")):
                    covers_unmapped_code = True
                resolved_rel = resolve_delta_target_path(val_str, delta_rel, eidos_rel_prefix=ctx.eidos_rel_prefix)
                if resolved_rel is not None:
                    norm_p = resolved_rel
                    norm_low = norm_p.lower()
                    declared_delta_paths.add(norm_low)
                    if _is_system_level_spec(norm_p, ctx.system_spec_paths) or (
                        op == "add"
                        and (
                            "/architecture/containers/" in f"/{norm_low.strip('/')}"
                            or "/architecture/components/" in f"/{norm_low.strip('/')}"
                        )
                    ):
                        covers_unmapped_code = True
                    pref_low = ctx.eidos_rel_prefix.lower().strip("/")
                    eidos_rel = (
                        norm_p[len(pref_low) + 1 :] if pref_low and norm_low.startswith(f"{pref_low}/") else norm_p
                    )
                    eidos_rel_low = eidos_rel.lower()
                    declared_delta_paths.add(eidos_rel_low)
                    found_target_doc = False
                    if not ctx.effective_uncommitted:
                        rel_cands = [norm_p] if norm_p == eidos_rel else [norm_p, eidos_rel]
                        for rel_cand in rel_cands:
                            _, new_tc = ctx.fetch_versions(rel_cand)
                            if new_tc is not None:
                                fm_tc, _, _ = extract_frontmatter(new_tc)
                                if isinstance(fm_tc, dict) and fm_tc.get("id"):
                                    declared_delta_targets.add(str(fm_tc["id"]).strip().lower())
                                    found_target_doc = True
                                    break
                    if not found_target_doc:
                        for cand_p in (ctx.eval_root / norm_p, ctx.eval_eidos / eidos_rel):
                            if cand_p.is_file() and cand_p.suffix.lower() == ".md":
                                t_doc, _, _ = get_cached_spec_document(cand_p)
                                if t_doc is not None and t_doc.doc_id:
                                    declared_delta_targets.add(t_doc.doc_id.strip().lower())
                                    found_target_doc = True
                                break
                    if not found_target_doc and ctx.idx is not None:
                        for ent in ctx.idx.get_entities():
                            efp = str(ent.get("file_path", "")).replace("\\", "/").lower()
                            eid = str(ent.get("id", "")).strip().lower()
                            if eid and (efp in (norm_low, eidos_rel_low) or efp.endswith("/" + eidos_rel_low)):
                                declared_delta_targets.add(eid)
                                break
        except OSError:
            pass

    if pre_apply_delta_files and not covers_unmapped_code:
        covers_unmapped_code = _delta_targets_system_spec(ctx, declared_delta_targets)

    return _ActiveDeltaTargetsStageResult(
        declared_delta_targets=declared_delta_targets,
        declared_delta_paths=declared_delta_paths,
        active_delta_files=active_delta_files,
        pre_apply_delta_files=pre_apply_delta_files,
        newly_applied_deltas=newly_applied_deltas,
        open_deltas_in_diff=open_deltas_in_diff,
        covers_unmapped_code=covers_unmapped_code,
    )


def _evaluate_spec_code_coverage(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
    code_stage: _CodeClassificationStageResult,
    delta_stage: _ActiveDeltaTargetsStageResult,
) -> _SpecCoverageStageResult:
    """Stage 3: Evaluate scoped 1-hop spec coverage, unmapped code drift, and design subgraph drift."""
    has_pre_apply_deltas = len(delta_stage.pre_apply_delta_files) > 0
    declared_delta_targets = delta_stage.declared_delta_targets
    declared_delta_paths = delta_stage.declared_delta_paths
    code_changed = len(code_stage.structural_code_files) > 0

    uncovered_components: list[tuple[str, str, str]] = []
    uncovered_direct_components: list[tuple[str, str, str]] = []

    raw_ents = ctx.idx.get_entities() if ctx.idx is not None else ()
    design_entities = [
        e for e in raw_ents if str(e.get("type", "")).startswith("design/") and is_active_entity_status(e.get("status"))
    ]
    owners_by_file: dict[str, set[str]] = {}
    design_owner_mappings = list(code_stage.all_comp_mappings)
    mapped_design_files = {c for c, _, _ in design_owner_mappings}
    unowned_design_files = [f for f in code_stage.design_changes if f not in mapped_design_files]
    if unowned_design_files and not ctx.eidos_symlink_or_escape:
        extra_design_mappings = map_code_to_components(ctx.eval_eidos, unowned_design_files, repo_root=ctx.eval_root)
        design_owner_mappings += [(cf, cid, ctx.remap_path(str(sp))) for cf, cid, sp in extra_design_mappings]
    for cf, cid, _spath in design_owner_mappings:
        owners_by_file.setdefault(cf, set()).add(cid)

    design_subgraph_cache: dict[str, tuple[set[str], set[str], set[str]]] = {}

    def _design_subgraph_for(cf: str) -> tuple[set[str], set[str], set[str]]:
        if cf not in design_subgraph_cache:
            bound = _resolve_bound_design_ids(ctx.idx, cf, owners_by_file.get(cf, set()))
            if bound:
                d_paths, d_ids = _collect_design_subgraph(design_entities, bound, repo_root=ctx.eval_root)
                d_paths = {ctx.remap_path(dp) for dp in d_paths}
            else:
                d_paths, d_ids = set(), set()
            design_subgraph_cache[cf] = (bound, d_paths, d_ids)
        return design_subgraph_cache[cf]

    trivial_records: list[dict[str, Any]] = []
    spec_inspector = _SpecDiffInspector(
        ctx.eval_root,
        ctx.resolved_base_ref,
        ctx.head_ref,
        ctx.effective_uncommitted,
        merge_base=ctx.resolved_merge_base,
        versions_fn=ctx.fetch_versions,
    )

    if code_changed:
        for cf, cid, spath in code_stage.comp_mappings:
            allowed_paths, allowed_ids = _collect_1hop_spec_targets(
                ctx.idx, cf, cid, spath, system_spec_paths=ctx.system_spec_paths
            )
            allowed_paths = {ctx.remap_path(ap) for ap in allowed_paths}
            if cf in code_stage.design_changes or Path(cf).suffix.lower() in DESIGN_EXTS:
                _, d_paths, d_ids = _design_subgraph_for(cf)
                allowed_paths |= d_paths
                allowed_ids |= {i.lower() for i in d_ids}
            if has_pre_apply_deltas and (
                (declared_delta_targets & allowed_ids)
                or (declared_delta_paths & allowed_paths)
                or any(_path_in(dp, allowed_paths) for dp in declared_delta_paths)
            ):
                continue
            addition = code_stage.structural_additions.get(cf)
            effective_removed = (
                _filter_sibling_relocated_symbols(
                    addition.removed_symbol_names,
                    cf=cf,
                    cid=cid,
                    all_comp_mappings=code_stage.all_comp_mappings,
                    smap=code_stage.smap,
                    idx=ctx.idx,
                )
                if addition is not None and addition.removed_symbol_names
                else None
            )
            covered_by_spec, rejected_rule, rejected_specs = _spec_coverage_verdict(
                classification.spec_files,
                allowed_paths,
                allowed_ids,
                addition=addition,
                removed_symbol_names_override=effective_removed,
                owner_spec=str(spath),
                inspector=spec_inspector,
                system_spec_paths=ctx.system_spec_paths,
            )
            if rejected_rule and not any(r["file"] == cf for r in trivial_records):
                if rejected_rule == "stale_removed_symbol" and effective_removed:
                    additions_list = [f"removed '{s}'" for s in effective_removed]
                else:
                    additions_list = (
                        list(addition.reasons) if addition is not None else ["modified signature or public symbols"]
                    )
                trivial_records.append(
                    {
                        "file": cf,
                        "owner": ctx.remap_path(str(spath)),
                        "additions": additions_list,
                        "spec_files": sorted(ctx.remap_path(rs) for rs in rejected_specs),
                        "rule": rejected_rule,
                    }
                )
            if not covered_by_spec:
                (uncovered_components if has_pre_apply_deltas else uncovered_direct_components).append((cf, cid, spath))

    if ctx.effective_strict and code_stage.body_only_code_files and not classification.test_files:
        for cf, cid, spath in code_stage.body_comp_mappings:
            allowed_paths, allowed_ids = _collect_1hop_spec_targets(
                ctx.idx, cf, cid, spath, system_spec_paths=ctx.system_spec_paths
            )
            allowed_paths = {ctx.remap_path(ap) for ap in allowed_paths}
            if cf in code_stage.design_changes or Path(cf).suffix.lower() in DESIGN_EXTS:
                _, d_paths, d_ids = _design_subgraph_for(cf)
                allowed_paths |= d_paths
                allowed_ids |= {i.lower() for i in d_ids}
            if has_pre_apply_deltas and (
                (declared_delta_targets & allowed_ids)
                or (declared_delta_paths & allowed_paths)
                or any(_path_in(dp, allowed_paths) for dp in declared_delta_paths)
            ):
                continue
            covered_by_spec, rejected_rule, rejected_specs = _spec_coverage_verdict(
                classification.spec_files,
                allowed_paths,
                allowed_ids,
                addition=None,
                owner_spec=str(spath),
                inspector=spec_inspector,
                system_spec_paths=ctx.system_spec_paths,
            )
            if rejected_rule and not any(r["file"] == cf for r in trivial_records):
                trivial_records.append(
                    {
                        "file": cf,
                        "owner": ctx.remap_path(str(spath)),
                        "additions": ["modified implementation body (--strict)"],
                        "spec_files": sorted(ctx.remap_path(rs) for rs in rejected_specs),
                        "rule": rejected_rule,
                    }
                )
            if not covered_by_spec:
                (uncovered_components if has_pre_apply_deltas else uncovered_direct_components).append((cf, cid, spath))

    mapped_files = {c for c, _, _ in code_stage.all_comp_mappings}
    unmapped_candidates = (
        [*code_stage.structural_code_files, *(code_stage.body_only_code_files if not classification.test_files else ())]
        if ctx.effective_strict
        else code_stage.structural_code_files
    )
    unmapped_code_files = [cf for cf in unmapped_candidates if cf not in mapped_files]

    changed_sys_specs = [s for s in classification.spec_files if _is_system_level_spec(s, ctx.system_spec_paths)]
    system_spec_substantively_updated = any(spec_inspector.is_substantive(s) for s in changed_sys_specs)
    arch_or_system_substantively_updated = system_spec_substantively_updated or any(
        (
            "/architecture/containers/" in f"/{s.replace(chr(92), '/').lower().strip('/')}"
            or "/architecture/components/" in f"/{s.replace(chr(92), '/').lower().strip('/')}"
        )
        and spec_inspector.is_substantive(s)
        for s in classification.spec_files
    )
    uncovered_unmapped_code: list[str] = []
    if not (system_spec_substantively_updated or (has_pre_apply_deltas and delta_stage.covers_unmapped_code)):
        for ucf in unmapped_code_files:
            old_uc, new_uc = code_stage.versions.get(ucf, (None, None))
            is_deleted = old_uc is not None and new_uc is None
            if is_deleted and arch_or_system_substantively_updated:
                continue
            uncovered_unmapped_code.append(ucf)
            if changed_sys_specs and not any(r["file"] == ucf for r in trivial_records):
                addition = code_stage.structural_additions.get(ucf)
                additions_list = list(addition.reasons) if addition is not None else ["modified unmapped code file"]
                trivial_records.append(
                    {
                        "file": ucf,
                        "owner": changed_sys_specs[0],
                        "additions": additions_list,
                        "spec_files": sorted(changed_sys_specs),
                        "rule": "trivial_spec_diff",
                    }
                )
    unmapped_drift = bool(uncovered_unmapped_code)

    uncovered_design: list[tuple[str, str, list[str], list[str]]] = []
    for cf, (cat, reasons) in sorted(code_stage.design_changes.items()):
        bound, d_paths, d_ids = _design_subgraph_for(cf)
        if not bound:
            continue
        satisfying_paths = set(d_paths)
        satisfying_ids = {i.lower() for i in d_ids}
        matching_design_specs = [s for s in classification.spec_files if _path_in(s, satisfying_paths)]
        covered = any(spec_inspector.is_substantive(s) for s in matching_design_specs)
        if not covered and has_pre_apply_deltas:
            covered = bool(
                (declared_delta_targets & satisfying_ids)
                or (declared_delta_paths & satisfying_paths)
                or any(_path_in(dp, satisfying_paths) for dp in declared_delta_paths)
            )
        if not covered:
            uncovered_design.append((cf, cat, reasons, sorted(bound)))
            if matching_design_specs and not any(r["file"] == cf for r in trivial_records):
                trivial_records.append(
                    {
                        "file": cf,
                        "owner": matching_design_specs[0],
                        "additions": list(reasons) if reasons else [f"modified {cat}"],
                        "spec_files": sorted(matching_design_specs),
                        "rule": "trivial_spec_diff",
                    }
                )
    design_drift = bool(uncovered_design)
    frontend_code_files = [cf for cf, _, _, _ in uncovered_design]

    return _SpecCoverageStageResult(
        uncovered_components=uncovered_components,
        uncovered_direct_components=uncovered_direct_components,
        uncovered_unmapped_code=uncovered_unmapped_code,
        unmapped_drift=unmapped_drift,
        uncovered_design=uncovered_design,
        design_drift=design_drift,
        frontend_code_files=frontend_code_files,
        trivial_records=trivial_records,
    )


def _semver_key(raw_v: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.match((raw_v or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def _verify_newly_applied_deltas(
    ctx: DriftEvalContext,
    validation_report: ValidationReport,
    newly_applied_deltas: list[tuple[str, str, str | None]],
) -> bool:
    """Verify newly applied SpecDeltas against eval_eidos, waiving superseded stacked versions and later-delta renames."""

    def _verify_delta_in_eval(df_rel: str, delta_id_str: str, new_dc_val: str | None) -> tuple[bool, str, Any]:
        delta_eval_path = ctx.eval_root / df_rel
        temp_written = False
        try:
            if not delta_eval_path.is_file() and new_dc_val is not None and ctx.snap_root is not None:
                delta_eval_path.parent.mkdir(parents=True, exist_ok=True)
                delta_eval_path.write_text(new_dc_val, encoding="utf-8")
                temp_written = True
            lookup_ref = str(delta_eval_path) if delta_eval_path.is_file() else delta_id_str
            return verify_delta_mutations(
                ctx.eval_eidos,
                lookup_ref,
                git_repo_root=ctx.git_root,
                snapshot_root=ctx.snap_root,
                git_sub_prefix=ctx.git_sub_prefix,
                head_ref=ctx.head_ref if not ctx.effective_uncommitted else "HEAD",
                base_ref=(ctx.resolved_merge_base or ctx.resolved_base_ref) if not ctx.effective_uncommitted else None,
            )
        finally:
            if temp_written:
                with contextlib.suppress(OSError):
                    delta_eval_path.unlink(missing_ok=True)

    canon_id_map: dict[str, str] = {}
    specs_by_id: dict[str, tuple[Path, str, dict[str, Any]]] = {}
    child_to_owner: dict[str, str] = {}
    pref_low_v = ctx.eidos_rel_prefix.lower().strip("/")
    for vdoc in validation_report.documents:
        vid = str(vdoc.doc_id or "").strip()
        if not vid:
            continue
        canon_id_map[vid.upper()] = vid
        specs_by_id[vid] = (vdoc.file_path, str(vdoc.doc_type or ""), dict(vdoc.frontmatter or {}))
        if vdoc.doc_type != "delta/mutation":
            for inv in vdoc.model.all_invariants():
                if inv.id:
                    child_to_owner[str(inv.id).strip().upper()] = vid.upper()
            for dec in vdoc.model.all_decisions():
                if dec.id:
                    child_to_owner[str(dec.id).strip().upper()] = vid.upper()
        vfp = vdoc.file_path
        try:
            vrel = vfp.resolve().relative_to(ctx.eval_root.resolve()).as_posix()
        except ValueError:
            vrel = ctx.remap_path(vfp.as_posix()).replace("\\", "/")
        vrel_low = normalize_rel_path(vrel).lower()
        if vrel_low:
            canon_id_map[vrel_low] = vid
            if pref_low_v and vrel_low.startswith(f"{pref_low_v}/"):
                canon_id_map[vrel_low[len(pref_low_v) + 1 :]] = vid

    def _canon_delta_target(
        raw_target: str,
        delta_rel: str = "",
        extra_canon: dict[str, str] | None = None,
    ) -> str:
        return _canonicalize_delta_target(raw_target, canon_id_map, pref_low_v, delta_rel, extra_canon)

    def _load_delta_declared_mutations(df_rel_val: str, new_dc_val: str | None) -> list[dict[str, Any]]:
        fm_d = None
        if new_dc_val is not None:
            fm_d, _, _ = extract_frontmatter(new_dc_val)
        elif (ctx.eval_root / df_rel_val).is_file():
            with contextlib.suppress(OSError):
                fm_d, _, _ = extract_frontmatter((ctx.eval_root / df_rel_val).read_text(encoding="utf-8"))
        if isinstance(fm_d, dict) and isinstance(fm_d.get("mutations"), list):
            return [m for m in fm_d["mutations"] if isinstance(m, dict)]
        return []

    applied_verifications: list[tuple[str, str, str | None, bool, str, Any, list[dict[str, Any]]]] = [
        (
            df_rel,
            delta_id_str,
            new_dc_val,
            *_verify_delta_in_eval(df_rel, delta_id_str, new_dc_val),
            _load_delta_declared_mutations(df_rel, new_dc_val),
        )
        for df_rel, delta_id_str, new_dc_val in newly_applied_deltas
    ]

    verified_target_versions: dict[str, set[str]] = {}
    if len(applied_verifications) > 1:
        for _df_rel, _did, _new_dc_val, _ok_ver, _vmsg, ver_rep, decl_muts in applied_verifications:
            if ver_rep is None:
                continue
            for m_idx, vm in enumerate(ver_rep.mutations):
                if not vm.verified or m_idx >= len(decl_muts):
                    continue
                m_decl = decl_muts[m_idx]
                exp_obj = m_decl.get("expect")
                exp_fm = exp_obj.get("frontmatter") if isinstance(exp_obj, dict) else None
                if isinstance(exp_fm, dict) and isinstance(exp_fm.get("version"), str):
                    canon_t = _canon_delta_target(str(m_decl.get("target") or vm.target), _df_rel)
                    if canon_t:
                        verified_target_versions.setdefault(canon_t.upper(), set()).add(exp_fm["version"].strip())

    def _eval_at_head_with_semver_waiver(
        ver_rep: Any, decl_muts: list[dict[str, Any]], df_rel_val: str
    ) -> list[tuple[int, Any, str]]:
        failed_muts = [(idx_m, m) for idx_m, m in enumerate(ver_rep.mutations) if not m.verified]
        unresolved: list[tuple[int, Any, str]] = []
        for idx_m, fm_item in failed_muts:
            reason_raw = (fm_item.failure_reason or "").strip()
            m_vf = _VER_FAIL_RE.match(reason_raw)
            waived = False
            recheck_err = ""
            if m_vf and verified_target_versions and idx_m < len(decl_muts):
                exp_v, act_v = m_vf.group(1).strip(), m_vf.group(2).strip()
                exp_t, act_t = _semver_key(exp_v), _semver_key(act_v)
                canon_t = _canon_delta_target(str(fm_item.target), df_rel_val)
                if (
                    exp_t is not None
                    and act_t is not None
                    and act_t > exp_t
                    and act_v in verified_target_versions.get(canon_t.upper(), set())
                ):
                    m_decl_copy = dict(decl_muts[idx_m])
                    orig_exp = m_decl_copy.get("expect")
                    if isinstance(orig_exp, dict):
                        exp_copy = dict(orig_exp)
                        orig_fm = exp_copy.get("frontmatter")
                        if isinstance(orig_fm, dict):
                            fm_copy = dict(orig_fm)
                            fm_copy["version"] = act_v
                            exp_copy["frontmatter"] = fm_copy
                        m_decl_copy["expect"] = exp_copy
                    recheck_diags: list[str] = []
                    t_file = specs_by_id[canon_t][0] if canon_t in specs_by_id else None
                    recheck_ok = _evaluate_declarative_postcondition(
                        m_decl_copy,
                        canon_t,
                        specs_by_id,
                        {},
                        target_file=t_file,
                        diagnostics=recheck_diags,
                    )
                    if recheck_ok is True:
                        waived = True
                    elif recheck_diags:
                        recheck_err = recheck_diags[0]
            if not waived:
                reason = recheck_err or fm_item.failure_reason or fm_item.details or fm_item.status
                unresolved.append((idx_m, fm_item, reason))
        return unresolved

    initial_unresolved: list[list[tuple[int, Any, str]] | None] = []
    any_unresolved = False
    for df_rel_i, _did, _new_dc_val, ok_ver, _ver_msg, ver_rep, decl_muts in applied_verifications:
        if ok_ver and (ver_rep is None or ver_rep.is_verified):
            initial_unresolved.append([])
        elif ver_rep is not None:
            unres = _eval_at_head_with_semver_waiver(ver_rep, decl_muts, df_rel_i)
            initial_unresolved.append(unres)
            if unres or not ver_rep.mutations:
                any_unresolved = True
        else:
            initial_unresolved.append(None)
            any_unresolved = True

    # For multi-commit ranges with stacked applied deltas, verify earlier deltas whose targets were
    # subsequently modified by a later verified applied delta at their own apply commit (fail-closed).
    range_base = (ctx.resolved_merge_base or ctx.resolved_base_ref) if not ctx.effective_uncommitted else None
    head_sha = ""
    commit_order: dict[str, int] = {}
    apply_commits: dict[int, tuple[str, str, int]] = {}
    if any_unresolved and len(applied_verifications) > 1 and range_base and ctx.git_root is not None:
        head_sha, commit_order = _resolve_range_commit_order(ctx.git_root, range_base, ctx.head_ref)
        if len(commit_order) > 1 and head_sha:
            for idx_av, (df_rel, delta_id_val, _ndc, _ok, _vmsg, _vr, _dm) in enumerate(applied_verifications):
                git_rel = f"{ctx.git_sub_prefix}/{df_rel}" if ctx.git_sub_prefix else df_rel
                found_ac = _find_delta_apply_commit(
                    ctx.git_root, range_base, head_sha, git_rel, commit_order, delta_id=delta_id_val
                )
                if found_ac is not None:
                    apply_commits[idx_av] = (found_ac[0], found_ac[1], commit_order[found_ac[0]])

    # Process HEAD-passing deltas first, then remaining deltas newest -> oldest (fail-closed -1 when apply commit missing).
    ordered_indices = sorted(
        range(len(applied_verifications)),
        key=lambda idx_av: (
            1
            if initial_unresolved[idx_av] == []
            and (
                applied_verifications[idx_av][3]
                or (applied_verifications[idx_av][5] is not None and applied_verifications[idx_av][5].mutations)
            )
            else 0,
            apply_commits[idx_av][2] if idx_av in apply_commits else -1,
        ),
        reverse=True,
    )
    verified_superseding_targets: dict[str, list[tuple[str, bool]]] = {}
    anc_cache: dict[tuple[str, str], bool] = {}
    commit_snap_cache: dict[str, Any] = {}
    snap_alias_cache: dict[str, tuple[dict[str, str], dict[str, str]]] = {}
    applied_delta_drift = False

    def _record_verified_targets(
        ver_rep: Any,
        decl_muts: list[dict[str, Any]],
        df_rel_val: str,
        commit_sha: str,
        verified_at_head: bool,
        extra_canon: dict[str, str] | None = None,
        extra_child_owner: dict[str, str] | None = None,
    ) -> None:
        if ver_rep is None or not commit_sha:
            return
        for m_idx, vm in enumerate(ver_rep.mutations):
            raw_t = str(decl_muts[m_idx].get("target") or vm.target) if m_idx < len(decl_muts) else str(vm.target)
            canon_t = _canon_delta_target(raw_t, df_rel_val, extra_canon).upper()
            mut_at_head = bool(verified_at_head or getattr(vm, "verified", False))
            if canon_t:
                verified_superseding_targets.setdefault(canon_t, []).append((commit_sha, mut_at_head))
                owner_up = child_to_owner.get(canon_t) or (extra_child_owner or {}).get(canon_t, "")
                if owner_up:
                    verified_superseding_targets.setdefault(owner_up, []).append((commit_sha, mut_at_head))

    def _target_superseded(
        raw_t: str,
        df_rel_val: str,
        apply_sha: str,
        extra_canon: dict[str, str] | None = None,
        extra_child_owner: dict[str, str] | None = None,
    ) -> bool:
        if ctx.git_root is None:
            return False
        canon_t = _canon_delta_target(raw_t, df_rel_val, extra_canon).upper()
        owner_up = child_to_owner.get(canon_t) or (extra_child_owner or {}).get(canon_t, "")
        candidate_keys = [k for k in (canon_t, owner_up) if k]
        if extra_canon and candidate_keys:
            wanted_ids = set(candidate_keys)
            for alias_k, mapped_id in extra_canon.items():
                if str(mapped_id).upper() in wanted_ids:
                    alias_up = alias_k.upper()
                    if alias_up not in wanted_ids:
                        candidate_keys.append(alias_up)
                        wanted_ids.add(alias_up)
        for key in candidate_keys:
            for v_sha, v_at_head in verified_superseding_targets.get(key, ()):
                if not v_sha or v_sha == apply_sha:
                    continue
                if v_at_head:
                    if not _is_git_ancestor(ctx.git_root, v_sha, apply_sha, anc_cache):
                        return True
                elif _is_git_ancestor(ctx.git_root, apply_sha, v_sha, anc_cache):
                    return True
        return False

    try:
        for idx_av in ordered_indices:
            df_rel, delta_id_str, _new_dc_val, ok_ver, ver_msg, ver_rep, decl_muts = applied_verifications[idx_av]
            unres = initial_unresolved[idx_av]
            cur_sha = apply_commits[idx_av][0] if idx_av in apply_commits else ""

            if unres == [] and (ok_ver or (ver_rep is not None and ver_rep.mutations)):
                _record_verified_targets(ver_rep, decl_muts, df_rel, cur_sha, verified_at_head=True)
                continue

            if (
                unres
                and ver_rep is not None
                and idx_av in apply_commits
                and range_base
                and verified_superseding_targets
                and ctx.git_root is not None
                and apply_commits[idx_av][0] != head_sha
            ):
                apply_sha, path_at_sha, _apply_idx = apply_commits[idx_av]
                rel_at_apply = path_at_sha
                if ctx.git_sub_prefix and rel_at_apply.startswith(f"{ctx.git_sub_prefix}/"):
                    rel_at_apply = rel_at_apply[len(ctx.git_sub_prefix) + 1 :]
                eff_df_rel = rel_at_apply or df_rel
                superseded_indices = {
                    m_idx
                    for m_idx, fm_item, _reason in unres
                    if _target_superseded(str(fm_item.target), eff_df_rel, apply_sha)
                }
                head_unres = list(unres)
                unres, snap_canon, snap_child = _verify_delta_at_apply_commit(
                    ctx,
                    apply_sha=apply_sha,
                    path_at_sha=path_at_sha,
                    delta_id_str=delta_id_str,
                    df_rel=eff_df_rel,
                    range_base=range_base,
                    unres=unres,
                    decl_muts=decl_muts,
                    superseded_indices=superseded_indices,
                    target_superseded_fn=_target_superseded,
                    verify_fn=verify_delta_mutations,
                    commit_snap_cache=commit_snap_cache,
                    snap_alias_cache=snap_alias_cache,
                )
                if not unres:
                    _record_historical_replay_delta_warning(
                        validation_report, df_rel, ver_rep.delta_id, apply_sha, head_unres, remap_path=ctx.remap_path
                    )
                    _record_verified_targets(
                        ver_rep,
                        decl_muts,
                        eff_df_rel,
                        apply_sha,
                        verified_at_head=False,
                        extra_canon=snap_canon,
                        extra_child_owner=snap_child,
                    )
                    continue

            _record_unfulfilled_delta_errors(
                validation_report, df_rel, ver_rep, unres, ver_msg, remap_path=ctx.remap_path
            )
            applied_delta_drift = True
    finally:
        for snap_obj in commit_snap_cache.values():
            _cleanup_snapshot_tmpdir(snap_obj, ctx.eidos_rel_prefix)

    return applied_delta_drift


def _find_ready_to_apply_deltas(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
    validation_report: ValidationReport,
    open_deltas_in_diff: list[tuple[str, str, str, str | None]],
) -> list[dict[str, Any]]:
    """Detect diff-touched and spec-overlapping open SpecDeltas that are already 100% verified on disk."""
    schema_error_paths = tuple(validation_report.schema_errors.keys())
    candidate_open_deltas: list[tuple[str, str, str, str | None]] = []
    seen_open_delta_keys: set[str] = set()
    for df_rel, delta_id_str, delta_status, new_dc_val in open_deltas_in_diff:
        norm_path_key = normalize_rel_path(df_rel).lower()
        id_key = delta_id_str.strip().lower()
        if norm_path_key in seen_open_delta_keys or (id_key and id_key in seen_open_delta_keys):
            continue
        seen_open_delta_keys.add(norm_path_key)
        if id_key:
            seen_open_delta_keys.add(id_key)
        candidate_open_deltas.append((df_rel, delta_id_str, delta_status, new_dc_val))

    if classification.spec_files and ctx.eval_eidos.exists() and not ctx.eidos_symlink_or_escape:
        pref_low = ctx.eidos_rel_prefix.lower().strip("/")
        touched_spec_keys: set[str] = set()
        for sf in classification.spec_files:
            norm_sf = normalize_rel_path(str(sf)).lower()
            if not norm_sf:
                continue
            touched_spec_keys.add(norm_sf)
            if pref_low and norm_sf.startswith(f"{pref_low}/"):
                touched_spec_keys.add(norm_sf[len(pref_low) + 1 :])
            old_sc, new_sc = ctx.fetch_versions(sf)
            for raw_sc in (new_sc, old_sc):
                if not raw_sc:
                    continue
                fm_sc, _, _ = extract_frontmatter(raw_sc)
                if not isinstance(fm_sc, dict):
                    continue
                sc_id = str(fm_sc.get("id") or "").strip().lower()
                if sc_id:
                    touched_spec_keys.add(sc_id)
                invs_raw = fm_sc.get("invariants")
                invs_sc = list(invs_raw) if isinstance(invs_raw, list) else []
                tech_sc = fm_sc.get("technical")
                if isinstance(tech_sc, dict) and isinstance(tech_sc.get("invariants"), list):
                    invs_sc.extend(tech_sc["invariants"])
                for inv_item in invs_sc:
                    if isinstance(inv_item, dict) and inv_item.get("id"):
                        touched_spec_keys.add(str(inv_item["id"]).strip().lower())

        for doc in validation_report.documents:
            if doc.doc_type != "delta/mutation":
                continue
            d_status = str(doc.frontmatter.get("status") or "proposed").strip().lower()
            if d_status not in ("proposed", "in_review", "approved"):
                continue
            d_muts = doc.model.mutations if doc.model is not None else []
            if not d_muts:
                continue
            doc_fp = doc.file_path
            if not doc_fp.is_absolute():
                d_rel = normalize_rel_path(doc_fp.as_posix())
            else:
                resolved_fp = doc_fp.resolve()
                if resolved_fp.is_relative_to(ctx.eval_root):
                    d_rel = resolved_fp.relative_to(ctx.eval_root).as_posix()
                elif resolved_fp.is_relative_to(ctx.repo_root):
                    d_rel = resolved_fp.relative_to(ctx.repo_root).as_posix()
                else:
                    d_rel = ctx.remap_path(str(doc_fp)).replace("\\", "/")
            if "archive" in Path(d_rel).parts:
                continue
            d_id = str(doc.doc_id or d_rel).strip()
            norm_path_key = normalize_rel_path(d_rel).lower()
            id_key = d_id.lower()
            if norm_path_key in seen_open_delta_keys or (id_key and id_key in seen_open_delta_keys):
                continue
            from eidos.core.lifecycle.delta_verifier import resolve_delta_target_path

            overlaps = False
            for m in d_muts:
                raw_t = str(m.target or "").strip()
                if not raw_t:
                    continue
                resolved_rel = resolve_delta_target_path(raw_t, d_rel, eidos_rel_prefix=ctx.eidos_rel_prefix)
                if resolved_rel is not None:
                    res_low = resolved_rel.lower()
                    eidos_rel = (
                        res_low[len(pref_low) + 1 :] if pref_low and res_low.startswith(f"{pref_low}/") else res_low
                    )
                    if res_low in touched_spec_keys or eidos_rel in touched_spec_keys:
                        overlaps = True
                        break
                t_norm = normalize_rel_path(raw_t).lower()
                if t_norm and (
                    t_norm in touched_spec_keys or (pref_low and f"{pref_low}/{t_norm}" in touched_spec_keys)
                ):
                    overlaps = True
                    break
            if overlaps:
                seen_open_delta_keys.add(norm_path_key)
                if id_key:
                    seen_open_delta_keys.add(id_key)
                candidate_open_deltas.append((d_rel, d_id, d_status, None))

    ready_to_apply_deltas: list[dict[str, Any]] = []
    for df_rel, delta_id_str, delta_status, new_dc_val in candidate_open_deltas:
        delta_eval_path = ctx.eval_root / df_rel
        temp_written = False
        try:
            if not delta_eval_path.is_file() and new_dc_val is not None and ctx.snap_root is not None:
                delta_eval_path.parent.mkdir(parents=True, exist_ok=True)
                delta_eval_path.write_text(new_dc_val, encoding="utf-8")
                temp_written = True
            lookup_ref = str(delta_eval_path) if delta_eval_path.is_file() else delta_id_str
            ready_item = is_delta_ready_to_apply(
                ctx.eval_eidos,
                lookup_ref,
                delta_rel_path=df_rel,
                delta_status=delta_status,
                schema_error_paths=schema_error_paths,
                git_repo_root=ctx.git_root,
                snapshot_root=ctx.snap_root,
                git_sub_prefix=ctx.git_sub_prefix,
                head_ref=ctx.head_ref if not ctx.effective_uncommitted else "HEAD",
                base_ref=(ctx.resolved_merge_base or ctx.resolved_base_ref) if not ctx.effective_uncommitted else None,
            )
        finally:
            if temp_written:
                with contextlib.suppress(OSError):
                    delta_eval_path.unlink(missing_ok=True)
        if ready_item is not None:
            ready_to_apply_deltas.append(ready_item)
    ready_to_apply_deltas.sort(key=lambda item: (str(item["id"]), str(item["path"])))
    return ready_to_apply_deltas


def _run_validation_applied_deltas_and_onboarding(
    ctx: DriftEvalContext,
    classification: ChangedFilesClassification,
    delta_stage: _ActiveDeltaTargetsStageResult,
    *,
    boundaries_only: bool = False,
    filter_boundary_records_fn: Any = None,
) -> _ValidationAndDeltasStageResult:
    """Stage 4: Run spec validation, import boundaries, applied/ready delta checks, and onboarding governance."""
    if ctx.eidos_symlink_or_escape:
        validation_report = ValidationReport()
    else:
        eval_ws = ctx.build_eval_workspace()
        validator = SpecValidator()
        validation_report = validator.validate_directory(
            ctx.eval_eidos,
            check_import_boundaries=False,
            repo_config=(
                ctx.eval_config
                if (ctx.repo_config_override is None and ctx.eval_config_errors)
                else ctx.repo_config_override
            ),
            workspace=eval_ws,
            boundaries_only=boundaries_only,
        )
        ctx.remap_validation_report(validation_report)

    if ctx.eval_config_errors:
        cfg_err_key = f"{ctx.eidos_rel_prefix}/eidos.yaml" if ctx.eidos_rel_prefix else "eidos.yaml"
        existing_cfg_keys = [
            k for k in validation_report.schema_errors if k == "eidos.yaml" or k.endswith("/eidos.yaml")
        ]
        target_cfg_key = existing_cfg_keys[0] if existing_cfg_keys else cfg_err_key
        cfg_bucket = validation_report.schema_errors.setdefault(target_cfg_key, [])
        for em in ctx.eval_config_errors:
            remapped_em = ctx.remap_path(em)
            if remapped_em not in cfg_bucket:
                cfg_bucket.append(remapped_em)

    boundary_check_sev = "error" if boundaries_only else ctx.eval_config.drift.checks.import_boundaries
    if boundary_check_sev == "off" or not ctx.eval_eidos.exists() or ctx.eidos_symlink_or_escape:
        boundary_violations: list[dict[str, Any]] = []
        ratchet_shrink_candidates: list[dict[str, Any]] = []
        boundary_drift = False
    else:
        raw_boundary_violations, raw_shrink_candidates = evaluate_import_boundaries(
            ctx.eval_eidos,
            repo_root=ctx.eval_root,
            documents=validation_report.documents,
            git_repo_root=ctx.snap_git_root,
            source_ref=ctx.snap_source_ref,
        )
        remapped_boundary_violations = ctx.remap_boundary_records(raw_boundary_violations)
        ratchet_shrink_candidates = ctx.remap_boundary_records(raw_shrink_candidates)
        _ = filter_boundary_records_fn
        if boundary_check_sev == "warn":
            for v in remapped_boundary_violations:
                msg = format_boundary_violation_message(v, max_evidence=3)
                if msg not in validation_report.warnings:
                    validation_report.warnings.append(msg)
            boundary_violations = []
            boundary_drift = False
        else:
            boundary_violations = remapped_boundary_violations
            boundary_drift = bool(boundary_violations)

    if ctx.eidos_symlink_or_escape or boundaries_only:
        applied_delta_drift = False
        ready_to_apply_deltas = []
        onboarding_drift = False
    else:
        applied_delta_drift = _verify_newly_applied_deltas(ctx, validation_report, delta_stage.newly_applied_deltas)
        ready_to_apply_deltas = _find_ready_to_apply_deltas(
            ctx, classification, validation_report, delta_stage.open_deltas_in_diff
        )
        onboarding_drift = _validate_onboarding_governance(
            onboarding_files=classification.onboarding_files,
            repo_root=ctx.repo_root,
            eval_root=ctx.eval_root,
            effective_uncommitted=ctx.effective_uncommitted,
            fetch_versions_fn=ctx.fetch_versions,
            validation_report=validation_report,
        )

    return _ValidationAndDeltasStageResult(
        validation_report=validation_report,
        boundary_violations=boundary_violations,
        ratchet_shrink_candidates=ratchet_shrink_candidates,
        boundary_drift=boundary_drift,
        applied_delta_drift=applied_delta_drift,
        ready_to_apply_deltas=ready_to_apply_deltas,
        onboarding_drift=onboarding_drift,
    )


def _run_invariant_traceability(ctx: DriftEvalContext) -> _InvariantTraceabilityStageResult:
    """Stage 5: Verify invariant static test bindings and detect orphan invariants in the evaluated tree."""
    if ctx.eidos_symlink_or_escape:
        return _InvariantTraceabilityStageResult(invariants=[], uncovered_invariants=[], orphan_invariants=[])

    cached_tests = _load_or_update_test_binding_cache(
        ctx.eval_root,
        eidos_dir=ctx.eval_eidos,
        repo_config=ctx.eval_config,
        git_repo_root=ctx.snap_git_root,
        source_ref=ctx.snap_source_ref,
    )
    invariants = extract_invariants_and_verify(
        ctx.eval_eidos,
        ctx.eval_root,
        cached_tests=cached_tests,
        repo_config=ctx.eval_config,
        git_repo_root=ctx.snap_git_root,
        source_ref=ctx.snap_source_ref,
    )
    for inv in invariants:
        inv.spec_path = ctx.remap_path(inv.spec_path)
    uncovered_invariants = [inv for inv in invariants if not inv.has_test_coverage]
    raw_orphans = detect_orphan_invariants(
        ctx.eval_root,
        {inv.invariant_id for inv in invariants},
        eidos_dir=ctx.eval_eidos,
        cached_tests=cached_tests,
        repo_config=ctx.eval_config,
        git_repo_root=ctx.snap_git_root,
        source_ref=ctx.snap_source_ref,
    )
    orphan_invariants = [(oid, ctx.remap_path(loc)) for oid, loc in raw_orphans]
    return _InvariantTraceabilityStageResult(
        invariants=invariants,
        uncovered_invariants=uncovered_invariants,
        orphan_invariants=orphan_invariants,
    )
