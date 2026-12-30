"""Benchmark orchestrator, multi-trial A/B aggregator, and JSON/Markdown report writer."""

from __future__ import annotations

import json
import subprocess
import tempfile
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from tests.skill_evals.adapters import AgentAdapter, load_transcript_file
from tests.skill_evals.grader import (
    grade_decision_output,
    grade_disk_state,
    grade_trajectory,
    grade_with_judge,
)
from tests.skill_evals.models import CheckResult, Scenario, TrialResult
from tests.skill_evals.sandbox import REPO_ROOT, build_tier1_workspace, build_tier2_sandbox

_UNTRACKED_SKIP_PARTS = frozenset({"__pycache__", ".pytest_cache", ".cache", ".git"})


def _capture_sandbox_git_diff(sandbox_dir: Path) -> str:
    """Capture tracked ``git diff HEAD`` plus previews of newly created untracked non-cache files."""
    parts: list[str] = []
    proc = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        parts.append(proc.stdout.rstrip())

    ls_proc = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=sandbox_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if ls_proc.returncode == 0 and ls_proc.stdout.strip():
        for rel in sorted(ln.strip() for ln in ls_proc.stdout.splitlines() if ln.strip()):
            rel_path = Path(rel)
            if any(seg in _UNTRACKED_SKIP_PARTS for seg in rel_path.parts):
                continue
            full_path = sandbox_dir / rel_path
            if not full_path.is_file():
                continue
            try:
                content = full_path.read_text(encoding="utf-8", errors="replace")[:2000]
            except OSError:
                continue
            parts.append(f"+++ new file: {rel}\n{content.rstrip()}")

    return "\n\n".join(parts)


def _validate_compare_ref(repo_root: Path, compare_ref: str) -> None:
    """Fail fast before running live trials if ``compare_ref`` is unsafe or unresolvable."""
    cleaned = compare_ref.strip()
    if not cleaned or cleaned.startswith("-") or any(ch.isspace() for ch in cleaned):
        raise ValueError(f"Invalid --compare-ref value: {compare_ref!r}")
    proc = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{cleaned}^{{commit}}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"--compare-ref '{cleaned}' does not resolve to a commit in {repo_root}")


