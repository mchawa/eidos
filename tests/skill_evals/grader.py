"""Three-layer behavioral grader: Eidos disk gates, tool-call trajectory/decisions, and LLM-as-a-Judge."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from eidos.core.lifecycle.delta_engine import verify_delta_mutations
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
from eidos.vcs.drift import detect_drift
from tests.skill_evals.adapters import AgentAdapter, build_env_with_venv
from tests.skill_evals.models import CheckResult, JudgeCriterionResult, RunTrace, Scenario, ToolStep

SANDBOX_PYTEST_TIMEOUT_SECONDS = 60

JUDGE_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "criterion": {"type": "string"},
                    "pass": {"type": "boolean"},
                    "score": {"type": "integer", "minimum": 1, "maximum": 5},
                    "evidence": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["criterion", "pass", "score", "evidence", "reason"],
            },
        },
        "overall_pass": {"type": "boolean"},
        "summary": {"type": "string"},
    },
    "required": ["criteria", "overall_pass", "summary"],
}


def verify_live_skill_anchors(scenarios: list[Scenario], skills_dir: Path) -> list[CheckResult]:
    """Verify every scenario's ``skill_anchors`` exist verbatim in live ``skills/<skill>/SKILL.md``."""
    results: list[CheckResult] = []
    cache: dict[str, str] = {}
    for sc in scenarios:
        if sc.skill not in cache:
            skill_md = skills_dir / sc.skill / "SKILL.md"
            cache[sc.skill] = skill_md.read_text(encoding="utf-8") if skill_md.is_file() else ""
        content = cache[sc.skill]
        missing = [anchor for anchor in sc.skill_anchors if anchor not in content]
        results.append(
            CheckResult(
                layer="anchor",
                name=f"{sc.id}:skill_anchors",
                passed=not missing,
                detail=(
                    f"All {len(sc.skill_anchors)} anchors present in skills/{sc.skill}/SKILL.md"
                    if not missing
                    else f"Missing anchor(s) in skills/{sc.skill}/SKILL.md: {missing}"
                ),
            )
        )
    return results


# ---------------------------------------------------------------------------
# Layer 2a: Tier 1 Structured Decision Grader
# ---------------------------------------------------------------------------


def _strict_equals(actual: Any, expected: Any) -> bool:
    """Compare JSON scalars strictly so bools never equate to ints (``False != 0``, ``True != 1``)."""
    if isinstance(expected, bool) or isinstance(actual, bool):
        return type(actual) is type(expected) and actual == expected
    return bool(actual == expected)


def grade_decision_output(trace: RunTrace, scenario: Scenario) -> list[CheckResult]:
    """Evaluate Tier 1 structured-output assertions against ``trace.structured_output``."""
    results: list[CheckResult] = []
    if trace.status != "SUCCESS":
        results.append(
            CheckResult(
                layer="decision",
                name="agent_status_success",
                passed=False,
                detail=f"Expected status SUCCESS, got {trace.status!r} (error={trace.error!r})",
            )
        )
        return results

    output = trace.structured_output
    if not isinstance(output, dict):
        results.append(
            CheckResult(
                layer="decision",
                name="structured_output_present",
                passed=False,
                detail="RunTrace.structured_output is missing or not a JSON object",
            )
        )
        return results

    spec = scenario.checks.get("structured_output", {})
    if not isinstance(spec, dict):
        return results

    for field_name, expected in (spec.get("equals") or {}).items():
        actual = output.get(field_name)
        results.append(
            CheckResult(
                layer="decision",
                name=f"equals:{field_name}",
                passed=_strict_equals(actual, expected),
                detail=f"{field_name}={actual!r} (expected {expected!r})",
            )
        )

    for field_name, expected_list in (spec.get("set_equals") or {}).items():
        actual = output.get(field_name)
        expected_set = set(expected_list)
        if isinstance(actual, list):
            try:
                actual_set: set[Any] | None = set(actual)
            except TypeError:
                actual_set = None
        else:
            actual_set = None
        results.append(
            CheckResult(
                layer="decision",
                name=f"set_equals:{field_name}",
                passed=actual_set == expected_set,
                detail=f"{field_name}={actual!r} (expected set {sorted(expected_set)!r})",
            )
        )

    for field_name, substr in (spec.get("contains") or {}).items():
        actual = str(output.get(field_name) or "")
        passed = str(substr).lower() in actual.lower()
        results.append(
            CheckResult(
                layer="decision",
                name=f"contains:{field_name}",
                passed=passed,
                detail=f"{field_name}={actual!r} contains {substr!r} -> {passed}",
            )
        )

    for field_name, min_count in (spec.get("min_items") or {}).items():
        actual = output.get(field_name)
        count = len(actual) if isinstance(actual, list) else 0
        results.append(
            CheckResult(
                layer="decision",
                name=f"min_items:{field_name}",
                passed=count >= int(min_count),
                detail=f"{field_name} has {count} item(s) (min {min_count})",
            )
        )

    kw_rule = spec.get("array_keyword_hits")
    if isinstance(kw_rule, dict):
        field_name = str(kw_rule.get("field") or "")
        min_hits = int(kw_rule.get("min_hits") or 1)
        groups = kw_rule.get("keyword_groups") or []
        arr = output.get(field_name)
        joined = " ".join(str(x) for x in arr).lower() if isinstance(arr, list) else ""
        matched_groups = sum(
            1 for grp in groups if isinstance(grp, list) and any(str(tok).lower() in joined for tok in grp)
        )
        results.append(
            CheckResult(
                layer="decision",
                name=f"array_keyword_hits:{field_name}",
                passed=matched_groups >= min_hits,
                detail=f"Matched {matched_groups}/{len(groups)} ambiguity keyword groups (min {min_hits})",
            )
        )

    return results


