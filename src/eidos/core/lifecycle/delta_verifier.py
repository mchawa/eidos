"""Stateless Git-baseline and declarative expect: post-condition verifier for SpecDeltas (CMP-DELTA-ENGINE)."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from pathlib import Path
from typing import Any

from eidos.core.lifecycle.catalog import _build_spec_catalog_with_invariants
from eidos.core.lifecycle.delta_baseline import (
    _EIDOS_ROOT_SPEC_FILES as _EIDOS_ROOT_SPEC_FILES,
)
from eidos.core.lifecycle.delta_baseline import (
    _EIDOS_TOP_DIRS as _EIDOS_TOP_DIRS,
)
from eidos.core.lifecycle.delta_baseline import (
    SUPPORTED_MUTATION_OPERATIONS as SUPPORTED_MUTATION_OPERATIONS,
)
from eidos.core.lifecycle.delta_baseline import (
    DeltaVerificationReport as DeltaVerificationReport,
)
from eidos.core.lifecycle.delta_baseline import (
    MutationVerificationItem as MutationVerificationItem,
)
from eidos.core.lifecycle.delta_baseline import (
    _digest_dict as _digest_dict,
)
from eidos.core.lifecycle.delta_baseline import (
    _digest_normalized_bytes as _digest_normalized_bytes,
)
from eidos.core.lifecycle.delta_baseline import (
    _extract_mutation_target as _extract_mutation_target,
)
from eidos.core.lifecycle.delta_baseline import (
    _git_rel_path as _git_rel_path,
)
from eidos.core.lifecycle.delta_baseline import (
    _inspect_delta_git_creation as _inspect_delta_git_creation,
)
from eidos.core.lifecycle.delta_baseline import (
    _is_shallow_git_repo as _is_shallow_git_repo,
)
from eidos.core.lifecycle.delta_baseline import (
    _lexical_eidos_rel_path as _lexical_eidos_rel_path,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_delta_lookup as _resolve_delta_lookup,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_git_baseline_sha as _resolve_git_baseline_sha,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_git_head_sha as _resolve_git_head_sha,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_git_repo_root as _resolve_git_repo_root,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_safe_spec_candidate as _resolve_safe_spec_candidate,
)
from eidos.core.lifecycle.delta_baseline import (
    _resolve_target_path_and_id as _resolve_target_path_and_id,
)
from eidos.core.lifecycle.delta_baseline import (
    normalize_delta_mutation as normalize_delta_mutation,
)
from eidos.core.lifecycle.delta_baseline import (
    resolve_delta_target_path as resolve_delta_target_path,
)
from eidos.core.lifecycle.delta_expectations import (
    _PROSE_EXPECT_FIELDS as _PROSE_EXPECT_FIELDS,
)
from eidos.core.lifecycle.delta_expectations import (
    _evaluate_declarative_postcondition as _evaluate_declarative_postcondition,
)
from eidos.core.lifecycle.delta_expectations import (
    _extract_decision_ids as _extract_decision_ids,
)
from eidos.core.lifecycle.delta_expectations import (
    _extract_expected_decision_ids as _extract_expected_decision_ids,
)
from eidos.core.lifecycle.delta_expectations import (
    _is_shallow_committed_delta as _is_shallow_committed_delta,
)
from eidos.core.lifecycle.delta_expectations import (
    _normalize_expect_spec as _normalize_expect_spec,
)
from eidos.core.lifecycle.delta_expectations import (
    _resolve_frontmatter_path as _resolve_frontmatter_path,
)
from eidos.core.lifecycle.delta_expectations import (
    _strip_spec_comments as _strip_spec_comments,
)
from eidos.core.lifecycle.delta_expectations import (
    _verify_modify_target_digest as _verify_modify_target_digest,
)
from eidos.core.spec.models import infer_entity_type_from_path, resolve_entity_prefix_meta
from eidos.core.spec.parser import parse_spec_file
from eidos.core.workspace.project import (
    _safe_is_file,
    _safe_resolve_or_none,
    find_git_root,
    find_repo_root,
    resolve_spec_and_repo_roots,
)

_logger = logging.getLogger(__name__)


def verify_delta_mutations(
    eidos_dir: Path,
    delta_id_or_path: str,
    *,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> tuple[bool, str, DeltaVerificationReport | None]:
    """Verify that all composable semantic mutations declared in a SpecDelta are fulfilled in living specifications."""
    file_path, amb_err = _resolve_delta_lookup(eidos_dir, delta_id_or_path)
    if amb_err:
        return False, amb_err, None

    if not file_path or not file_path.exists():
        return False, f"SpecDelta '{delta_id_or_path}' not found.", None

    doc = parse_spec_file(file_path)
    if doc.errors:
        return False, f"Failed to parse SpecDelta '{file_path}': {'; '.join(doc.errors)}", None
    if doc.doc_type != "delta/mutation":
        return False, f"Document at '{file_path}' is not a SpecDelta (type: {doc.doc_type}).", None

    raw_mutations = doc.frontmatter.get("mutations", [])
    if not isinstance(raw_mutations, list):
        bad_report = DeltaVerificationReport(
            delta_id=doc.doc_id,
            delta_file=file_path,
            total_mutations=0,
            verified_count=0,
            is_verified=False,
            mutations=[],
        )
        return (
            False,
            f"SpecDelta '{doc.doc_id}' declares malformed 'mutations' (expected a list, got {type(raw_mutations).__name__}).",
            bad_report,
        )
    if not raw_mutations:
        empty_report = DeltaVerificationReport(
            delta_id=doc.doc_id,
            delta_file=file_path,
            total_mutations=0,
            verified_count=0,
            is_verified=False,
            mutations=[],
        )
        return False, f"SpecDelta '{doc.doc_id}' declares zero mutations (mutations: []).", empty_report

    delta_status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
    creation_cache: dict[tuple[Path, str, bool, str], tuple[bool, str | None, bool]] = {}
    shallow_committed = _is_shallow_committed_delta(
        eidos_dir,
        file_path,
        creation_cache=creation_cache,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
    )
    specs_by_id, invariant_map = _build_spec_catalog_with_invariants(eidos_dir)
    invariants = set(invariant_map.keys())
    rev_cache: dict[Path, list[str]] = {}
    blob_cache: dict[tuple[str, str], tuple[bytes | None, dict[str, Any] | None]] = {}

    delta_decision_ids = _extract_decision_ids(doc.frontmatter.get("decisions"))

    def _load_target_fm_and_errors(lookup_key: str, resolved_path: Path | None) -> tuple[dict[str, Any], list[str]]:
        fm_out = specs_by_id[lookup_key][2] if lookup_key in specs_by_id else {}
        if not fm_out and resolved_path and resolved_path.exists():
            parsed_t = parse_spec_file(resolved_path)
            return parsed_t.frontmatter or {}, parsed_t.errors
        return fm_out, []

    items: list[MutationVerificationItem] = []
    for raw_m in raw_mutations:
        if not isinstance(raw_m, dict):
            items.append(
                MutationVerificationItem(
                    action="",
                    target="unspecified_target",
                    verified=False,
                    status="MALFORMED_MUTATION",
                    details="",
                    failure_reason=f"Malformed mutation entry (expected mapping, got {type(raw_m).__name__}).",
                )
            )
            continue

        m = normalize_delta_mutation(raw_m)
        raw_op = raw_m.get("operation")
        raw_target = raw_m.get("target")
        op = raw_op.strip().lower() if isinstance(raw_op, str) else ""
        target = _extract_mutation_target(m)
        details = str(m.get("details", "")).strip()

        verified = False
        status = "UNKNOWN"
        failure_reason: str | None = None
        diag: list[str] = []

        lookup_target, target_path_resolved, target_path_exists = _resolve_target_path_and_id(
            target, eidos_dir, specs_by_id, delta_file=file_path
        )
        t_meta = resolve_entity_prefix_meta(lookup_target) or resolve_entity_prefix_meta(target)
        entity_kind = t_meta[1] if t_meta else None
        is_path_like_target = isinstance(raw_target, str) and (
            "/" in target or "\\" in target or target.endswith(".md")
        )
        lexical_rel_target = (
            _lexical_eidos_rel_path(target, eidos_dir, delta_file=file_path) if is_path_like_target else None
        )
        if entity_kind is None and is_path_like_target:
            inferred = infer_entity_type_from_path(target)
            if inferred is None and lexical_rel_target is not None:
                inferred = infer_entity_type_from_path(lexical_rel_target)
            if inferred is not None and inferred[1] == "tech/security":
                entity_kind = "security"
        invalid_path_target = is_path_like_target and not target_path_exists and lexical_rel_target is None

        overlapping_decisions = sorted(delta_decision_ids & _extract_expected_decision_ids(m))

        # 1. Removal / Deprecation Operations
        if overlapping_decisions:
            verified = False
            status = "DUPLICATE_DECISION"
            failure_reason = (
                f"Duplicate decision ID(s) {', '.join(overlapping_decisions)} declared in both this SpecDelta's "
                f"'decisions' frontmatter and mutation '{target}' expect.frontmatter.decisions.id. "
                "Record planned DEC-* decisions solely on the owning CNT-*/CMP-* specification."
            )

        elif not isinstance(raw_op, str) or op not in SUPPORTED_MUTATION_OPERATIONS:
            verified = False
            status = "UNSUPPORTED_ACTION"
            failure_reason = (
                f"Unsupported mutation operation '{op}'."
                if isinstance(raw_op, str)
                else f"Malformed or missing mutation operation ({raw_op!r})."
            )

        elif not isinstance(raw_target, str) or not raw_target.strip():
            verified = False
            status = "INVALID_TARGET"
            failure_reason = f"Malformed mutation: missing or non-string target ({raw_target!r}) for operation '{op}'."

        elif invalid_path_target:
            verified = False
            status = "INVALID_TARGET"
            failure_reason = (
                f"Malformed mutation target '{target}' escapes eidos directory or is not a valid contained path."
            )

        elif op == "deprecate" and entity_kind == "invariant":
            verified = False
            status = "UNSUPPORTED_ACTION"
            failure_reason = f"Operation 'deprecate' is not supported for invariant targets (got '{target}')."

        elif op in ("remove", "deprecate") and entity_kind == "security":
            verified = False
            status = "UNSUPPORTED_ACTION"
            failure_reason = f"Operation '{op}' is not supported for singleton tech/security targets (got '{target}')."

        elif op == "remove" and entity_kind == "invariant":
            if lookup_target not in invariants:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                verified = False
                status = "STILL_PRESENT"
                failure_reason = f"Invariant '{lookup_target}' is still present."

        elif op == "deprecate":
            if lookup_target not in specs_by_id and not target_path_exists:
                verified = False
                status = "MISSING"
                failure_reason = (
                    f"Target '{lookup_target}' not found in living specifications "
                    "(operation 'deprecate' requires an existing specification with status 'deprecated' or 'retired')."
                )
            else:
                doc_fm, target_parse_errors = _load_target_fm_and_errors(lookup_target, target_path_resolved)
                if target_parse_errors:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = f"Target '{lookup_target}' could not be parsed: {'; '.join(target_parse_errors)}"
                elif str(doc_fm.get("status", "")).lower() in ("deprecated", "retired"):
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_path_resolved,
                        diagnostics=diag,
                    )
                    if decl_ok is False:
                        verified = False
                        status = "UNMODIFIED"
                        failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                    else:
                        verified = True
                        status = "DEPRECATED"
                else:
                    verified = False
                    status = "ACTIVE_NOT_DEPRECATED"
                    failure_reason = (
                        f"Target '{lookup_target}' has status '{doc_fm.get('status')}', expected deprecated/retired."
                    )

        elif op == "remove" and entity_kind in ("capability", "policy"):
            if lookup_target not in specs_by_id and not target_path_exists:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, target_file=target_path_resolved, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                doc_fm, target_parse_errors = _load_target_fm_and_errors(lookup_target, target_path_resolved)
                if target_parse_errors:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = f"Target '{lookup_target}' could not be parsed: {'; '.join(target_parse_errors)}"
                elif str(doc_fm.get("status", "")).lower() in ("deprecated", "retired"):
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_path_resolved,
                        diagnostics=diag,
                    )
                    if decl_ok is False:
                        verified = False
                        status = "UNMODIFIED"
                        failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                    else:
                        verified = True
                        status = "DEPRECATED"
                else:
                    verified = False
                    status = "ACTIVE_NOT_DEPRECATED"
                    failure_reason = (
                        f"Target '{lookup_target}' has status '{doc_fm.get('status')}', expected deprecated/retired."
                    )

        elif op == "remove":
            still_present = lookup_target in specs_by_id or target_path_exists
            if not still_present:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, target_file=target_path_resolved, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "ABSENT_AS_EXPECTED"
            else:
                verified = False
                status = "STILL_PRESENT"
                failure_reason = f"Target '{lookup_target}' is still present in living specifications."

        # 2. Addition Operations
        elif op == "add" and entity_kind == "invariant":
            if lookup_target in invariants:
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                if decl_ok is False:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                else:
                    verified = True
                    status = "FOUND"
            else:
                verified = False
                status = "MISSING"
                failure_reason = f"Invariant '{lookup_target}' not found on parent specification."

        elif op == "add":
            found = lookup_target in specs_by_id or target_path_exists
            if found:
                add_parse_err: str | None = None
                if target_path_exists and target_path_resolved is not None and target_path_resolved.is_file():
                    if target_path_resolved.suffix.lower() == ".md":
                        _add_fm, add_errors = _load_target_fm_and_errors(lookup_target, target_path_resolved)
                        if add_errors:
                            add_parse_err = f"Target '{lookup_target}' could not be parsed: {'; '.join(add_errors)}"
                    else:
                        try:
                            target_path_resolved.read_bytes().decode("utf-8")
                        except (OSError, UnicodeDecodeError) as exc:
                            add_parse_err = (
                                f"Target '{lookup_target}' at '{target_path_resolved.name}' could not be read ({exc})."
                            )
                if add_parse_err is not None:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = add_parse_err
                else:
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_path_resolved,
                        diagnostics=diag,
                    )
                    if decl_ok is False:
                        verified = False
                        status = "UNMODIFIED"
                        failure_reason = "; ".join(diag) if diag else "Declarative expect post-condition failed."
                    else:
                        verified = True
                        status = "FOUND"
            else:
                verified = False
                status = "MISSING"
                failure_reason = f"Target '{lookup_target}' not found."

        # 3. Modification Operations
        elif op == "modify" and entity_kind == "invariant":
            if lookup_target not in invariant_map:
                verified = False
                status = "MISSING"
                failure_reason = f"Invariant '{lookup_target}' not found on parent specification."
            else:
                inv_file, inv_dict = invariant_map[lookup_target]
                decl_ok = _evaluate_declarative_postcondition(
                    m, lookup_target, specs_by_id, invariant_map, diagnostics=diag
                )
                verified, status, failure_reason = _verify_modify_target_digest(
                    cur_sha=_digest_dict(inv_dict),
                    decl_ok=decl_ok,
                    diag=diag,
                    delta_status=delta_status,
                    shallow_committed=shallow_committed,
                    target_label="Invariant",
                    lookup_target=lookup_target,
                    eidos_dir=eidos_dir,
                    delta_file=file_path,
                    target_file=inv_file,
                    rev_cache=rev_cache,
                    blob_cache=blob_cache,
                    creation_cache=creation_cache,
                    git_repo_root=git_repo_root,
                    snapshot_root=snapshot_root,
                    git_sub_prefix=git_sub_prefix,
                    head_ref=head_ref,
                    base_ref=base_ref,
                )

        elif op == "modify":
            target_file: Path | None = None
            if lookup_target in specs_by_id:
                target_file = specs_by_id[lookup_target][0]
            elif target_path_resolved is not None:
                target_file = target_path_resolved

            if target_file is None or not target_file.exists():
                verified = False
                status = "MISSING"
                failure_reason = f"Target specification '{lookup_target}' not found."
            else:
                try:
                    raw_target_bytes = target_file.read_bytes()
                    raw_target_bytes.decode("utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    verified = False
                    status = "UNMODIFIED"
                    failure_reason = f"Target '{lookup_target}' at '{target_file.name}' could not be read ({exc})."
                else:
                    decl_ok = _evaluate_declarative_postcondition(
                        m,
                        lookup_target,
                        specs_by_id,
                        invariant_map,
                        target_file=target_file,
                        diagnostics=diag,
                    )
                    verified, status, failure_reason = _verify_modify_target_digest(
                        cur_sha=_digest_normalized_bytes(raw_target_bytes),
                        decl_ok=decl_ok,
                        diag=diag,
                        delta_status=delta_status,
                        shallow_committed=shallow_committed,
                        target_label="Target",
                        lookup_target=lookup_target,
                        eidos_dir=eidos_dir,
                        delta_file=file_path,
                        target_file=target_file,
                        rev_cache=rev_cache,
                        blob_cache=blob_cache,
                        creation_cache=creation_cache,
                        git_repo_root=git_repo_root,
                        snapshot_root=snapshot_root,
                        git_sub_prefix=git_sub_prefix,
                        head_ref=head_ref,
                        base_ref=base_ref,
                    )

        items.append(
            MutationVerificationItem(
                action=op,
                target=target,
                verified=verified,
                status=status,
                details=details,
                failure_reason=failure_reason,
            )
        )

    verified_count = sum(1 for it in items if it.verified)
    total_mutations = len(items)
    is_verified = verified_count == total_mutations

    report = DeltaVerificationReport(
        delta_id=doc.doc_id,
        delta_file=file_path,
        total_mutations=total_mutations,
        verified_count=verified_count,
        is_verified=is_verified,
        mutations=items,
    )

    msg = (
        f"All {total_mutations} mutation(s) verified for SpecDelta '{doc.doc_id}'."
        if is_verified
        else f"{verified_count}/{total_mutations} mutation(s) verified for SpecDelta '{doc.doc_id}' ({total_mutations - verified_count} unfulfilled)."
    )
    return is_verified, msg, report


def is_delta_ready_to_apply(
    eidos_dir: Path,
    delta_id_or_path: str,
    *,
    delta_rel_path: str = "",
    delta_status: str = "proposed",
    schema_error_paths: list[str] | set[str] | tuple[str, ...] | None = None,
    git_repo_root: Path | None = None,
    snapshot_root: Path | None = None,
    git_sub_prefix: str = "",
    head_ref: str = "HEAD",
    base_ref: str | None = None,
) -> dict[str, Any] | None:
    """Return ready-to-apply metadata when an open SpecDelta satisfies all apply_delta preconditions, else None.

    Enforces active non-archived status, zero schema validation errors on the delta document,
    non-empty mutations, and 100% verified mutation post-conditions.
    """
    from eidos.core.spec.validator import SpecValidator
    from eidos.core.workspace.project import normalize_rel_path

    norm_status = (delta_status or "proposed").strip().lower()
    if norm_status not in ("proposed", "in_review", "approved"):
        return None
    check_rel = delta_rel_path or str(delta_id_or_path)
    if not Path(check_rel).is_absolute() and "archive" in Path(check_rel).parts:
        return None

    if schema_error_paths is not None:
        err_keys = {normalize_rel_path(str(k)).lower() for k in schema_error_paths}
        cand_keys = {normalize_rel_path(check_rel).lower()}
        if delta_id_or_path:
            cand_keys.add(normalize_rel_path(str(delta_id_or_path)).lower())
            p_cand = Path(str(delta_id_or_path))
            if p_cand.is_absolute():
                p_cand_res = _safe_resolve_or_none(p_cand)
                eidos_res = _safe_resolve_or_none(eidos_dir)
                if p_cand_res is not None and eidos_res is not None:
                    with contextlib.suppress(ValueError):
                        cand_keys.add(normalize_rel_path(p_cand_res.relative_to(eidos_res.parent).as_posix()).lower())
                    with contextlib.suppress(ValueError):
                        cand_keys.add(normalize_rel_path(p_cand_res.relative_to(eidos_res).as_posix()).lower())
        if cand_keys & err_keys:
            return None

    ok_ver, _, ver_rep = verify_delta_mutations(
        eidos_dir,
        delta_id_or_path,
        git_repo_root=git_repo_root,
        snapshot_root=snapshot_root,
        git_sub_prefix=git_sub_prefix,
        head_ref=head_ref,
        base_ref=base_ref,
    )
    if not ok_ver or ver_rep is None or ver_rep.total_mutations <= 0 or not ver_rep.is_verified:
        return None

    resolved_eidos = _safe_resolve_or_none(eidos_dir) or eidos_dir
    resolved_delta = _safe_resolve_or_none(ver_rep.delta_file) or ver_rep.delta_file
    try:
        rel_delta_to_eidos = resolved_delta.relative_to(resolved_eidos)
        rel_delta_parts = rel_delta_to_eidos.parts
    except ValueError:
        rel_delta_to_eidos = None
        rel_delta_parts = resolved_delta.parts
    if any(pt.lower() == "archive" for pt in rel_delta_parts[:-1]):
        return None

    actual_doc = parse_spec_file(ver_rep.delta_file) if _safe_is_file(ver_rep.delta_file) else None
    if actual_doc is None or actual_doc.errors:
        return None
    effective_status = norm_status
    if isinstance(actual_doc.frontmatter, dict):
        raw_actual_status = actual_doc.frontmatter.get("status")
        if raw_actual_status is not None and str(raw_actual_status).strip():
            effective_status = str(raw_actual_status).strip().lower()
            if effective_status not in ("proposed", "in_review", "approved"):
                return None

    if schema_error_paths is not None:
        err_entries = [str(k) for k in schema_error_paths if str(k).strip()]
        err_keys = {normalize_rel_path(e).lower() for e in err_entries}
        base_roots: list[Path] = [resolved_eidos, resolved_eidos.parent]
        with contextlib.suppress(OSError, ValueError):
            _, spec_repo_root = resolve_spec_and_repo_roots(resolved_eidos)
            base_roots.append(spec_repo_root)
        with contextlib.suppress(OSError, ValueError):
            base_roots.append(find_repo_root(resolved_eidos))
        git_root_found = find_git_root(resolved_eidos)
        if git_root_found is not None:
            base_roots.append(git_root_found)
        for extra_root in (git_repo_root, snapshot_root, Path.cwd()):
            if extra_root is not None:
                base_roots.append(extra_root)

        resolved_cand_keys = {
            normalize_rel_path(resolved_delta.as_posix()).lower(),
            normalize_rel_path(ver_rep.delta_file.as_posix()).lower(),
        }
        for b_root in base_roots:
            b_res = _safe_resolve_or_none(b_root)
            if b_res is not None and resolved_delta.is_relative_to(b_res):
                resolved_cand_keys.add(normalize_rel_path(resolved_delta.relative_to(b_res).as_posix()).lower())
        if resolved_cand_keys & err_keys:
            return None

        delta_parts_low = tuple(p.lower() for p in resolved_delta.parts)
        min_suffix_len = len(rel_delta_to_eidos.parts) if rel_delta_to_eidos is not None else 2
        for raw_err in err_entries:
            err_p = Path(raw_err)
            if err_p.is_absolute():
                err_res = _safe_resolve_or_none(err_p)
                if err_res is not None and err_res == resolved_delta:
                    return None
                continue
            norm_err = normalize_rel_path(raw_err)
            err_parts_low = tuple(p.lower() for p in Path(norm_err).parts)
            if (
                len(err_parts_low) >= max(2, min_suffix_len)
                and len(delta_parts_low) >= len(err_parts_low)
                and delta_parts_low[-len(err_parts_low) :] == err_parts_low
            ):
                return None

    if schema_error_paths is None and actual_doc is not None and SpecValidator().validate_document(actual_doc):
        return None

    return {
        "id": ver_rep.delta_id or str(delta_id_or_path),
        "path": delta_rel_path or str(ver_rep.delta_file),
        "status": effective_status,
        "verified_mutations": ver_rep.verified_count,
        "total_mutations": ver_rep.total_mutations,
    }


def detect_delta_conflicts(
    eidos_dir: Path,
    *,
    include_blast_radius: bool = True,
) -> dict[str, Any]:
    """Detect direct target collisions and 1-hop blast-radius overlaps across open SpecDeltas (DLT-2026-156)."""
    from eidos.core.lifecycle.delta_engine import normalize_delta_mutation

    deltas_dir = eidos_dir / "deltas"
    active_statuses = {"proposed", "in_review", "approved"}
    specs_by_id, invariant_map = _build_spec_catalog_with_invariants(eidos_dir)
    spec_id_by_path: dict[Path, str] = {}
    for spec_id, (spec_path, _, _) in specs_by_id.items():
        spec_id_by_path[_safe_resolve_or_none(spec_path) or spec_path] = spec_id

    active_records: list[dict[str, Any]] = []
    if deltas_dir.is_dir():
        for fp in sorted(deltas_dir.glob("*.md")):
            if not fp.is_file() or fp.is_symlink() or fp.name.lower() == "readme.md":
                continue
            doc = parse_spec_file(fp)
            if doc.doc_type != "delta/mutation":
                continue
            status = str(doc.frontmatter.get("status", "proposed")).strip().lower()
            if status not in active_statuses:
                continue
            raw_muts = doc.frontmatter.get("mutations") or []
            if not isinstance(raw_muts, list):
                raw_muts = []
            targets_ops: dict[str, set[str]] = {}
            for raw_m in raw_muts:
                if not isinstance(raw_m, dict):
                    continue
                m = normalize_delta_mutation(raw_m)
                op = str(m.get("operation", "")).strip().lower()
                raw_t = _extract_mutation_target(m)
                if not raw_t:
                    continue
                canon_t, _, target_exists = _resolve_target_path_and_id(raw_t, eidos_dir, specs_by_id, delta_file=fp)
                if not target_exists and canon_t == raw_t and ("/" in raw_t or "\\" in raw_t or raw_t.endswith(".md")):
                    lex_rel = _lexical_eidos_rel_path(raw_t, eidos_dir, delta_file=fp)
                    if lex_rel is not None:
                        canon_t = lex_rel
                inv_entry = invariant_map.get(canon_t) or invariant_map.get(raw_t)
                if inv_entry is not None:
                    inv_owner_path = _safe_resolve_or_none(inv_entry[0]) or inv_entry[0]
                    owner_spec_id = spec_id_by_path.get(inv_owner_path)
                    if owner_spec_id:
                        canon_t = owner_spec_id
                targets_ops.setdefault(canon_t, set()).add(op or "modify")
            active_records.append(
                {
                    "id": doc.doc_id,
                    "title": doc.title,
                    "status": status,
                    "file": fp.name,
                    "targets": targets_ops,
                    "neighbors": set(),
                }
            )

    active_records.sort(key=lambda r: r["id"])

    if include_blast_radius and len(active_records) >= 2:
        from eidos.core.index.graph.graph_index import get_architectural_index

        spec_root, repo_root = resolve_spec_and_repo_roots(eidos_dir)
        idx = get_architectural_index(repo_root=repo_root, eidos_dir=spec_root)
        excluded_neighbor_types = {
            "delta/mutation",
            "product/exploration",
            "product/policy",
            "product/persona",
            "agent/memory",
            "tech/security",
        }
        for rec in active_records:
            t_ids = sorted(rec["targets"].keys())
            if not t_ids:
                continue
            try:
                neighbors = idx.get_k_hop_neighborhood(t_ids, max_depth=1, min_confidence="derived")
                rec["neighbors"] = {
                    str(n["id"])
                    for n in neighbors
                    if n.get("id")
                    and str(n["id"]) not in rec["targets"]
                    and str(n.get("type") or "") not in excluded_neighbor_types
                }
            except (sqlite3.Error, OSError, RuntimeError) as exc:
                _logger.debug("Skipping 1-hop neighborhood expansion for %s: %s", t_ids, exc)

    destructive_ops = {"remove", "deprecate"}
    direct_conflicts: list[dict[str, Any]] = []
    blast_overlaps: list[dict[str, Any]] = []

    for i in range(len(active_records)):
        rec_a = active_records[i]
        targets_a = set(rec_a["targets"].keys())
        for j in range(i + 1, len(active_records)):
            rec_b = active_records[j]
            targets_b = set(rec_b["targets"].keys())
            shared_targets = sorted(targets_a & targets_b)
            for tgt in shared_targets:
                ops_a = sorted(rec_a["targets"][tgt])
                ops_b = sorted(rec_b["targets"][tgt])
                is_high = bool((set(ops_a) & destructive_ops) or (set(ops_b) & destructive_ops))
                severity = "high" if is_high else "medium"
                reason = (
                    f"Incompatible operations ({'/'.join(ops_a)} vs {'/'.join(ops_b)}) on '{tgt}'"
                    if is_high
                    else f"Concurrent {'/'.join(ops_a)} and {'/'.join(ops_b)} on '{tgt}'"
                )
                direct_conflicts.append(
                    {
                        "delta_a": rec_a["id"],
                        "delta_b": rec_b["id"],
                        "target": tgt,
                        "operations_a": ops_a,
                        "operations_b": ops_b,
                        "severity": severity,
                        "reason": reason,
                    }
                )

            if include_blast_radius:
                shared_neighbors = sorted(
                    ((rec_a["neighbors"] | targets_a) & (rec_b["neighbors"] | targets_b)) - set(shared_targets)
                )
                if shared_neighbors:
                    blast_overlaps.append(
                        {
                            "delta_a": rec_a["id"],
                            "delta_b": rec_b["id"],
                            "shared_entities": shared_neighbors,
                            "severity": "info",
                        }
                    )

    return {
        "active_deltas_scanned": len(active_records),
        "include_blast_radius": include_blast_radius,
        "has_direct_conflicts": bool(direct_conflicts),
        "direct_target_conflicts": direct_conflicts,
        "blast_radius_overlaps": blast_overlaps,
        "summary": {
            "high": sum(1 for c in direct_conflicts if c["severity"] == "high"),
            "medium": sum(1 for c in direct_conflicts if c["severity"] == "medium"),
            "blast_radius_overlaps": len(blast_overlaps),
        },
    }
