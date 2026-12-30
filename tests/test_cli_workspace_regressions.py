"""Consolidated CLI, workspace resolution, config, and symlink-containment regression tests."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import types
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import typer

import eidos.cli.delta_commands as delta_cmd_mod
import eidos.cli.drift_commands as drift_cmd_mod
from eidos.cli._shared import (
    MAX_SAFE_CLI_INT,
    _looks_like_path_hint,
    _resolve_hint_file_eidos_dir,
    _safe_is_symlink,
    cli_error_boundary,
    console,
    echo_json,
    normalize_cli_repo_paths,
    resolve_cli_eidos_dir,
    resolve_cli_repo_root,
)
from eidos.cli._workspace import _is_portal_spec_root, _is_repo_named_eidos
from eidos.cli._workspace import resolve_cli_workspace as orig_resolve_ws
from eidos.cli.drift_commands import _render_rich_drift_report
from eidos.cli.main import app
from eidos.cli.spec_commands import _load_validate_repo_config
from eidos.core.lifecycle.archiver import archive_deltas
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import create_delta
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import add_memory
from eidos.core.workspace.config import CONFIG_FILENAME, validate_config_data
from eidos.core.workspace.project import atomic_write_bytes, check_not_symlink, load_project
from eidos.core.workspace.project_git import (
    _has_eidos_markers,
    clear_subproject_roots_cache,
    discover_nested_subproject_roots,
    find_git_root,
)
from eidos.core.workspace.project_paths import match_path_pattern
from eidos.vcs import GitResolutionError
from tests._helpers import commit_all, init_git_repo, inv_id, write_minimal_eidos, write_text

_SKIP_POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
_SKIP_POSIX_CHMOD = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX non-root chmod permission enforcement required",
)


def _write_spec_dir(
    spec_dir: Path,
    *,
    system_id: str = "SYS-DEMO",
    title: str = "Demo System",
) -> Path:
    """Write minimal valid system + architecture specs directly into ``spec_dir``."""
    if spec_dir.name == "eidos":
        return write_minimal_eidos(spec_dir, system_id=system_id, title=title, include_arch=True)
    write_text(
        spec_dir / "system.md",
        "---\n"
        "type: product/system\n"
        f"id: {system_id}\n"
        f"title: {title}\n"
        "status: active\n"
        "version: 1.0.0\n"
        "archetypes: [service]\n"
        "---\n"
        f"# {title}\n",
    )
    write_text(
        spec_dir / "architecture" / "system-architecture.md",
        "---\n"
        "type: tech/architecture\n"
        "id: ARCH-DEMO\n"
        f"title: {title} Architecture\n"
        "status: active\n"
        "c4_context:\n"
        "  actors: []\n"
        "  external_systems: []\n"
        "---\n"
        f"# {title} Architecture\n",
    )
    return spec_dir


def _write_container_and_component(
    eidos_dir: Path,
    *,
    cnt_id: str,
    cnt_title: str,
    cnt_source_path: str,
    cmp_id: str,
    cmp_title: str,
    cmp_source_path: str,
) -> None:
    write_text(
        eidos_dir / "architecture" / "containers" / f"{cnt_id.lower()}.md",
        "---\n"
        "type: tech/container\n"
        f"id: {cnt_id}\n"
        f"title: {cnt_title}\n"
        "status: active\n"
        "container_type: service\n"
        f"source_path: {cnt_source_path}\n"
        "---\n"
        f"# {cnt_title}\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / f"{cmp_id.lower()}.md",
        "---\n"
        "type: tech/component\n"
        f"id: {cmp_id}\n"
        f"title: {cmp_title}\n"
        "status: active\n"
        f"container: {cnt_id}\n"
        f"source_path: {cmp_source_path}\n"
        "---\n"
        f"# {cmp_title}\n",
    )


def _scaffold_governed_repo(repo: Path, *, title: str = "Demo System", with_git: bool = True) -> Path:
    """Create a minimal clean governed repository with system, domain, capability, container, component, and test."""
    if with_git:
        init_git_repo(repo)
    else:
        repo.mkdir(parents=True, exist_ok=True)

    ok, msg, _ = init_repository(repo, title=title)
    assert ok, msg
    eidos_dir = repo / "eidos"
    app_inv = inv_id("APP-001")

    write_text(
        repo / "src" / "app.py",
        '"""Demo app."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 1\n',
    )
    write_text(
        repo / "tests" / "test_app.py",
        f'from src.app import compute_total\n\n\ndef test_app_invariant():\n    """Verifies {app_inv}."""\n    assert compute_total(1) == 2\n',
    )
    write_text(
        eidos_dir / "domains" / "core" / "domain.md",
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Domain: Core\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\ndomain: DOM-CORE\n---\n"
        "# Container: App\n\n## Public Surface\n* `compute_total`\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "app.md",
        "---\ntype: tech/component\nid: CMP-APP\ntitle: App Component\ncontainer: CNT-APP\n"
        "status: active\nsource_path: src/app.py\n---\n"
        "# Component: App\n\n## Public Surface\n* `compute_total`\n",
    )
    write_text(
        eidos_dir / "domains" / "core" / "capabilities" / "app.md",
        "---\ntype: product/capability\nid: CAP-APP\ntitle: App Capability\ndomain: DOM-CORE\n"
        "status: active\ntechnical:\n  containers:\n    - CNT-APP\n  components:\n    - CMP-APP\n"
        f"  invariants:\n    - id: {app_inv}\n      rule: compute_total increments inputs.\n"
        '      test_binding: "tests/test_app.py::test_app_invariant"\n---\n'
        f"# Capability: App\n\nVerifies `{app_inv}`.\n",
    )

    if with_git:
        commit_all(repo, "initial clean repo")

    return eidos_dir


def _assert_no_unhandled_traceback(res: Any) -> None:
    """Assert Click/Typer result exited cleanly without an unhandled Python exception."""
    assert res.exception is None or isinstance(res.exception, SystemExit), (
        f"Unexpected unhandled exception: {res.exception!r}\nstdout={res.stdout!r}"
    )


def _parse_json_stdout(res: Any) -> dict[str, Any]:
    """Assert stdout is non-empty valid JSON and return the decoded dict."""
    _assert_no_unhandled_traceback(res)
    assert res.stdout.strip(), f"Expected valid JSON on stdout, got empty stdout (exit_code={res.exit_code})"
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, dict)
    return parsed


# ---------------------------------------------------------------------------
# Path Normalization, Context Tiers, Subproject Discovery & Rich Escaping
# ---------------------------------------------------------------------------