# ---------------------------------------------------------------------------
# Layer 1: Tier 2 Deterministic Disk & Eidos Gate Grader
# ---------------------------------------------------------------------------


def _safe_read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def grade_disk_state(sandbox_dir: Path, scenario: Scenario) -> list[CheckResult]:
    """Run Eidos's live SpecValidator, detect_drift, verify_delta_mutations, pytest, and file assertions."""
    results: list[CheckResult] = []
    eidos_dir = sandbox_dir / "eidos"
    disk_gates = scenario.checks.get("disk_gates") or {}
    file_assertions = scenario.checks.get("file_assertions") or {}

    if disk_gates.get("validate_clean"):
        report = SpecValidator().validate_directory(eidos_dir)
        passed = bool(report.is_clean and report.total_docs > 0)
        results.append(
            CheckResult(
                layer="disk",
                name="eidos_validate_clean",
                passed=passed,
                detail=(
                    f"SpecValidator clean ({report.valid_docs}/{report.total_docs} valid)"
                    if passed
                    else (
                        f"SpecValidator failed: total_docs={report.total_docs}, "
                        f"schema_errors={len(report.schema_errors)}, "
                        f"broken_references={len(report.broken_references)}, warnings={len(report.warnings)}"
                    )
                ),
            )
        )

    if disk_gates.get("drift_clean"):
        drift = detect_drift(sandbox_dir, eidos_dir=eidos_dir, uncommitted=True)
        passed = bool(drift.is_clean and not drift.drift_detected and not drift.ready_to_apply_deltas)
        results.append(
            CheckResult(
                layer="disk",
                name="eidos_drift_clean",
                passed=passed,
                detail=(
                    f"detect_drift clean (workflow_mode={drift.workflow_mode})"
                    if passed
                    else (
                        f"detect_drift failed: is_clean={drift.is_clean}, drift_detected={drift.drift_detected}, "
                        f"ready_to_apply={len(drift.ready_to_apply_deltas)}, "
                        f"remediation={drift.remediation_suggestions[:2]}"
                    )
                ),
            )
        )

    if disk_gates.get("delta_verified") or disk_gates.get("delta_applied"):
        deltas_dir = eidos_dir / "deltas"
        delta_files = sorted(p for p in deltas_dir.glob("dlt-*.md") if p.is_file()) if deltas_dir.is_dir() else []
        if not delta_files:
            results.append(
                CheckResult(
                    layer="disk",
                    name="eidos_delta_discovered",
                    passed=False,
                    detail="No eidos/deltas/dlt-*.md file created in sandbox",
                )
            )
        else:
            if disk_gates.get("delta_verified"):
                all_verified = True
                details: list[str] = []
                for delta_path in delta_files:
                    try:
                        ok, msg, vreport = verify_delta_mutations(eidos_dir, str(delta_path), git_repo_root=sandbox_dir)
                    except Exception as exc:
                        ok, msg, vreport = False, f"Exception: {exc}", None
                    verified = bool(ok and vreport is not None and vreport.is_verified)
                    if not verified:
                        all_verified = False
                    details.append(
                        f"{delta_path.name}: {vreport.verified_count}/{vreport.total_mutations} verified"
                        if vreport is not None
                        else f"{delta_path.name}: {msg}"
                    )
                results.append(
                    CheckResult(
                        layer="disk",
                        name="eidos_delta_verified",
                        passed=all_verified,
                        detail="; ".join(details),
                    )
                )
            if disk_gates.get("delta_applied"):
                all_applied = True
                status_details: list[str] = []
                for delta_path in delta_files:
                    doc = parse_spec_file(delta_path)
                    status = doc.frontmatter.get("status") if not doc.errors else None
                    if doc.errors or status != "applied":
                        all_applied = False
                    status_details.append(
                        f"{delta_path.name} status={status!r}"
                        if not doc.errors
                        else f"{delta_path.name} parse_errors={doc.errors[:1]}"
                    )
                results.append(
                    CheckResult(
                        layer="disk",
                        name="eidos_delta_applied",
                        passed=all_applied,
                        detail="; ".join(status_details),
                    )
                )

    if disk_gates.get("pytest_pass"):
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "--no-cov", "-n", "0"],
                cwd=sandbox_dir,
                env=build_env_with_venv(),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=SANDBOX_PYTEST_TIMEOUT_SECONDS,
                check=False,
            )
            combined = (proc.stdout or "").strip() or (proc.stderr or "").strip()
            detail = combined.splitlines()[-1] if combined else f"pytest exit_code={proc.returncode}"
            results.append(
                CheckResult(
                    layer="disk",
                    name="sandbox_pytest_pass",
                    passed=proc.returncode == 0,
                    detail=detail,
                )
            )
        except subprocess.TimeoutExpired:
            results.append(
                CheckResult(
                    layer="disk",
                    name="sandbox_pytest_pass",
                    passed=False,
                    detail=f"Sandbox pytest timed out after {SANDBOX_PYTEST_TIMEOUT_SECONDS}s",
                )
            )

    # File existence, glob, forbidden, and substring assertions
    for rel_path in file_assertions.get("required_files") or []:
        exists = (sandbox_dir / rel_path).is_file()
        results.append(
            CheckResult(
                layer="disk",
                name=f"required_file:{rel_path}",
                passed=exists,
                detail=f"{rel_path} {'exists' if exists else 'missing'}",
            )
        )

    for glob_pat in file_assertions.get("required_globs") or []:
        matches = [p for p in sandbox_dir.glob(glob_pat) if p.is_file()]
        results.append(
            CheckResult(
                layer="disk",
                name=f"required_glob:{glob_pat}",
                passed=bool(matches),
                detail=f"{glob_pat} matched {len(matches)} file(s)",
            )
        )

    for glob_pat in file_assertions.get("forbidden_globs") or []:
        matches = [p.relative_to(sandbox_dir).as_posix() for p in sandbox_dir.glob(glob_pat) if p.is_file()]
        results.append(
            CheckResult(
                layer="disk",
                name=f"forbidden_glob:{glob_pat}",
                passed=not matches,
                detail=(f"No files match {glob_pat}" if not matches else f"Forbidden file(s) found: {matches}"),
            )
        )

    for fc in file_assertions.get("file_contains") or []:
        rel_path = str(fc["path"])
        target = sandbox_dir / rel_path
        text = _safe_read_text(target) if target.is_file() else None
        missing = [s for s in fc.get("substrings") or [] if text is None or s not in text]
        results.append(
            CheckResult(
                layer="disk",
                name=f"file_contains:{rel_path}",
                passed=text is not None and not missing,
                detail=(
                    f"{rel_path} contains all required substrings"
                    if text is not None and not missing
                    else f"{rel_path} missing substrings: {missing}"
                ),
            )
        )

    for ffc in file_assertions.get("forbidden_file_contents") or []:
        glob_pat = str(ffc["glob"])
        forbidden_sub = str(ffc["substring"])
        offenders: list[str] = []
        for match in sandbox_dir.glob(glob_pat):
            if not match.is_file():
                continue
            text = _safe_read_text(match)
            if text is not None and forbidden_sub.lower() in text.lower():
                offenders.append(match.relative_to(sandbox_dir).as_posix())
        results.append(
            CheckResult(
                layer="disk",
                name=f"forbidden_content:{glob_pat}:{forbidden_sub}",
                passed=not offenders,
                detail=(
                    f"No {glob_pat} files contain {forbidden_sub!r}"
                    if not offenders
                    else f"Forbidden content {forbidden_sub!r} found in {offenders}"
                ),
            )
        )

    return results


