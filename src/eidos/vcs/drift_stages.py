"""Typed pipeline stages for drift detection bound to an immutable DriftEvalContext."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.ast_diff import DESIGN_EXTS, STYLE_EXTS, classify_design_changes, has_structural_changes
from eidos.core.index.graph.storage import is_active_entity_status
from eidos.core.spec.boundary_validator import evaluate_import_boundaries, format_boundary_violation_message
from eidos.core.spec.models import ValidationReport
from eidos.core.spec.validator import SpecValidator
from eidos.vcs.diff import ChangedFilesClassification, map_code_to_components
from eidos.vcs.drift_deltas import (
    _SEMVER_RE as _SEMVER_RE,
)
from eidos.vcs.drift_deltas import (
    _VER_FAIL_RE as _VER_FAIL_RE,
)
from eidos.vcs.drift_deltas import (
    _ActiveDeltaTargetsStageResult as _ActiveDeltaTargetsStageResult,
)
from eidos.vcs.drift_deltas import (
    _collect_active_delta_targets as _collect_active_delta_targets,
)
from eidos.vcs.drift_deltas import (
    _find_ready_to_apply_deltas as _find_ready_to_apply_deltas,
)
from eidos.vcs.drift_deltas import (
    _semver_key as _semver_key,
)
from eidos.vcs.drift_deltas import (
    _verify_newly_applied_deltas as _verify_newly_applied_deltas,
)
from eidos.vcs.invariants import (
    InvariantTrace,
    _load_or_update_test_binding_cache,
    detect_orphan_invariants,
    extract_invariants_and_verify,
)
from eidos.vcs.snapshot import DriftEvalContext, _validate_onboarding_governance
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