def test_normalize_cli_repo_paths_and_blast_radius_from_subdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Planned/deleted repo-relative paths from a subdirectory must not double-prefix CWD."""
    repo = init_git_repo(tmp_path / "repo")
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System")

    (repo / "src" / "app" / "cli" / "sub").mkdir(parents=True)
    write_text(repo / "src" / "app" / "cli" / "main.py", "def run_cli() -> None:\n    pass\n")
    write_text(repo / "src" / "app" / "vcs" / "diff.py", "def compute_diff() -> list[str]:\n    return []\n")

    _write_container_and_component(
        eidos_dir,
        cnt_id="CNT-CLI",
        cnt_title="CLI Container",
        cnt_source_path="src/app/cli",
        cmp_id="CMP-CLI",
        cmp_title="CLI Entrypoint",
        cmp_source_path="src/app/cli/**",
    )
    _write_container_and_component(
        eidos_dir,
        cnt_id="CNT-VCS",
        cnt_title="VCS Container",
        cnt_source_path="src/app/vcs",
        cmp_id="CMP-VCS",
        cmp_title="VCS Diff Engine",
        cmp_source_path="src/app/vcs/**",
    )

    monkeypatch.chdir(repo / "src" / "app" / "cli")

    # 1. Repo-relative planned/deleted path in sibling dir stays repo-relative
    assert normalize_cli_repo_paths(["src/app/vcs/new_helper.py"], repo) == ["src/app/vcs/new_helper.py"]
    assert normalize_cli_repo_paths(["src/app/vcs/new_sub/new_helper.py"], repo) == [
        "src/app/vcs/new_sub/new_helper.py"
    ]
    # 2. Repo-relative planned path inside CURRENT dir must NOT double-prefix
    assert normalize_cli_repo_paths(["src/app/cli/new_cmd.py"], repo) == ["src/app/cli/new_cmd.py"]
    # 3. Truly CWD-relative planned files still resolve against CWD
    assert normalize_cli_repo_paths(["new_sibling.py"], repo) == ["src/app/cli/new_sibling.py"]
    assert normalize_cli_repo_paths(["./new_sibling.py"], repo) == ["src/app/cli/new_sibling.py"]
    assert normalize_cli_repo_paths(["sub/new_child.py"], repo) == ["src/app/cli/sub/new_child.py"]
    assert normalize_cli_repo_paths(["../vcs/new_helper.py"], repo) == ["src/app/vcs/new_helper.py"]
    # 4. Planned top-level directory not existing under either root or CWD stays repo-relative
    assert normalize_cli_repo_paths(["services/billing/invoice.py"], repo) == ["services/billing/invoice.py"]

    # 5. End-to-end `eidos context -f src/app/vcs/new_helper.py --json` from src/app/cli routes to CMP-VCS
    ctx_res = cli_runner.invoke(app, ["context", "-f", "src/app/vcs/new_helper.py", "--no-semantic", "--json"])
    assert ctx_res.exit_code == 0, ctx_res.output
    ctx_data = json.loads(ctx_res.stdout)
    assert ctx_data["query"]["files"] == ["src/app/vcs/new_helper.py"]
    comp_ids = {c["id"] for c in ctx_data["components"]}
    assert "CMP-VCS" in comp_ids
    assert "CMP-CLI" not in comp_ids

    # 6. End-to-end CWD-relative planned sibling resolves to CMP-CLI
    ctx_sib = cli_runner.invoke(app, ["context", "-f", "new_sibling.py", "--no-semantic", "--json"])
    assert ctx_sib.exit_code == 0, ctx_sib.output
    ctx_sib_data = json.loads(ctx_sib.stdout)
    assert ctx_sib_data["query"]["files"] == ["src/app/cli/new_sibling.py"]
    assert "CMP-CLI" in {c["id"] for c in ctx_sib_data["components"]}

    # 7. End-to-end `eidos index blast-radius src/app/vcs/new_helper.py --json` resolves CMP-VCS
    br_res = cli_runner.invoke(app, ["index", "blast-radius", "src/app/vcs/new_helper.py", "--json"])
    assert br_res.exit_code == 0, br_res.output
    br_data = json.loads(br_res.stdout)
    assert "CMP-VCS" in br_data["resolved_entities"] or "CNT-VCS" in br_data["resolved_entities"]
    assert "CMP-CLI" not in br_data["resolved_entities"]


def test_context_tier_normalization_and_strict_validation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """`eidos context --tier` normalizes case/whitespace and fails closed on invalid tiers."""
    repo = init_git_repo(tmp_path / "ctx_tier_repo")
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-ACME", title="Acme System")
    write_text(repo / "src" / "billing.py", "def charge() -> bool:\n    return True\n")
    _write_container_and_component(
        eidos_dir,
        cnt_id="CNT-BILLING",
        cnt_title="Billing Service",
        cnt_source_path="src",
        cmp_id="CMP-BILLING",
        cmp_title="Billing Engine",
        cmp_source_path="src/billing.py",
    )
    write_text(
        eidos_dir / "policies" / "pol-audit.md",
        "---\n"
        "type: product/policy\n"
        "id: POL-AUDIT\n"
        "title: Audit Trail Policy\n"
        "status: active\n"
        "category: compliance\n"
        "severity: advisory\n"
        "---\n"
        "# Audit Trail Policy\n",
    )

    # 1. Mixed-case/padded `--tier " DEEP "` produces the exact same deep payload as `--tier deep`
    res_lower = cli_runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "deep", "--no-semantic", "--path", str(eidos_dir), "--json"],
    )
    res_upper = cli_runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", " DEEP ", "--no-semantic", "--path", str(eidos_dir), "--json"],
    )
    assert res_lower.exit_code == 0, res_lower.output
    assert res_upper.exit_code == 0, res_upper.output
    data_lower = json.loads(res_lower.stdout)
    data_upper = json.loads(res_upper.stdout)
    assert data_upper["tier"] == "deep"
    assert data_upper["policies"] == data_lower["policies"]
    assert data_upper["provenance_tags"] == data_lower["provenance_tags"]

    # 2. Invalid tier fails closed with exit code 1 in both JSON and Rich modes
    res_bad_json = cli_runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "ultra", "--path", str(eidos_dir), "--json"],
    )
    assert res_bad_json.exit_code == 1
    assert "Invalid --tier 'ultra'" in json.loads(res_bad_json.stdout)["error"]

    res_bad_rich = cli_runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "ultra", "--path", str(eidos_dir)],
    )
    assert res_bad_rich.exit_code == 1
    assert "Invalid --tier" in res_bad_rich.output

    # 3. Rootless monorepo early-return empty-diff path validates and normalizes --tier BEFORE returning
    mono = init_git_repo(tmp_path / "rootless_mono")
    write_minimal_eidos(mono / "services" / "alpha" / "eidos", system_id="SYS-ALPHA", title="Alpha")
    commit_all(mono, "init mono")
    monkeypatch.chdir(mono)

    res_mono_bad = cli_runner.invoke(app, ["context", "--uncommitted", "--tier", "bogus", "--json"])
    assert res_mono_bad.exit_code == 1
    assert "Invalid --tier 'bogus'" in json.loads(res_mono_bad.stdout)["error"]

    res_mono_upper = cli_runner.invoke(app, ["context", "--uncommitted", "--tier", "DEEP", "--json"])
    assert res_mono_upper.exit_code == 0, res_mono_upper.output
    assert json.loads(res_mono_upper.stdout)["tier"] == "deep"


@pytest.mark.parametrize(
    "subcmd_args",
    [
        ["index", "status"],
        ["index", "sync", "--no-semantic"],
        ["index", "search", "auth", "--no-semantic"],
        ["index", "blast-radius", "CNT-CORE"],
        ["index", "repo-map"],
        ["index", "find-symbol", "handler"],
        ["index", "find-references", "handler"],
        ["index", "semantic", "status"],
        ["index", "health"],
        ["index", "eval", "--no-semantic"],
        ["index", "affected-tests", "-f", "src/app.py"],
    ],
)
def test_all_index_subcommands_fail_closed_on_nonexistent_dir(
    tmp_path: Path,
    subcmd_args: list[str],
    cli_runner: Any,
) -> None:
    """All 11 `eidos index` subcommands reject nonexistent `--path` and never create `.cache/index.db`."""
    missing = tmp_path / "does_not_exist" / "eidos"
    assert not missing.exists()

    res_json = cli_runner.invoke(app, [*subcmd_args, "--path", str(missing), "--json"])
    assert res_json.exit_code == 1, (subcmd_args, res_json.output)
    assert "not found" in json.loads(res_json.stdout)["error"].lower()
    assert not missing.exists(), f"{subcmd_args} created nonexistent directory {missing}"
    assert not (missing / ".cache" / "index.db").exists()

    res_rich = cli_runner.invoke(app, [*subcmd_args, "--path", str(missing)])
    assert res_rich.exit_code == 1, (subcmd_args, res_rich.output)
    assert not missing.exists()


def test_index_subcommand_rejects_regular_file_as_eidos_dir(tmp_path: Path, cli_runner: Any) -> None:
    """Passing a regular file to `--path` fails cleanly with exit 1."""
    not_a_dir = write_text(tmp_path / "plain_file.txt", "hello")
    res = cli_runner.invoke(app, ["index", "status", "--path", str(not_a_dir), "--json"])
    assert res.exit_code == 1
    assert "not a directory" in json.loads(res.stdout)["error"].lower()


def test_discover_nested_subproject_roots_prunes_excluded_parent_children(tmp_path: Path) -> None:
    """Single-level `subprojects_exclude` match still prunes tests/, node_modules/, .hidden/, and gitignored dirs."""
    mono = init_git_repo(tmp_path / "mono_prune")
    write_minimal_eidos(mono / "eidos")
    write_text(
        mono / "eidos" / CONFIG_FILENAME,
        "version: 1\nworkspace:\n  subprojects_exclude:\n    - 'services/*'\n",
    )
    write_text(mono / ".gitignore", "services/legacy/ignored_dir/\n")

    write_minimal_eidos(mono / "services" / "legacy" / "eidos", system_id="SYS-LEGACY")
    write_minimal_eidos(mono / "services" / "legacy" / "tests" / "fixture" / "eidos", system_id="SYS-FIXTURE")
    write_minimal_eidos(mono / "services" / "legacy" / "node_modules" / "pkg" / "eidos", system_id="SYS-NM")
    write_minimal_eidos(mono / "services" / "legacy" / ".hidden" / "pkg" / "eidos", system_id="SYS-HIDDEN")
    write_minimal_eidos(mono / "services" / "legacy" / "ignored_dir" / "pkg" / "eidos", system_id="SYS-IGN")
    write_minimal_eidos(mono / "services" / "legacy" / "nested_app" / "eidos", system_id="SYS-NESTED")
    write_minimal_eidos(mono / "packages" / "core" / "eidos", system_id="SYS-CORE")

    clear_subproject_roots_cache()
    discovered = discover_nested_subproject_roots(mono)
    rel_discovered = [p.relative_to(mono.resolve()).as_posix() for p in discovered]

    assert "services/legacy" not in rel_discovered
    assert "services/legacy/tests/fixture" not in rel_discovered
    assert "services/legacy/node_modules/pkg" not in rel_discovered
    assert "services/legacy/.hidden/pkg" not in rel_discovered
    assert "services/legacy/ignored_dir/pkg" not in rel_discovered
    assert "packages/core" in rel_discovered
    assert "services/legacy/nested_app" in rel_discovered


def test_delta_archive_cli_rejects_negative_keep_recent_and_value_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """`eidos delta archive` rejects negative `--keep-recent` and ValueErrors cleanly in JSON and Rich modes."""
    repo = tmp_path / "archive_repo"
    init_repository(repo, title="Archive Demo")
    eidos_dir = repo / "eidos"

    res_neg_json = cli_runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "-1", "--dry-run", "--path", str(eidos_dir), "--json"],
    )
    assert res_neg_json.exit_code == 1
    assert "keep_recent" in json.loads(res_neg_json.stdout)["error"]

    res_neg_rich = cli_runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "-1", "--dry-run", "--path", str(eidos_dir)],
    )
    assert res_neg_rich.exit_code == 1
    assert "keep_recent" in res_neg_rich.output

    def _raise_val_err(**_kw: Any) -> dict[str, Any]:
        raise ValueError("Invalid delta schema during archive [bad/tag]")

    monkeypatch.setattr(delta_cmd_mod, "archive_deltas", _raise_val_err)
    res_val_json = cli_runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--path", str(eidos_dir), "--json"],
    )
    assert res_val_json.exit_code == 1
    assert "Invalid delta schema during archive" in json.loads(res_val_json.stdout)["error"]

    res_val_rich = cli_runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--path", str(eidos_dir)],
    )
    assert res_val_rich.exit_code == 1
    assert "Invalid delta schema during archive" in res_val_rich.output

    monkeypatch.setattr(delta_cmd_mod, "archive_deltas", archive_deltas)
    create_delta(eidos_dir, "Test delta", kind="feature")
    res_ok = cli_runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--dry-run", "--path", str(eidos_dir), "--json"],
    )
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.stdout)["keep_recent"] == 0


@_SKIP_POSIX
def test_resolve_hint_file_eidos_dir_stops_at_symlinked_ancestor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Symlinked intermediate directory must not allow hint routing to escape into an external repo."""
    repo = init_git_repo(tmp_path / "repo")
    billing_eidos = write_minimal_eidos(repo / "services" / "billing" / "eidos", system_id="SYS-BILLING")
    billing_src = repo / "services" / "billing" / "src"
    billing_src.mkdir(parents=True)

    other_repo = init_git_repo(tmp_path / "other_repo")
    other_eidos = write_minimal_eidos(other_repo / "eidos", system_id="SYS-OTHER")
    write_text(other_repo / "file.py", "x = 1\n")

    ext_link = billing_src / "ext"
    ext_link.symlink_to(other_repo)
    (billing_src / "leaf.py").symlink_to(other_repo / "file.py")
    loop_link = billing_src / "loop"
    loop_link.symlink_to(loop_link)

    monkeypatch.chdir(repo)

    resolved_existing = _resolve_hint_file_eidos_dir("services/billing/src/ext/file.py")
    assert resolved_existing == billing_eidos.resolve()
    assert resolved_existing != other_eidos.resolve()

    assert _resolve_hint_file_eidos_dir("services/billing/src/ext/sub/new_file.py") == billing_eidos.resolve()
    assert _resolve_hint_file_eidos_dir(str(ext_link / "file.py")) == billing_eidos.resolve()
    assert _resolve_hint_file_eidos_dir("services/billing/src/leaf.py") == billing_eidos.resolve()
    assert _resolve_hint_file_eidos_dir("services/billing/src/loop/anything.py") == billing_eidos.resolve()
    assert _resolve_hint_file_eidos_dir("../other_repo/file.py") is None


