"""Zero-compromise CI planner: tree-SHA deduplication and inductively sound path classification.

Invoked by the ``plan`` job in ``.github/workflows/ci.yml`` using only the Python standard
library so it runs immediately on ``ubuntu-latest`` with no dependency installation.

Design guarantees:
1. **Fail-closed**: Any unknown path, missing/non-ancestor base commit, API/timeout error, or
   ``workflow_call`` / ``workflow_dispatch`` / ``merge_group`` / tag event enables the
   full CI matrix.
2. **Inductive soundness on ``push`` to ``main``**: Changed files are diffed against the
   most recent *successful* ``ci.yml`` push commit on ``main`` (not blindly ``EVENT_BEFORE``),
   eliminating the cancelled/failed intermediate push blind spot.
3. **Cryptographic PR-to-``main`` deduplication**: A ``push`` to ``main`` skips redundant
   re-execution only when:
   - ``last_green_main_sha == EVENT_BEFORE`` (``main`` was already green prior to the merge),
   - ``HEAD`` is the merge commit of a same-repo closed/merged PR targeting ``main``,
   - Neither ``.github/workflows/ci.yml`` nor ``tests/ci_plan.py`` changed (anti-spoofing),
   - The PR's green ``ci.yml`` run uploaded a ``ci-verified`` artifact whose ``tested_tree_sha``
     and ``tested_base_sha`` cryptographically match ``HEAD^{tree}`` and ``EVENT_BEFORE``.
   - When the cryptographic receipt matches and the diff touches history-sensitive paths
     (``eidos/deltas/`` or ``eidos/memory/``), tree-only heavy jobs (``test``, ``wheel-e2e``,
     ``portal-e2e``, ``prek``, frontend Vitest/Vite) are still skipped, and only post-merge
     history checks re-run (Python ``validate`` + ``drift``, plus ``build-site`` when
     ``eidos/deltas/`` changed for changelog commit ancestry).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
import zipfile
import zlib
from dataclasses import dataclass
from typing import Any

ZERO_SHA = "0" * 40
HEX40_RE = re.compile(r"^[0-9a-f]{40}$")
MAX_ARTIFACT_ZIP_BYTES = 65_536
MAX_ARTIFACT_JSON_BYTES = 16_384
SUBPROCESS_TIMEOUT_SECONDS = 30

# Paths that always force the entire CI matrix to run.
ALWAYS_FULL_EXACT: frozenset[str] = frozenset(
    {
        ".github/workflows/ci.yml",
        "tests/ci_plan.py",
        "pyproject.toml",
        "uv.lock",
        ".gitignore",
        ".gitattributes",
        "src/eidos/portal/frontend/scripts/hatch_build.py",
    }
)
ALWAYS_FULL_PREFIXES: tuple[str, ...] = ("assets/portal/",)

# Paths that must never be skipped via PR->main tree-SHA deduplication (anti-spoofing):
# Workflow/planner edits must verify directly on main with the full CI pipeline.
DEDUP_BLOCKED_EXACT: frozenset[str] = frozenset(
    {
        ".github/workflows/ci.yml",
        "tests/ci_plan.py",
    }
)

# History-sensitive paths where tree-only jobs (pytest matrix, wheel-e2e, portal-e2e, prek,
# frontend) are still safely deduplicated via a verified PR tree-SHA receipt, while post-merge
# git-history checks re-run on main (Python validate/drift; plus build-site for delta changelogs).
DEDUP_DELTA_PREFIX = "eidos/deltas/"
DEDUP_MEMORY_PREFIX = "eidos/memory/"
DEDUP_HISTORY_ONLY_PREFIXES: tuple[str, ...] = (
    DEDUP_DELTA_PREFIX,
    DEDUP_MEMORY_PREFIX,
)

# Explicit non-code, non-test-read config files where only prek hooks apply.
# Note: .github/dependabot.yml is tested by tests/test_ci_plan.py, .devcontainer/devcontainer.json
# is tested by tests/test_context_storage_and_workspace_hardening.py, and .devcontainer/ is NOT
# excluded by eidos drift (so only known non-code, non-test-read .devcontainer files are listed here).
PREK_ONLY_EXACT: frozenset[str] = frozenset(
    {
        "prek.toml",
        ".devcontainer/devcontainer-lock.json",
        ".devcontainer/post-create.sh",
    }
)
PREK_ONLY_PREFIXES: tuple[str, ...] = (".vscode/",)

WHEEL_E2E_TESTS: frozenset[str] = frozenset(
    {
        "tests/conftest.py",
        "tests/smoke_wheel_e2e.py",
        "tests/test_semantic_index.py",
        "tests/test_index_lock_contention.py",
    }
)

PORTAL_E2E_TESTS: frozenset[str] = frozenset(
    {
        "tests/smoke_portal_browser.py",
    }
)

FRONTEND_CONSUMED_TESTS: frozenset[str] = frozenset(
    {
        "tests/fixtures/mermaid_click_vectors.json",
        "tests/fixtures/mermaid_node_slug_vectors.json",
    }
)


@dataclass(frozen=True)
class JobPlan:
    deduplicated: bool
    run_prek: bool
    run_validate: bool
    run_frontend_tests: bool
    run_frontend_build: bool
    run_validate_python: bool
    run_test: bool
    run_wheel_e2e: bool
    run_portal_e2e: bool
    run_build_site: bool
    diff_base: str
    tested_tree_sha: str
    tested_base_sha: str
    pr_number: str
    pr_head_sha: str
    reason: str

    def to_github_outputs(self) -> dict[str, str]:
        return {
            "deduplicated": _b(self.deduplicated),
            "run_prek": _b(self.run_prek),
            "run_validate": _b(self.run_validate),
            "run_frontend_tests": _b(self.run_frontend_tests),
            "run_frontend_build": _b(self.run_frontend_build),
            "run_validate_python": _b(self.run_validate_python),
            "run_test": _b(self.run_test),
            "run_wheel_e2e": _b(self.run_wheel_e2e),
            "run_portal_e2e": _b(self.run_portal_e2e),
            "run_build_site": _b(self.run_build_site),
            "diff_base": self.diff_base,
            "tested_tree_sha": self.tested_tree_sha,
            "tested_base_sha": self.tested_base_sha,
            "pr_number": self.pr_number,
            "pr_head_sha": self.pr_head_sha,
            "plan_reason": self.reason,
        }


def _b(value: bool) -> str:
    return "true" if value else "false"


def _is_hex40(value: str | None) -> bool:
    return bool(value and HEX40_RE.fullmatch(value) and value != ZERO_SHA)


def _normalize_path(path: str) -> str:
    cleaned = path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def classify_changed_files(paths: list[str]) -> dict[str, bool]:
    """Classify changed repo paths into exact required CI job flags (fail-closed).

    Every unrecognized path enables all jobs so new top-level files can never be
    silently skipped.
    """
    flags: dict[str, bool] = {
        "run_prek": True,
        "run_validate": False,
        "run_frontend_tests": False,
        "run_frontend_build": False,
        "run_validate_python": False,
        "run_test": False,
        "run_wheel_e2e": False,
        "run_portal_e2e": False,
        "run_build_site": False,
    }

    if not paths:
        return flags

    def enable_all() -> dict[str, bool]:
        return dict.fromkeys(flags, True)

    for raw_path in paths:
        p = _normalize_path(raw_path)
        if not p:
            continue

        # 1. Always-full inputs (including any nested .gitignore honored by Hatchling)
        if p in ALWAYS_FULL_EXACT or p.startswith(ALWAYS_FULL_PREFIXES) or p.endswith("/.gitignore"):
            return enable_all()

        # 2. Prek-only / editor / non-CI automation configs
        if p in PREK_ONLY_EXACT or p.startswith(PREK_ONLY_PREFIXES):
            flags["run_prek"] = True
            continue

        # 3. License file (embedded into wheel/sdist metadata by Hatchling)
        if p == "LICENSE":
            flags["run_prek"] = True
            flags["run_wheel_e2e"] = True
            continue

        # 4. Release & Dependabot workflows/config & Dev Container config/features (read by pytest)
        if p in {
            ".github/workflows/release.yml",
            ".github/workflows/dependabot-auto-merge.yml",
            ".github/workflows/dependabot-portal-bundle.yml",
            ".github/dependabot.yml",
            ".devcontainer/devcontainer.json",
        } or p.startswith("devcontainer-features/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            continue

        # 5. Portal frontend sources (Vite/Vitest TS app + scanned by test_scaffolder/test_docs_sync)
        # Note: hatch_build.py and nested .gitignore were already caught by step 1.
        if p.startswith("src/eidos/portal/frontend/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_frontend_tests"] = True
            flags["run_frontend_build"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            continue

        # 6. Python runtime sources (non-frontend):
        # Vitest shells out to eidos.portal.generator/mermaid (which imports eidos.core and eidos.vcs
        # via eidos.portal.__init__), so run_frontend_tests must run; only the Vite bundle rebuild
        # (run_frontend_build) is unaffected.
        if p.startswith("src/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_frontend_tests"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            flags["run_wheel_e2e"] = True
            flags["run_portal_e2e"] = True
            flags["run_build_site"] = True
            continue

        # 7. Non-portal bundled assets (schemas/mermaid also consumed by Vitest cross-language tests)
        if p.startswith("assets/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            if p.startswith(("assets/schemas/", "assets/mermaid/")):
                flags["run_frontend_tests"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            flags["run_wheel_e2e"] = True
            flags["run_portal_e2e"] = True
            flags["run_build_site"] = True
            continue

        # 8. Eidos living specifications (markdown.test.ts walks every eidos/**/*.md + Mermaid parse)
        if p.startswith("eidos/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_frontend_tests"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            flags["run_portal_e2e"] = True
            flags["run_build_site"] = True
            continue

        # 9. Documentation & Zensical site config (also read by test_docs_sync.py / test_changelog.py)
        if p.startswith("docs/") or p == "zensical.toml":
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            flags["run_build_site"] = True
            continue

        # 10. README.md (read by test_docs_sync.py and embedded into wheel/sdist metadata)
        if p == "README.md":
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            flags["run_wheel_e2e"] = True
            continue

        # 11. Agent skills / onboarding metadata (verified by pytest skill conformance & parity checks; excluded from sdist/wheel)
        if p.startswith(("skills/", ".agents/")) or p in {"skills-lock.json", "AGENTS.md"}:
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            continue

        # 12. Automated test suite
        if p.startswith("tests/"):
            flags["run_prek"] = True
            flags["run_validate"] = True
            flags["run_validate_python"] = True
            flags["run_test"] = True
            if p in FRONTEND_CONSUMED_TESTS:
                flags["run_frontend_tests"] = True
            if p in WHEEL_E2E_TESTS:
                flags["run_wheel_e2e"] = True
            if p in PORTAL_E2E_TESTS:
                flags["run_portal_e2e"] = True
            continue

        # 13. Fail-closed for any unknown path
        return enable_all()

    return flags


def has_dedup_blocked_changes(paths: list[str]) -> bool:
    for raw_path in paths:
        p = _normalize_path(raw_path)
        if p in DEDUP_BLOCKED_EXACT:
            return True
    return False


def classify_history_only_changes(paths: list[str]) -> tuple[bool, bool]:
    """Return ``(has_delta_changes, has_memory_changes)`` for post-merge git-history checks."""
    has_delta = False
    has_memory = False
    for raw_path in paths:
        p = _normalize_path(raw_path)
        if p.startswith(DEDUP_DELTA_PREFIX):
            has_delta = True
        elif p.startswith(DEDUP_MEMORY_PREFIX):
            has_memory = True
        if has_delta and has_memory:
            break
    return has_delta, has_memory


def _run_cmd(args: list[str], *, binary: bool = False) -> subprocess.CompletedProcess[Any] | None:
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=not binary,
            encoding=None if binary else "utf-8",
            errors=None if binary else "replace",
            timeout=SUBPROCESS_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def git_rev_parse(ref: str) -> str | None:
    res = _run_cmd(["git", "rev-parse", "--verify", "--quiet", ref])
    if res is None or res.returncode != 0:
        return None
    out = res.stdout.strip()
    return out or None


def git_commit_exists(ref: str) -> bool:
    res = _run_cmd(["git", "cat-file", "-e", f"{ref}^{{commit}}"])
    return res is not None and res.returncode == 0


def git_is_ancestor(ancestor: str, descendant: str = "HEAD") -> bool:
    res = _run_cmd(["git", "merge-base", "--is-ancestor", ancestor, descendant])
    return res is not None and res.returncode == 0


def git_parents(ref: str = "HEAD") -> list[str]:
    res = _run_cmd(["git", "rev-list", "--parents", "-n", "1", ref])
    if res is None or res.returncode != 0:
        return []
    parts = res.stdout.strip().split()
    return parts[1:] if len(parts) > 1 else []


def git_diff_names(base: str, head: str = "HEAD") -> list[str] | None:
    res = _run_cmd(
        [
            "git",
            "-c",
            "core.quotepath=false",
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            "--end-of-options",
            base,
            head,
            "--",
        ],
    )
    if res is None or res.returncode != 0:
        return None
    return [entry for entry in res.stdout.split("\0") if entry]


def gh_api_json(endpoint: str) -> Any | None:
    res = _run_cmd(["gh", "api", endpoint])
    if res is None or res.returncode != 0 or not res.stdout.strip():
        return None
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError:
        return None


def gh_api_bytes(endpoint: str) -> bytes | None:
    res = _run_cmd(["gh", "api", endpoint], binary=True)
    if res is None or res.returncode != 0 or not res.stdout:
        return None
    if len(res.stdout) > MAX_ARTIFACT_ZIP_BYTES:
        return None
    return res.stdout


def find_last_green_main_sha(repo: str, current_sha: str) -> str | None:
    """Return the most recent successful ``ci.yml`` push commit on ``main`` that is an ancestor of HEAD."""
    data = gh_api_json(f"repos/{repo}/actions/workflows/ci.yml/runs?branch=main&event=push&status=success&per_page=15")
    if not isinstance(data, dict):
        return None
    runs = data.get("workflow_runs")
    if not isinstance(runs, list):
        return None
    for run in runs:
        if not isinstance(run, dict):
            continue
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            continue
        sha = run.get("head_sha")
        if not isinstance(sha, str) or not _is_hex40(sha) or sha == current_sha:
            continue
        if git_commit_exists(sha) and git_is_ancestor(sha, "HEAD"):
            return sha
    return None


def read_verified_artifact(repo: str, run_id: int) -> dict[str, Any] | None:
    """Download and parse the ``ci-verified`` artifact JSON from a completed CI run."""
    artifacts_payload = gh_api_json(f"repos/{repo}/actions/runs/{run_id}/artifacts?name=ci-verified&per_page=10")
    if not isinstance(artifacts_payload, dict):
        return None
    artifacts = artifacts_payload.get("artifacts")
    if not isinstance(artifacts, list):
        return None

    candidates = [
        art["id"]
        for art in artifacts
        if isinstance(art, dict)
        and art.get("name") == "ci-verified"
        and art.get("expired") is False
        and isinstance(art.get("id"), int)
    ]
    if not candidates:
        return None
    artifact_id = max(candidates)

    zip_bytes = gh_api_bytes(f"repos/{repo}/actions/artifacts/{artifact_id}/zip")
    if not zip_bytes:
        return None

    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            if "ci-verified.json" not in zf.namelist():
                return None
            info = zf.getinfo("ci-verified.json")
            if info.file_size > MAX_ARTIFACT_JSON_BYTES:
                return None
            parsed = json.loads(zf.read("ci-verified.json").decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
    except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError, KeyError, zlib.error, RuntimeError, OSError):
        return None


def verify_pr_tree_dedup(
    *,
    repo: str,
    head_sha: str,
    head_tree_sha: str,
    event_before: str,
    last_green_main_sha: str | None,
    changed_files: list[str],
) -> tuple[bool, str]:
    """Verify whether ``push`` to ``main`` is cryptographically identical to a green PR CI run."""
    if not (_is_hex40(head_sha) and _is_hex40(head_tree_sha) and _is_hex40(event_before)):
        return False, "missing valid commit/tree/base SHA"
    if last_green_main_sha != event_before:
        return False, "main was not green immediately prior to this push"
    if not git_is_ancestor(event_before, "HEAD"):
        return False, "EVENT_BEFORE is not an ancestor of HEAD"
    if has_dedup_blocked_changes(changed_files):
        return False, "diff touches workflow/planner paths that require direct full main verification"

    pulls = gh_api_json(f"repos/{repo}/commits/{head_sha}/pulls")
    if not isinstance(pulls, list) or not pulls:
        return False, "commit is not associated with a merged PR"

    matching_pr: dict[str, Any] | None = None
    for pr in pulls:
        if not isinstance(pr, dict):
            continue
        base_ref = (pr.get("base") or {}).get("ref")
        head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
        if (
            pr.get("state") == "closed"
            and pr.get("merged_at")
            and pr.get("merge_commit_sha") == head_sha
            and base_ref == "main"
            and head_repo == repo
        ):
            matching_pr = pr
            break

    if matching_pr is None:
        return False, "no eligible same-repo merged PR matching HEAD merge_commit_sha"

    pr_number = matching_pr.get("number")
    pr_head_sha = (matching_pr.get("head") or {}).get("sha")
    if not isinstance(pr_number, int) or not _is_hex40(pr_head_sha):
        return False, "PR metadata missing valid number or head SHA"

    runs_payload = gh_api_json(
        f"repos/{repo}/actions/workflows/ci.yml/runs?head_sha={pr_head_sha}&status=success&per_page=10"
    )
    if not isinstance(runs_payload, dict):
        return False, "unable to query PR CI runs"
    runs = runs_payload.get("workflow_runs")
    if not isinstance(runs, list):
        return False, "no successful PR CI runs found"

    for run in runs:
        if not isinstance(run, dict):
            continue
        run_event = run.get("event")
        run_id = run.get("id")
        if (
            run_event not in ("pull_request", "workflow_dispatch")
            or run.get("status") != "completed"
            or run.get("conclusion") != "success"
            or not isinstance(run_id, int)
        ):
            continue

        receipt = read_verified_artifact(repo, run_id)
        if receipt is None:
            continue

        if (
            receipt.get("schema_version") == 1
            and receipt.get("verified_all_required") is True
            and receipt.get("event") == run_event
            and receipt.get("pr_head_sha") == pr_head_sha
            and receipt.get("tested_tree_sha") == head_tree_sha
            and receipt.get("tested_base_sha") == event_before
            and (run_event != "pull_request" or receipt.get("pr_number") == pr_number)
        ):
            return (
                True,
                f"tree-SHA deduplicated against green {run_event} run {run_id} for PR #{pr_number} "
                f"(tree={head_tree_sha[:12]}, base={event_before[:12]})",
            )

    return False, f"no matching ci-verified receipt for PR #{pr_number} ({pr_head_sha[:12]})"


def _full_plan(
    *,
    diff_base: str,
    tested_tree_sha: str,
    tested_base_sha: str,
    pr_number: str,
    pr_head_sha: str,
    reason: str,
) -> JobPlan:
    return JobPlan(
        deduplicated=False,
        run_prek=True,
        run_validate=True,
        run_frontend_tests=True,
        run_frontend_build=True,
        run_validate_python=True,
        run_test=True,
        run_wheel_e2e=True,
        run_portal_e2e=True,
        run_build_site=True,
        diff_base=diff_base,
        tested_tree_sha=tested_tree_sha,
        tested_base_sha=tested_base_sha,
        pr_number=pr_number,
        pr_head_sha=pr_head_sha,
        reason=reason,
    )


def compute_plan(env: dict[str, str]) -> JobPlan:
    event_name = env.get("EVENT_NAME", "").strip()
    ref_type = env.get("REF_TYPE", "").strip()
    ref_name = env.get("REF_NAME", "").strip()
    repo = env.get("GH_REPO", "").strip()
    base_ref = env.get("BASE_REF", "").strip() or "main"
    event_before = env.get("EVENT_BEFORE", "").strip()
    pr_number = env.get("PR_NUMBER", "").strip()
    pr_head_sha = env.get("PR_HEAD_SHA", "").strip()
    merge_group_base_sha = env.get("MERGE_GROUP_BASE_SHA", "").strip()
    force_full = env.get("FORCE_FULL", "").strip().lower() == "true"

    head_sha = git_rev_parse("HEAD") or ""
    head_tree_sha = git_rev_parse("HEAD^{tree}") or ""

    # 1. Events that always run the full CI pipeline
    if force_full or ref_type == "tag" or event_name in ("workflow_call", "workflow_dispatch", "merge_group"):
        tested_tree_out = ""
        tested_base_out = ""
        receipt_head_sha = ""
        diff_base = ""

        # Allow same-repo non-main workflow_dispatch runs (e.g. dependabot-portal-bundle.yml)
        # to emit a verified receipt only when branch sits directly on top of origin/main (behind_by == 0).
        # Pin diff_base to the exact resolved origin_main SHA to avoid TOCTOU drift between jobs.
        if event_name == "workflow_dispatch" and ref_type == "branch" and ref_name != "main":
            origin_main = git_rev_parse("origin/main")
            if (
                origin_main
                and _is_hex40(head_tree_sha)
                and _is_hex40(head_sha)
                and git_is_ancestor(origin_main, "HEAD")
            ):
                tested_tree_out = head_tree_sha
                tested_base_out = origin_main
                receipt_head_sha = head_sha
                diff_base = origin_main

        if (
            not diff_base
            and event_name == "merge_group"
            and _is_hex40(merge_group_base_sha)
            and git_commit_exists(merge_group_base_sha)
        ):
            diff_base = merge_group_base_sha

        if not diff_base and git_commit_exists(f"origin/{base_ref}"):
            diff_base = f"origin/{base_ref}"

        return _full_plan(
            diff_base=diff_base,
            tested_tree_sha=tested_tree_out,
            tested_base_sha=tested_base_out,
            pr_number="",
            pr_head_sha=receipt_head_sha,
            reason=f"full pipeline ({event_name or 'unknown'}{', tag' if ref_type == 'tag' else ''})",
        )

    # 2. pull_request targeting main
    if event_name == "pull_request":
        parents = git_parents("HEAD")
        tested_base_sha = ""
        diff_base = ""
        if len(parents) == 2 and _is_hex40(pr_head_sha) and parents[1] == pr_head_sha and _is_hex40(parents[0]):
            tested_base_sha = parents[0]
            diff_base = parents[0]
        elif git_commit_exists(f"origin/{base_ref}"):
            mb_res = _run_cmd(["git", "merge-base", f"origin/{base_ref}", "HEAD"])
            diff_base = (
                mb_res.stdout.strip() if (mb_res is not None and mb_res.returncode == 0) else f"origin/{base_ref}"
            )

        tested_tree_out = head_tree_sha if (tested_base_sha and _is_hex40(head_tree_sha)) else ""
        changed = git_diff_names(diff_base, "HEAD") if diff_base else None
        if changed is None:
            return _full_plan(
                diff_base=diff_base,
                tested_tree_sha=tested_tree_out,
                tested_base_sha=tested_base_sha,
                pr_number=pr_number,
                pr_head_sha=pr_head_sha,
                reason="full pipeline (unable to compute PR diff)",
            )

        flags = classify_changed_files(changed)
        return JobPlan(
            deduplicated=False,
            diff_base=diff_base,
            tested_tree_sha=tested_tree_out,
            tested_base_sha=tested_base_sha,
            pr_number=pr_number,
            pr_head_sha=pr_head_sha,
            reason=f"PR #{pr_number or '?'} path plan ({len(changed)} changed file(s) vs {diff_base[:12]})",
            **flags,
        )

    # 3. push to main (tree-SHA dedup + last-green inductive path filtering)
    if event_name == "push" and ref_name == "main":
        last_green_sha = find_last_green_main_sha(repo, head_sha) if repo and _is_hex40(head_sha) else None

        # Step 3a: Try cryptographic tree-SHA deduplication against a merged same-repo PR
        if _is_hex40(event_before) and git_commit_exists(event_before) and git_is_ancestor(event_before, "HEAD"):
            push_changed = git_diff_names(event_before, "HEAD")
            if push_changed is not None and repo:
                dedup_ok, dedup_reason = verify_pr_tree_dedup(
                    repo=repo,
                    head_sha=head_sha,
                    head_tree_sha=head_tree_sha,
                    event_before=event_before,
                    last_green_main_sha=last_green_sha,
                    changed_files=push_changed,
                )
                if dedup_ok:
                    has_delta, has_memory = classify_history_only_changes(push_changed)
                    if has_delta or has_memory:
                        scopes = [label for flag, label in ((has_delta, "deltas"), (has_memory, "memory")) if flag]
                        scope_str = "+".join(scopes)
                        return JobPlan(
                            deduplicated=True,
                            run_prek=False,
                            run_validate=True,
                            run_frontend_tests=False,
                            run_frontend_build=False,
                            run_validate_python=True,
                            run_test=False,
                            run_wheel_e2e=False,
                            run_portal_e2e=False,
                            run_build_site=has_delta,
                            diff_base=event_before,
                            tested_tree_sha="",
                            tested_base_sha="",
                            pr_number="",
                            pr_head_sha="",
                            reason=f"partial history-only dedup ({scope_str}): {dedup_reason}",
                        )
                    return JobPlan(
                        deduplicated=True,
                        run_prek=False,
                        run_validate=False,
                        run_frontend_tests=False,
                        run_frontend_build=False,
                        run_validate_python=False,
                        run_test=False,
                        run_wheel_e2e=False,
                        run_portal_e2e=False,
                        run_build_site=False,
                        diff_base=event_before,
                        tested_tree_sha="",
                        tested_base_sha="",
                        pr_number="",
                        pr_head_sha="",
                        reason=dedup_reason,
                    )

        # Step 3b: Inductive path filtering from last successful CI run on main
        if last_green_sha is None:
            fallback_base = (
                event_before
                if (
                    _is_hex40(event_before)
                    and git_commit_exists(event_before)
                    and git_is_ancestor(event_before, "HEAD")
                )
                else ""
            )
            return _full_plan(
                diff_base=fallback_base,
                tested_tree_sha="",
                tested_base_sha="",
                pr_number="",
                pr_head_sha="",
                reason="full pipeline (no prior successful main CI ancestor available)",
            )

        inductive_changed = git_diff_names(last_green_sha, "HEAD")
        if inductive_changed is None:
            return _full_plan(
                diff_base=last_green_sha,
                tested_tree_sha="",
                tested_base_sha="",
                pr_number="",
                pr_head_sha="",
                reason="full pipeline (unable to compute diff from last green main commit)",
            )

        flags = classify_changed_files(inductive_changed)
        return JobPlan(
            deduplicated=False,
            diff_base=last_green_sha,
            tested_tree_sha="",
            tested_base_sha="",
            pr_number="",
            pr_head_sha="",
            reason=f"inductive main plan ({len(inductive_changed)} changed file(s) since last green {last_green_sha[:12]})",
            **flags,
        )

    # 4. Any other event -> fail-closed full run
    diff_base = (
        event_before
        if (_is_hex40(event_before) and git_commit_exists(event_before) and git_is_ancestor(event_before, "HEAD"))
        else ""
    )
    return _full_plan(
        diff_base=diff_base,
        tested_tree_sha="",
        tested_base_sha="",
        pr_number="",
        pr_head_sha="",
        reason=f"full pipeline (unscoped event '{event_name or 'unknown'}')",
    )


def _write_outputs(plan: JobPlan, output_path: str | None) -> None:
    outputs = plan.to_github_outputs()
    if output_path:
        with open(output_path, "a", encoding="utf-8") as fh:
            for key, val in outputs.items():
                # Outputs are strictly single-line values; guard against embedded newlines.
                safe_val = val.replace("\r", " ").replace("\n", " ")
                fh.write(f"{key}={safe_val}\n")


def _write_summary(plan: JobPlan, summary_path: str | None) -> None:
    lines = [
        "## CI Execution Plan",
        "",
        f"**Reason:** {plan.reason}",
        "",
        "| Stage / Job | Scheduled |",
        "| :--- | :---: |",
        f"| Deduplicated from PR | {'✅ Yes' if plan.deduplicated else 'No'} |",
        f"| Pre-commit Hooks (`prek`) | {'▶️ Run' if plan.run_prek else '⏭️ Skip'} |",
        f"| Validate Specs & Plugin (`validate`) | {'▶️ Run' if plan.run_validate else '⏭️ Skip'} |",
        f"| ↳ Frontend Vitest (`run_frontend_tests`) | {'▶️ Run' if plan.run_frontend_tests else '⏭️ Skip'} |",
        f"| ↳ Frontend Bundle Build (`run_frontend_build`) | {'▶️ Run' if plan.run_frontend_build else '⏭️ Skip'} |",
        f"| ↳ Python `ty` / `validate` / `drift` | {'▶️ Run' if plan.run_validate_python else '⏭️ Skip'} |",
        f"| Test Matrix Python 3.11-3.15 (`test`) | {'▶️ Run' if plan.run_test else '⏭️ Skip'} |",
        f"| Installed Wheel E2E Linux/Win/macOS (`wheel-e2e`) | {'▶️ Run' if plan.run_wheel_e2e else '⏭️ Skip'} |",
        f"| Portal Headless Browser E2E (`portal-e2e`) | {'▶️ Run' if plan.run_portal_e2e else '⏭️ Skip'} |",
        f"| Build Docs & Living Portal (`build-site`) | {'▶️ Run' if plan.run_build_site else '⏭️ Skip'} |",
        "",
    ]
    text = "\n".join(lines)
    print(text)
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main() -> int:
    plan = compute_plan(dict(os.environ))
    _write_outputs(plan, os.environ.get("GITHUB_OUTPUT"))
    _write_summary(plan, os.environ.get("GITHUB_STEP_SUMMARY"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
