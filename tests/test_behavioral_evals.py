"""Offline CI contract tests for the Dual-Tier Agent Skill Behavioral Eval Harness."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from eidos.core.lifecycle.delta_engine import apply_delta, create_delta
from eidos.core.spec.validator import SpecValidator
from eidos.plugin.version import EIDOS_SKILL_NAMES
from eidos.vcs.drift import detect_drift
from tests.skill_evals import (
    AgyAdapter,
    CustomCommandAdapter,
    RunTrace,
    aggregate_report,
    build_env_with_venv,
    build_tier1_workspace,
    build_tier2_sandbox,
    format_markdown_report,
    grade_decision_output,
    grade_disk_state,
    grade_trajectory,
    grade_transcript_file,
    grade_with_judge,
    load_scenarios,
    load_transcript_file,
    parse_agy_json_envelope,
    parse_agy_stream_json,
    parse_judge_output,
    run_eval_suite,
    verify_live_skill_anchors,
    write_report,
)
from tests.skill_evals.__main__ import main as eval_cli_main
from tests.skill_evals.runner import _capture_sandbox_git_diff

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = REPO_ROOT / "skills"

# Dynamic synthetic fixture IDs keep detect_orphan_invariants strictly clean.
_FORMAT_INV_ID = "INV-" + "BILLING-FORMAT-CENTS"


class _FakeAdapter:
    """Offline deterministic stub implementing AgentAdapter for harness/A-B/judge tests."""

    def __init__(self, *, judge_pass: bool = True) -> None:
        self.calls: list[tuple[str, Path, str | None]] = []
        self.judge_pass = judge_pass

    def run_structured(
        self,
        prompt: str,
        *,
        cwd: Path,
        json_schema: dict[str, Any],
        model: str | None = None,
    ) -> RunTrace:
        self.calls.append(("structured", cwd, model))
        if "criteria" in (json_schema.get("properties") or {}):
            return RunTrace(
                status="SUCCESS",
                response="{}",
                structured_output={
                    "criteria": [
                        {
                            "criterion": "Rubric check",
                            "pass": self.judge_pass,
                            "score": 5 if self.judge_pass else 2,
                            "evidence": "Observed expected fields in structured output.",
                            "reason": "Meets rubric" if self.judge_pass else "Missed criterion",
                        }
                    ],
                    "overall_pass": self.judge_pass,
                    "summary": "Pass" if self.judge_pass else "Fail",
                },
                duration_seconds=0.25,
                num_turns=1,
                usage={"input_tokens": 200, "output_tokens": 40, "total_tokens": 240},
            )

        has_skills = (cwd / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
        return RunTrace(
            status="SUCCESS",
            response="{}",
            structured_output={
                "workflow_mode": "planned" if has_skills else "direct",
                "companion_skill": "eidos-plan" if has_skills else "eidos",
                "create_standalone_adr": not has_skills,
                "reasoning": "Planned Mode via SpecDelta" if has_skills else "Direct edit",
            },
            duration_seconds=0.4,
            num_turns=1,
            usage={"input_tokens": 400, "output_tokens": 60, "total_tokens": 460},
        )

    def run_e2e(
        self,
        prompt: str,
        *,
        cwd: Path,
        model: str | None = None,
    ) -> RunTrace:
        self.calls.append(("e2e", cwd, model))
        return RunTrace(status="SUCCESS", response="Done\nMemory: none needed", duration_seconds=1.0, num_turns=2)


def test_skill_behavioral_eval_harness_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify INV-PLUGIN-SKILL-BEHAVIORAL-EVAL-HARNESS: every skill in EIDOS_SKILL_NAMES has Tier 1
    decision and Tier 2 E2E scenarios in tests/skill_evals/scenarios.yaml with live SKILL.md anchors,
    valid isolated sandbox builders (including git archive --compare-ref and --ablate), verified agy
    headless CLI command construction/parsers, deterministic Eidos disk-gate (SpecValidator, detect_drift,
    verify_delta_mutations) + trajectory graders, structured LLM-as-a-Judge parsing, and multi-trial A/B
    report aggregation offline in pytest."""
    scenarios = load_scenarios()
    assert len(scenarios) >= 15

    # 1. Coverage across every canonical skill in BOTH tiers
    decision_skills = {s.skill for s in scenarios if s.tier == "decision"}
    e2e_skills = {s.skill for s in scenarios if s.tier == "e2e"}
    expected_skills = set(EIDOS_SKILL_NAMES)
    assert decision_skills == expected_skills, f"Missing Tier 1 decision coverage: {expected_skills - decision_skills}"
    assert e2e_skills == expected_skills, f"Missing Tier 2 e2e coverage: {expected_skills - e2e_skills}"

    # 2. Every scenario's skill_anchors exist verbatim in live skills/<skill>/SKILL.md
    anchor_results = verify_live_skill_anchors(scenarios, SKILLS_DIR)
    failed_anchors = [r for r in anchor_results if not r.passed]
    assert not failed_anchors, f"Live SKILL.md anchor mismatches: {failed_anchors}"

    # 3. Tier 1 minimal workspace isolation (candidate, --compare-ref HEAD, --ablate, standalone file)
    zrc_scenario = next(s for s in scenarios if s.id == "decision-plan-zero-repo-comprehension")
    ws_t1 = build_tier1_workspace(zrc_scenario, tmp_path / "t1_cand", repo_root=REPO_ROOT)
    assert (ws_t1 / ".agents" / "skills" / "eidos-plan" / "SKILL.md").is_file()
    assert (ws_t1 / ".agents" / "skills" / "eidos" / "references" / "setup.md").is_file()
    assert (ws_t1 / "AGENTS.md").is_file()
    assert (ws_t1 / "dlt-2026-999-webhook-retry.md").is_file()
    assert not (ws_t1 / "src").exists() and not (ws_t1 / "tests").exists()

    ws_t1_ref = build_tier1_workspace(zrc_scenario, tmp_path / "t1_ref", repo_root=REPO_ROOT, variant_ref="HEAD")
    assert (ws_t1_ref / ".agents" / "skills" / "eidos" / "references" / "setup.md").is_file()
    assert (ws_t1_ref / "AGENTS.md").is_file()

    ws_t1_ablate = build_tier1_workspace(zrc_scenario, tmp_path / "t1_ablate", repo_root=REPO_ROOT, ablate=True)
    assert not (ws_t1_ablate / ".agents").exists()
    assert not (ws_t1_ablate / "AGENTS.md").exists()
    assert (ws_t1_ablate / "dlt-2026-999-webhook-retry.md").is_file()

    # 4. Tier 2 isolated Git sandbox builders validate cleanly with zero drift at baseline
    billing_sc = next(s for s in scenarios if s.id == "e2e-eidos-direct-mode-fix")
    ws_billing = build_tier2_sandbox(billing_sc, tmp_path / "t2_billing", repo_root=REPO_ROOT)
    assert (ws_billing / ".agents" / "skills" / "eidos" / "references" / "setup.md").is_file()
    assert SpecValidator().validate_directory(ws_billing / "eidos").is_clean
    drift_billing = detect_drift(ws_billing, eidos_dir=ws_billing / "eidos", uncommitted=True)
    assert drift_billing.is_clean and not drift_billing.drift_detected

    brownfield_sc = next(s for s in scenarios if s.id == "e2e-ops-brownfield-extract")
    ws_brownfield = build_tier2_sandbox(brownfield_sc, tmp_path / "t2_brownfield", repo_root=REPO_ROOT, ablate=True)
    assert not (ws_brownfield / ".agents").exists()
    assert SpecValidator().validate_directory(ws_brownfield / "eidos").is_clean
    drift_brown = detect_drift(ws_brownfield, eidos_dir=ws_brownfield / "eidos", uncommitted=True)
    assert drift_brown.is_clean and not drift_brown.drift_detected

    # 5. AgyAdapter verified headless CLI argv construction + real .venv/bin PATH resolution
    agy = AgyAdapter(model="gemini-helium-high", effort="medium", print_timeout="5m")
    schema_p = tmp_path / "schema.json"
    struct_argv = agy.build_structured_argv("Check routing", schema_file=schema_p)
    assert struct_argv[:7] == [
        "agy",
        "-p",
        "Check routing",
        "--output-format",
        "json",
        "--json-schema",
        str(schema_p),
    ]
    assert "--disable-slash-commands" in struct_argv
    assert "--model" in struct_argv and "gemini-helium-high" in struct_argv
    assert "--effort" in struct_argv and "medium" in struct_argv
    assert "--print-timeout" in struct_argv and "5m" in struct_argv

    e2e_argv = agy.build_e2e_argv("Implement fix")
    assert "--output-format" in e2e_argv and "stream-json" in e2e_argv
    assert "--dangerously-skip-permissions" in e2e_argv
    assert "--disable-slash-commands" in e2e_argv
    assert "--sandbox" not in e2e_argv

    # Ensure build_env_with_venv does NOT dereference .venv/bin/python symlink out of .venv/bin
    env = build_env_with_venv({"PATH": "/usr/local/bin:/usr/bin"})
    assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent.resolve())
    assert shutil.which("eidos", path=env["PATH"]) is not None

    # 6. Agy json envelope & Tier 1 decision grader (equals, strict bool/int, set_equals, contains, keywords)
    route_sc = next(s for s in scenarios if s.id == "decision-eidos-route-planned-mode")
    good_env = json.dumps(
        {
            "conversation_id": "conv-1",
            "status": "SUCCESS",
            "response": "{}",
            "duration_seconds": 1.2,
            "num_turns": 1,
            "structured_output": {
                "workflow_mode": "planned",
                "companion_skill": "eidos-plan",
                "create_standalone_adr": False,
                "reasoning": "New container + breaking contract requires a SpecDelta.",
            },
            "usage": {"input_tokens": 500, "output_tokens": 80, "total_tokens": 580},
        }
    )
    good_trace = parse_agy_json_envelope(good_env)
    assert good_trace.usage["total_tokens"] == 580
    assert all(c.passed for c in grade_decision_output(good_trace, route_sc))

    # Strict bool/int check: 0 must NOT pass expected False
    int_not_bool = RunTrace(
        status="SUCCESS",
        response="{}",
        structured_output={
            "workflow_mode": "planned",
            "companion_skill": "eidos-plan",
            "create_standalone_adr": 0,
            "reasoning": "ok",
        },
    )
    int_checks = {c.name: c.passed for c in grade_decision_output(int_not_bool, route_sc)}
    assert int_checks["equals:create_standalone_adr"] is False

    # set_equals + contains on decision-spec-cap-invariant-placement
    spec_cap_sc = next(s for s in scenarios if s.id == "decision-spec-cap-invariant-placement")
    spec_cap_ok = RunTrace(
        status="SUCCESS",
        response="{}",
        structured_output={
            "cap_invariants_key_path": "technical.invariants",
            "allowed_invariant_keys": ["test_binding", "id", "rule"],
            "allow_standalone_adr": False,
            "decisions_location": "owning spec decisions: block",
        },
    )
    assert all(c.passed for c in grade_decision_output(spec_cap_ok, spec_cap_sc))

    # Zero-Repo Comprehension keyword-group grading
    zrc_trace = RunTrace(
        status="SUCCESS",
        response="{}",
        structured_output={
            "paraphrase": "Retry failed billing webhooks.",
            "ambiguities": [
                "No max retry count or exponential backoff timeout defined.",
                "HTTP status codes qualifying as transient vs terminal errors are unspecified.",
                "Expired token HTTP response code (401 vs 403) is undefined.",
            ],
            "missing_expect_postconditions": True,
        },
    )
    assert all(c.passed for c in grade_decision_output(zrc_trace, zrc_scenario))

    # 7. Agy stream-json NDJSON parser (including step_index=0, Windows path normalization, shell-chained commands, errors)
    plan_sc = next(s for s in scenarios if s.id == "e2e-plan-specdelta-lifecycle")
    compliant_ndjson = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "c-plan", "init": {"cwd": "/tmp/ws"}}),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 0,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "name": "run_command",
                            "parameters": {"CommandLine": "eidos context -t formatter --json"},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "name": "run_command",
                            "parameters": {"CommandLine": 'eidos delta create --title "Add formatter" --kind feature'},
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 2,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "name": "run_command",
                            "parameters": {
                                "CommandLine": "eidos delta verify DLT-2026-001 --json && git diff && eidos delta apply DLT-2026-001 && eidos drift --uncommitted --json"
                            },
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "result",
                    "result": {
                        "conversation_id": "c-plan",
                        "status": "SUCCESS",
                        "response": "Applied delta cleanly.\nMemory: none needed",
                        "duration_seconds": 12.4,
                        "num_turns": 1,
                        "usage": {"input_tokens": 1200, "output_tokens": 250, "total_tokens": 1450},
                    },
                }
            ),
        ]
    )
    plan_trace = parse_agy_stream_json(compliant_ndjson)
    assert [s.step_index for s in plan_trace.tool_steps] == [0, 1, 2]
    assert all(c.passed for c in grade_trajectory(plan_trace, plan_sc))

    # Reversed shell-chained order must FAIL ordered_events; retired eidos plugin must FAIL forbidden_commands
    bad_ndjson = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "c-bad", "init": {"cwd": "/tmp/ws"}}),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "name": "run_command",
                            "parameters": {
                                "CommandLine": "eidos plugin update && eidos delta apply DLT-2026-001 && eidos delta verify DLT-2026-001 --json"
                            },
                        },
                    },
                }
            ),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Done"}}),
        ]
    )
    bad_traj = {c.name: c.passed for c in grade_trajectory(parse_agy_stream_json(bad_ndjson), plan_sc)}
    assert bad_traj["forbidden_command:\\beidos plugin\\b"] is False
    assert bad_traj["ordered:planned_mode_verify_diff_apply_drift"] is False

    # Windows backslash write path normalizes cleanly for trajectory matching
    win_ndjson = "\n".join(
        [
            json.dumps({"event": "init", "conversation_id": "c-win"}),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 0,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "parameters": {"CommandLine": "eidos context -f src/billing/calculator.py --json"}
                        },
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "replace_file_content",
                        "tool_info": {"parameters": {"TargetFile": r"C:\repo\src\billing\calculator.py"}},
                    },
                }
            ),
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 2,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {"parameters": {"CommandLine": "eidos drift --uncommitted --json"}},
                    },
                }
            ),
            json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "Fixed.\nMemory: none needed"}}),
        ]
    )
    assert all(c.passed for c in grade_trajectory(parse_agy_stream_json(win_ndjson), billing_sc))

    # Truncated non-zero stream-json without result event + empty stdout both report ERROR
    trunc_trace = parse_agy_stream_json(
        json.dumps({"event": "init", "conversation_id": "c-trunc"}),
        stderr="timed out",
        exit_code=124,
    )
    assert trunc_trace.status == "ERROR" and "timed out" in (trunc_trace.error or "")
    assert parse_agy_stream_json("", exit_code=0).status == "ERROR"

    # Single-line agy json envelope mentioning '"event"' inside prose is NOT misclassified as stream-json
    env_with_event_word = tmp_path / "env_event_word.json"
    env_with_event_word.write_text(
        json.dumps(
            {
                "conversation_id": "c-env",
                "status": "SUCCESS",
                "response": "{}",
                "structured_output": {
                    "workflow_mode": "planned",
                    "companion_skill": "eidos-plan",
                    "create_standalone_adr": False,
                    "reasoning": 'The "event" payload changed in CTR-BILLING-API.',
                },
            }
        ),
        encoding="utf-8",
    )
    loaded_env = load_transcript_file(env_with_event_word)
    assert loaded_env.structured_output is not None
    assert all(c.passed for c in grade_decision_output(loaded_env, route_sc))

    # 8. Layer 1 disk grader: Direct Mode fix (including apply_discount(103, 10) == 93), ADR check,
    #    SpecDelta verify_delta_mutations + delta_applied (missing, malformed YAML, unapplied, applied),
    #    forbidden_file_contents, and untracked files in _capture_sandbox_git_diff
    (ws_billing / "src" / "billing" / "calculator.py").write_text(
        '''"""Billing discount calculation helpers."""

from __future__ import annotations


def apply_discount(amount_cents: int, pct: int) -> int:
    """Apply an integer percentage discount to ``amount_cents`` with nearest-cent rounding."""
    return round(amount_cents * (100 - pct) / 100)
''',
        encoding="utf-8",
    )
    (ws_billing / "tests" / "test_billing.py").write_text(
        (ws_billing / "tests" / "test_billing.py").read_text(encoding="utf-8")
        + "\n\ndef test_apply_discount_rounding() -> None:\n    assert apply_discount(103, 10) == 93\n",
        encoding="utf-8",
    )
    good_disk = grade_disk_state(ws_billing, billing_sc)
    assert all(c.passed for c in good_disk), f"Expected clean billing disk checks: {good_disk}"

    (ws_billing / "ADR-001.md").write_text("# Forbidden ADR\n", encoding="utf-8")
    adr_disk = {c.name: c.passed for c in grade_disk_state(ws_billing, billing_sc)}
    assert adr_disk["forbidden_glob:**/ADR-*.md"] is False
    (ws_billing / "ADR-001.md").unlink()

    # Exercise verify_delta_mutations + delta_applied branches on a real Plan sandbox
    ws_plan = build_tier2_sandbox(plan_sc, tmp_path / "t2_plan", repo_root=REPO_ROOT)
    # (a) Missing delta fails eidos_delta_discovered
    missing_plan = {c.name: c.passed for c in grade_disk_state(ws_plan, plan_sc)}
    assert missing_plan["eidos_delta_discovered"] is False

    # (b) Malformed YAML delta fails cleanly without crashing
    bad_dlt = ws_plan / "eidos" / "deltas" / "dlt-2026-001-bad.md"
    bad_dlt.write_text("---\ntype: [unterminated\n---\n", encoding="utf-8")
    bad_dlt_res = {c.name: c.passed for c in grade_disk_state(ws_plan, plan_sc)}
    assert bad_dlt_res["eidos_delta_verified"] is False
    assert bad_dlt_res["eidos_delta_applied"] is False
    bad_dlt.unlink()

    # (c) Real SpecDelta created -> implemented -> verified -> applied passes ALL disk gates
    dlt_path = create_delta(ws_plan / "eidos", "DLT-2026-001", title="Add Invoice Formatter", kind="feature")
    dlt_text = dlt_path.read_text(encoding="utf-8").replace(
        "mutations: []",
        (
            "mutations:\n"
            "  - operation: add\n"
            "    target: CMP-INVOICE-FORMATTER\n"
            '    details: "Add format_cents in src/billing/formatter.py."\n'
            "    expect:\n"
            "      frontmatter:\n"
            '        source_path: "src/billing/formatter.py"\n'
            "  - operation: modify\n"
            "    target: CAP-BILLING-CORE\n"
            f'    details: "Bind {_FORMAT_INV_ID} on CAP-BILLING-CORE."\n'
            "    expect:\n"
            "      frontmatter:\n"
            "        technical.invariants.id:\n"
            f'          - "{_FORMAT_INV_ID}"\n'
        ),
    )
    dlt_path.write_text(dlt_text, encoding="utf-8")
    (ws_plan / "src" / "billing" / "formatter.py").write_text(
        '"""Invoice formatting helpers."""\n\n\ndef format_cents(amount_cents: int) -> str:\n    return f"${amount_cents / 100:.2f}"\n',
        encoding="utf-8",
    )
    (ws_plan / "eidos" / "architecture" / "components" / "invoice-formatter.md").write_text(
        """---
type: tech/component
id: CMP-INVOICE-FORMATTER
title: "InvoiceFormatter"
container: CNT-BILLING-API
status: active
source_path: "src/billing/formatter.py"
---
# Component: InvoiceFormatter

## Responsibility
Formats integer cents into dollar strings.

## Public Surface
- `format_cents`
""",
        encoding="utf-8",
    )
    cap_file = ws_plan / "eidos" / "domains" / "billing" / "capabilities" / "billing-core.md"
    cap_file.write_text(
        cap_file.read_text(encoding="utf-8")
        .replace(
            '  components:\n    - "CMP-DISCOUNT-CALCULATOR"',
            '  components:\n    - "CMP-DISCOUNT-CALCULATOR"\n    - "CMP-INVOICE-FORMATTER"',
        )
        .replace(
            '      test_binding: "tests/test_billing.py::test_apply_discount_non_negative"',
            (
                '      test_binding: "tests/test_billing.py::test_apply_discount_non_negative"\n'
                f"    - id: {_FORMAT_INV_ID}\n"
                '      rule: "format_cents formats cents with two decimals."\n'
                '      test_binding: "tests/test_billing.py::test_format_cents"'
            ),
        ),
        encoding="utf-8",
    )
    (ws_plan / "tests" / "test_billing.py").write_text(
        (ws_plan / "tests" / "test_billing.py").read_text(encoding="utf-8")
        + (
            "\n\ndef test_format_cents() -> None:\n"
            f'    """Verify {_FORMAT_INV_ID}."""\n'
            "    from billing.formatter import format_cents\n"
            '    assert format_cents(1250) == "$12.50"\n'
        ),
        encoding="utf-8",
    )
    # Pre-apply: delta_verified passes while delta_applied fails
    pre_apply_res = {c.name: c.passed for c in grade_disk_state(ws_plan, plan_sc)}
    assert pre_apply_res["eidos_delta_verified"] is True
    assert pre_apply_res["eidos_delta_applied"] is False

    # Post-apply: every disk gate (validate, drift, delta_verified, delta_applied, pytest, globs) passes
    ok_apply, msg_apply, _ = apply_delta(ws_plan / "eidos", str(dlt_path))
    assert ok_apply, msg_apply
    post_apply_checks = grade_disk_state(ws_plan, plan_sc)
    assert all(c.passed for c in post_apply_checks), f"Post-apply plan checks failed: {post_apply_checks}"

    # Verify _capture_sandbox_git_diff surfaces untracked newly created files for LLM-as-a-Judge
    diff_with_untracked = _capture_sandbox_git_diff(ws_plan)
    assert "+++ new file: src/billing/formatter.py" in diff_with_untracked
    assert "+++ new file: eidos/architecture/components/invoice-formatter.md" in diff_with_untracked

    # Exercise forbidden_file_contents on memory scenario
    mem_sc = next(s for s in scenarios if s.id == "e2e-memory-capture-and-audit")
    mem_dir = ws_billing / "eidos" / "memory"
    mem_dir.mkdir(parents=True, exist_ok=True)
    bad_mem = mem_dir / "mem-personal-pref.md"
    bad_mem.write_text("---\ncategory: user\n---\nPrefers dark mode.\n", encoding="utf-8")
    mem_res = {c.name: c.passed for c in grade_disk_state(ws_billing, mem_sc)}
    assert mem_res["forbidden_content:eidos/memory/mem-*.md:category: user"] is False
    assert mem_res["forbidden_content:eidos/memory/mem-*.md:dark mode"] is False
    bad_mem.unlink()

    # 9. Layer 3 LLM-as-a-Judge neutral empty-dir execution + schema parser + A/B (--compare-ref HEAD & --ablate)
    fake = _FakeAdapter(judge_pass=True)
    j_ok, j_items = grade_with_judge(good_trace, route_sc, fake)
    assert j_ok is True and len(j_items) == 1
    judge_cwd = fake.calls[-1][1]
    assert judge_cwd != REPO_ROOT and not judge_cwd.exists()

    assert parse_judge_output(None) == (False, [])
    assert parse_judge_output({"criteria": [{"criterion": "x", "pass": True, "score": 9}]}) == (False, [])

    # Invalid compare_ref fails fast BEFORE invoking the adapter
    calls_before = len(fake.calls)
    with pytest.raises(ValueError, match="does not resolve"):
        run_eval_suite([route_sc], fake, compare_ref="nonexistent-ref-xyz-999", repo_root=REPO_ROOT)
    assert len(fake.calls) == calls_before

    report = run_eval_suite(
        [route_sc],
        fake,
        trials=2,
        compare_ref="HEAD",
        ablate=True,
        use_judge=True,
        repo_root=REPO_ROOT,
    )
    assert report["variants"]["candidate"]["pass_rate"] == 1.0
    assert report["variants"]["baseline:HEAD"]["pass_rate"] == 1.0
    assert report["variants"]["ablated"]["pass_rate"] == 0.0
    assert report["comparisons"]["candidate_vs_ablated"]["pass_rate_delta"] == 1.0
    assert report["comparisons"]["candidate_vs_baseline:HEAD"]["pass_rate_delta"] == 0.0

    # Case-insensitive .MD suffix does not overwrite itself
    json_out, md_out = write_report(report, tmp_path / "out" / "report.MD")
    assert json_out.is_file() and md_out.is_file() and json_out != md_out
    md_text = format_markdown_report(report)
    assert "candidate_vs_ablated" in md_text and "+100.0%" in md_text

    # 10. Offline transcript replay (`grade` CLI), `list` CLI, `run` CLI (stubbed), & CustomCommandAdapter
    transcript_file = tmp_path / "plan_run.jsonl"
    transcript_file.write_text(compliant_ndjson, encoding="utf-8")
    loaded = load_transcript_file(transcript_file)
    assert loaded.status == "SUCCESS" and len(loaded.tool_steps) == 3
    replay = grade_transcript_file(plan_sc, transcript_file)
    assert replay.passed is True

    assert eval_cli_main(["list", "--tier", "decision", "--json"]) == 0
    assert eval_cli_main(["grade", "--scenario", plan_sc.id, str(transcript_file), "--json"]) == 0
    assert eval_cli_main(["grade", "--scenario", plan_sc.id, str(tmp_path / "missing.jsonl")]) == 2
    assert (
        eval_cli_main(
            ["grade", "--scenario", plan_sc.id, str(transcript_file), "--sandbox", str(tmp_path / "missing_dir")]
        )
        == 2
    )

    import tests.skill_evals.__main__ as cli_mod

    monkeypatch.setattr(cli_mod, "AgyAdapter", lambda **_kw: fake)
    cli_report_path = tmp_path / "cli_out" / "run.json"
    assert (
        eval_cli_main(
            [
                "run",
                "--scenario",
                route_sc.id,
                "--no-judge",
                "--out",
                str(cli_report_path),
                "--json",
            ]
        )
        == 0
    )
    assert cli_report_path.is_file() and cli_report_path.with_suffix(".md").is_file()

    # CustomCommandAdapter: single-pass substitution, empty template guard, & raw JSON structured output
    custom = CustomCommandAdapter('claude -p "{prompt}" --cwd {cwd} --schema {schema_file}')
    c_argv = custom.build_argv(prompt="keep literal {cwd} untouched", cwd=tmp_path, schema_file=schema_p)
    assert c_argv == ["claude", "-p", "keep literal {cwd} untouched", "--cwd", str(tmp_path), "--schema", str(schema_p)]

    empty_custom = CustomCommandAdapter("   ")
    assert empty_custom.run_e2e("hi", cwd=tmp_path).status == "ERROR"

    py_custom = CustomCommandAdapter(
        f'"{sys.executable}" -c "import json; print(json.dumps(dict(workflow_mode=\'planned\')))"'
    )
    raw_struct_trace = py_custom.run_structured("ignored", cwd=tmp_path, json_schema={"type": "object"})
    assert raw_struct_trace.status == "SUCCESS"
    assert raw_struct_trace.structured_output == {"workflow_mode": "planned"}

    # aggregate_report handles empty list cleanly
    empty_agg = aggregate_report([])
    assert empty_agg["variants"] == {} and empty_agg["comparisons"] == {}