def test_repo_map_preserves_brackets_and_rich_cli_outputs_escape_markup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """`index repo-map` preserves `[id]` & truncation markers; Rich CLI outputs never crash on `[/...]`."""
    monkeypatch.setattr(console, "_width", None)
    repo = init_git_repo(tmp_path / "rich_escape_repo")
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-ACME", title="Next.js [id] & [/bold] System")

    write_text(
        repo / "src" / "pages" / "[id]" / "page.tsx",
        "export function renderDetailPage(id: string): string {\n  return id;\n}\n",
    )
    for i in range(6):
        write_text(
            repo / "src" / f"module_{i}.py",
            f"def compute_metric_{i}(alpha: int, beta: int) -> int:\n    return alpha + beta + {i}\n",
        )

    _write_container_and_component(
        eidos_dir,
        cnt_id="CNT-WEB",
        cnt_title="Web App [id] [/red]",
        cnt_source_path="src",
        cmp_id="CMP-ROUTE",
        cmp_title="Route Handler [id] [/bold]",
        cmp_source_path="src/pages/[id]/page.tsx",
    )

    # 1. `eidos index repo-map` preserves `[id]` and truncation notice intact
    rm_full = cli_runner.invoke(app, ["index", "repo-map", "--path", str(eidos_dir), "--max-tokens", "2000"])
    assert rm_full.exit_code == 0, rm_full.output
    assert "src/pages/[id]/page.tsx" in rm_full.stdout

    rm_trunc = cli_runner.invoke(app, ["index", "repo-map", "--path", str(eidos_dir), "--max-tokens", "20"])
    assert rm_trunc.exit_code == 0, rm_trunc.output
    assert "[remaining modules truncated" in rm_trunc.stdout

    # 2. `eidos index search`
    res_search_miss = cli_runner.invoke(app, ["index", "search", "[/\\]", "--no-semantic", "--path", str(eidos_dir)])
    assert res_search_miss.exit_code == 0, res_search_miss.output
    assert "[/\\]" in res_search_miss.output

    res_search_hit = cli_runner.invoke(
        app, ["index", "search", "Route Handler", "--no-semantic", "--path", str(eidos_dir)]
    )
    assert res_search_hit.exit_code == 0, res_search_hit.output
    assert "[id]" in res_search_hit.output

    # 3. `eidos index blast-radius`
    res_br_miss = cli_runner.invoke(app, ["index", "blast-radius", "[/\\]", "--path", str(eidos_dir)])
    assert res_br_miss.exit_code == 0, res_br_miss.output
    assert "[/\\]" in res_br_miss.output

    res_br_hit = cli_runner.invoke(app, ["index", "blast-radius", "CMP-ROUTE", "--path", str(eidos_dir)])
    assert res_br_hit.exit_code == 0, res_br_hit.output
    assert "CNT-WEB" in res_br_hit.output

    # 4. `eidos index find-symbol`
    res_sym_miss = cli_runner.invoke(app, ["index", "find-symbol", "[/\\]", "--path", str(eidos_dir)])
    assert res_sym_miss.exit_code == 0, res_sym_miss.output
    assert "[/\\]" in res_sym_miss.output

    wide_env = {"COLUMNS": "200"}
    res_sym_hit = cli_runner.invoke(
        app,
        ["index", "find-symbol", "renderDetailPage", "--path", str(eidos_dir)],
        env=wide_env,
    )
    assert res_sym_hit.exit_code == 0, res_sym_hit.output
    assert "src/pages/[id]/page.tsx" in res_sym_hit.output

    # 5. `eidos memory list` and `eidos memory search`
    add_memory(
        eidos_dir,
        title="Next.js [id] [/bold] gotcha",
        category="feedback",
        summary="Always escape [/bold] and [id] brackets in CLI tables.",
        guidance="Use rich.markup.escape for dynamic Rich cells.",
        paths=["src/pages/[id]/page.tsx"],
        auto_entities=False,
    )
    res_mem_list = cli_runner.invoke(app, ["memory", "list", "--path", str(eidos_dir)], env=wide_env)
    assert res_mem_list.exit_code == 0, res_mem_list.output
    assert "[/bold]" in res_mem_list.output

    res_mem_search = cli_runner.invoke(
        app,
        ["memory", "search", "brackets", "--no-semantic", "--path", str(eidos_dir)],
        env=wide_env,
    )
    assert res_mem_search.exit_code == 0, res_mem_search.output
    assert "[/bold]" in res_mem_search.output

    res_mem_search_bad = cli_runner.invoke(
        app,
        ["memory", "search", "[/\\]", "--no-semantic", "--path", str(eidos_dir)],
    )
    assert res_mem_search_bad.exit_code == 0, res_mem_search_bad.output
    assert "[/\\]" in res_mem_search_bad.output

    # 6. `_render_rich_drift_report` with `[/red]` and `[id]` across every diagnostic list
    fake_result = types.SimpleNamespace(
        workflow_mode="direct",
        drift_detected=True,
        is_clean=False,
        classification=types.SimpleNamespace(
            code_files=["src/pages/[id]/page.tsx"],
            spec_files=[],
            delta_files=[],
            test_files=[],
        ),
        structural_code_files=["src/pages/[id]/page.tsx"],
        body_only_code_files=[],
        touched_components=["CMP-[id]", "CMP-[/bold]"],
        uncovered_invariants=[],
        orphan_invariants=[],
        remediation_suggestions=["Update spec for src/pages/[id]/page.tsx [/red]"],
        validation_report=types.SimpleNamespace(
            is_clean=False,
            valid_docs=1,
            total_docs=2,
            schema_errors={"eidos/pages/[id]/bad.md": ["Unexpected [/yellow] token"]},
            broken_references=["src/pages/[id]/[/broken].ts"],
        ),
        boundary_violations=[
            {
                "source": "CMP-[id]",
                "target": "CNT-[/red]",
                "rule": "deny([/rule])",
                "observed_imports": 2,
                "max_imports": 0,
                "evidence": ["src/pages/[id]/page.tsx -> [/bad]"],
            }
        ],
        ratchet_shrink_candidates=[
            {
                "source": "CMP-[id]",
                "target": "CNT-[/cyan]",
                "spec_path": "eidos/[id]/spec.md",
                "observed_imports": 1,
                "max_imports": 3,
                "action": "lower [/max] to 1",
            }
        ],
        validation_warnings=["Advisory warning with [/yellow] and [id]"],
        ready_to_apply_deltas=[
            {
                "id": "DLT-2026-[/id]",
                "path": "eidos/deltas/[id].md",
                "status": "approved",
                "verified_mutations": 1,
                "total_mutations": 1,
            }
        ],
        untouched_consumers=[],
        cross_layer_review=[
            {
                "target_id": "CMP-[/cyan]",
                "target_path": "eidos/pages/[id]/spec.md",
                "relationship": "direct_reference",
                "reason": "references [/bold] decision [id]",
                "triggers": [{"entity_id": "CMP-[id]", "changes": ["version:1.0.0->[/dim]"]}],
            }
        ],
        affected_memories=[],
        affected_tests=[],
    )
    _render_rich_drift_report(fake_result, eff_fail_on_warnings=False)


def test_load_project_on_repo_named_eidos(tmp_path: Path, live_repo_root: Path) -> None:
    """`load_project(eidos_dir=<repo_named_eidos>)` resolves `<repo>/eidos`, not `<repo>`."""
    repo_named_eidos = init_git_repo(tmp_path / "eidos")
    spec_dir = write_minimal_eidos(repo_named_eidos / "eidos", system_id="SYS-NAMED-EIDOS", title="Named Eidos Repo")

    proj_from_root = load_project(eidos_dir=repo_named_eidos)
    assert proj_from_root.repo_root == repo_named_eidos.resolve()
    assert proj_from_root.eidos_dir == spec_dir.resolve()
    assert proj_from_root.system_id == "SYS-NAMED-EIDOS"

    proj_from_spec = load_project(eidos_dir=spec_dir)
    assert proj_from_spec.repo_root == repo_named_eidos.resolve()
    assert proj_from_spec.eidos_dir == spec_dir.resolve()
    assert proj_from_spec.system_id == "SYS-NAMED-EIDOS"

    uninit_repo = tmp_path / "uninit_repo"
    uninit_repo.mkdir()
    proj_uninit = load_project(eidos_dir=uninit_repo / "eidos")
    assert proj_uninit.eidos_dir == (uninit_repo / "eidos").resolve()
    assert proj_uninit.repo_root == uninit_repo.resolve()

    if live_repo_root.name == "eidos" and (live_repo_root / "eidos" / "system.md").is_file():
        live_proj = load_project(eidos_dir=live_repo_root)
        assert live_proj.eidos_dir == (live_repo_root / "eidos").resolve()
        assert live_proj.repo_root == live_repo_root.resolve()
        assert live_proj.system_id is not None


def test_memory_add_from_diff_dot_prefixed_spec_dir_and_dot_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """`--from-diff` excludes `.spec/memory/**` and does not falsely strip unrelated `.memory/**`."""
    # Case 1: Dot-prefixed spec dir `.spec/`
    repo_dot = init_git_repo(tmp_path / "dot_spec_repo")
    spec_dir = _write_spec_dir(repo_dot / ".spec")
    write_text(repo_dot / "src" / "app.py", "v = 1\n")
    commit_all(repo_dot, "initial")

    write_text(spec_dir / "memory" / "notes.md", "# scratch\n")
    write_text(repo_dot / "src" / "app.py", "v = 2\n")

    monkeypatch.chdir(repo_dot)
    res_dot = cli_runner.invoke(
        app,
        [
            "memory",
            "add",
            "--path",
            ".spec",
            "-t",
            "Dot spec note",
            "--from-diff",
            "--no-auto-entities",
            "--no-semantic",
            "--json",
        ],
    )
    assert res_dot.exit_code == 0, res_dot.output
    data_dot = json.loads(res_dot.stdout)
    assert "src/app.py" in data_dot["targets"]["paths"]
    assert all(not p.startswith(".spec/memory/") for p in data_dot["targets"]["paths"])

    # Case 2: Spec dir equal to repo_root (`eidos_dir == repo_root`) with unrelated `.memory/config.json`
    repo_flat = init_git_repo(tmp_path / "flat_spec_repo")
    _write_spec_dir(repo_flat)
    write_text(repo_flat / "src" / "main.py", "x = 1\n")
    commit_all(repo_flat, "initial")

    write_text(repo_flat / "memory" / "existing.md", "existing\n")
    write_text(repo_flat / ".memory" / "config.json", "{}\n")

    monkeypatch.chdir(repo_flat)
    res_flat = cli_runner.invoke(
        app,
        [
            "memory",
            "add",
            "--path",
            ".",
            "-t",
            "Flat spec dot-memory check",
            "--from-diff",
            "--no-auto-entities",
            "--no-semantic",
            "--json",
        ],
    )
    assert res_flat.exit_code == 0, res_flat.output
    data_flat = json.loads(res_flat.stdout)
    assert ".memory/config.json" in data_flat["targets"]["paths"]
    assert "memory/existing.md" not in data_flat["targets"]["paths"]


# ---------------------------------------------------------------------------
# Workspace Symlink Preservation, Dot-Spec Precedence, Brace Globs & Changelog
# ---------------------------------------------------------------------------


