"""Tests for zero-compromise CI planner (tests/ci_plan.py) and workflow wiring."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from eidos.core.spec.parser import safe_load_yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CI_PLAN_PATH = REPO_ROOT / "tests" / "ci_plan.py"


def _load_ci_plan():
    spec = importlib.util.spec_from_file_location("ci_plan", CI_PLAN_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ci_plan"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_receipt_zip(payload: dict[str, Any] | str, filename: str = "ci-verified.json") -> bytes:
    buf = io.BytesIO()
    data = payload if isinstance(payload, str) else json.dumps(payload)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(filename, data)
    return buf.getvalue()


def _flags(
    *,
    prek: bool = True,
    validate: bool = False,
    fe_tests: bool = False,
    fe_build: bool = False,
    val_py: bool = False,
    test: bool = False,
    wheel: bool = False,
    portal: bool = False,
    site: bool = False,
) -> dict[str, bool]:
    return {
        "run_prek": prek,
        "run_validate": validate,
        "run_frontend_tests": fe_tests,
        "run_frontend_build": fe_build,
        "run_validate_python": val_py,
        "run_test": test,
        "run_wheel_e2e": wheel,
        "run_portal_e2e": portal,
        "run_build_site": site,
    }


ALL_TRUE = _flags(
    prek=True,
    validate=True,
    fe_tests=True,
    fe_build=True,
    val_py=True,
    test=True,
    wheel=True,
    portal=True,
    site=True,
)


# ---------------------------------------------------------------------------
# 1. Fail-closed path classification matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changed_files", "expected"),
    [
        # Empty diff -> prek only
        ([], _flags()),
        # prek.toml / non-test-read configs -> prek ONLY
        (
            [
                "prek.toml",
                ".devcontainer/devcontainer-lock.json",
                ".devcontainer/post-create.sh",
                ".vscode/settings.json",
            ],
            _flags(),
        ),
        # Unlisted code file under .devcontainer/ -> FAIL-CLOSED FULL (eidos drift scans .devcontainer/)
        ([".devcontainer/setup.py"], ALL_TRUE),
        # LICENSE -> prek + wheel-e2e (embedded by Hatchling)
        (["LICENSE"], _flags(wheel=True)),
        # release & dependabot workflows / dependabot.yml / devcontainer.json / devcontainer-features -> prek + validate_python + test
        (
            [
                ".github/workflows/release.yml",
                ".github/workflows/dependabot-auto-merge.yml",
                ".github/workflows/dependabot-portal-bundle.yml",
                ".github/dependabot.yml",
                ".devcontainer/devcontainer.json",
                "devcontainer-features/src/eidos/install.sh",
            ],
            _flags(validate=True, val_py=True, test=True),
        ),
        # Portal frontend TS/Vitest change -> frontend tests + build + validate_python + test
        (
            ["src/eidos/portal/frontend/src/App.tsx"],
            _flags(validate=True, fe_tests=True, fe_build=True, val_py=True, test=True),
        ),
        # Nested .gitignore (honored by Hatchling) & hatch_build.py -> ALWAYS FULL
        (["src/eidos/portal/frontend/.gitignore"], ALL_TRUE),
        (["src/eidos/portal/frontend/scripts/hatch_build.py"], ALL_TRUE),
        # Compiled portal bundle -> ALWAYS FULL
        (["assets/portal/bundle.html.gz"], ALL_TRUE),
        # Core Python source edit -> runs frontend Vitest (cross-language Mermaid/portal tests), skips Vite build
        (
            ["src/eidos/vcs/snapshot.py"],
            _flags(validate=True, fe_tests=True, val_py=True, test=True, wheel=True, portal=True, site=True),
        ),
        # Bundled schemas/mermaid assets -> runs frontend Vitest, skips Vite build
        (
            ["assets/schemas/v1/system.schema.yaml"],
            _flags(validate=True, fe_tests=True, val_py=True, test=True, wheel=True, portal=True, site=True),
        ),
        # Bundled onboarding assets -> skips both frontend Vitest and Vite build
        (
            ["assets/onboarding/agents-md.md"],
            _flags(validate=True, val_py=True, test=True, wheel=True, portal=True, site=True),
        ),
        # Eidos living specs -> runs frontend Vitest (asciidoc.test.ts walks eidos/**/*.md), skips Vite build & wheel
        (
            ["eidos/architecture/components/drift-detector.md"],
            _flags(validate=True, fe_tests=True, val_py=True, test=True, portal=True, site=True),
        ),
        # Docs / zensical edit -> skips frontend, wheel-e2e, portal-e2e; runs test (test_docs_sync) + build-site
        (
            ["docs/guides/cli.md", "zensical.toml"],
            _flags(validate=True, val_py=True, test=True, site=True),
        ),
        # README.md -> runs test (test_docs_sync) + wheel-e2e (embedded readme); skips frontend, portal-e2e, build-site
        (
            ["README.md"],
            _flags(validate=True, val_py=True, test=True, wheel=True),
        ),
        # Skills / plugin metadata -> validate + test; skips frontend, wheel-e2e, portal-e2e, build-site
        (
            ["skills/eidos/SKILL.md", "skills-lock.json", "AGENTS.md"],
            _flags(validate=True, val_py=True, test=True),
        ),
        # Standard unit test edit -> prek + validate_python + test
        (
            ["tests/test_drift.py"],
            _flags(validate=True, val_py=True, test=True),
        ),
        # Vitest-consumed Mermaid vector fixtures -> also runs frontend Vitest
        (
            ["tests/fixtures/mermaid_click_vectors.json"],
            _flags(validate=True, fe_tests=True, val_py=True, test=True),
        ),
        (
            ["tests/fixtures/mermaid_node_slug_vectors.json"],
            _flags(validate=True, fe_tests=True, val_py=True, test=True),
        ),
        # Windows/wheel smoke tests or conftest -> also runs wheel-e2e
        (
            ["tests/conftest.py"],
            _flags(validate=True, val_py=True, test=True, wheel=True),
        ),
        # Portal browser smoke test -> also runs portal-e2e
        (
            ["tests/smoke_portal_browser.py"],
            _flags(validate=True, val_py=True, test=True, portal=True),
        ),
        # CI workflow / planner / pyproject / uv.lock / unknown top-level file -> FAIL-CLOSED FULL
        ([".github/workflows/ci.yml"], ALL_TRUE),
        (["tests/ci_plan.py"], ALL_TRUE),
        (["pyproject.toml"], ALL_TRUE),
        (["some_new_unrecognized_root_file.txt"], ALL_TRUE),
    ],
)
def test_classify_changed_files_matrix(changed_files: list[str], expected: dict[str, bool]) -> None:
    mod = _load_ci_plan()
    assert mod.classify_changed_files(changed_files) == expected


def test_classify_normalizes_dot_prefix_and_backslashes() -> None:
    mod = _load_ci_plan()
    flags = mod.classify_changed_files([r".\prek.toml", "./docs/index.md"])
    assert flags == _flags(validate=True, val_py=True, test=True, site=True)


# ---------------------------------------------------------------------------
# 2. Real temporary Git repo tests (renames, non-ASCII, spaces, ancestry)
# ---------------------------------------------------------------------------


def test_real_git_diff_names_handles_renames_non_ascii_and_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mod = _load_ci_plan()

    def run_git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return res.stdout.strip()

    run_git("init", "-b", "main")
    run_git("config", "user.email", "test@example.com")
    run_git("config", "user.name", "CI Test")

    (tmp_path / "src" / "eidos").mkdir(parents=True)
    (tmp_path / "src" / "eidos" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".vscode").mkdir(parents=True)
    run_git("add", ".")
    run_git("commit", "-m", "chore: base")
    base_sha = run_git("rev-parse", "HEAD")

    # Rename out of src/ into .vscode/ AND add non-ASCII delta + spaced docs path
    run_git("mv", "src/eidos/mod.py", ".vscode/mod.py")
    (tmp_path / "eidos" / "deltas").mkdir(parents=True)
    (tmp_path / "eidos" / "deltas" / "dlt-café.md").write_text("# Delta\n", encoding="utf-8")
    (tmp_path / "docs").mkdir(parents=True)
    (tmp_path / "docs" / "my guide.md").write_text("# Guide\n", encoding="utf-8")
    run_git("add", ".")
    run_git("commit", "-m", "chore: rename and unicode")

    monkeypatch.chdir(tmp_path)
    changed = mod.git_diff_names(base_sha, "HEAD")
    assert changed is not None
    # --no-renames ensures deleted src/eidos/mod.py is NOT silently dropped!
    assert "src/eidos/mod.py" in changed
    assert ".vscode/mod.py" in changed
    # -c core.quotepath=false -z ensures unquoted non-ASCII & spaced paths!
    assert "eidos/deltas/dlt-café.md" in changed
    assert "docs/my guide.md" in changed
    assert mod.classify_history_only_changes(["eidos/deltas/dlt-café.md"]) == (True, False)
    assert mod.has_dedup_blocked_changes(["eidos/deltas/dlt-café.md"]) is False
    assert mod.has_dedup_blocked_changes([".github/workflows/ci.yml"]) is True
    flags = mod.classify_changed_files(["src/eidos/mod.py", ".vscode/mod.py"])
    assert flags["run_test"] is True
    assert flags["run_wheel_e2e"] is True
    assert mod.git_is_ancestor(base_sha, "HEAD") is True
    assert mod.git_parents("HEAD") == [base_sha]


# ---------------------------------------------------------------------------
# 3. Tree-SHA deduplication & inductive push-to-main planning
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("run_event", ["pull_request", "workflow_dispatch"])
def test_push_to_main_deduplicates_matching_merged_pr(monkeypatch: pytest.MonkeyPatch, run_event: str) -> None:
    mod = _load_ci_plan()
    base_sha = "1" * 40
    head_sha = "2" * 40
    pr_head_sha = "3" * 40
    tree_sha = "4" * 40

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: head_sha if ref == "HEAD" else tree_sha)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc == base_sha)
    monkeypatch.setattr(mod, "git_diff_names", lambda base, head="HEAD": ["src/eidos/vcs/snapshot.py"])

    def fake_gh_json(endpoint: str) -> Any:
        if "workflows/ci.yml/runs?branch=main" in endpoint:
            return {"workflow_runs": [{"status": "completed", "conclusion": "success", "head_sha": base_sha}]}
        if f"commits/{head_sha}/pulls" in endpoint:
            return [
                {
                    "number": 42,
                    "state": "closed",
                    "merged_at": "2026-12-11T00:00:00Z",
                    "merge_commit_sha": head_sha,
                    "base": {"ref": "main"},
                    "head": {"sha": pr_head_sha, "repo": {"full_name": "mchawa/eidos"}},
                }
            ]
        if f"head_sha={pr_head_sha}" in endpoint:
            return {"workflow_runs": [{"id": 999, "event": run_event, "status": "completed", "conclusion": "success"}]}
        if "runs/999/artifacts" in endpoint:
            assert "name=ci-verified" in endpoint
            return {
                "artifacts": [
                    {"id": 500, "name": "ci-verified", "expired": False},
                    {"id": 777, "name": "ci-verified", "expired": False},
                ]
            }
        return None

    old_zip = _make_receipt_zip({"schema_version": 1, "verified_all_required": False})
    newest_zip = _make_receipt_zip(
        {
            "schema_version": 1,
            "event": run_event,
            "pr_number": 42 if run_event == "pull_request" else None,
            "pr_head_sha": pr_head_sha,
            "tested_base_sha": base_sha,
            "tested_tree_sha": tree_sha,
            "verified_all_required": True,
        }
    )
    monkeypatch.setattr(mod, "gh_api_json", fake_gh_json)
    monkeypatch.setattr(mod, "gh_api_bytes", lambda ep: newest_zip if "777/zip" in ep else old_zip)

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "GH_REPO": "mchawa/eidos",
            "EVENT_BEFORE": base_sha,
        }
    )
    assert plan.deduplicated is True
    assert plan.run_prek is False
    assert plan.run_validate is False
    assert plan.run_frontend_tests is False
    assert plan.run_frontend_build is False
    assert plan.run_test is False
    assert plan.run_wheel_e2e is False
    assert plan.run_portal_e2e is False
    assert plan.run_build_site is False
    assert "PR #42" in plan.reason


@pytest.mark.parametrize(
    ("changed_files", "expect_build_site", "expected_scope"),
    [
        (["eidos/deltas/dlt-2026-999-test.md"], True, "deltas"),
        (["src/eidos/vcs/snapshot.py", "eidos/deltas/dlt-2026-999-test.md"], True, "deltas"),
        (["eidos/memory/mem-test.md"], False, "memory"),
        (
            ["src/eidos/cli/main.py", "eidos/deltas/dlt-2026-999-test.md", "eidos/memory/mem-test.md"],
            True,
            "deltas+memory",
        ),
    ],
)
def test_push_to_main_partial_history_dedup_for_deltas_and_memory(
    monkeypatch: pytest.MonkeyPatch,
    changed_files: list[str],
    expect_build_site: bool,
    expected_scope: str,
) -> None:
    """When cryptographic PR tree-SHA receipt matches and deltas/memory changed, skip heavy tree-only jobs."""
    mod = _load_ci_plan()
    base_sha = "1" * 40
    head_sha = "2" * 40
    pr_head_sha = "3" * 40
    tree_sha = "4" * 40

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: head_sha if ref == "HEAD" else tree_sha)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc == base_sha)
    monkeypatch.setattr(mod, "git_diff_names", lambda base, head="HEAD": changed_files)

    def fake_gh_json(endpoint: str) -> Any:
        if "workflows/ci.yml/runs?branch=main" in endpoint:
            return {"workflow_runs": [{"status": "completed", "conclusion": "success", "head_sha": base_sha}]}
        if f"commits/{head_sha}/pulls" in endpoint:
            return [
                {
                    "number": 62,
                    "state": "closed",
                    "merged_at": "2026-12-29T00:00:00Z",
                    "merge_commit_sha": head_sha,
                    "base": {"ref": "main"},
                    "head": {"sha": pr_head_sha, "repo": {"full_name": "mchawa/eidos"}},
                }
            ]
        if f"head_sha={pr_head_sha}" in endpoint:
            return {
                "workflow_runs": [{"id": 999, "event": "pull_request", "status": "completed", "conclusion": "success"}]
            }
        if "runs/999/artifacts" in endpoint:
            return {"artifacts": [{"id": 777, "name": "ci-verified", "expired": False}]}
        return None

    receipt_zip = _make_receipt_zip(
        {
            "schema_version": 1,
            "event": "pull_request",
            "pr_number": 62,
            "pr_head_sha": pr_head_sha,
            "tested_base_sha": base_sha,
            "tested_tree_sha": tree_sha,
            "verified_all_required": True,
        }
    )
    monkeypatch.setattr(mod, "gh_api_json", fake_gh_json)
    monkeypatch.setattr(mod, "gh_api_bytes", lambda ep: receipt_zip if "777/zip" in ep else None)

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "GH_REPO": "mchawa/eidos",
            "EVENT_BEFORE": base_sha,
        }
    )
    assert plan.deduplicated is True
    assert plan.run_prek is False
    assert plan.run_validate is True
    assert plan.run_validate_python is True
    assert plan.run_frontend_tests is False
    assert plan.run_frontend_build is False
    assert plan.run_test is False
    assert plan.run_wheel_e2e is False
    assert plan.run_portal_e2e is False
    assert plan.run_build_site is expect_build_site
    assert plan.diff_base == base_sha
    assert f"partial history-only dedup ({expected_scope})" in plan.reason
    assert "PR #62" in plan.reason


@pytest.mark.parametrize(
    "tamper_case",
    [
        "main_was_red",
        "fork_pr",
        "tree_mismatch",
        "base_mismatch",
        "pr_number_mismatch",
        "pr_head_sha_mismatch",
        "verified_false",
        "bad_schema_version",
        "event_mismatch",
        "blocked_ci_yml",
        "blocked_ci_plan",
        "blocked_ci_yml_with_delta",
        "delta_with_tree_mismatch",
        "expired_artifact",
        "corrupt_zip",
        "missing_json_entry",
        "invalid_json",
        "oversized_json",
    ],
)
def test_push_to_main_refuses_dedup_on_every_unsafe_condition(
    monkeypatch: pytest.MonkeyPatch, tamper_case: str
) -> None:
    mod = _load_ci_plan()
    older_green = "0" * 39 + "a"
    base_sha = "1" * 40
    head_sha = "2" * 40
    pr_head_sha = "3" * 40
    tree_sha = "4" * 40

    changed = ["src/eidos/vcs/snapshot.py"]
    if tamper_case == "blocked_ci_yml":
        changed = [".github/workflows/ci.yml"]
    elif tamper_case == "blocked_ci_plan":
        changed = ["tests/ci_plan.py"]
    elif tamper_case == "blocked_ci_yml_with_delta":
        changed = [".github/workflows/ci.yml", "eidos/deltas/dlt-2026-999-test.md"]
    elif tamper_case == "delta_with_tree_mismatch":
        changed = ["eidos/deltas/dlt-2026-999-test.md"]

    last_green = older_green if tamper_case == "main_was_red" else base_sha
    head_repo = "attacker/eidos" if tamper_case == "fork_pr" else "mchawa/eidos"
    expired = tamper_case == "expired_artifact"

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: head_sha if ref == "HEAD" else tree_sha)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc in (base_sha, older_green))
    monkeypatch.setattr(mod, "git_diff_names", lambda base, head="HEAD": changed)

    def fake_gh_json(endpoint: str) -> Any:
        if "workflows/ci.yml/runs?branch=main" in endpoint:
            return {"workflow_runs": [{"status": "completed", "conclusion": "success", "head_sha": last_green}]}
        if f"commits/{head_sha}/pulls" in endpoint:
            return [
                {
                    "number": 42,
                    "state": "closed",
                    "merged_at": "2026-12-11T00:00:00Z",
                    "merge_commit_sha": head_sha,
                    "base": {"ref": "main"},
                    "head": {"sha": pr_head_sha, "repo": {"full_name": head_repo}},
                }
            ]
        if f"head_sha={pr_head_sha}" in endpoint:
            return {
                "workflow_runs": [{"id": 999, "event": "pull_request", "status": "completed", "conclusion": "success"}]
            }
        if "runs/999/artifacts" in endpoint:
            return {"artifacts": [{"id": 777, "name": "ci-verified", "expired": expired}]}
        return None

    receipt_payload: dict[str, Any] = {
        "schema_version": 2 if tamper_case == "bad_schema_version" else 1,
        "event": "workflow_dispatch" if tamper_case == "event_mismatch" else "pull_request",
        "pr_number": 999 if tamper_case == "pr_number_mismatch" else 42,
        "pr_head_sha": ("7" * 40) if tamper_case == "pr_head_sha_mismatch" else pr_head_sha,
        "tested_base_sha": ("8" * 40) if tamper_case == "base_mismatch" else base_sha,
        "tested_tree_sha": ("9" * 40) if tamper_case in ("tree_mismatch", "delta_with_tree_mismatch") else tree_sha,
        "verified_all_required": tamper_case != "verified_false",
    }
    if tamper_case == "corrupt_zip":
        receipt_zip = b"not-a-valid-zip"
    elif tamper_case == "missing_json_entry":
        receipt_zip = _make_receipt_zip(receipt_payload, filename="other.json")
    elif tamper_case == "invalid_json":
        receipt_zip = _make_receipt_zip("{broken json")
    elif tamper_case == "oversized_json":
        receipt_zip = _make_receipt_zip(" " * (mod.MAX_ARTIFACT_JSON_BYTES + 100))
    else:
        receipt_zip = _make_receipt_zip(receipt_payload)

    monkeypatch.setattr(mod, "gh_api_json", fake_gh_json)
    monkeypatch.setattr(mod, "gh_api_bytes", lambda ep: receipt_zip if "777/zip" in ep else None)

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "GH_REPO": "mchawa/eidos",
            "EVENT_BEFORE": base_sha,
        }
    )
    assert plan.deduplicated is False
    assert plan.run_prek is True
    assert plan.run_test is True
    assert plan.diff_base == last_green


def test_find_last_green_main_sha_skips_current_and_non_ancestors(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_ci_plan()
    cur = "a" * 40
    orphan = "b" * 40
    good = "c" * 40

    monkeypatch.setattr(
        mod,
        "gh_api_json",
        lambda ep: {
            "workflow_runs": [
                {"status": "completed", "conclusion": "success", "head_sha": cur},
                {"status": "completed", "conclusion": "success", "head_sha": orphan},
                {"status": "completed", "conclusion": "success", "head_sha": good},
            ]
        },
    )
    monkeypatch.setattr(mod, "git_commit_exists", lambda sha: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc == good)

    assert mod.find_last_green_main_sha("mchawa/eidos", cur) == good


def test_inductive_push_catches_cancelled_prior_src_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    """If commit A (src/) was cancelled and commit B only edited prek.toml, diffing from last_green includes src/."""
    mod = _load_ci_plan()
    green_sha = "a" * 40
    cancelled_sha = "b" * 40
    head_sha = "c" * 40
    tree_sha = "d" * 40

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: head_sha if ref == "HEAD" else tree_sha)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc in (green_sha, cancelled_sha))

    def fake_diff(base: str, head: str = "HEAD") -> list[str]:
        if base == cancelled_sha:
            return ["prek.toml"]
        if base == green_sha:
            return ["src/eidos/cli/main.py", "prek.toml"]
        return []

    monkeypatch.setattr(mod, "git_diff_names", fake_diff)
    monkeypatch.setattr(
        mod,
        "gh_api_json",
        lambda ep: (
            {"workflow_runs": [{"status": "completed", "conclusion": "success", "head_sha": green_sha}]}
            if "branch=main" in ep
            else []
        ),
    )

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "GH_REPO": "mchawa/eidos",
            "EVENT_BEFORE": cancelled_sha,
        }
    )
    assert plan.deduplicated is False
    assert plan.diff_base == green_sha
    assert plan.run_test is True
    assert plan.run_wheel_e2e is True
    assert plan.run_portal_e2e is True
    assert plan.run_build_site is True
    assert plan.run_frontend_tests is True
    assert plan.run_frontend_build is False


def test_push_to_main_fails_closed_when_no_green_ancestor_and_ignores_orphan_event_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_ci_plan()
    orphan_before = "1" * 40
    head_sha = "2" * 40

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: head_sha)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: ref == orphan_before)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": False)
    monkeypatch.setattr(mod, "gh_api_json", lambda ep: None)

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "push",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "GH_REPO": "mchawa/eidos",
            "EVENT_BEFORE": orphan_before,
        }
    )
    assert plan.deduplicated is False
    assert plan.diff_base == ""
    assert all(
        getattr(plan, attr) is True
        for attr in (
            "run_prek",
            "run_validate",
            "run_frontend_tests",
            "run_frontend_build",
            "run_validate_python",
            "run_test",
            "run_wheel_e2e",
            "run_portal_e2e",
            "run_build_site",
        )
    )


def test_pr_merge_commit_and_non_merge_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_ci_plan()
    main_sha = "a" * 40
    pr_head_sha = "b" * 40
    merge_sha = "c" * 40
    tree_sha = "d" * 40

    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: merge_sha if ref == "HEAD" else tree_sha)
    monkeypatch.setattr(mod, "git_parents", lambda ref="HEAD": [main_sha, pr_head_sha])
    monkeypatch.setattr(mod, "git_diff_names", lambda base, head="HEAD": ["prek.toml"])

    plan = mod.compute_plan(
        {
            "EVENT_NAME": "pull_request",
            "REF_TYPE": "branch",
            "REF_NAME": "42/merge",
            "BASE_REF": "main",
            "PR_NUMBER": "42",
            "PR_HEAD_SHA": pr_head_sha,
        }
    )
    assert plan.deduplicated is False
    assert plan.diff_base == main_sha
    assert plan.tested_base_sha == main_sha
    assert plan.tested_tree_sha == tree_sha
    assert plan.pr_number == "42"
    assert plan.pr_head_sha == pr_head_sha
    assert plan.run_prek is True
    assert plan.run_test is False

    # Non-2-parent checkout fallback: uses merge-base and suppresses tested_base_sha/tested_tree_sha
    monkeypatch.setattr(mod, "git_parents", lambda ref="HEAD": [main_sha])
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(
        mod,
        "_run_cmd",
        lambda args, binary=False: subprocess.CompletedProcess(args, 0, stdout=f"{main_sha}\n", stderr=""),
    )
    fallback_plan = mod.compute_plan(
        {
            "EVENT_NAME": "pull_request",
            "REF_TYPE": "branch",
            "REF_NAME": "feature",
            "BASE_REF": "main",
            "PR_NUMBER": "42",
            "PR_HEAD_SHA": pr_head_sha,
        }
    )
    assert fallback_plan.diff_base == main_sha
    assert fallback_plan.tested_base_sha == ""
    assert fallback_plan.tested_tree_sha == ""

    # Diff error -> fail-closed full
    monkeypatch.setattr(mod, "git_diff_names", lambda base, head="HEAD": None)
    err_plan = mod.compute_plan(
        {
            "EVENT_NAME": "pull_request",
            "REF_TYPE": "branch",
            "REF_NAME": "feature",
            "BASE_REF": "main",
            "PR_NUMBER": "42",
            "PR_HEAD_SHA": pr_head_sha,
        }
    )
    assert err_plan.run_wheel_e2e is True
    assert err_plan.run_frontend_build is True


def test_workflow_call_merge_group_and_unscoped_event_force_full(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_ci_plan()
    mg_base = "e" * 40
    monkeypatch.setattr(mod, "git_rev_parse", lambda ref: "a" * 40)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": True)

    for env, expected_base in (
        ({"EVENT_NAME": "push", "REF_TYPE": "tag", "REF_NAME": "v0.41.0", "FORCE_FULL": "true"}, "origin/main"),
        (
            {
                "EVENT_NAME": "merge_group",
                "REF_TYPE": "branch",
                "REF_NAME": "gh-readonly-queue/main/pr-1",
                "MERGE_GROUP_BASE_SHA": mg_base,
            },
            mg_base,
        ),
        ({"EVENT_NAME": "workflow_call", "REF_TYPE": "tag", "REF_NAME": "v0.41.0"}, "origin/main"),
        ({"EVENT_NAME": "schedule", "REF_TYPE": "branch", "REF_NAME": "main"}, ""),
    ):
        plan = mod.compute_plan(env)
        assert plan.deduplicated is False
        assert plan.diff_base == expected_base
        assert plan.run_prek is True
        assert plan.run_frontend_tests is True
        assert plan.run_frontend_build is True
        assert plan.run_test is True
        assert plan.run_wheel_e2e is True
        assert plan.run_portal_e2e is True
        assert plan.run_build_site is True


def test_workflow_dispatch_receipt_and_pinned_diff_base(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_ci_plan()
    origin_main = "1" * 40
    head_sha = "2" * 40
    tree_sha = "3" * 40

    def fake_rev_parse(ref: str) -> str | None:
        return {"HEAD": head_sha, "HEAD^{tree}": tree_sha, "origin/main": origin_main}.get(ref)

    monkeypatch.setattr(mod, "git_rev_parse", fake_rev_parse)
    monkeypatch.setattr(mod, "git_commit_exists", lambda ref: True)
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": anc == origin_main)

    # Up-to-date non-main branch -> emits receipt inputs AND pins diff_base to exact origin_main SHA
    plan = mod.compute_plan(
        {
            "EVENT_NAME": "workflow_dispatch",
            "REF_TYPE": "branch",
            "REF_NAME": "dependabot/npm_and_yarn/src/eidos/portal/frontend/portal-minor-patch",
        }
    )
    assert plan.run_test is True
    assert plan.tested_base_sha == origin_main
    assert plan.tested_tree_sha == tree_sha
    assert plan.pr_head_sha == head_sha
    assert plan.diff_base == origin_main

    # Stale branch (behind_by > 0) -> must NOT emit receipt inputs
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": False)
    stale_plan = mod.compute_plan(
        {
            "EVENT_NAME": "workflow_dispatch",
            "REF_TYPE": "branch",
            "REF_NAME": "dependabot/stale-branch",
        }
    )
    assert stale_plan.tested_base_sha == ""
    assert stale_plan.tested_tree_sha == ""
    assert stale_plan.pr_head_sha == ""

    # Manual workflow_dispatch on main -> must NOT emit receipt inputs
    monkeypatch.setattr(mod, "git_is_ancestor", lambda anc, desc="HEAD": True)
    main_plan = mod.compute_plan(
        {
            "EVENT_NAME": "workflow_dispatch",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
        }
    )
    assert main_plan.tested_base_sha == ""
    assert main_plan.tested_tree_sha == ""


def test_subprocess_timeout_fails_closed_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_ci_plan()

    def raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd="gh", timeout=30)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert mod.gh_api_json("repos/mchawa/eidos/pulls") is None
    assert mod.gh_api_bytes("repos/mchawa/eidos/actions/artifacts/1/zip") is None
    assert mod.git_diff_names("a" * 40, "HEAD") is None


def test_cli_main_writes_outputs_and_summary(tmp_path: Path) -> None:
    gh_out = tmp_path / "github_output.txt"
    gh_sum = tmp_path / "github_summary.md"
    res = subprocess.run(
        [sys.executable, str(CI_PLAN_PATH)],
        cwd=str(REPO_ROOT),
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/local/bin"),
            "EVENT_NAME": "workflow_call",
            "REF_TYPE": "branch",
            "REF_NAME": "main",
            "FORCE_FULL": "true",
            "GITHUB_OUTPUT": str(gh_out),
            "GITHUB_STEP_SUMMARY": str(gh_sum),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    out_text = gh_out.read_text(encoding="utf-8")
    assert "run_test=true\n" in out_text
    assert "run_frontend_tests=true\n" in out_text
    assert "run_frontend_build=true\n" in out_text
    assert "run_wheel_e2e=true\n" in out_text
    assert "deduplicated=false\n" in out_text
    assert "## CI Execution Plan" in gh_sum.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. Workflow wiring, ci-gate script execution, & guardrail checks
# ---------------------------------------------------------------------------


def _extract_ci_gate_python() -> str:
    ci_doc = safe_load_yaml((REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    run_block = str(ci_doc["jobs"]["ci-gate"]["steps"][0]["run"])
    marker = "python3 - << 'EOF'\n"
    start = run_block.index(marker) + len(marker)
    end = run_block.rindex("\nEOF")
    return run_block[start:end]


def test_ci_gate_inline_script_behavior(tmp_path: Path) -> None:
    gate_script = _extract_ci_gate_python()
    gate_file = tmp_path / "run_ci_gate.py"
    gate_file.write_text(gate_script + "\n", encoding="utf-8")

    def run_gate(extra_env: dict[str, str], case_id: str) -> tuple[subprocess.CompletedProcess[str], str, Path]:
        gh_out = tmp_path / f"out_{case_id}.txt"
        receipt_dir = tmp_path / f"receipt_{case_id}"
        base_env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_OUTPUT": str(gh_out),
            "RECEIPT_DIR": str(receipt_dir),
            "WORKFLOW_NAME": "CI",
            "EVENT_NAME": "pull_request",
            "REF_TYPE": "branch",
            "REF": "refs/pull/42/merge",
            "REPO": "mchawa/eidos",
            "PR_HEAD_REPO": "mchawa/eidos",
            "PLAN_RESULT": "success",
            "PLAN_REASON": "test",
            "DEDUPLICATED": "false",
            "RUN_PREK": "true",
            "RUN_VALIDATE": "true",
            "RUN_TEST": "false",
            "RUN_WHEEL_E2E": "false",
            "RUN_PORTAL_E2E": "false",
            "RUN_BUILD_SITE": "false",
            "RES_PREK": "success",
            "RES_VALIDATE": "success",
            "RES_TEST": "skipped",
            "RES_WHEEL_E2E": "skipped",
            "RES_PORTAL_E2E": "skipped",
            "RES_BUILD_SITE": "skipped",
            "TESTED_TREE_SHA": "a" * 40,
            "TESTED_BASE_SHA": "b" * 40,
            "PR_NUMBER": "42",
            "PR_HEAD_SHA": "c" * 40,
        }
        base_env.update(extra_env)
        proc = subprocess.run(
            [sys.executable, str(gate_file)],
            env=base_env,
            capture_output=True,
            text=True,
            check=False,
        )
        out_text = gh_out.read_text(encoding="utf-8") if gh_out.is_file() else ""
        return proc, out_text, receipt_dir / "ci-verified.json"

    # 1. Clean same-repo PR -> passes & emits receipt
    proc, out_text, receipt_path = run_gate({}, "clean_pr")
    assert proc.returncode == 0, proc.stderr
    assert "emit_receipt=true\n" in out_text
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert receipt["verified_all_required"] is True
    assert receipt["pr_number"] == 42

    # 2. Fork PR -> passes but MUST NOT emit receipt
    proc, out_text, receipt_path = run_gate({"PR_HEAD_REPO": "attacker/eidos"}, "fork_pr")
    assert proc.returncode == 0
    assert "emit_receipt=false\n" in out_text
    assert not receipt_path.exists()

    # 3. ZERO_SHA -> passes but MUST NOT emit receipt
    proc, out_text, receipt_path = run_gate({"TESTED_BASE_SHA": "0" * 40}, "zero_sha")
    assert proc.returncode == 0
    assert "emit_receipt=false\n" in out_text
    assert not receipt_path.exists()

    # 4. Non-CI workflow (Release workflow_call) -> passes but MUST NOT emit receipt
    proc, out_text, receipt_path = run_gate({"WORKFLOW_NAME": "Release"}, "release_call")
    assert proc.returncode == 0
    assert "emit_receipt=false\n" in out_text
    assert not receipt_path.exists()

    # 5. Scheduled job silently skipped -> MUST FAIL loudly
    proc, _, _ = run_gate({"RUN_TEST": "true", "RES_TEST": "skipped"}, "skipped_req")
    assert proc.returncode == 1
    assert "scheduled to run but concluded 'skipped'" in proc.stderr

    # 6. Malformed/empty RUN_* output -> MUST FAIL closed
    proc, _, _ = run_gate({"RUN_TEST": ""}, "empty_flag")
    assert proc.returncode == 1
    assert "invalid scheduled flag" in proc.stderr

    # 7. Plan failed -> MUST FAIL
    proc, _, _ = run_gate({"PLAN_RESULT": "failure"}, "plan_fail")
    assert proc.returncode == 1


def test_workflow_wiring_and_release_permissions_consistency() -> None:
    ci_raw = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    ci_doc = safe_load_yaml(ci_raw)
    ci_on = ci_doc.get("on") or ci_doc.get(True) or {}
    assert "merge_group" in ci_on

    ci_jobs = ci_doc["jobs"]
    assert set(ci_jobs.keys()) == {
        "plan",
        "prek",
        "validate",
        "test",
        "wheel-e2e",
        "portal-e2e",
        "build-site",
        "ci-gate",
    }

    # Heavy jobs must gate on [plan, prek, validate] with explicit !cancelled() guards (MEM-GUARD-*-5AA7)
    for heavy_job in ("test", "wheel-e2e", "portal-e2e", "build-site"):
        job_cfg = ci_jobs[heavy_job]
        assert job_cfg["needs"] == ["plan", "prek", "validate"]
        cond = str(job_cfg["if"])
        assert "!cancelled()" in cond
        assert "needs.prek.result == 'skipped'" in cond
        assert "needs.validate.result == 'skipped'" in cond

    # Canonical single-leg coverage (Python 3.14) must be in the matrix and wired to --cov + gates
    test_job = ci_jobs["test"]
    py_matrix = [str(v) for v in test_job["strategy"]["matrix"]["python-version"]]
    assert "3.14" in py_matrix
    assert "'3.14'" in str(test_job.get("env", {}).get("COLLECT_COVERAGE", ""))
    run_suite_steps = [s for s in test_job["steps"] if "parallel test suite" in str(s.get("name", "")).lower()]
    assert len(run_suite_steps) == 1
    run_suite_cmd = str(run_suite_steps[0].get("run", ""))
    assert "--cov=src/eidos" in run_suite_cmd
    assert "--no-cov" in run_suite_cmd

    per_file_cov_steps = [s for s in test_job["steps"] if "per-file >90%" in str(s.get("name", "")).lower()]
    assert len(per_file_cov_steps) == 1
    assert "matrix.python-version == '3.14'" in str(per_file_cov_steps[0].get("if", ""))

    # Diff-line coverage step must cover workflow_dispatch on non-main branches (matches receipt emission)
    diff_cov_steps = [s for s in test_job["steps"] if "diff-line" in str(s.get("name", "")).lower()]
    assert len(diff_cov_steps) == 1
    assert "matrix.python-version == '3.14'" in str(diff_cov_steps[0].get("if", ""))
    assert "workflow_dispatch" in str(diff_cov_steps[0].get("if", ""))

    # ci-gate must run on !cancelled() and overwrite receipt artifact on re-runs
    assert "!cancelled()" in str(ci_jobs["ci-gate"]["if"])
    upload_steps = [s for s in ci_jobs["ci-gate"]["steps"] if "upload-artifact" in str(s.get("uses", ""))]
    assert len(upload_steps) == 1
    assert upload_steps[0]["with"].get("overwrite") is True

    # release.yml run-ci must grant at least plan's read-only permissions for workflow_call
    release_doc = safe_load_yaml((REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))
    run_ci_perms = release_doc["jobs"]["run-ci"].get("permissions", {})
    plan_perms = ci_jobs["plan"].get("permissions", {})
    for perm_key, perm_val in plan_perms.items():
        assert run_ci_perms.get(perm_key) == perm_val, f"release.yml run-ci missing permission {perm_key}: {perm_val}"

    # dependabot.yml must group github-actions updates
    dep_doc = safe_load_yaml((REPO_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    gh_actions_updates = [u for u in dep_doc["updates"] if u.get("package-ecosystem") == "github-actions"]
    assert len(gh_actions_updates) == 1
    assert gh_actions_updates[0].get("groups"), "github-actions ecosystem should define update groups"

    # dependabot-portal-bundle.yml must sync Python .venv via uv before pnpm test (Vitest runs eidos.portal.*)
    bundle_doc = safe_load_yaml(
        (REPO_ROOT / ".github" / "workflows" / "dependabot-portal-bundle.yml").read_text(encoding="utf-8")
    )
    bundle_steps = bundle_doc["jobs"]["build-bundle"]["steps"]
    step_names = [str(s.get("name", "")) for s in bundle_steps]
    uv_sync_idx = next(
        (i for i, s in enumerate(bundle_steps) if "uv sync" in str(s.get("run", ""))),
        None,
    )
    pnpm_test_idx = next(
        (i for i, s in enumerate(bundle_steps) if "pnpm test" in str(s.get("run", ""))),
        None,
    )
    assert uv_sync_idx is not None, f"dependabot-portal-bundle.yml missing uv sync step: {step_names}"
    assert pnpm_test_idx is not None, f"dependabot-portal-bundle.yml missing pnpm test step: {step_names}"
    assert uv_sync_idx < pnpm_test_idx, "uv sync must run before pnpm test so .venv/bin/python exists for Vitest"

    # dependabot-auto-merge.yml must retry gh pr merge on transient 5xx/504 errors and guard against double-merge
    automerge_raw = (REPO_ROOT / ".github" / "workflows" / "dependabot-auto-merge.yml").read_text(encoding="utf-8")
    automerge_doc = safe_load_yaml(automerge_raw)
    automerge_run = str(automerge_doc["jobs"]["auto-merge"]["steps"][0]["run"])
    assert "for merge_try in" in automerge_run
    assert "gh pr merge" in automerge_run
    assert ".merged" in automerge_run