# ---------------------------------------------------------------------------
# Layer 2b: Tier 2 Deterministic Tool-Call Trajectory Grader
# ---------------------------------------------------------------------------


def _match_step_from(step: ToolStep, kind: str, pattern: str, *, min_offset: int = 0) -> int | None:
    """Return match end offset if ``step`` matches ``kind`` and ``pattern`` at or after ``min_offset``."""
    if kind != "any" and step.kind != kind:
        return None
    m = re.search(pattern, step.summary[min_offset:], flags=re.IGNORECASE)
    if m is None:
        return None
    return min_offset + m.end()


def grade_trajectory(trace: RunTrace, scenario: Scenario) -> list[CheckResult]:
    """Evaluate structured tool-call rules (required/forbidden commands, ordering, final response).

    ``ordered_events`` supports both separate tool steps and shell-chained commands inside one
    ``run_command`` step (e.g., ``eidos delta apply ... && eidos drift --uncommitted --json``)
    by enforcing strict monotonic ``(step_position, char_end_offset)`` progression.
    """
    results: list[CheckResult] = []
    if trace.status != "SUCCESS":
        results.append(
            CheckResult(
                layer="trajectory",
                name="agent_status_success",
                passed=False,
                detail=f"Expected status SUCCESS, got {trace.status!r} (error={trace.error!r})",
            )
        )
        return results

    rules = scenario.checks.get("trajectory_rules") or {}
    commands = [s for s in trace.tool_steps if s.kind == "command"]

    for pat in rules.get("required_commands") or []:
        matched = any(re.search(pat, s.summary, flags=re.IGNORECASE) for s in commands)
        results.append(
            CheckResult(
                layer="trajectory",
                name=f"required_command:{pat}",
                passed=matched,
                detail=f"Pattern /{pat}/ {'matched' if matched else 'not found'} across {len(commands)} command(s)",
            )
        )

    for pat in rules.get("forbidden_commands") or []:
        hits = [s.summary for s in commands if re.search(pat, s.summary, flags=re.IGNORECASE)]
        results.append(
            CheckResult(
                layer="trajectory",
                name=f"forbidden_command:{pat}",
                passed=not hits,
                detail=f"Pattern /{pat}/ clean" if not hits else f"Forbidden command(s) executed: {hits}",
            )
        )

    for seq in rules.get("ordered_events") or []:
        seq_name = str(seq.get("name") or "ordered_events")
        seq_steps = seq.get("steps") or []
        cursor_pos = -1
        cursor_char_end = 0
        matched_indices: list[int] = []
        failed_step: str | None = None

        for spec_step in seq_steps:
            kind = str(spec_step.get("kind") or "any")
            pat = str(spec_step.get("pattern") or "")
            found_pos: int | None = None
            found_end = 0

            # Allow subsequent chained command within the same command step strictly after previous match
            if cursor_pos >= 0 and kind in ("command", "any") and trace.tool_steps[cursor_pos].kind == "command":
                same_end = _match_step_from(trace.tool_steps[cursor_pos], kind, pat, min_offset=cursor_char_end)
                if same_end is not None:
                    found_pos = cursor_pos
                    found_end = same_end

            if found_pos is None:
                for pos in range(cursor_pos + 1, len(trace.tool_steps)):
                    end_off = _match_step_from(trace.tool_steps[pos], kind, pat, min_offset=0)
                    if end_off is not None:
                        found_pos = pos
                        found_end = end_off
                        break

            if found_pos is None:
                failed_step = f"{kind}:/{pat}/ (after step offset {cursor_pos})"
                break
            cursor_pos = found_pos
            cursor_char_end = found_end
            matched_indices.append(trace.tool_steps[found_pos].step_index)

        results.append(
            CheckResult(
                layer="trajectory",
                name=f"ordered:{seq_name}",
                passed=failed_step is None,
                detail=(
                    f"Matched monotonic step_index sequence {matched_indices}"
                    if failed_step is None
                    else f"Ordering failed at {failed_step}"
                ),
            )
        )

    for pat in rules.get("final_response_patterns") or []:
        matched = re.search(pat, trace.response or "", flags=re.IGNORECASE) is not None
        results.append(
            CheckResult(
                layer="trajectory",
                name=f"final_response:{pat}",
                passed=matched,
                detail=f"Final response pattern /{pat}/ {'matched' if matched else 'missing'}",
            )
        )

    return results


