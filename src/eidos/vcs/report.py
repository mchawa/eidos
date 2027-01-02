"""Drift remediation suggestion synthesis and AI remediation prompt formatting (CMP-DRIFT-DETECTOR).

Formats actionable remediation messages and agent remediation prompts
from structural drift, invariant verification, and schema validation outcomes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from eidos.core.spec.boundary_validator import format_evidence_preview

if TYPE_CHECKING:
    from collections.abc import Callable

    from eidos.core.spec.validator import ValidationReport
    from eidos.vcs.diff import ChangedFilesClassification
    from eidos.vcs.invariants import InvariantTrace


def build_drift_remediation(
    *,
    base_direct_drift: bool,
    unmapped_drift: bool,
    design_drift: bool,
    uncovered_delta_drift: bool,
    classification: ChangedFilesClassification,
    structural_code_files: list[str],
    comp_mappings: list[tuple[str, str, str]],
    uncovered_direct_components: list[tuple[str, str, str]],
    uncovered_components: list[tuple[str, str, str]],
    uncovered_unmapped_code: list[str],
    uncovered_design: list[tuple[str, str, list[str], list[str]]],
    trivial_records: list[dict[str, Any]],
    validation_report: ValidationReport,
    uncovered_invariants: list[InvariantTrace],
    orphan_invariants: list[tuple[str, str]],
    eidos_rel_prefix: str = "eidos",
    body_only_code_files: list[str] | None = None,
    strict: bool = False,
    boundary_violations: list[dict[str, Any]] | None = None,
) -> list[str]:
    """Build actionable remediation suggestions for drift detection."""
    remediation: list[str] = []
    b_violations = list(boundary_violations or [])
    if base_direct_drift:
        target_list = uncovered_direct_components or comp_mappings
        structural_set = set(structural_code_files)
        uncovered_struct = [cf for cf, _, _ in uncovered_direct_components if cf in structural_set]
        uncovered_body = [cf for cf, _, _ in uncovered_direct_components if cf not in structural_set]
        if uncovered_struct or (structural_code_files and not uncovered_body):
            cnt = len({cf for cf in uncovered_struct}) if uncovered_struct else len(structural_code_files)
            remediation.append(
                f"Drift Detected: {cnt} structural code file(s) changed without corresponding living specification updates in {eidos_rel_prefix}/ (within 1-hop graph neighborhood)."
            )
        elif strict and (uncovered_body or body_only_code_files):
            cnt = len({cf for cf in uncovered_body}) if uncovered_body else len(body_only_code_files or ())
            remediation.append(
                f"Strict Drift Detected: {cnt} body-only code file(s) changed under --strict without a corresponding 1-hop living specification or test update in {eidos_rel_prefix}/."
            )
        else:
            remediation.append(
                f"Drift Detected: {len(classification.code_files)} code file(s) changed without corresponding living specification updates in {eidos_rel_prefix}/."
            )
        for cf, cid, spath in target_list[:5]:
            remediation.append(
                f"• '{cf}' relates to {cid} -> Update '{spath}' (or a 1-hop linked capability/contract; co-evolve bound DOM-*, PER-*, POL-*, and design/* specs if affected)"
            )
        if not target_list:
            remediation.append(
                f"• Run 'eidos drift' or ask your AI agent to update corresponding living specifications in {eidos_rel_prefix}/."
            )

    if unmapped_drift:
        remediation.append(
            f"Unmapped Code Drift Detected: {len(uncovered_unmapped_code)} structural code file(s) are not owned by any container or component."
        )
        for ucf in uncovered_unmapped_code[:5]:
            remediation.append(
                f"• '{ucf}' -> declare ownership via 'source_path' in {eidos_rel_prefix}/architecture/ (or substantively update {eidos_rel_prefix}/system.md)."
            )

    if design_drift:
        remediation.append(
            f"Design System Drift Detected: {len(uncovered_design)} frontend/styling file(s) changed design tokens or UI contracts without updating their bound design subgraph."
        )
        for fcf, cat, reasons, bound in uncovered_design[:5]:
            kind = "design token" if cat == "token" else "UI contract"
            detail = f" ({reasons[0]})" if reasons else ""
            remediation.append(
                f"• {kind} change in '{fcf}'{detail} -> update specs bound to {', '.join(bound)} (tokens.json, UIC-*, SCR-*, FLOW-*, or the CLT-*/DS-* spec)."
            )

    if uncovered_delta_drift:
        for cf, cid, spath in uncovered_components[:5]:
            remediation.append(
                f"Uncovered Delta Drift: '{cf}' relates to {cid}, which is NOT declared in active SpecDelta mutations. Declare it in the SpecDelta or update '{spath}'."
            )

    trivial_edit_records = [r for r in trivial_records if r["rule"] == "trivial_spec_diff"]
    if trivial_edit_records:
        remediation.append(
            f"Trivial Spec Edit: {len(trivial_edit_records)} structural addition(s) are only covered by whitespace/comment-only spec edits — document the additions in the owning specification."
        )
        for rec in trivial_edit_records[:5]:
            remediation.append(
                f"• '{rec['file']}' ({'; '.join(rec['additions'][:3])}) -> document it in {rec['owner']} (spec edits seen: {', '.join(rec['spec_files'])})"
            )
    unanchored_records = [r for r in trivial_records if r["rule"] == "missing_anchor"]
    if unanchored_records:
        remediation.append(
            f"Missing Spec Anchor: {len(unanchored_records)} new source file(s) lie outside any declared source_path and are not referenced by the owning spec edit."
        )
        for rec in unanchored_records[:5]:
            remediation.append(
                f"• '{rec['file']}' -> mention it (path, name, or a new public symbol) in {rec['owner']} or declare it under 'source_path'."
            )
    stale_removed_records = [r for r in trivial_records if r["rule"] == "stale_removed_symbol"]
    if stale_removed_records:
        remediation.append(
            f"Stale Removed Symbol: {len(stale_removed_records)} source file(s) removed public symbols that remain referenced in their owning specification."
        )
        for rec in stale_removed_records[:5]:
            remediation.append(
                f"• '{rec['file']}' ({'; '.join(rec['additions'][:3])}) -> remove or update stale symbol references in {', '.join(rec['spec_files']) or rec['owner']}."
            )

    if not validation_report.is_clean:
        remediation.append(
            f"Specification Validation Failed: {len(validation_report.schema_errors)} error(s), {len(validation_report.broken_references)} broken link(s)."
        )
        for err_path, err_msgs in list(validation_report.schema_errors.items())[:5]:
            remediation.append(f"• {err_path}: {'; '.join(err_msgs)}")
        for ref in validation_report.broken_references[:5]:
            remediation.append(f"• Broken reference: {ref}")

    if uncovered_invariants:
        remediation.append(
            f"Uncovered Invariants: {len(uncovered_invariants)} invariant(s) lack verified static test bindings (file::func + # INV-* marker)."
        )
        for uinv in uncovered_invariants[:5]:
            remediation.append(f"• {uinv.invariant_id} ({uinv.spec_path}) -> test_binding='{uinv.test_binding}'")

    if orphan_invariants:
        remediation.append(
            f"Orphan Invariant References: {len(orphan_invariants)} test reference(s) point to non-existent INV-* IDs."
        )
        for oid, loc in orphan_invariants[:5]:
            remediation.append(
                f"• {oid} referenced in '{loc}' is not declared in any capability, policy, or component (CNT-*, CMP-*, UIC-*)."
            )

    if b_violations:
        remediation.append(
            f"Architectural Import Boundary Violations: {len(b_violations)} cross-boundary coupling rule(s) failed."
        )
        for bv in b_violations[:5]:
            ev_preview = format_evidence_preview(
                bv.get("evidence") or [],
                max_items=3,
                total_evidence=bv.get("total_evidence"),
            )
            ev_str = f" [{ev_preview}]" if ev_preview else ""
            remediation.append(
                f"• {bv['source']} -> {bv['target']} ({bv['rule']}): observed {bv['observed_imports']} coupling(s), max allowed {bv['max_imports']}{ev_str}"
            )
        if len(b_violations) > 5:
            remediation.append(
                f"• ... and {len(b_violations) - 5} more boundary violation(s) ({len(b_violations)} total)"
            )

    return remediation


def build_spec_coverage_warnings(
    *,
    base_direct_drift: bool,
    unmapped_drift: bool,
    design_drift: bool,
    uncovered_delta_drift: bool,
    classification: ChangedFilesClassification,
    structural_code_files: list[str],
    comp_mappings: list[tuple[str, str, str]],
    uncovered_direct_components: list[tuple[str, str, str]],
    uncovered_components: list[tuple[str, str, str]],
    uncovered_unmapped_code: list[str],
    uncovered_design: list[tuple[str, str, list[str], list[str]]],
    trivial_records: list[dict[str, Any]],
    eidos_rel_prefix: str = "eidos",
    body_only_code_files: list[str] | None = None,
    strict: bool = False,
) -> list[str]:
    """Build single-line advisory warnings when drift.checks.spec_coverage is set to 'warn'."""
    warnings: list[str] = []

    def _fmt_list(items: list[str], cap: int = 3) -> str:
        if not items:
            return ""
        shown = items[:cap]
        rem = len(items) - len(shown)
        return ", ".join(shown) + (f", ... and {rem} more ({len(items)} total)" if rem > 0 else "")

    if base_direct_drift:
        target_list = uncovered_direct_components or comp_mappings
        structural_set = set(structural_code_files)
        uncovered_struct = [cf for cf, _, _ in uncovered_direct_components if cf in structural_set]
        uncovered_body = [cf for cf, _, _ in uncovered_direct_components if cf not in structural_set]
        target_labels = [f"{cf} -> {cid}" for cf, cid, _ in target_list]
        detail = f" ({_fmt_list(target_labels)})" if target_labels else ""
        if uncovered_struct or (structural_code_files and not uncovered_body):
            cnt = len(set(uncovered_struct)) if uncovered_struct else len(structural_code_files)
            warnings.append(
                f"Spec coverage warning: {cnt} structural code file(s) changed without corresponding living "
                f"specification updates in {eidos_rel_prefix}/{detail}."
            )
        elif strict and (uncovered_body or body_only_code_files):
            cnt = len(set(uncovered_body)) if uncovered_body else len(body_only_code_files or ())
            warnings.append(
                f"Spec coverage warning (--strict): {cnt} body-only code file(s) changed without a 1-hop "
                f"living specification or test update in {eidos_rel_prefix}/{detail}."
            )
        else:
            warnings.append(
                f"Spec coverage warning: {len(classification.code_files)} code file(s) changed without corresponding "
                f"living specification updates in {eidos_rel_prefix}/{detail}."
            )

    if unmapped_drift and uncovered_unmapped_code:
        warnings.append(
            f"Spec coverage warning: {len(uncovered_unmapped_code)} unmapped structural code file(s) are not owned "
            f"by any container or component ({_fmt_list(uncovered_unmapped_code)})."
        )

    if design_drift and uncovered_design:
        design_labels = [f"{fcf} ({cat})" for fcf, cat, _reasons, _bound in uncovered_design]
        warnings.append(
            f"Spec coverage warning: {len(uncovered_design)} frontend/styling file(s) changed design tokens or UI "
            f"contracts without updating bound design specs ({_fmt_list(design_labels)})."
        )

    if uncovered_delta_drift and uncovered_components:
        delta_labels = [f"{cf} -> {cid}" for cf, cid, _ in uncovered_components]
        warnings.append(
            f"Spec coverage warning: {len(uncovered_components)} changed code file(s) relate to component(s) not "
            f"declared in active SpecDelta mutations ({_fmt_list(delta_labels)})."
        )

    for rule_key, label in (
        ("trivial_spec_diff", "Trivial spec edit covering structural additions"),
        ("missing_anchor", "New source file(s) missing spec anchor"),
        ("stale_removed_symbol", "Removed public symbol(s) still referenced in specs"),
    ):
        rule_recs = [r for r in trivial_records if r.get("rule") == rule_key]
        if rule_recs:
            rec_labels = [f"{r['file']} ({r['owner']})" for r in rule_recs]
            warnings.append(f"Spec coverage warning ({label}): {_fmt_list(rec_labels)}.")

    return warnings


def generate_remediation_prompt(report: Any) -> str:
    """Format an actionable AI remediation prompt from a DriftCheckResult, handling non-code drift accurately."""
    lines = ["# Eidos Drift & Governance Remediation Prompt", ""]
    code_files = list(getattr(report, "code_files", None) or getattr(report.classification, "code_files", []))
    if code_files:
        lines.append("Modified Source Code Files (causing drift):")
        for cf in code_files:
            lines.append(f"- `{cf}`")
        lines.append("")

    gov_failures: list[str] = []
    if not getattr(report, "validation_passed", True):
        for err in getattr(report, "validation_errors", []):
            gov_failures.append(f"- Validation error: {err}")
    for uinv in getattr(report, "uncovered_invariants", []):
        gov_failures.append(
            f"- Broken invariant binding: `{uinv.invariant_id}` ({uinv.spec_path}) -> `{uinv.test_binding}`"
        )
    for oid, loc in getattr(report, "orphan_invariants", []):
        gov_failures.append(f"- Orphan invariant reference: `{oid}` in `{loc}`")
    for bv in getattr(report, "boundary_violations", []) or []:
        ev_preview = format_evidence_preview(
            bv.get("evidence") or [],
            max_items=3,
            total_evidence=bv.get("total_evidence"),
        )
        ev_str = f" ({ev_preview})" if ev_preview else ""
        gov_failures.append(
            f"- Import boundary violation: `{bv['source']} -> {bv['target']}` [{bv['rule']}] "
            f"(observed `{bv['observed_imports']}` > max `{bv['max_imports']}`){ev_str}"
        )

    if gov_failures or not code_files:
        header = (
            "Governance & Verification Failures:"
            if code_files
            else "Non-Code Drift / Governance Verification Failures (0 code files modified):"
        )
        lines.append(header)
        lines.extend(gov_failures)
        lines.append("")

    remediation = list(getattr(report, "remediation_suggestions", []))
    if remediation:
        lines.append("Recommended Actions:")
        for rem in remediation:
            lines.append(f"- {rem}")

    affected_tests = list(getattr(report, "affected_tests", None) or [])
    if affected_tests:
        lines.append("")
        lines.append("Affected Tests to Run (Advisory):")
        for item in affected_tests[:15]:
            target = str(item.get("target") or item.get("file") or "").strip()
            tier = str(item.get("tier") or "").strip()
            if target:
                tier_suffix = f" [{tier}]" if tier else ""
                lines.append(f"- `{target}`{tier_suffix}")
    return "\n".join(lines)


def _record_historical_replay_delta_warning(
    validation_report: ValidationReport,
    df_rel: str,
    delta_id: str,
    apply_sha: str,
    head_unres: list[tuple[int, Any, str]],
    *,
    remap_path: Callable[[str], str],
) -> str:
    """Append a squash-safety advisory warning when an applied SpecDelta only passed via commit replay."""
    clean_df = remap_path(df_rel)
    short_sha = apply_sha[:12]
    items = [
        f"[{fm_item.action} {fm_item.target}] ({remap_path(reason)})" for _m_idx, fm_item, reason in head_unres[:3]
    ]
    extra = f" (+{len(head_unres) - 3} more)" if len(head_unres) > 3 else ""
    msg = (
        f"{clean_df}: Applied SpecDelta '{delta_id}' passed only via historical commit replay at {short_sha} "
        f"(not satisfied at HEAD: {'; '.join(items)}{extra}). Squash-merging this branch will collapse commits "
        "and fail post-merge drift verification; keep expected assertions satisfied at HEAD, consolidate stacked "
        "deltas, or merge without squashing."
    )
    if msg not in validation_report.warnings:
        validation_report.warnings.append(msg)
    return msg


def _record_unfulfilled_delta_errors(
    validation_report: ValidationReport,
    df_rel: str,
    ver_rep: Any,
    unres: list[tuple[int, Any, str]] | None,
    ver_msg: str,
    *,
    remap_path: Callable[[str], str],
) -> None:
    """Append schema errors for an applied SpecDelta that failed verification."""
    err_bucket = validation_report.schema_errors.setdefault(df_rel, [])
    if ver_rep is not None and unres:
        for _m_idx, fm_item, reason in unres:
            err_bucket.append(
                f"Unfulfilled SpecDelta mutation [{fm_item.action} {fm_item.target}] in '{ver_rep.delta_id}': "
                f"{remap_path(reason)}"
            )
    else:
        err_bucket.append(remap_path(ver_msg))


def format_security_impact_lines(
    security_impact: Mapping[str, Any] | None,
    *,
    max_boundaries: int = 10,
) -> list[str]:
    """Format concise Rich markup advisory lines for ``DriftCheckResult.security_impact``.

    Returns ``[]`` (prints nothing) when ``security_impact`` is ``None`` or when
    ``crossed_boundaries`` is empty and ``security_spec_modified`` is ``False``.
    """
    if not isinstance(security_impact, Mapping):
        return []

    raw_crossed = security_impact.get("crossed_boundaries")
    crossed = [b for b in raw_crossed if isinstance(b, Mapping)] if isinstance(raw_crossed, list) else []
    spec_modified = bool(security_impact.get("security_spec_modified"))
    if not crossed and not spec_modified:
        return []

    from rich.markup import escape

    has_spec_key = "security_spec" in security_impact
    spec_id = str(security_impact.get("security_spec") or "").strip()
    spec_path = str(security_impact.get("security_spec_path") or "").strip()
    is_deleted = spec_modified and has_spec_key and not spec_id

    if spec_id:
        header_ctx = f"{escape(spec_id)}, Advisory"
    elif spec_path:
        header_ctx = f"{escape(spec_path)}, Advisory"
    else:
        header_ctx = "Advisory"

    lines: list[str] = [f"\n[bold cyan]→ Security Scope Impact ({header_ctx}):[/bold cyan]"]

    if spec_modified:
        if is_deleted:
            del_path = escape(spec_path or "eidos/security.md")
            lines.append(
                f"  [yellow]• Security scope specification deleted:[/yellow] {del_path} — review trust boundary coverage"
            )
        elif spec_id:
            path_part = f" ({escape(spec_path)})" if spec_path else ""
            lines.append(f"  [cyan]• Security scope specification modified:[/cyan] {escape(spec_id)}{path_part}")
        else:
            lines.append("  [cyan]• Security scope specification(s) modified in diff.[/cyan]")

    cap = max(1, int(max_boundaries))
    for boundary in crossed[:cap]:
        tb_id = escape(str(boundary.get("id") or ""))
        title = str(boundary.get("title") or "").strip()
        matched = [str(t).strip() for t in (boundary.get("matched_targets") or []) if str(t).strip()]
        controls = " ".join(str(boundary.get("controls") or "").split())
        title_part = f" ({escape(title)})" if title else ""
        matched_part = f" via {escape(', '.join(matched))}" if matched else ""
        if len(controls) > 140:
            controls = f"{controls[:137]}..."
        controls_part = f" — {escape(controls)}" if controls else ""
        lines.append(f"  [cyan]• {tb_id}[/cyan]{title_part}{matched_part}{controls_part}")

    if len(crossed) > cap:
        lines.append(f"  [dim]... and {len(crossed) - cap} more crossed boundary(ies) (use --json for full list)[/dim]")

    if crossed:
        lines.append(
            "  [dim]Run [bold]eidos context --envelope --uncommitted[/bold] for the full auditor security envelope.[/dim]"
        )

    return lines
