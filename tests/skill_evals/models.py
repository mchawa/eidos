"""Data models and YAML catalog loader for the Dual-Tier Agent Skill Behavioral Eval Harness."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eidos.core.spec.parser import safe_load_yaml
from eidos.plugin.version import EIDOS_SKILL_NAMES

VALID_TIERS: frozenset[str] = frozenset({"decision", "e2e"})
VALID_SKILLS: frozenset[str] = frozenset(EIDOS_SKILL_NAMES)
DEFAULT_SCENARIOS_PATH = Path(__file__).parent / "scenarios.yaml"


@dataclass(frozen=True)
class Scenario:
    """Declarative behavioral evaluation scenario for a canonical Eidos Agent Skill."""

    id: str
    tier: str
    skill: str
    title: str
    prompt: str
    skill_anchors: tuple[str, ...]
    checks: dict[str, Any] = field(default_factory=dict)
    judge_rubric: tuple[str, ...] = ()
    json_schema: dict[str, Any] | None = None
    fixture: str | None = None
    workspace_files: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolStep:
    """Normalized tool invocation extracted from an agent execution trace."""

    step_index: int
    kind: str  # "command" | "write_file" | "read_file" | "skill_load" | "subagent" | "tool"
    tool_name: str
    summary: str
    parameters: dict[str, Any] = field(default_factory=dict)
    output: str = ""
    error: str | None = None


@dataclass
class RunTrace:
    """Normalized execution output from a Tier 1 or Tier 2 agent invocation."""

    status: str
    response: str
    conversation_id: str = ""
    error: str | None = None
    structured_output: dict[str, Any] | None = None
    duration_seconds: float = 0.0
    num_turns: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    tool_steps: list[ToolStep] = field(default_factory=list)
    subagents: list[dict[str, Any]] = field(default_factory=list)
    raw_events: list[dict[str, Any]] = field(default_factory=list)
    stderr: str = ""
    exit_code: int = 0


@dataclass(frozen=True)
class CheckResult:
    """Outcome of one deterministic disk, trajectory, or structured-decision check."""

    layer: str  # "disk" | "trajectory" | "decision" | "anchor"
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class JudgeCriterionResult:
    """Structured LLM-as-a-Judge evaluation for one rubric criterion."""

    criterion: str
    passed: bool
    score: int  # 1..5
    evidence: str
    reason: str


@dataclass
class TrialResult:
    """Full grading result for a single scenario execution trial."""

    scenario_id: str
    tier: str
    skill: str
    variant: str  # "candidate" | "baseline:<ref>" | "ablated"
    trial_index: int
    passed: bool
    deterministic_passed: bool
    judge_passed: bool | None
    checks: list[CheckResult] = field(default_factory=list)
    judge_results: list[JudgeCriterionResult] = field(default_factory=list)
    duration_seconds: float = 0.0
    num_turns: int = 0
    usage: dict[str, int] = field(default_factory=dict)
    status: str = "SUCCESS"
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "tier": self.tier,
            "skill": self.skill,
            "variant": self.variant,
            "trial_index": self.trial_index,
            "passed": self.passed,
            "deterministic_passed": self.deterministic_passed,
            "judge_passed": self.judge_passed,
            "status": self.status,
            "error": self.error,
            "duration_seconds": round(self.duration_seconds, 3),
            "num_turns": self.num_turns,
            "usage": dict(self.usage),
            "checks": [{"layer": c.layer, "name": c.name, "passed": c.passed, "detail": c.detail} for c in self.checks],
            "judge_results": [
                {
                    "criterion": j.criterion,
                    "passed": j.passed,
                    "score": j.score,
                    "evidence": j.evidence,
                    "reason": j.reason,
                }
                for j in self.judge_results
            ],
        }


def validate_scenario_entry(raw: Any, index: int) -> Scenario:
    """Validate and deserialize a single raw YAML scenario entry."""
    if not isinstance(raw, dict):
        raise ValueError(f"Scenario #{index} must be a mapping, got {type(raw).__name__}")

    for required in ("id", "tier", "skill", "title", "prompt", "skill_anchors"):
        if required not in raw or not raw[required]:
            raise ValueError(f"Scenario #{index} missing required field '{required}'")

    scenario_id = str(raw["id"]).strip()
    tier = str(raw["tier"]).strip()
    skill = str(raw["skill"]).strip()

    if tier not in VALID_TIERS:
        raise ValueError(f"Scenario '{scenario_id}' has invalid tier '{tier}' (expected one of {sorted(VALID_TIERS)})")
    if skill not in VALID_SKILLS:
        raise ValueError(
            f"Scenario '{scenario_id}' references unknown skill '{skill}' (expected one of {sorted(VALID_SKILLS)})"
        )

    anchors_raw = raw["skill_anchors"]
    if not isinstance(anchors_raw, list) or not all(isinstance(a, str) and a.strip() for a in anchors_raw):
        raise ValueError(f"Scenario '{scenario_id}' skill_anchors must be a non-empty list of strings")

    checks_raw = raw.get("checks", {})
    if not isinstance(checks_raw, dict):
        raise ValueError(f"Scenario '{scenario_id}' checks must be a mapping")

    rubric_raw = raw.get("judge_rubric", [])
    if not isinstance(rubric_raw, list) or not all(isinstance(r, str) and r.strip() for r in rubric_raw):
        raise ValueError(f"Scenario '{scenario_id}' judge_rubric must be a list of strings")

    json_schema = raw.get("json_schema")
    if tier == "decision":
        if not isinstance(json_schema, dict) or json_schema.get("type") != "object":
            raise ValueError(f"Tier 1 scenario '{scenario_id}' must declare an object json_schema")
    elif json_schema is not None and not isinstance(json_schema, dict):
        raise ValueError(f"Scenario '{scenario_id}' json_schema must be a mapping or null")

    fixture = raw.get("fixture")
    if tier == "e2e" and (not isinstance(fixture, str) or not fixture.strip()):
        raise ValueError(f"Tier 2 scenario '{scenario_id}' must declare a non-empty fixture name")

    ws_files = raw.get("workspace_files") or {}
    if not isinstance(ws_files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in ws_files.items()
    ):
        raise ValueError(f"Scenario '{scenario_id}' workspace_files must map relative paths to string contents")

    return Scenario(
        id=scenario_id,
        tier=tier,
        skill=skill,
        title=str(raw["title"]).strip(),
        prompt=str(raw["prompt"]).strip(),
        skill_anchors=tuple(anchors_raw),
        checks=checks_raw,
        judge_rubric=tuple(rubric_raw),
        json_schema=json_schema,
        fixture=str(fixture).strip() if isinstance(fixture, str) and fixture.strip() else None,
        workspace_files=dict(ws_files),
    )


def load_scenarios(path: Path | None = None) -> list[Scenario]:
    """Load and validate all dual-tier behavioral eval scenarios from YAML."""
    scenarios_path = path or DEFAULT_SCENARIOS_PATH
    raw_data = safe_load_yaml(scenarios_path.read_text(encoding="utf-8"))
    if not isinstance(raw_data, dict) or not isinstance(raw_data.get("scenarios"), list):
        raise ValueError(f"{scenarios_path} must contain a top-level 'scenarios' list")

    scenarios: list[Scenario] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_data["scenarios"]):
        sc = validate_scenario_entry(entry, idx)
        if sc.id in seen_ids:
            raise ValueError(f"Duplicate scenario id '{sc.id}' in {scenarios_path}")
        seen_ids.add(sc.id)
        scenarios.append(sc)
    return scenarios