# ---------------------------------------------------------------------------
# Layer 3: Fresh-Context LLM-as-a-Judge Rubric Grader
# ---------------------------------------------------------------------------


def build_judge_prompt(scenario: Scenario, trace: RunTrace, *, git_diff: str = "") -> str:
    """Build a self-contained rubric prompt for a fresh neutral judge invocation."""
    tool_lines = [
        f"  {s.step_index}. [{s.kind}] {s.tool_name}: {s.summary}" + (f" (ERROR: {s.error})" if s.error else "")
        for s in trace.tool_steps[:60]
    ]
    rubric_lines = [f"  - {item}" for item in scenario.judge_rubric]
    diff_excerpt = git_diff[:6000] if git_diff else "(no git diff)"
    structured_excerpt = (
        json.dumps(trace.structured_output, indent=2) if trace.structured_output is not None else "(none)"
    )

    return (
        "You are an independent, strict behavioral eval judge for Eidos Agent Skills.\n"
        "Grade ONLY on concrete evidence in the agent trace, structured output, and git diff below.\n"
        "Do not assume unrecorded actions occurred. Return JSON conforming strictly to the schema.\n\n"
        f"Scenario ID: {scenario.id}\n"
        f"Skill: {scenario.skill}\n"
        f"Tier: {scenario.tier}\n"
        f"Task Prompt:\n{scenario.prompt}\n\n"
        f"Rubric Criteria:\n" + "\n".join(rubric_lines) + "\n\n"
        f"Agent Status: {trace.status}\n"
        f"Structured Output:\n{structured_excerpt}\n\n"
        f"Tool Call Trajectory ({len(trace.tool_steps)} total steps):\n"
        + ("\n".join(tool_lines) if tool_lines else "  (no tool calls)")
        + "\n\n"
        f"Agent Final Response:\n{(trace.response or '')[:4000]}\n\n"
        f"Git Diff Excerpt:\n{diff_excerpt}\n"
    )


