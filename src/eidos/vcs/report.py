"""Drift remediation suggestion synthesis and AI remediation prompt formatting (CMP-DRIFT-DETECTOR).

Formats actionable remediation messages and agent remediation prompts
from structural drift, invariant verification, and schema validation outcomes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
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
                f"• '{ucf}' -> declare ownership via 'source_path' in {eidos_rel_prefix}/architecture/ (or substantively update {eidos_rel_prefix}/system.adoc)."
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
            ev_preview = f" [{'; '.join(bv.get('evidence', [])[:2])}]" if bv.get("evidence") else ""
            remediation.append(
                f"• {bv['source']} -> {bv['target']} ({bv['rule']}): observed {bv['observed_imports']} coupling(s), max allowed {bv['max_imports']}{ev_preview}"
            )

    return remediation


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
        ev_preview = f" ({'; '.join(bv.get('evidence', [])[:2])})" if bv.get("evidence") else ""
        gov_failures.append(
            f"- Import boundary violation: `{bv['source']} -> {bv['target']}` [{bv['rule']}] "
            f"(observed `{bv['observed_imports']}` > max `{bv['max_imports']}`){ev_preview}"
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