@_SKIP_POSIX
def test_load_project_rejects_symlinked_eidos_and_preserves_valid_ancestors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_project keeps raw eidos_dir unresolved for config checks and never jumps repo_root outside."""
    outside = tmp_path / "outside_proj"
    outside_eidos = write_minimal_eidos(outside / "eidos", system_id="SYS-OUT", title="Outside")
    write_text(outside_eidos / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n  strict: true\n")

    # 1. External symlink: repo_ext/eidos -> outside/eidos
    repo_ext = init_git_repo(tmp_path / "repo_ext")
    (repo_ext / "eidos").symlink_to(outside_eidos)

    for proj in (
        load_project(eidos_dir=repo_ext / "eidos"),
        load_project(eidos_dir=repo_ext),
        load_project(repo_root=repo_ext, eidos_dir=repo_ext / "eidos"),
        load_project(repo_root=repo_ext, eidos_dir=Path("eidos")),
        load_project(repo_root=repo_ext),
        load_project(start_dir=repo_ext),
    ):
        assert proj.repo_root == repo_ext.resolve()
        assert proj.repo_config.drift.warn_only is False
        assert proj.repo_config.drift.strict is False

    # 2. Internal symlink: repo_int/eidos -> repo_int/real_eidos
    repo_int = init_git_repo(tmp_path / "repo_int")
    real_eidos = _write_spec_dir(repo_int / "real_eidos")
    write_text(real_eidos / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n  strict: true\n")
    (repo_int / "eidos").symlink_to(real_eidos)

    for proj in (
        load_project(eidos_dir=repo_int / "eidos"),
        load_project(eidos_dir=repo_int),
        load_project(repo_root=repo_int, eidos_dir=repo_int / "eidos"),
        load_project(repo_root=repo_int),
        load_project(start_dir=repo_int),
    ):
        assert proj.repo_root == repo_int.resolve()
        assert proj.repo_config.drift.warn_only is False
        assert proj.repo_config.drift.strict is False

    # 3. Intermediate symlink ancestor + uncollapsed <symlink>/.. traversal
    repo_anc = init_git_repo(tmp_path / "repo_anc")
    write_minimal_eidos(repo_anc / "eidos")
    write_text(repo_anc / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    (repo_anc / "sub").symlink_to(outside)

    proj_anc = load_project(eidos_dir=repo_anc / "sub" / "eidos")
    assert proj_anc.repo_root == repo_anc.resolve()
    assert proj_anc.repo_config.drift.warn_only is False

    proj_dotdot = load_project(eidos_dir=repo_anc / "sub" / ".." / "eidos", repo_root=repo_anc)
    assert proj_dotdot.repo_root == repo_anc.resolve()
    assert proj_dotdot.repo_config.drift.strict is False

    # 4. Symlink loop: repo_loop/eidos -> repo_loop/eidos (fails closed cleanly without ELOOP crash)
    repo_loop = init_git_repo(tmp_path / "repo_loop")
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    for proj in (
        load_project(eidos_dir=repo_loop / "eidos"),
        load_project(repo_root=repo_loop),
    ):
        assert proj.repo_root == repo_loop.resolve()
        assert proj.repo_config.drift.warn_only is False

    # 5. Positive controls: symlinked mount parent, symlinked HOME, symlinked TMPDIR
    real_mount = tmp_path / "real_mount"
    mnt_link = tmp_path / "mnt_link"
    real_mount.mkdir()
    mnt_link.symlink_to(real_mount)
    valid_repo = real_mount / "valid_service"
    write_minimal_eidos(valid_repo / "eidos", system_id="SYS-VALID")
    write_text(valid_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")

    proj_mnt = load_project(repo_root=mnt_link / "valid_service", eidos_dir=Path("eidos"))
    assert proj_mnt.repo_config.drift.strict is True
    assert proj_mnt.system_id == "SYS-VALID"

    real_home = tmp_path / "real_home"
    sym_home = tmp_path / "sym_home"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    home_repo = real_home / "home_proj"
    write_minimal_eidos(home_repo / "eidos")
    write_text(home_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    monkeypatch.setenv("HOME", str(sym_home))
    assert load_project(eidos_dir=sym_home / "home_proj" / "eidos").repo_config.drift.strict is True

    real_tmp = tmp_path / "real_tmp"
    sym_tmp = tmp_path / "sym_tmp"
    real_tmp.mkdir()
    sym_tmp.symlink_to(real_tmp)
    tmp_repo = real_tmp / "tmp_proj"
    write_minimal_eidos(tmp_repo / "eidos")
    write_text(tmp_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    assert load_project(eidos_dir=sym_tmp / "tmp_proj" / "eidos").repo_config.drift.strict is True


@_SKIP_POSIX
def test_doctor_cli_rejects_symlinked_eidos_and_loop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """eidos doctor preserves symlinked eidos_dir for config checks and keeps repo_root inside the repo."""
    outside = tmp_path / "outside_doc"
    outside_eidos = write_minimal_eidos(outside / "eidos")
    write_text(outside_eidos / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")

    repo_ext = init_git_repo(tmp_path / "doc_repo_ext")
    (repo_ext / "eidos").symlink_to(outside_eidos)

    repo_int = init_git_repo(tmp_path / "doc_repo_int")
    _write_spec_dir(repo_int / "real_eidos")
    write_text(repo_int / "real_eidos" / CONFIG_FILENAME, "version: 1\n")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    repo_loop = init_git_repo(tmp_path / "doc_repo_loop")
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    for target_arg, expected_repo in (
        (repo_ext / "eidos", repo_ext),
        (repo_ext, repo_ext),
        (repo_int / "eidos", repo_int),
        (repo_loop / "eidos", repo_loop),
    ):
        res = cli_runner.invoke(app, ["doctor", "--path", str(target_arg), "--json"])
        assert res.exit_code == 1, f"Expected exit 1 for {target_arg}: {res.output}"
        payload = json.loads(res.stdout)
        assert payload["healthy"] is False
        assert payload["checks"]["repo_config"]["ok"] is False
        assert payload["checks"]["repo_config"]["status"] == "invalid"
        assert any("symbolic link" in e.lower() for e in payload["checks"]["repo_config"]["errors"])
        assert Path(payload["checks"]["git_repository"]["repo_root"]).resolve() == expected_repo.resolve()

    assert not (outside_eidos / ".cache" / "index.db").exists()

    # Positive control: valid non-symlink repo under symlinked cwd passes config check
    real_cwd = init_git_repo(tmp_path / "doc_real_cwd")
    sym_cwd = tmp_path / "doc_sym_cwd"
    write_minimal_eidos(real_cwd / "eidos")
    write_text(real_cwd / "eidos" / CONFIG_FILENAME, "version: 1\n")
    sym_cwd.symlink_to(real_cwd)
    monkeypatch.chdir(sym_cwd)
    res_ok = cli_runner.invoke(app, ["doctor", "--path", "eidos", "--json"])
    payload_ok = json.loads(res_ok.stdout)
    assert payload_ok["checks"]["repo_config"]["ok"] is True
    assert payload_ok["checks"]["repo_config"]["status"] == "valid"


@_SKIP_POSIX
def test_drift_cli_refuses_warn_only_from_symlinked_eidos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """eidos drift keeps eidos_dir unresolved for config loading, never honoring warn_only via symlink."""
    outside = tmp_path / "outside_drift"
    outside_eidos = write_minimal_eidos(outside / "eidos")
    write_text(outside_eidos / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")

    repo_ext = init_git_repo(tmp_path / "drift_repo_ext")
    write_text(repo_ext / "src" / "app.py", "def hello() -> int:\n    return 1\n")
    commit_all(repo_ext, "init")
    (repo_ext / "eidos").symlink_to(outside_eidos)
    write_text(
        repo_ext / "src" / "app.py",
        "def hello() -> int:\n    return 1\n\ndef added_api() -> int:\n    return 2\n",
    )

    repo_int = init_git_repo(tmp_path / "drift_repo_int")
    _write_spec_dir(repo_int / "real_eidos")
    write_text(repo_int / "real_eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")
    write_text(repo_int / "src" / "app.py", "def hello() -> int:\n    return 1\n")
    commit_all(repo_int, "init")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")
    write_text(
        repo_int / "src" / "app.py",
        "def hello() -> int:\n    return 1\n\ndef added_api() -> int:\n    return 2\n",
    )

    captured: list[dict[str, Any]] = []
    orig_detect_drift = drift_cmd_mod.detect_drift

    def _spy_detect_drift(**kwargs: Any) -> Any:
        captured.append(kwargs)
        return orig_detect_drift(**kwargs)

    monkeypatch.setattr(drift_cmd_mod, "detect_drift", _spy_detect_drift)

    res_ext = cli_runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_ext / "eidos"), "--json"])
    assert res_ext.exit_code == 1, res_ext.output
    assert json.loads(res_ext.stdout)["is_clean"] is False
    assert captured[-1]["repo_root"] == repo_ext.resolve()
    assert captured[-1]["eidos_dir"] == repo_ext / "eidos"
    assert captured[-1]["eidos_dir"].is_symlink()

    res_int = cli_runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_int / "eidos"), "--json"])
    assert res_int.exit_code == 1, res_int.output
    assert json.loads(res_int.stdout)["is_clean"] is False
    assert captured[-1]["repo_root"] == repo_int.resolve()
    assert captured[-1]["eidos_dir"] == repo_int / "eidos"
    assert captured[-1]["eidos_dir"].is_symlink()

    # Positive control: real non-symlink eidos/eidos.yaml with warn_only: true still exits 0
    repo_ok = init_git_repo(tmp_path / "drift_repo_ok")
    write_minimal_eidos(repo_ok / "eidos")
    write_text(repo_ok / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")
    write_text(repo_ok / "src" / "app.py", "def a() -> int:\n    return 1\n")
    commit_all(repo_ok, "init")
    write_text(repo_ok / "src" / "app.py", "def a() -> int:\n    return 1\n\ndef b() -> int:\n    return 2\n")
    res_ok = cli_runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_ok / "eidos"), "--json"])
    assert res_ok.exit_code == 0, res_ok.output


@_SKIP_POSIX
def test_validate_and_spec_discover_reject_symlinked_eidos(tmp_path: Path, cli_runner: Any) -> None:
    """eidos validate and eidos spec discover fail closed on external, internal, and looping eidos/ symlinks."""
    outside = tmp_path / "outside_spec"
    outside_eidos = write_minimal_eidos(outside / "eidos")
    write_text(outside_eidos / CONFIG_FILENAME, "version: 1\ndrift:\n  fail_on_warnings: true\n")

    repo_ext = init_git_repo(tmp_path / "spec_repo_ext")
    (repo_ext / "eidos").symlink_to(outside_eidos)

    repo_int = init_git_repo(tmp_path / "spec_repo_int")
    _write_spec_dir(repo_int / "real_eidos")
    write_text(repo_int / "real_eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  fail_on_warnings: true\n")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    repo_anc = init_git_repo(tmp_path / "spec_repo_anc")
    (repo_anc / "sub").symlink_to(outside)

    repo_loop = init_git_repo(tmp_path / "spec_repo_loop")
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    # 1. _load_validate_repo_config must NOT honor fail_on_warnings from symlinked eidos/
    cfg_ext, root_ext = _load_validate_repo_config(repo_ext / "eidos")
    assert root_ext == repo_ext.resolve()
    assert cfg_ext.drift.fail_on_warnings is False

    cfg_int, root_int = _load_validate_repo_config(repo_int / "eidos")
    assert root_int == repo_int.resolve()
    assert cfg_int.drift.fail_on_warnings is False

    # 2. eidos validate CLI fails closed on external, internal, ancestor, and looping symlinks
    for val_target in (
        repo_ext / "eidos",
        repo_int / "eidos",
        repo_anc / "sub" / "eidos",
        repo_loop / "eidos",
    ):
        res_v = cli_runner.invoke(app, ["validate", str(val_target), "--json"])
        assert res_v.exit_code == 1, f"Expected exit 1 for validate {val_target}: {res_v.output}"
        assert json.loads(res_v.stdout)["is_clean"] is False

    # 3. Positive control: real subdir repo/eidos/architecture still loads repo/eidos/eidos.yaml
    repo_valid = init_git_repo(tmp_path / "spec_repo_valid")
    write_minimal_eidos(repo_valid / "eidos")
    write_text(repo_valid / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  fail_on_warnings: true\n")
    cfg_sub, root_sub = _load_validate_repo_config(repo_valid / "eidos" / "architecture")
    assert root_sub == repo_valid.resolve()
    assert cfg_sub.drift.fail_on_warnings is True

    # 4. eidos spec discover CLI fails closed on external, internal, ancestor, and looping symlinks
    for disc_target in (
        repo_ext / "eidos",
        repo_ext,
        repo_int / "eidos",
        repo_anc / "sub" / "eidos",
        repo_anc / "sub",
        repo_loop / "eidos",
    ):
        res_d = cli_runner.invoke(app, ["spec", "discover", "-p", str(disc_target), "--json"])
        assert res_d.exit_code == 1, f"Expected exit 1 for spec discover {disc_target}: {res_d.output}"
        assert "symbolic link" in json.loads(res_d.stdout).get("error", "").lower()

    # 5. Positive control: valid repo succeeds in spec discover
    write_text(repo_valid / "src" / "main.py", "x = 1\n")
    res_d_ok = cli_runner.invoke(app, ["spec", "discover", "-p", str(repo_valid / "eidos"), "--json"])
    assert res_d_ok.exit_code == 0, res_d_ok.output
    assert Path(json.loads(res_d_ok.stdout)["repo_root"]).resolve() == repo_valid.resolve()


@_SKIP_POSIX
@pytest.mark.parametrize("dir_name", ["tmp", "var", "etc"])
def test_check_not_symlink_and_atomic_write_reject_relative_tmp_var_etc(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dir_name: str,
) -> None:
    """Relative ./tmp, ./var, ./etc symlinks cannot bypass check_not_symlink or atomic_write_bytes."""
    ws = tmp_path / f"ws_rel_{dir_name}"
    outside = tmp_path / f"outside_rel_{dir_name}"
    ws.mkdir()
    outside.mkdir()
    (ws / dir_name).symlink_to(outside)

    monkeypatch.chdir(ws)

    with pytest.raises(ValueError, match="symlink"):
        check_not_symlink(Path(dir_name) / "sub" / "file.txt")
    with pytest.raises(FileExistsError, match="symlink"):
        check_not_symlink(Path(dir_name) / "file.txt", error_cls=FileExistsError)

    with pytest.raises(ValueError, match="symlink"):
        atomic_write_bytes(Path(dir_name) / "escaped.txt", b"should not write")
    with pytest.raises(ValueError, match="symlink"):
        atomic_write_bytes(Path(dir_name) / "sub" / "escaped.txt", b"should not write")

    assert list(outside.iterdir()) == []

    ws_real = tmp_path / f"ws_real_{dir_name}"
    (ws_real / dir_name).mkdir(parents=True)
    monkeypatch.chdir(ws_real)
    rel_ok = Path(dir_name) / "sub" / "ok.txt"
    check_not_symlink(rel_ok)
    atomic_write_bytes(rel_ok, b"safe-relative")
    assert rel_ok.read_bytes() == b"safe-relative"

    abs_ok = tmp_path / f"abs_ok_{dir_name}.txt"
    check_not_symlink(abs_ok)
    atomic_write_bytes(abs_ok, b"safe-absolute")
    assert abs_ok.read_bytes() == b"safe-absolute"


def test_resolve_cli_eidos_dir_handles_dot_spec_and_precedence(tmp_path: Path, cli_runner: Any) -> None:
    """resolve_cli_eidos_dir returns <target>/.spec with eidos/ > .spec/ > specs/ > .git precedence."""
    # 1. Git repo with initialized .spec/
    dot_git = init_git_repo(tmp_path / "dot_spec_git")
    _write_spec_dir(dot_git / ".spec", system_id="SYS-DOTSPEC", title="Dot Spec System")
    assert resolve_cli_eidos_dir(dot_git) == dot_git / ".spec"
    assert resolve_cli_repo_root(dot_git / ".spec") == dot_git.resolve()

    res_val = cli_runner.invoke(app, ["validate", str(dot_git), "--json"])
    assert res_val.exit_code == 0, res_val.output
    val_payload = json.loads(res_val.stdout)
    assert val_payload["is_clean"] is True
    assert val_payload["total_docs"] == 2

    res_cfg = cli_runner.invoke(app, ["-p", str(dot_git), "config", "init", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert (dot_git / ".spec" / CONFIG_FILENAME).is_file()
    assert not (dot_git / CONFIG_FILENAME).exists()

    res_doc = cli_runner.invoke(app, ["doctor", "-p", str(dot_git), "--json"])
    doc_payload = json.loads(res_doc.stdout)
    assert doc_payload["checks"]["living_specs"]["exists"] is True
    assert doc_payload["checks"]["living_specs"]["valid"] is True
    assert doc_payload["checks"]["repo_config"]["status"] == "valid"

    # 2. Non-git directory with Eidos .spec/ markers or eidos.yaml -> returns .spec/; empty/unrelated does not hijack
    dot_nongit = tmp_path / "dot_spec_nongit"
    _write_spec_dir(dot_nongit / ".spec")
    assert resolve_cli_eidos_dir(dot_nongit) == dot_nongit / ".spec"

    dot_nongit_cfg = tmp_path / "dot_spec_nongit_cfg"
    write_text(dot_nongit_cfg / ".spec" / CONFIG_FILENAME, "version: 1\n")
    assert resolve_cli_eidos_dir(dot_nongit_cfg) == dot_nongit_cfg / ".spec"

    dot_empty = tmp_path / "dot_spec_empty"
    (dot_empty / ".spec").mkdir(parents=True)
    assert resolve_cli_eidos_dir(dot_empty) != dot_empty / ".spec"

    unrelated_dot_and_specs = init_git_repo(tmp_path / "unrelated_dot_and_specs")
    write_text(unrelated_dot_and_specs / ".spec" / "kiro.json", '{"tool": "kiro"}\n')
    _write_spec_dir(unrelated_dot_and_specs / "specs")
    assert resolve_cli_eidos_dir(unrelated_dot_and_specs) == unrelated_dot_and_specs / "specs"
    res_disc_specs = cli_runner.invoke(app, ["spec", "discover", "-p", str(unrelated_dot_and_specs), "--json"])
    assert res_disc_specs.exit_code == 0, res_disc_specs.output

    uninit_dot = init_git_repo(tmp_path / "uninit_dot_spec_repo")
    write_text(uninit_dot / ".spec" / "tool.md", "# unrelated tool\n")
    assert resolve_cli_eidos_dir(uninit_dot) == uninit_dot / "eidos"
    res_uninit_cfg = cli_runner.invoke(app, ["-p", str(uninit_dot), "config", "init", "--json"])
    assert res_uninit_cfg.exit_code == 1
    assert "run 'eidos init' first" in res_uninit_cfg.output.lower()
    assert not (uninit_dot / ".spec" / CONFIG_FILENAME).exists()

    # 3. Precedence: .spec/ beats specs/
    both_dot_and_specs = init_git_repo(tmp_path / "both_dot_and_specs")
    _write_spec_dir(both_dot_and_specs / ".spec")
    _write_spec_dir(both_dot_and_specs / "specs")
    assert resolve_cli_eidos_dir(both_dot_and_specs) == both_dot_and_specs / ".spec"

    # 4. Precedence: eidos/ still beats .spec/
    both_eidos_and_dot = init_git_repo(tmp_path / "both_eidos_and_dot")
    write_minimal_eidos(both_eidos_and_dot / "eidos")
    _write_spec_dir(both_eidos_and_dot / ".spec")
    assert resolve_cli_eidos_dir(both_eidos_and_dot) == both_eidos_and_dot / "eidos"

    # 5. Regular file named .spec is NOT treated as a directory
    file_dot_spec = init_git_repo(tmp_path / "file_dot_spec")
    write_text(file_dot_spec / ".spec", "not a dir\n")
    assert resolve_cli_eidos_dir(file_dot_spec) == file_dot_spec / "eidos"


def test_match_path_pattern_brace_glob_prefixes_and_specificity() -> None:
    """Brace globs match directory prefixes and score by the matching branch without sibling inflation."""
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing}") == 508
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing}/") == 508
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing,payments}/**") == 508
    assert match_path_pattern("src/auth/login.py", "src/auth/**") == 508

    specific_score = match_path_pattern("src/auth/login/handler.py", "src/auth/login/**")
    broad_brace_score = match_path_pattern("src/auth/login/handler.py", "src/{auth,billing,payments}/**")
    assert specific_score == 514
    assert broad_brace_score == 508
    assert specific_score > broad_brace_score

    assert match_path_pattern("src/auth_extra/login.py", "src/{auth,billing}") == 0
    assert match_path_pattern("src/other/login.py", "src/{auth,billing}/") == 0

    assert match_path_pattern("src/payments/a.py", "src/{auth,{billing,payments}}") == 512
    assert match_path_pattern("src/a/c/x.py", "src/{a,b}/{c,d}") == 507
    assert match_path_pattern("src/other.py", "src/{auth,}") == 503
    assert match_path_pattern("src/auth/login.py", "src/{auth,}") == 508
    assert match_path_pattern("src/auth/sub/x.py", "src/{auth,auth/sub}") == 512
    assert match_path_pattern("src/auth/sub/login.py", "src/{auth,billing}/**/*.py") == match_path_pattern(
        "src/auth/sub/login.py", "src/auth/**/*.py"
    )

    assert match_path_pattern("src/{single}/a.py", "src/{single}") == 512
    assert match_path_pattern("src/{unclosed/a.py", "src/{unclosed") == 513
    assert match_path_pattern("src/a.py", "{,}") == 0

    assert match_path_pattern("src/app/[id]/auth/page.tsx", "src/app/[id]/{auth,billing}") == 517
    assert match_path_pattern("src/app/[id]/route.ts", "src/app/[id]/{page,route}.{ts,tsx}") == 2021
    assert match_path_pattern("src/v1/api.ts", "src/v[12]/{api,rpc}.ts") > 500

    huge_pat = "{a,b}/{c,d}/{e,f}/{g,h}/{i,j}/{k,l}/{m,n}/{o,p}/{q,r}"
    assert match_path_pattern("b/d/f/h/j/l/n/p/r/file.py", huge_pat) > 0
    assert match_path_pattern("b/d/f/h/j/l/n/p/z/file.py", huge_pat) == 0


@_SKIP_POSIX
def test_delta_changelog_cli_handles_value_and_os_errors_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """eidos delta changelog converts ValueError and OSError from update_changelog_files into clean CLI errors."""
    repo = init_git_repo(tmp_path / "cl_cli_repo")
    write_minimal_eidos(repo / "eidos")
    commit_all(repo, "feat: add initial changelog baseline")

    outside = tmp_path / "outside_cl_cli"
    outside.mkdir()
    outside_secret = outside / "secret.md"

    # 1. Symlinked output file -> ValueError caught cleanly via fail_cli
    sym_out = repo / "sym_changelog.md"
    sym_out.symlink_to(outside_secret)
    res_sym = cli_runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(sym_out)],
    )
    assert res_sym.exit_code == 1
    _assert_no_unhandled_traceback(res_sym)
    assert "error:" in res_sym.output.lower()
    assert "symbolic link" in res_sym.output.lower()
    assert not outside_secret.exists()

    # 2. Relative ./tmp symlink ancestor -> ValueError caught cleanly via fail_cli
    (repo / "tmp").symlink_to(outside)
    monkeypatch.chdir(repo)
    res_rel_sym = cli_runner.invoke(
        app,
        ["delta", "changelog", "-p", "eidos", "--no-docs", "-o", "tmp/CHANGELOG.md"],
    )
    assert res_rel_sym.exit_code == 1
    _assert_no_unhandled_traceback(res_rel_sym)
    assert "symbolic link" in res_rel_sym.output.lower()
    assert not (outside / "CHANGELOG.md").exists()

    # 3. OSError (output path is an existing directory -> IsADirectoryError)
    existing_dir = repo / "already_a_dir"
    existing_dir.mkdir()
    res_dir = cli_runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(existing_dir)],
    )
    assert res_dir.exit_code == 1
    _assert_no_unhandled_traceback(res_dir)
    assert "error:" in res_dir.output.lower()

    # 4. Explicit PermissionError (OSError) from update_changelog_files
    def _raise_perm(self: ChangelogGenerator, **_kw: Any) -> dict[str, Any]:
        raise PermissionError("Read-only filesystem")

    with monkeypatch.context() as mp:
        mp.setattr(ChangelogGenerator, "update_changelog_files", _raise_perm)
        res_perm = cli_runner.invoke(
            app,
            ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(repo / "OUT.md")],
        )
    assert res_perm.exit_code == 1
    _assert_no_unhandled_traceback(res_perm)
    assert "read-only filesystem" in res_perm.output.lower()

    # 5. Positive control: valid output path succeeds
    valid_out = repo / "release" / "CHANGELOG.md"
    res_ok = cli_runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(valid_out)],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert valid_out.is_file()
    assert "Add initial changelog baseline" in valid_out.read_text(encoding="utf-8")


@_SKIP_POSIX
def test_doctor_symlink_eidos_skips_deltas_and_memories_without_external_writes(
    tmp_path: Path,
    cli_runner: Any,
) -> None:
    """doctor never reads external deltas/memories or writes outside/eidos/.cache/index.db via symlink."""
    outside = tmp_path / "outside_f1_doc"
    outside_eidos = write_minimal_eidos(outside / "eidos")
    write_text(
        outside_eidos / "deltas" / "dlt-2026-001.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: External Active Delta\n"
        "status: active\n"
        "mutations: []\n"
        "---\n"
        "# External Delta\n",
    )
    write_text(
        outside_eidos / "memory" / "mem-ext-001.md",
        "---\n"
        "type: agent/memory\n"
        "id: MEM-EXT-001\n"
        "title: External Memory\n"
        "status: active\n"
        "category: gotcha\n"
        "verified_at: '2026-12-09'\n"
        "targets:\n"
        "  entities: [SYS-APP]\n"
        "---\n"
        "## Guidance\nDo not leak external memory.\n",
    )

    repo_ext = init_git_repo(tmp_path / "f1_repo_ext")
    (repo_ext / "eidos").symlink_to(outside_eidos)

    for with_cfg in (False, True):
        if with_cfg:
            write_text(outside_eidos / CONFIG_FILENAME, "version: 1\n")
        for target_arg in (repo_ext / "eidos", repo_ext):
            res = cli_runner.invoke(app, ["doctor", "--path", str(target_arg), "--json"])
            assert res.exit_code == 1, res.output
            payload = json.loads(res.stdout)
            assert payload["healthy"] is False
            assert payload["checks"]["open_deltas"]["active_count"] == 0
            assert payload["checks"]["open_deltas"]["status"] == "clean"
            assert payload["checks"]["team_memories"]["total_active"] == 0
            assert payload["checks"]["team_memories"]["status"] == "empty"
            assert not (outside_eidos / ".cache" / "index.db").exists()


@_SKIP_POSIX
def test_symlink_bypasses_zero_config_and_ambient_mount_parent_controls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Subdir/config-only load_project, _load_validate_repo_config, zero-config validate/discover/drift, and mount parents."""
    # 1. load_project & _load_validate_repo_config on subdir (repo/src) and config-only symlinked eidos/
    outside_cfg = tmp_path / "f2_outside_cfg"
    write_minimal_eidos(outside_cfg / "eidos", system_id="SYS-F2OUT")
    write_text(
        outside_cfg / "eidos" / CONFIG_FILENAME,
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n  fail_on_warnings: true\n",
    )

    repo_ext = init_git_repo(tmp_path / "f2_repo_ext")
    write_text(repo_ext / "src" / "app.py", "x = 1\n")
    (repo_ext / "eidos").symlink_to(outside_cfg / "eidos")

    repo_int = init_git_repo(tmp_path / "f2_repo_int")
    _write_spec_dir(repo_int / "real_eidos", system_id="SYS-F2INT")
    write_text(
        repo_int / "real_eidos" / CONFIG_FILENAME,
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n  fail_on_warnings: true\n",
    )
    write_text(repo_int / "src" / "app.py", "x = 1\n")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    repo_int_cfgonly = init_git_repo(tmp_path / "f2_repo_int_cfgonly")
    write_text(
        repo_int_cfgonly / "real_eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n  strict: true\n"
    )
    (repo_int_cfgonly / "eidos").symlink_to(repo_int_cfgonly / "real_eidos")

    proj_ext_src = load_project(eidos_dir=repo_ext / "src")
    assert proj_ext_src.repo_root == repo_ext.resolve()
    assert proj_ext_src.eidos_dir == repo_ext.resolve() / "eidos"
    assert proj_ext_src.cache_dir == repo_ext.resolve() / "eidos" / ".cache"
    assert proj_ext_src.repo_config.drift.warn_only is False
    assert proj_ext_src.repo_config.drift.strict is False
    assert proj_ext_src.system_id is None

    proj_int_src = load_project(eidos_dir=repo_int / "src")
    assert proj_int_src.repo_root == repo_int.resolve()
    assert proj_int_src.eidos_dir == repo_int.resolve() / "eidos"
    assert proj_int_src.cache_dir == repo_int.resolve() / "eidos" / ".cache"
    assert proj_int_src.repo_config.drift.warn_only is False
    assert proj_int_src.repo_config.drift.strict is False

    proj_cfgonly = load_project(eidos_dir=repo_int_cfgonly)
    assert proj_cfgonly.repo_root == repo_int_cfgonly.resolve()
    assert proj_cfgonly.eidos_dir == repo_int_cfgonly.resolve() / "eidos"
    assert proj_cfgonly.repo_config.drift.warn_only is False
    assert proj_cfgonly.repo_config.drift.strict is False

    cfg_int_src, root_int_src = _load_validate_repo_config(repo_int / "src")
    assert root_int_src == repo_int.resolve()
    assert cfg_int_src.drift.fail_on_warnings is False

    cfg_ext_src, root_ext_src = _load_validate_repo_config(repo_ext / "src")
    assert root_ext_src == repo_ext.resolve()
    assert cfg_ext_src.drift.fail_on_warnings is False

    # 2. Zero-config (NO eidos.yaml) symlink fail-closed in validate, spec discover, and drift
    outside_nocfg = tmp_path / "f2_outside_nocfg"
    write_minimal_eidos(outside_nocfg / "eidos")

    repo_ext_nocfg = init_git_repo(tmp_path / "f2_repo_ext_nocfg")
    write_text(repo_ext_nocfg / "src" / "main.py", "x = 1\n")
    commit_all(repo_ext_nocfg, "init")
    (repo_ext_nocfg / "eidos").symlink_to(outside_nocfg / "eidos")

    repo_int_nocfg = init_git_repo(tmp_path / "f2_repo_int_nocfg")
    _write_spec_dir(repo_int_nocfg / "real_eidos")
    write_text(repo_int_nocfg / "src" / "main.py", "x = 1\n")
    commit_all(repo_int_nocfg, "init")
    (repo_int_nocfg / "eidos").symlink_to(repo_int_nocfg / "real_eidos")

    repo_anc_nocfg = init_git_repo(tmp_path / "f2_repo_anc_nocfg")
    (repo_anc_nocfg / "sub").symlink_to(outside_nocfg)

    for val_target in (
        repo_ext_nocfg / "eidos",
        repo_ext_nocfg,
        repo_int_nocfg / "eidos",
        repo_anc_nocfg / "sub" / "eidos",
    ):
        res_v = cli_runner.invoke(app, ["validate", str(val_target), "--json"])
        assert res_v.exit_code == 1, f"Zero-config validate should fail for {val_target}: {res_v.output}"
        assert json.loads(res_v.stdout)["is_clean"] is False
    assert not (outside_nocfg / "eidos" / ".cache" / "index.db").exists()

    for disc_target in (
        repo_ext_nocfg / "eidos",
        repo_ext_nocfg,
        repo_int_nocfg / "eidos",
        repo_anc_nocfg / "sub" / "eidos",
        repo_anc_nocfg / "sub",
    ):
        res_d = cli_runner.invoke(app, ["spec", "discover", "-p", str(disc_target), "--json"])
        assert res_d.exit_code == 1, f"Zero-config spec discover should fail for {disc_target}: {res_d.output}"
        assert "symbolic link" in json.loads(res_d.stdout).get("error", "").lower()

    for drift_target in (repo_ext_nocfg / "eidos", repo_int_nocfg / "eidos", repo_anc_nocfg / "sub" / "eidos"):
        res_dr = cli_runner.invoke(app, ["drift", "--uncommitted", "-p", str(drift_target), "--json"])
        assert res_dr.exit_code == 1, f"Zero-config drift should fail for {drift_target}: {res_dr.output}"
        assert json.loads(res_dr.stdout)["is_clean"] is False

    # Positive controls under symlinked $TMPDIR, $HOME, and cwd (zero-config)
    real_env_root = tmp_path / "f2_real_env_root"
    sym_env_root = tmp_path / "f2_sym_env_root"
    real_env_root.mkdir()
    sym_env_root.symlink_to(real_env_root)
    env_repo = init_git_repo(real_env_root / "env_proj")
    write_minimal_eidos(env_repo / "eidos")
    write_text(env_repo / "src" / "main.py", "x = 1\n")
    commit_all(env_repo, "init")

    with monkeypatch.context() as mp:
        mp.setenv("HOME", str(sym_env_root))
        assert cli_runner.invoke(app, ["validate", str(sym_env_root / "env_proj" / "eidos"), "--json"]).exit_code == 0
        assert (
            cli_runner.invoke(app, ["spec", "discover", "-p", str(sym_env_root / "env_proj"), "--json"]).exit_code == 0
        )
        assert (
            cli_runner.invoke(
                app, ["drift", "--uncommitted", "-p", str(sym_env_root / "env_proj" / "eidos"), "--json"]
            ).exit_code
            == 0
        )

    with monkeypatch.context() as mp:
        mp.setenv("TMPDIR", str(sym_env_root))
        mp.setattr(tempfile, "tempdir", None)
        assert cli_runner.invoke(app, ["validate", str(sym_env_root / "env_proj" / "eidos"), "--json"]).exit_code == 0

    with monkeypatch.context() as mp:
        mp.chdir(sym_env_root / "env_proj")
        assert cli_runner.invoke(app, ["validate", "eidos", "--json"]).exit_code == 0
        assert cli_runner.invoke(app, ["spec", "discover", "--json"]).exit_code == 0
        assert cli_runner.invoke(app, ["drift", "--uncommitted", "--json"]).exit_code == 0

    # 3. Positive controls: valid non-symlink repos under symlinked mount parent PASS cleanly
    real_amb = tmp_path / "real_amb"
    sym_amb = tmp_path / "sym_amb"
    real_amb.mkdir()
    sym_amb.symlink_to(real_amb)

    plain_repo = real_amb / "plain_repo"
    write_minimal_eidos(plain_repo / "eidos", system_id="SYS-PLAIN")
    write_text(plain_repo / "src" / "main.py", "x = 1\n")

    res_plain_val = cli_runner.invoke(app, ["validate", str(sym_amb / "plain_repo" / "eidos"), "--json"])
    assert res_plain_val.exit_code == 0, res_plain_val.output
    assert json.loads(res_plain_val.stdout)["is_clean"] is True

    res_plain_disc1 = cli_runner.invoke(app, ["spec", "discover", "-p", str(sym_amb / "plain_repo"), "--json"])
    assert res_plain_disc1.exit_code == 0, res_plain_disc1.output
    res_plain_disc2 = cli_runner.invoke(
        app, ["spec", "discover", "-p", str(sym_amb / "plain_repo" / "eidos"), "--json"]
    )
    assert res_plain_disc2.exit_code == 0, res_plain_disc2.output

    write_text(plain_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    proj_amb1 = load_project(eidos_dir=sym_amb / "plain_repo" / "eidos")
    assert proj_amb1.repo_config.drift.strict is True
    assert proj_amb1.system_id == "SYS-PLAIN"
    assert load_project(eidos_dir=sym_amb / "plain_repo").repo_config.drift.strict is True
    proj_amb_src = load_project(eidos_dir=sym_amb / "plain_repo" / "src")
    assert proj_amb_src.repo_config.drift.strict is True
    assert proj_amb_src.eidos_dir == (plain_repo / "eidos").resolve()

    git_under_amb = init_git_repo(real_amb / "git_under_amb")
    write_minimal_eidos(git_under_amb / "eidos")
    commit_all(git_under_amb, "init")
    res_amb_drift = cli_runner.invoke(
        app, ["drift", "--uncommitted", "-p", str(sym_amb / "git_under_amb" / "eidos"), "--json"]
    )
    assert res_amb_drift.exit_code == 0, res_amb_drift.output
    assert json.loads(res_amb_drift.stdout)["is_clean"] is True

    # Symlinked eidos/ inside a plain repo under symlinked mount parent STILL fails closed
    plain_bad = real_amb / "plain_bad"
    plain_bad.mkdir()
    (plain_bad / "eidos").symlink_to(outside_nocfg / "eidos")
    res_bad_val = cli_runner.invoke(app, ["validate", str(sym_amb / "plain_bad" / "eidos"), "--json"])
    assert res_bad_val.exit_code == 1
    assert json.loads(res_bad_val.stdout)["is_clean"] is False
    res_bad_disc = cli_runner.invoke(app, ["spec", "discover", "-p", str(sym_amb / "plain_bad"), "--json"])
    assert res_bad_disc.exit_code == 1


# ---------------------------------------------------------------------------
# CLI Error Boundaries, Read-Only Mounts, Unreadable Dirs, Loops & Overflow
# ---------------------------------------------------------------------------


def test_cli_error_boundary_handles_sqlite_overflow_and_passthrough(capsys: pytest.CaptureFixture[str]) -> None:
    """cli_error_boundary converts sqlite3.Error, OSError, OverflowError to JSON errors while honoring passthrough."""
    for exc in (
        sqlite3.OperationalError("attempt to write a readonly database"),
        PermissionError("permission denied"),
        OverflowError("Python int too large to convert to SQLite INTEGER"),
    ):
        with (
            pytest.raises(typer.Exit) as exit_info,
            cli_error_boundary(json_output=True, extra_json={"is_clean": False}),
        ):
            raise exc
        assert exit_info.value.exit_code == 1
        data = json.loads(capsys.readouterr().out)
        assert data["is_clean"] is False
        assert str(exc) in data["error"]

    with (
        pytest.raises(GitResolutionError, match="bad ref"),
        cli_error_boundary(json_output=True, passthrough=(GitResolutionError,)),
    ):
        raise GitResolutionError("bad ref")


def test_cli_commands_catch_sqlite_error_without_tracebacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """drift --json, spec list --json, validate --json, delta archive/changelog, and portal never leak sqlite3 tracebacks."""
    repo = tmp_path / "repo"
    eidos_dir = _scaffold_governed_repo(repo)
    monkeypatch.chdir(repo)

    ro_err = sqlite3.OperationalError("attempt to write a readonly database")

    # 1. spec list --json
    monkeypatch.setattr("eidos.cli.spec_commands.list_specs", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_list = cli_runner.invoke(app, ["spec", "list", "--json"])
    assert res_list.exit_code == 1
    assert "readonly database" in _parse_json_stdout(res_list)["error"]

    # 2. drift --uncommitted --json (single-project)
    with monkeypatch.context() as mp:
        mp.setattr("eidos.cli.drift_commands._evaluate_project_drift", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
        res_drift = cli_runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift.exit_code == 1
        drift_payload = _parse_json_stdout(res_drift)
        assert drift_payload["is_clean"] is False
        assert "readonly database" in drift_payload["error"]

    # 2b. drift --uncommitted --json (route_git_diff_workspaces failure boundary)
    with monkeypatch.context() as mp:
        mp.setattr("eidos.cli.drift_commands.route_git_diff_workspaces", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
        res_route = cli_runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_route.exit_code == 1
        route_payload = _parse_json_stdout(res_route)
        assert route_payload["is_clean"] is False
        assert "readonly database" in route_payload["error"]

    # 2c. drift --base invalid --warn-only --json preserves GitResolutionError passthrough
    res_git_warn = cli_runner.invoke(app, ["drift", "--base", "no-such-ref-xyz", "--warn-only", "--json"])
    assert res_git_warn.exit_code == 0
    git_warn_payload = _parse_json_stdout(res_git_warn)
    assert git_warn_payload["is_clean"] is False
    assert "error" in git_warn_payload

    # 3. validate --json
    monkeypatch.setattr(
        "eidos.cli.spec_commands.SpecValidator.validate_directory",
        lambda *a, **kw: (_ for _ in ()).throw(ro_err),
    )
    res_val = cli_runner.invoke(app, ["validate", "--json"])
    assert res_val.exit_code == 1
    val_payload = _parse_json_stdout(res_val)
    assert val_payload["is_clean"] is False
    assert "readonly database" in val_payload["error"]

    # 4. portal build and portal serve
    monkeypatch.setattr("eidos.cli.portal_commands.build_static_portal", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_build = cli_runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "out_site")])
    assert res_build.exit_code == 1
    _assert_no_unhandled_traceback(res_build)
    assert "readonly database" in res_build.output

    monkeypatch.setattr("eidos.cli.portal_commands.run_portal_server", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_serve = cli_runner.invoke(app, ["portal", "serve", "--path", str(eidos_dir)])
    assert res_serve.exit_code == 1
    _assert_no_unhandled_traceback(res_serve)
    assert "readonly database" in res_serve.output

    # 5. delta archive --json & delta changelog
    monkeypatch.setattr("eidos.cli.delta_commands.archive_deltas", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_arch = cli_runner.invoke(app, ["delta", "archive", "--dry-run", "--json"])
    assert res_arch.exit_code == 1
    assert "readonly database" in _parse_json_stdout(res_arch)["error"]

    monkeypatch.setattr(
        "eidos.cli.delta_commands.ChangelogGenerator.update_changelog_files",
        lambda *a, **kw: (_ for _ in ()).throw(ro_err),
    )
    res_cl = cli_runner.invoke(app, ["delta", "changelog"])
    assert res_cl.exit_code == 1
    _assert_no_unhandled_traceback(res_cl)
    assert "readonly database" in res_cl.output


@_SKIP_POSIX_CHMOD
def test_cli_readonly_eidos_and_index_db_live_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Live chmod 444 index.db + chmod 555 .cache/eidos succeeds on pre-synced DB and fails closed with JSON when unsynced."""
    repo = tmp_path / "ro_repo"
    eidos_dir = _scaffold_governed_repo(repo)
    monkeypatch.chdir(repo)

    sync_res = cli_runner.invoke(app, ["index", "sync", "--no-semantic", "--json"])
    assert sync_res.exit_code == 0, sync_res.output

    cache_dir = eidos_dir / ".cache"
    db_file = cache_dir / "index.db"
    assert db_file.is_file()
    sidecars = [p for p in cache_dir.iterdir() if p.is_file()]

    for f in sidecars:
        os.chmod(f, 0o444)
    os.chmod(cache_dir, 0o555)
    os.chmod(eidos_dir, 0o555)
    try:
        res_spec = cli_runner.invoke(app, ["spec", "list", "--json"])
        assert res_spec.exit_code == 0, res_spec.output
        assert _parse_json_stdout(res_spec)["count"] >= 1

        res_drift = cli_runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift.exit_code == 0, res_drift.output
        assert _parse_json_stdout(res_drift)["is_clean"] is True

        out_site = tmp_path / "ro_portal_out"
        res_portal = cli_runner.invoke(app, ["portal", "build", "-o", str(out_site)])
        _assert_no_unhandled_traceback(res_portal)
        assert res_portal.exit_code == 0, res_portal.output
        assert (out_site / "index.html").is_file()
    finally:
        os.chmod(eidos_dir, 0o755)
        os.chmod(cache_dir, 0o755)
        for f in sidecars:
            os.chmod(f, 0o644)

    # Unsynced read-only eidos/ (no .cache/index.db): must emit structured JSON errors instead of traceback
    unsynced = tmp_path / "ro_unsynced"
    unsynced_eidos = _scaffold_governed_repo(unsynced, title="RO Unsynced")
    shutil.rmtree(unsynced_eidos / ".cache", ignore_errors=True)
    monkeypatch.chdir(unsynced)
    os.chmod(unsynced_eidos, 0o555)
    try:
        res_spec_u = cli_runner.invoke(app, ["spec", "list", "--json"])
        assert res_spec_u.exit_code == 1
        assert "error" in _parse_json_stdout(res_spec_u)

        res_drift_u = cli_runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift_u.exit_code == 1
        drift_u_payload = _parse_json_stdout(res_drift_u)
        assert drift_u_payload["is_clean"] is False
        assert "error" in drift_u_payload

        res_portal_u = cli_runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "ro_unsynced_portal")])
        _assert_no_unhandled_traceback(res_portal_u)
        assert res_portal_u.exit_code == 1
    finally:
        os.chmod(unsynced_eidos, 0o755)


def test_spec_delta_memory_subcommands_default_path_to_none() -> None:
    """All 23 spec/delta/memory subcommands declare path default None so Click never stats unused ./eidos."""
    root_cmd: Any = typer.main.get_command(app)
    expected: dict[str, tuple[str, ...]] = {
        "spec": ("list", "show", "create", "delete"),
        "delta": ("list", "show", "create", "verify", "audit", "apply", "status", "conflicts", "delete", "archive"),
        "memory": ("add", "update", "list", "search", "show", "verify", "archive", "audit", "promote"),
    }
    checked = 0
    for group_name, sub_names in expected.items():
        group_cmd = root_cmd.commands[group_name]
        for sub_name in sub_names:
            sub_cmd = group_cmd.commands[sub_name]
            path_params = [p for p in sub_cmd.params if p.name == "path"]
            assert len(path_params) == 1, f"{group_name} {sub_name} missing path param"
            assert path_params[0].default is None, (
                f"{group_name} {sub_name} path default must be None, got {path_params[0].default!r}"
            )
            checked += 1
    assert checked == 23


@_SKIP_POSIX_CHMOD
def test_unreadable_root_eidos_and_monorepo_global_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """chmod 000 ./eidos never raises raw PermissionError in _has_eidos_markers/find_git_root and never breaks global -p."""
    repo = tmp_path / "mono"
    root_eidos = _scaffold_governed_repo(repo, title="Mono Root")
    sub = repo / "packages" / "api"
    sub_eidos = _scaffold_governed_repo(sub, title="API Service", with_git=False)
    commit_all(repo, "add api subproject")

    os.chmod(root_eidos, 0o000)
    monkeypatch.chdir(repo)
    try:
        assert _has_eidos_markers(root_eidos) is False
        assert _is_repo_named_eidos(root_eidos) is False
        assert find_git_root(root_eidos) == repo.resolve()
        assert find_git_root(Path("A" * 300)) is None or find_git_root(Path("A" * 300)) == repo.resolve()

        # Global -p targeting readable subproject succeeds across spec, delta, and memory commands
        for args in (
            ["-p", "packages/api/eidos", "spec", "list", "--json"],
            ["-p", "packages/api/eidos", "delta", "list", "--json"],
            ["-p", "packages/api/eidos", "delta", "status", "--json"],
            ["-p", "packages/api/eidos", "memory", "list", "--json"],
            ["-p", "packages/api/eidos", "memory", "audit", "--json"],
        ):
            res = cli_runner.invoke(app, args)
            assert res.exit_code == 0, f"{args} failed: {res.output}"
            _parse_json_stdout(res)
            assert sub_eidos.is_dir()

        # Single-project unreadable eidos/ commands emit valid JSON (never unhandled tracebacks)
        single = tmp_path / "single_000"
        single_eidos = _scaffold_governed_repo(single, title="Single 000")
        os.chmod(single_eidos, 0o000)
        monkeypatch.chdir(single)
        try:
            for args in (
                ["validate", "--json"],
                ["doctor", "--json"],
                ["drift", "--uncommitted", "--json"],
                ["config", "show", "--json"],
                ["index", "status", "--json"],
                ["context", "-t", "demo", "--json"],
            ):
                res = cli_runner.invoke(app, args)
                _parse_json_stdout(res)

            res_portal = cli_runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "single_portal")])
            _assert_no_unhandled_traceback(res_portal)
            assert res_portal.exit_code == 1
        finally:
            os.chmod(single_eidos, 0o755)
    finally:
        os.chmod(root_eidos, 0o755)


def test_cli_symlink_loop_glob_and_enametoolong_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cli_runner: Any,
) -> None:
    """Symlink loops and >255-char args never raise unhandled RuntimeError or OSError: ENAMETOOLONG."""
    repo = tmp_path / "loop_repo"
    _scaffold_governed_repo(repo, title="Loop Repo")
    sub = repo / "sub"
    sub.mkdir()

    # (a) Symlink loop from subdirectory in context -f and affected-tests -f (POSIX)
    if os.name != "nt":
        (repo / "loop_a").symlink_to(repo / "loop_b")
        (repo / "loop_b").symlink_to(repo / "loop_a")
        monkeypatch.chdir(sub)
        norm_loop = normalize_cli_repo_paths(["../loop_a/*.py"], repo, allow_cwd_glob_fallback=True)
        assert norm_loop == ["../loop_a/*.py"]

        res_ctx = cli_runner.invoke(app, ["context", "-f", "../loop_a/*.py", "--json"])
        assert res_ctx.exit_code == 0, res_ctx.output
        assert "components" in _parse_json_stdout(res_ctx)

        res_aff = cli_runner.invoke(app, ["index", "affected-tests", "-f", "../loop_a/*.py", "--json"])
        assert res_aff.exit_code == 0, res_aff.output
        assert "tests" in _parse_json_stdout(res_aff)

    # (b) ENAMETOOLONG (>255-char filename component) across helpers and CLI commands
    monkeypatch.chdir(repo)
    long_x = "X" * 300
    long_a = "A" * 300
    assert _safe_is_symlink(Path(long_a)) is False
    assert _looks_like_path_hint(long_x) is False
    assert _is_portal_spec_root(Path(long_a)) is False
    custom_arch_root = tmp_path / "custom_arch_specs"
    write_text(
        custom_arch_root / "architecture" / "overview.md",
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo\nstatus: active\n---\n# Arch\n",
    )
    assert _is_portal_spec_root(custom_arch_root) is True
    (custom_arch_root / "architecture" / "containers").mkdir()
    assert _is_portal_spec_root(custom_arch_root) is True
    assert normalize_cli_repo_paths([long_x, f"{long_x}/*.py"], repo, allow_cwd_glob_fallback=True) == [
        long_x,
        f"{long_x}/*.py",
    ]

    for json_args in (
        ["delta", "show", long_x, "--json"],
        ["delta", "status", long_x, "--json"],
        ["delta", "verify", long_x, "--json"],
        ["delta", "audit", long_x, "--json"],
        ["delta", "apply", long_x, "--json"],
        ["memory", "show", long_x, "--json"],
        ["memory", "verify", long_x, "--json"],
        ["memory", "archive", long_x, "--json"],
        ["drift", "-p", long_a, "--json"],
        ["validate", long_a, "--json"],
        ["spec", "list", "-p", long_a, "--json"],
        ["spec", "discover", "-p", long_a, "--json"],
        ["index", "status", "-p", long_a, "--json"],
        ["doctor", "-p", long_a, "--json"],
        ["config", "show", "-p", long_a, "--json"],
    ):
        res = cli_runner.invoke(app, json_args)
        assert res.exit_code == 1, f"Expected exit 1 for {json_args[:2]}, got {res.exit_code}: {res.output}"
        payload = _parse_json_stdout(res)
        assert (
            bool(payload.get("error"))
            or (
                payload.get("status") == "ERROR"
                and payload.get("is_clean") is False
                and bool(payload.get("error_message"))
            )
            or (payload.get("success") is False and bool(payload.get("message")))
        ), f"Expected structured failure JSON for {json_args[:2]}, got: {payload!r}"

    res_aff_long = cli_runner.invoke(app, ["index", "affected-tests", "-f", f"{long_a}*", "--json"])
    assert res_aff_long.exit_code == 0, res_aff_long.output
    assert "tests" in _parse_json_stdout(res_aff_long)

    for rich_args in (
        ["spec", "show", long_x],
        ["spec", "show", f"DLT-{long_x}"],
        ["portal", "build", "-p", long_a, "-o", str(tmp_path / "long_portal")],
        ["init", long_a],
    ):
        res = cli_runner.invoke(app, rich_args)
        _assert_no_unhandled_traceback(res)
        assert res.exit_code == 1


def test_config_schema_integer_maximum_bounds() -> None:
    """eidos-config.v1.schema.yaml rejects out-of-range integers while accepting safe upper bounds."""
    huge = 999999999999999999999999
    assert validate_config_data({"version": 1, "context": {"repo_map_max_tokens": huge}})
    assert validate_config_data({"version": 1, "context": {"budgets": {"anchor": huge}}})
    assert validate_config_data({"version": 1, "context": {"semantic": {"max_inline_refresh": huge}}})
    assert validate_config_data({"version": 1, "context": {"cochange": {"window_commits": huge}}})
    assert validate_config_data({"version": 1, "memory": {"commit_drift_threshold": huge}})
    assert validate_config_data({"version": 1, "memory": {"tier_caps": {"anchor": [huge, 0]}}})
    assert validate_config_data({"version": 1, "memory": {"default_expiry_days": 36501}})
    assert validate_config_data({"version": 1, "lifecycle": {"archive": {"keep_recent": huge}}})

    assert (
        validate_config_data(
            {
                "version": 1,
                "context": {
                    "repo_map_max_tokens": MAX_SAFE_CLI_INT,
                    "semantic": {"max_inline_refresh": MAX_SAFE_CLI_INT},
                },
                "memory": {"default_expiry_days": 36500, "tier_caps": {"anchor": [MAX_SAFE_CLI_INT, 0]}},
                "lifecycle": {"archive": {"keep_recent": MAX_SAFE_CLI_INT}},
            }
        )
        == []
    )


def test_echo_json_fallback_and_cli_overflow_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    cli_runner: Any,
) -> None:
    """echo_json handles >64-bit ints, eidos.yaml caps fail closed, and huge CLI int flags emit valid JSON."""
    huge_str = "999999999999999999999999"
    huge_int = int(huge_str)

    # 1. echo_json stdlib fallback for >64-bit positive/negative ints + Path default=str
    echo_json({"big": huge_int, "neg": -huge_int, "path": Path("a/b")})
    decoded = json.loads(capsys.readouterr().out)
    assert decoded == {"big": huge_int, "neg": -huge_int, "path": "a/b"}

    # 2. Schema-rejected huge eidos.yaml fails closed as valid JSON on config show & memory add
    bad_repo = tmp_path / "bad_cfg"
    bad_eidos = _scaffold_governed_repo(bad_repo, title="Bad Cfg")
    write_text(
        bad_eidos / CONFIG_FILENAME,
        f"version: 1\ncontext:\n  repo_map_max_tokens: {huge_str}\nmemory:\n  default_expiry_days: 9999999999\n",
    )
    monkeypatch.chdir(bad_repo)
    res_cfg = cli_runner.invoke(app, ["config", "show", "--json"])
    assert res_cfg.exit_code == 1
    cfg_payload = _parse_json_stdout(res_cfg)
    assert "error" in cfg_payload and cfg_payload.get("errors")

    res_mem_yaml = cli_runner.invoke(app, ["memory", "add", "--title", "T", "--guidance", "G", "--json"])
    assert res_mem_yaml.exit_code == 1
    assert "error" in _parse_json_stdout(res_mem_yaml)

    # 3. Clean repo for CLI flags + env var + programmatic timedelta/keep_recent guards
    repo = tmp_path / "ok_repo"
    _scaffold_governed_repo(repo, title="OK Repo")
    monkeypatch.chdir(repo)

    monkeypatch.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", huge_str)
    res_env_cfg = cli_runner.invoke(app, ["config", "show", "--json"])
    assert res_env_cfg.exit_code == 1, res_env_cfg.output
    env_err_payload = _parse_json_stdout(res_env_cfg)
    assert "error" in env_err_payload and any(
        "EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in env_err_payload.get("errors", [])
    )
    monkeypatch.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "9007199254740991")
    res_env_cap = cli_runner.invoke(app, ["config", "show", "--json"])
    assert res_env_cap.exit_code == 0, res_env_cap.output
    assert _parse_json_stdout(res_env_cap)["config"]["context"]["semantic"]["max_inline_refresh"] == 9007199254740991
    monkeypatch.delenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", raising=False)

    for args in (
        ["index", "search", "Demo", "--limit", huge_str, "--no-semantic", "--json"],
        ["index", "find-symbol", "compute_total", "--limit", huge_str, "--json"],
        ["index", "find-references", "compute_total", "--limit", huge_str, "--json"],
        ["memory", "search", "Demo", "--limit", huge_str, "--no-semantic", "--json"],
        ["delta", "archive", "--keep-recent", huge_str, "--dry-run", "--json"],
    ):
        res = cli_runner.invoke(app, args)
        assert res.exit_code == 1, f"Expected exit 1 for {args[:2]}, got {res.exit_code}: {res.output}"
        assert "error" in _parse_json_stdout(res)

    res_br = cli_runner.invoke(app, ["index", "blast-radius", "CNT-APP", "--depth", huge_str, "--json"])
    assert res_br.exit_code == 0, res_br.output
    assert _parse_json_stdout(res_br)["depth"] == huge_int

    res_rm = cli_runner.invoke(app, ["index", "repo-map", "--max-tokens", huge_str, "--json"])
    assert res_rm.exit_code == 0, res_rm.output
    assert _parse_json_stdout(res_rm)["max_tokens"] == huge_int

    # Direct timedelta OverflowError guard in memory_add_cmd when config bypasses YAML validation
    def _huge_expiry_ws(*a: Any, **kw: Any) -> Any:
        ws = orig_resolve_ws(*a, **kw)
        new_mem = replace(ws.config.memory, default_expiry_days=9999999999)
        return replace(ws, config=replace(ws.config, memory=new_mem))

    monkeypatch.setattr("eidos.cli.memory_commands.resolve_cli_workspace", _huge_expiry_ws)
    res_mem_ovf = cli_runner.invoke(app, ["memory", "add", "--title", "Overflow", "--guidance", "Test", "--json"])
    assert res_mem_ovf.exit_code == 1
    assert "default_expiry_days" in _parse_json_stdout(res_mem_ovf)["error"]

    # Direct eff_keep_recent upper-bound guard in delta_archive_cmd when config bypasses YAML validation
    def _huge_keep_ws(*a: Any, **kw: Any) -> Any:
        ws = orig_resolve_ws(*a, **kw)
        new_arch = replace(ws.config.lifecycle.archive, keep_recent=huge_int)
        return replace(ws, config=replace(ws.config, lifecycle=replace(ws.config.lifecycle, archive=new_arch)))

    monkeypatch.setattr("eidos.cli.delta_commands.resolve_cli_workspace", _huge_keep_ws)
    res_arch_ovf = cli_runner.invoke(app, ["delta", "archive", "--dry-run", "--json"])
    assert res_arch_ovf.exit_code == 1
    assert "keep_recent" in _parse_json_stdout(res_arch_ovf)["error"]
