"""SpecDelta drift-stage extraction, newly applied delta verification, and ready-to-apply detection."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eidos.core.index.graph.storage import get_cached_spec_document
from eidos.core.lifecycle.delta_engine import is_delta_ready_to_apply, verify_delta_mutations
from eidos.core.lifecycle.delta_verifier import _evaluate_declarative_postcondition, resolve_delta_target_path
from eidos.core.spec.models import FrontmatterModel, ValidationReport
from eidos.core.spec.parser import extract_frontmatter
from eidos.core.workspace.project import normalize_rel_path
from eidos.core.workspace.safe_fs import safe_unlink, safe_write_text
from eidos.vcs.cross_layer import _delta_targets_system_spec
from eidos.vcs.diff import ChangedFilesClassification
from eidos.vcs.report import _record_historical_replay_delta_warning, _record_unfulfilled_delta_errors
from eidos.vcs.snapshot import (
    DriftEvalContext,
    _canonicalize_delta_target,
    _cleanup_snapshot_tmpdir,
    _find_delta_apply_commit,
    _is_git_ancestor,
    _resolve_range_commit_order,
    _verify_delta_at_apply_commit,
)
from eidos.vcs.structural import _is_system_level_spec

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_VER_FAIL_RE = re.compile(r"^frontmatter\.version expected '([^']+)', got '([^']+)'$")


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


@contextlib.contextmanager
def _staged_snapshot_delta_ref(
    ctx: DriftEvalContext,
    df_rel: str,
    delta_id_str: str,
    new_dc_val: str | None,
) -> Generator[str, None, None]:
    """Materialize an in-memory snapshot delta blob inside ``ctx.eval_root`` when absent on disk."""
    delta_eval_path = ctx.eval_root / df_rel
    temp_written = False
    try:
        if not delta_eval_path.is_file() and new_dc_val is not None and ctx.snap_root is not None:
            safe_write_text(delta_eval_path, new_dc_val, root=ctx.eval_root, encoding="utf-8")
            temp_written = True
        lookup_ref = str(delta_eval_path) if delta_eval_path.is_file() else delta_id_str
        yield lookup_ref
    finally:
        if temp_written:
            with contextlib.suppress(OSError, ValueError):
                safe_unlink(delta_eval_path, root=ctx.eval_root, missing_ok=True)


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
        with _staged_snapshot_delta_ref(ctx, df_rel, delta_id_str, new_dc_val) as lookup_ref:
            return verify_delta_mutations(
                ctx.eval_eidos,
                lookup_ref,
                git_repo_root=ctx.git_root,
                snapshot_root=ctx.snap_root,
                git_sub_prefix=ctx.git_sub_prefix,
                head_ref=ctx.head_ref if not ctx.effective_uncommitted else "HEAD",
                base_ref=(ctx.resolved_merge_base or ctx.resolved_base_ref) if not ctx.effective_uncommitted else None,
            )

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
        with _staged_snapshot_delta_ref(ctx, df_rel, delta_id_str, new_dc_val) as lookup_ref:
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
        if ready_item is not None:
            ready_to_apply_deltas.append(ready_item)
    ready_to_apply_deltas.sort(key=lambda item: (str(item["id"]), str(item["path"])))
    return ready_to_apply_deltas