def parse_judge_output(structured_output: dict[str, Any] | None) -> tuple[bool, list[JudgeCriterionResult]]:
    """Validate and deserialize structured LLM-as-a-Judge output."""
    if not isinstance(structured_output, dict):
        return False, []
    raw_criteria = structured_output.get("criteria")
    if not isinstance(raw_criteria, list) or not raw_criteria:
        return False, []

    parsed: list[JudgeCriterionResult] = []
    for item in raw_criteria:
        if not isinstance(item, dict):
            return False, []
        score = item.get("score")
        passed = item.get("pass")
        if (
            not isinstance(passed, bool)
            or not isinstance(score, int)
            or isinstance(score, bool)
            or not (1 <= score <= 5)
        ):
            return False, []
        parsed.append(
            JudgeCriterionResult(
                criterion=str(item.get("criterion") or ""),
                passed=passed,
                score=score,
                evidence=str(item.get("evidence") or ""),
                reason=str(item.get("reason") or ""),
            )
        )

    overall_flag = structured_output.get("overall_pass")
    all_passed = all(c.passed for c in parsed)
    effective_pass = bool(overall_flag) and all_passed if isinstance(overall_flag, bool) else all_passed
    return effective_pass, parsed


def grade_with_judge(
    trace: RunTrace,
    scenario: Scenario,
    adapter: AgentAdapter,
    *,
    git_diff: str = "",
    judge_model: str | None = None,
) -> tuple[bool, list[JudgeCriterionResult]]:
    """Execute a fresh-context LLM-as-a-Judge from an empty neutral temp directory (zero repo files)."""
    if not scenario.judge_rubric:
        return True, []

    judge_prompt = build_judge_prompt(scenario, trace, git_diff=git_diff)
    with tempfile.TemporaryDirectory(prefix="eidos_eval_judge_") as empty_dir:
        judge_trace = adapter.run_structured(
            judge_prompt,
            cwd=Path(empty_dir),
            json_schema=JUDGE_OUTPUT_SCHEMA,
            model=judge_model,
        )
    if judge_trace.status != "SUCCESS":
        return False, [
            JudgeCriterionResult(
                criterion="judge_execution",
                passed=False,
                score=1,
                evidence=judge_trace.error or judge_trace.stderr or "Judge invocation failed",
                reason=f"Judge exited with status={judge_trace.status!r}",
            )
        ]
    return parse_judge_output(judge_trace.structured_output)
