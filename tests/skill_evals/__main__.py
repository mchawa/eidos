"""CLI entrypoint: ``uv run python -m tests.skill_evals <list|run|grade>``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tests.skill_evals.adapters import AgentAdapter, AgyAdapter, CustomCommandAdapter
from tests.skill_evals.models import VALID_SKILLS, load_scenarios
from tests.skill_evals.runner import format_markdown_report, grade_transcript_file, run_eval_suite, write_report

DEFAULT_REPORT_PATH = Path(".cache") / "skill_evals" / "report.json"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tests.skill_evals",
        description="Dual-tier AI Agent Skill Behavioral Eval Harness (first-class Antigravity agy).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # list
    p_list = sub.add_parser("list", help="List behavioral eval scenarios.")
    p_list.add_argument("--tier", choices=["decision", "e2e", "all"], default="all")
    p_list.add_argument("--skill", choices=sorted(VALID_SKILLS), default=None)
    p_list.add_argument("--json", action="store_true", dest="as_json")

    # run
    p_run = sub.add_parser("run", help="Run live behavioral evals via agy or custom CLI.")
    p_run.add_argument("--tier", choices=["decision", "e2e", "all"], default="all")
    p_run.add_argument("--skill", choices=sorted(VALID_SKILLS), default=None)
    p_run.add_argument("--scenario", default=None, help="Run a single scenario by ID.")
    p_run.add_argument("--agent", choices=["agy", "custom"], default="agy")
    p_run.add_argument(
        "--agent-cmd",
        default=None,
        help="Command template for --agent custom ({prompt}, {cwd}, {schema_file}).",
    )
    p_run.add_argument("--model", default=None, help="Model slug for agy (--model).")
    p_run.add_argument("--effort", default=None, help="Reasoning effort for agy (--effort).")
    p_run.add_argument("--print-timeout", default="10m", help="Timeout passed to agy --print-timeout (default: 10m).")
    p_run.add_argument(
        "--judge",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Enable/disable LLM-as-a-Judge.",
    )
    p_run.add_argument("--judge-model", default=None, help="Optional separate model slug for the LLM judge.")
    p_run.add_argument("--trials", type=int, default=1, help="Trials per scenario per variant (default: 1).")
    p_run.add_argument("--compare-ref", default=None, help="Git ref (e.g. main) for A/B baseline comparison.")
    p_run.add_argument("--ablate", action="store_true", help="Also run a no-skills/no-AGENTS.md ablation control.")
    p_run.add_argument("--out", type=Path, default=DEFAULT_REPORT_PATH, help="Output report path (.json or .md).")
    p_run.add_argument("--json", action="store_true", dest="as_json")

    # grade
    p_grade = sub.add_parser("grade", help="Re-grade a saved agy stream-json, json, or plain-text transcript.")
    p_grade.add_argument("--scenario", required=True, help="Scenario ID to grade against.")
    p_grade.add_argument("transcript", type=Path, help="Path to saved transcript (.jsonl, .json, .txt, .md).")
    p_grade.add_argument(
        "--sandbox", type=Path, default=None, help="Optional sandbox directory for Layer 1 disk gates."
    )
    p_grade.add_argument("--judge", action="store_true", default=False, help="Also run fresh agy LLM-as-a-Judge.")
    p_grade.add_argument("--judge-model", default=None, help="Model slug for optional LLM judge.")
    p_grade.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    scenarios = load_scenarios()

    if args.command == "list":
        filtered = [
            s
            for s in scenarios
            if (args.tier == "all" or s.tier == args.tier) and (args.skill is None or s.skill == args.skill)
        ]
        if args.as_json:
            print(
                json.dumps(
                    [{"id": s.id, "tier": s.tier, "skill": s.skill, "title": s.title} for s in filtered],
                    indent=2,
                )
            )
        else:
            for s in filtered:
                print(f"[{s.tier:8s}] ({s.skill:12s}) {s.id}: {s.title}")
        return 0

    if args.command == "grade":
        matches = [s for s in scenarios if s.id == args.scenario]
        if not matches:
            print(f"Unknown scenario id: {args.scenario}", file=sys.stderr)
            return 2
        if not args.transcript.is_file():
            print(f"Transcript file not found: {args.transcript}", file=sys.stderr)
            return 2
        if args.sandbox is not None and not args.sandbox.is_dir():
            print(f"Sandbox directory not found: {args.sandbox}", file=sys.stderr)
            return 2
        judge_adapter: AgentAdapter | None = AgyAdapter(model=args.judge_model) if args.judge else None
        res = grade_transcript_file(
            matches[0],
            args.transcript,
            sandbox_dir=args.sandbox,
            use_judge=args.judge,
            judge_adapter=judge_adapter,
            judge_model=args.judge_model,
        )
        if args.as_json:
            print(json.dumps(res.to_dict(), indent=2))
        else:
            verdict = "PASS" if res.passed else "FAIL"
            print(f"[{verdict}] {res.scenario_id} (det={res.deterministic_passed}, judge={res.judge_passed})")
            for chk in res.checks:
                mark = "PASS" if chk.passed else "FAIL"
                print(f"  - [{mark}] ({chk.layer}) {chk.name}: {chk.detail}")
        return 0 if res.passed else 1

    # run
    selected = [
        s
        for s in scenarios
        if (args.tier == "all" or s.tier == args.tier)
        and (args.skill is None or s.skill == args.skill)
        and (args.scenario is None or s.id == args.scenario)
    ]
    if not selected:
        print("No scenarios matched the requested filters.", file=sys.stderr)
        return 2

    adapter: AgentAdapter
    if args.agent == "custom":
        if not args.agent_cmd:
            print("--agent-cmd is required when --agent custom is selected.", file=sys.stderr)
            return 2
        adapter = CustomCommandAdapter(command_template=args.agent_cmd)
    else:
        adapter = AgyAdapter(model=args.model, effort=args.effort, print_timeout=args.print_timeout)

    judge_adapter = AgyAdapter(
        model=args.judge_model or args.model,
        effort=args.effort,
        print_timeout=args.print_timeout,
    )
    try:
        report = run_eval_suite(
            selected,
            adapter,
            trials=args.trials,
            compare_ref=args.compare_ref,
            ablate=args.ablate,
            use_judge=args.judge,
            judge_adapter=judge_adapter if args.agent == "agy" else adapter,
            judge_model=args.judge_model,
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    json_path, md_path = write_report(report, args.out)
    if args.as_json:
        print(json.dumps(report, indent=2))
    else:
        print(format_markdown_report(report))
        print(f"Reports written to: {json_path} and {md_path}")

    cand_summary = (report.get("variants") or {}).get("candidate") or {}
    total = int(cand_summary.get("total") or 0)
    passed = int(cand_summary.get("passed") or 0)
    return 0 if total > 0 and passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