def execute_single_trial(
    scenario: Scenario,
    adapter: AgentAdapter,
    *,
    variant: str = "candidate",
    variant_ref: str | None = None,
    ablate: bool = False,
    trial_index: int = 1,
    use_judge: bool = True,
    judge_adapter: AgentAdapter | None = None,
    judge_model: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> TrialResult:
    """Run one scenario trial inside an isolated temp workspace and apply all grading layers."""
    with tempfile.TemporaryDirectory(prefix=f"eidos_eval_{scenario.id}_") as tmp_dir:
        ws = Path(tmp_dir) / "workspace"
        checks: list[CheckResult] = []
        git_diff = ""

        if scenario.tier == "decision":
            build_tier1_workspace(scenario, ws, repo_root=repo_root, variant_ref=variant_ref, ablate=ablate)
            assert scenario.json_schema is not None
            trace = adapter.run_structured(scenario.prompt, cwd=ws, json_schema=scenario.json_schema)
            checks.extend(grade_decision_output(trace, scenario))
        else:
            build_tier2_sandbox(scenario, ws, repo_root=repo_root, variant_ref=variant_ref, ablate=ablate)
            trace = adapter.run_e2e(scenario.prompt, cwd=ws)
            checks.extend(grade_disk_state(ws, scenario))
            checks.extend(grade_trajectory(trace, scenario))
            git_diff = _capture_sandbox_git_diff(ws)

        det_passed = bool(checks) and all(c.passed for c in checks)

        judge_passed: bool | None = None
        judge_results = []
        if use_judge and scenario.judge_rubric and trace.status == "SUCCESS":
            j_adapter = judge_adapter or adapter
            judge_passed, judge_results = grade_with_judge(
                trace,
                scenario,
                j_adapter,
                git_diff=git_diff,
                judge_model=judge_model,
            )

        overall = det_passed and (True if judge_passed is None else judge_passed)
        return TrialResult(
            scenario_id=scenario.id,
            tier=scenario.tier,
            skill=scenario.skill,
            variant=variant,
            trial_index=trial_index,
            passed=overall,
            deterministic_passed=det_passed,
            judge_passed=judge_passed,
            checks=checks,
            judge_results=judge_results,
            duration_seconds=trace.duration_seconds,
            num_turns=trace.num_turns,
            usage=dict(trace.usage),
            status=trace.status,
            error=trace.error,
        )


def run_eval_suite(
    scenarios: list[Scenario],
    adapter: AgentAdapter,
    *,
    trials: int = 1,
    compare_ref: str | None = None,
    ablate: bool = False,
    use_judge: bool = True,
    judge_adapter: AgentAdapter | None = None,
    judge_model: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Run all selected scenarios across requested variants and trials, returning an aggregated report."""
    effective_trials = max(1, int(trials))
    if compare_ref:
        _validate_compare_ref(repo_root, compare_ref)

    variants: list[tuple[str, str | None, bool]] = [("candidate", None, False)]
    if compare_ref:
        variants.append((f"baseline:{compare_ref}", compare_ref, False))
    if ablate:
        variants.append(("ablated", None, True))

    all_results: list[TrialResult] = []
    for variant_label, v_ref, is_ablate in variants:
        for sc in scenarios:
            for trial_idx in range(1, effective_trials + 1):
                res = execute_single_trial(
                    sc,
                    adapter,
                    variant=variant_label,
                    variant_ref=v_ref,
                    ablate=is_ablate,
                    trial_index=trial_idx,
                    use_judge=use_judge,
                    judge_adapter=judge_adapter,
                    judge_model=judge_model,
                    repo_root=repo_root,
                )
                all_results.append(res)

    return aggregate_report(all_results, compare_ref=compare_ref, ablate=ablate, trials=effective_trials)


def aggregate_report(
    results: list[TrialResult],
    *,
    compare_ref: str | None = None,
    ablate: bool = False,
    trials: int = 1,
) -> dict[str, Any]:
    """Aggregate per-variant, per-skill, and A/B delta statistics from trial results."""
    by_variant: dict[str, list[TrialResult]] = defaultdict(list)
    for r in results:
        by_variant[r.variant].append(r)

    variant_summaries: dict[str, dict[str, Any]] = {}
    for variant, items in by_variant.items():
        total = len(items)
        passed = sum(1 for r in items if r.passed)
        det_passed = sum(1 for r in items if r.deterministic_passed)
        total_tokens = sum(r.usage.get("total_tokens", 0) for r in items)
        total_duration = sum(r.duration_seconds for r in items)

        by_skill: dict[str, dict[str, Any]] = {}
        skill_groups: dict[str, list[TrialResult]] = defaultdict(list)
        for r in items:
            skill_groups[r.skill].append(r)
        for skill, s_items in sorted(skill_groups.items()):
            s_pass = sum(1 for r in s_items if r.passed)
            by_skill[skill] = {
                "passed": s_pass,
                "total": len(s_items),
                "pass_rate": round(s_pass / len(s_items), 4) if s_items else 0.0,
            }

        variant_summaries[variant] = {
            "passed": passed,
            "deterministic_passed": det_passed,
            "total": total,
            "pass_rate": round(passed / total, 4) if total else 0.0,
            "deterministic_pass_rate": round(det_passed / total, 4) if total else 0.0,
            "total_tokens": total_tokens,
            "total_duration_seconds": round(total_duration, 3),
            "by_skill": by_skill,
        }

    comparisons: dict[str, dict[str, Any]] = {}
    cand = variant_summaries.get("candidate")
    if cand is not None:
        for other_label, other in variant_summaries.items():
            if other_label == "candidate":
                continue
            comparisons[f"candidate_vs_{other_label}"] = {
                "pass_rate_delta": round(cand["pass_rate"] - other["pass_rate"], 4),
                "deterministic_pass_rate_delta": round(
                    cand["deterministic_pass_rate"] - other["deterministic_pass_rate"], 4
                ),
                "token_delta": cand["total_tokens"] - other["total_tokens"],
            }

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "trials_per_scenario": max(1, int(trials)),
        "compare_ref": compare_ref,
        "ablate": ablate,
        "variants": variant_summaries,
        "comparisons": comparisons,
        "results": [r.to_dict() for r in results],
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    """Render a compact Markdown summary table for local review or PR comments."""
    lines = [
        "# Eidos Agent Skill Behavioral Eval Report",
        "",
        f"- **Generated**: `{report['generated_at']}`",
        f"- **Trials per scenario**: `{report['trials_per_scenario']}`",
        "",
        "## Variant Summary",
        "",
        "| Variant | Passed | Pass Rate | Deterministic Rate | Total Tokens | Duration (s) |",
        "| :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for variant, summary in (report.get("variants") or {}).items():
        lines.append(
            f"| `{variant}` | {summary['passed']}/{summary['total']} | "
            f"{summary['pass_rate'] * 100:.1f}% | {summary['deterministic_pass_rate'] * 100:.1f}% | "
            f"{summary['total_tokens']} | {summary['total_duration_seconds']:.1f} |"
        )

    comparisons = report.get("comparisons") or {}
    if comparisons:
        lines.extend(["", "## A/B Deltas", ""])
        for comp_name, delta in comparisons.items():
            lines.append(
                f"- **`{comp_name}`**: pass rate `{delta['pass_rate_delta'] * 100:+.1f}%`, "
                f"deterministic `{delta['deterministic_pass_rate_delta'] * 100:+.1f}%`, "
                f"tokens `{delta['token_delta']:+d}`"
            )

    lines.extend(
        [
            "",
            "## Scenario Results",
            "",
            "| Variant | Scenario | Tier | Skill | Trial | Verdict | Det | Judge |",
            "| :--- | :--- | :--- | :--- | ---: | :--- | :--- | :--- |",
        ]
    )
    for row in report.get("results") or []:
        verdict = "PASS" if row["passed"] else "FAIL"
        det = "PASS" if row["deterministic_passed"] else "FAIL"
        judge = "SKIP" if row["judge_passed"] is None else ("PASS" if row["judge_passed"] else "FAIL")
        lines.append(
            f"| `{row['variant']}` | `{row['scenario_id']}` | `{row['tier']}` | `{row['skill']}` | "
            f"{row['trial_index']} | **{verdict}** | {det} | {judge} |"
        )
    lines.append("")
    return "\n".join(lines)


def write_report(report: dict[str, Any], out_path: Path) -> tuple[Path, Path]:
    """Write structured JSON report plus companion Markdown summary."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".md":
        md_path = out_path
        json_path = out_path.with_suffix(".json")
    else:
        json_path = out_path
        md_path = out_path.with_suffix(".md")

    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(format_markdown_report(report), encoding="utf-8")
    return json_path, md_path


def grade_transcript_file(
    scenario: Scenario,
    transcript_path: Path,
    *,
    sandbox_dir: Path | None = None,
    use_judge: bool = False,
    judge_adapter: AgentAdapter | None = None,
    judge_model: str | None = None,
) -> TrialResult:
    """Re-grade a saved ``agy`` stream-json, json envelope, or plain-text transcript offline."""
    trace = load_transcript_file(transcript_path)
    checks: list[CheckResult] = []
    if scenario.tier == "decision":
        checks.extend(grade_decision_output(trace, scenario))
    else:
        if sandbox_dir is not None:
            checks.extend(grade_disk_state(sandbox_dir, scenario))
        checks.extend(grade_trajectory(trace, scenario))

    det_passed = bool(checks) and all(c.passed for c in checks)
    judge_passed: bool | None = None
    judge_results = []
    if use_judge and judge_adapter is not None and scenario.judge_rubric and trace.status == "SUCCESS":
        git_diff = _capture_sandbox_git_diff(sandbox_dir) if sandbox_dir is not None else ""
        judge_passed, judge_results = grade_with_judge(
            trace,
            scenario,
            judge_adapter,
            git_diff=git_diff,
            judge_model=judge_model,
        )

    overall = det_passed and (True if judge_passed is None else judge_passed)
    return TrialResult(
        scenario_id=scenario.id,
        tier=scenario.tier,
        skill=scenario.skill,
        variant="replay",
        trial_index=1,
        passed=overall,
        deterministic_passed=det_passed,
        judge_passed=judge_passed,
        checks=checks,
        judge_results=judge_results,
        duration_seconds=trace.duration_seconds,
        num_turns=trace.num_turns,
        usage=dict(trace.usage),
        status=trace.status,
        error=trace.error,
    )
