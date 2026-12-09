"""Regression tests for v0.41 functional bug hunt — Section 3: CLI & Workspace (Bugs 3.1-3.10)."""

from __future__ import annotations

import json
import os
import subprocess
import types
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from eidos.cli._shared import _resolve_hint_file_eidos_dir, normalize_cli_repo_paths
from eidos.cli.drift_commands import _render_rich_drift_report
from eidos.cli.main import app
from eidos.core.lifecycle.archiver import archive_deltas
from eidos.core.lifecycle.delta_engine import create_delta
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory_engine import add_memory
from eidos.core.workspace.project import load_project
from eidos.core.workspace.project_git import clear_subproject_roots_cache, discover_nested_subproject_roots
from eidos.plugin.installer import AGENTS_MD_FILENAME, install_plugin

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return res.stdout.strip()


def _init_git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-b", "main")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev User")


def _write_minimal_eidos(
    eidos_dir: Path,
    *,
    system_id: str = "SYS-ACME",
    system_title: str = "Acme System",
) -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: {system_id}\ntitle: {system_title}\nstatus: active\narchetypes: [service]\n---\n= {system_title}\n",
        encoding="utf-8",
    )
    arch_dir = eidos_dir / "architecture"
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-ACME\ntitle: Acme Architecture\nstatus: active\nc4_context:\n  actors: []\n---\n= Architecture\n",
        encoding="utf-8",
    )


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
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    cmp_dir.mkdir(parents=True, exist_ok=True)
    (cnt_dir / f"{cnt_id.lower()}.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        f"id: {cnt_id}\n"
        f"title: {cnt_title}\n"
        "status: active\n"
        "container_type: service\n"
        f"source_path: {cnt_source_path}\n"
        "---\n"
        f"= {cnt_title}\n",
        encoding="utf-8",
    )
    (cmp_dir / f"{cmp_id.lower()}.adoc").write_text(
        "---\n"
        "type: tech/component\n"
        f"id: {cmp_id}\n"
        f"title: {cmp_title}\n"
        "status: active\n"
        f"container: {cnt_id}\n"
        f"source_path: {cmp_source_path}\n"
        "---\n"
        f"= {cmp_title}\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Bug 3.1 [High]: normalize_cli_repo_paths & index blast-radius subdir prefixing
# ---------------------------------------------------------------------------


def test_bug_3_1_planned_and_deleted_repo_relative_paths_from_subdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 3.1: Planned/deleted repo-relative paths from a subdirectory must not double-prefix CWD."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_eidos(eidos_dir)

    (repo / "src" / "app" / "cli" / "sub").mkdir(parents=True)
    (repo / "src" / "app" / "vcs").mkdir(parents=True)
    (repo / "src" / "app" / "cli" / "main.py").write_text("def run_cli() -> None:\n    pass\n", encoding="utf-8")
    (repo / "src" / "app" / "vcs" / "diff.py").write_text(
        "def compute_diff() -> list[str]:\n    return []\n", encoding="utf-8"
    )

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

    # 5. End-to-end `eidos context -f src/app/vcs/new_helper.py --json` from src/app/cli routes to CMP-VCS / CNT-VCS
    ctx_res = runner.invoke(app, ["context", "-f", "src/app/vcs/new_helper.py", "--no-semantic", "--json"])
    assert ctx_res.exit_code == 0, ctx_res.output
    ctx_data = json.loads(ctx_res.stdout)
    assert ctx_data["query"]["files"] == ["src/app/vcs/new_helper.py"]
    comp_ids = {c["id"] for c in ctx_data["components"]}
    assert "CMP-VCS" in comp_ids
    assert "CMP-CLI" not in comp_ids

    # 6. End-to-end CWD-relative planned sibling `eidos context -f new_sibling.py --json` resolves to CMP-CLI
    ctx_sib = runner.invoke(app, ["context", "-f", "new_sibling.py", "--no-semantic", "--json"])
    assert ctx_sib.exit_code == 0, ctx_sib.output
    ctx_sib_data = json.loads(ctx_sib.stdout)
    assert ctx_sib_data["query"]["files"] == ["src/app/cli/new_sibling.py"]
    assert "CMP-CLI" in {c["id"] for c in ctx_sib_data["components"]}

    # 7. End-to-end `eidos index blast-radius src/app/vcs/new_helper.py --json` from src/app/cli resolves CMP-VCS
    br_res = runner.invoke(app, ["index", "blast-radius", "src/app/vcs/new_helper.py", "--json"])
    assert br_res.exit_code == 0, br_res.output
    br_data = json.loads(br_res.stdout)
    assert "CMP-VCS" in br_data["resolved_entities"] or "CNT-VCS" in br_data["resolved_entities"]
    assert "CMP-CLI" not in br_data["resolved_entities"]


# ---------------------------------------------------------------------------
# Bug 3.2 [High]: eidos context --tier case normalization & strict validation
# ---------------------------------------------------------------------------


def test_bug_3_2_context_tier_normalization_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 3.2: `eidos context --tier` normalizes case/whitespace and fails closed on invalid tiers."""
    repo = tmp_path / "ctx_tier_repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_eidos(eidos_dir)
    (repo / "src").mkdir()
    (repo / "src" / "billing.py").write_text("def charge() -> bool:\n    return True\n", encoding="utf-8")
    _write_container_and_component(
        eidos_dir,
        cnt_id="CNT-BILLING",
        cnt_title="Billing Service",
        cnt_source_path="src",
        cmp_id="CMP-BILLING",
        cmp_title="Billing Engine",
        cmp_source_path="src/billing.py",
    )
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True, exist_ok=True)
    (pol_dir / "pol-audit.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-AUDIT\n"
        "title: Audit Trail Policy\n"
        "status: active\n"
        "category: compliance\n"
        "severity: advisory\n"
        "---\n"
        "= Audit Trail Policy\n",
        encoding="utf-8",
    )

    # 1. Mixed-case/padded `--tier " DEEP "` produces the exact same deep payload as `--tier deep`
    res_lower = runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "deep", "--no-semantic", "--path", str(eidos_dir), "--json"],
    )
    res_upper = runner.invoke(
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
    res_bad_json = runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "ultra", "--path", str(eidos_dir), "--json"],
    )
    assert res_bad_json.exit_code == 1
    bad_payload = json.loads(res_bad_json.stdout)
    assert "Invalid --tier 'ultra'" in bad_payload["error"]

    res_bad_rich = runner.invoke(
        app,
        ["context", "-c", "CMP-BILLING", "--tier", "ultra", "--path", str(eidos_dir)],
    )
    assert res_bad_rich.exit_code == 1
    assert "Invalid --tier" in res_bad_rich.output

    # 3. Rootless monorepo early-return empty-diff path validates and normalizes --tier BEFORE returning
    mono = tmp_path / "rootless_mono"
    _init_git_repo(mono)
    _write_minimal_eidos(mono / "services" / "alpha" / "eidos")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init mono")
    monkeypatch.chdir(mono)

    res_mono_bad = runner.invoke(app, ["context", "--uncommitted", "--tier", "bogus", "--json"])
    assert res_mono_bad.exit_code == 1
    assert "Invalid --tier 'bogus'" in json.loads(res_mono_bad.stdout)["error"]

    res_mono_upper = runner.invoke(app, ["context", "--uncommitted", "--tier", "DEEP", "--json"])
    assert res_mono_upper.exit_code == 0, res_mono_upper.output
    assert json.loads(res_mono_upper.stdout)["tier"] == "deep"


# ---------------------------------------------------------------------------
# Bug 3.3 [High]: All 11 eidos index subcommands fail closed on nonexistent eidos_dir
# ---------------------------------------------------------------------------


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
def test_bug_3_3_all_index_subcommands_fail_on_nonexistent_dir_without_creating_db(
    tmp_path: Path,
    subcmd_args: list[str],
) -> None:
    """Bug 3.3: All 11 `eidos index` subcommands must reject nonexistent `--path` and never create `.cache/index.db`."""
    missing = tmp_path / "does_not_exist" / "eidos"
    assert not missing.exists()

    res_json = runner.invoke(app, [*subcmd_args, "--path", str(missing), "--json"])
    assert res_json.exit_code == 1, (subcmd_args, res_json.output)
    payload = json.loads(res_json.stdout)
    assert "not found" in payload["error"].lower()
    assert not missing.exists(), f"{subcmd_args} created nonexistent directory {missing}"
    assert not (missing / ".cache" / "index.db").exists()

    res_rich = runner.invoke(app, [*subcmd_args, "--path", str(missing)])
    assert res_rich.exit_code == 1, (subcmd_args, res_rich.output)
    assert not missing.exists()


def test_bug_3_3_index_subcommand_rejects_file_as_eidos_dir(tmp_path: Path) -> None:
    """Bug 3.3 edge case: passing a regular file to `--path` fails cleanly with exit 1."""
    not_a_dir = tmp_path / "plain_file.txt"
    not_a_dir.write_text("hello", encoding="utf-8")
    res = runner.invoke(app, ["index", "status", "--path", str(not_a_dir), "--json"])
    assert res.exit_code == 1
    assert "not a directory" in json.loads(res.stdout)["error"].lower()


# ---------------------------------------------------------------------------
# Bug 3.4 [High]: discover_nested_subproject_roots prunes dirnames on partial subprojects_exclude match
# ---------------------------------------------------------------------------


def test_bug_3_4_discover_nested_subproject_roots_prunes_excluded_parent_children(tmp_path: Path) -> None:
    """Bug 3.4: Single-level `subprojects_exclude` match must still prune tests/, node_modules/, .venv/, and gitignored dirs."""
    mono = tmp_path / "mono_prune"
    _init_git_repo(mono)
    _write_minimal_eidos(mono / "eidos")
    (mono / "eidos" / "eidos.yaml").write_text(
        "version: 1\nworkspace:\n  subprojects_exclude:\n    - 'services/*'\n",
        encoding="utf-8",
    )
    (mono / ".gitignore").write_text("services/legacy/ignored_dir/\n", encoding="utf-8")

    # services/legacy matches `services/*` (single-level, not full-subtree `services/**`)
    _write_minimal_eidos(mono / "services" / "legacy" / "eidos", system_id="SYS-LEGACY")
    # Forbidden/pruned children under services/legacy that MUST NOT be descended into:
    _write_minimal_eidos(mono / "services" / "legacy" / "tests" / "fixture" / "eidos", system_id="SYS-FIXTURE")
    _write_minimal_eidos(mono / "services" / "legacy" / "node_modules" / "pkg" / "eidos", system_id="SYS-NM")
    _write_minimal_eidos(mono / "services" / "legacy" / ".hidden" / "pkg" / "eidos", system_id="SYS-HIDDEN")
    _write_minimal_eidos(mono / "services" / "legacy" / "ignored_dir" / "pkg" / "eidos", system_id="SYS-IGN")
    # A real non-excluded nested subproject under services/legacy (not in skip_dirs/hidden/ignored)
    _write_minimal_eidos(mono / "services" / "legacy" / "nested_app" / "eidos", system_id="SYS-NESTED")
    # A sibling non-excluded subproject
    _write_minimal_eidos(mono / "packages" / "core" / "eidos", system_id="SYS-CORE")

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


# ---------------------------------------------------------------------------
# Bug 3.5 [Medium]: eidos delta archive ValueError & negative --keep-recent handling
# ---------------------------------------------------------------------------


def test_bug_3_5_delta_archive_negative_keep_recent_and_value_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 3.5: `eidos delta archive` rejects negative `--keep-recent` and ValueErrors cleanly in JSON and Rich modes."""
    repo = tmp_path / "archive_repo"
    init_repository(repo, title="Archive Demo")
    eidos_dir = repo / "eidos"

    res_neg_json = runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "-1", "--dry-run", "--path", str(eidos_dir), "--json"],
    )
    assert res_neg_json.exit_code == 1
    payload = json.loads(res_neg_json.stdout)
    assert "keep_recent" in payload["error"]

    res_neg_rich = runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "-1", "--dry-run", "--path", str(eidos_dir)],
    )
    assert res_neg_rich.exit_code == 1
    assert "keep_recent" in res_neg_rich.output

    # Also verify ValueError raised by archive_deltas itself is caught cleanly (no raw traceback)
    import eidos.cli.delta_commands as delta_cmd_mod

    def _raise_val_err(**_kw: Any) -> dict[str, Any]:
        raise ValueError("Invalid delta schema during archive [bad/tag]")

    monkeypatch.setattr(delta_cmd_mod, "archive_deltas", _raise_val_err)
    res_val_json = runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--path", str(eidos_dir), "--json"],
    )
    assert res_val_json.exit_code == 1
    assert "Invalid delta schema during archive" in json.loads(res_val_json.stdout)["error"]

    res_val_rich = runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--path", str(eidos_dir)],
    )
    assert res_val_rich.exit_code == 1
    assert "Invalid delta schema during archive" in res_val_rich.output

    # Restore and verify valid keep_recent=0 still succeeds
    monkeypatch.setattr(delta_cmd_mod, "archive_deltas", archive_deltas)
    create_delta(eidos_dir, "Test delta", kind="feature")
    res_ok = runner.invoke(
        app,
        ["delta", "archive", "--keep-recent", "0", "--dry-run", "--path", str(eidos_dir), "--json"],
    )
    assert res_ok.exit_code == 0
    assert json.loads(res_ok.stdout)["keep_recent"] == 0


# ---------------------------------------------------------------------------
# Bug 3.6 [Medium]: eidos plugin uninstall checks UninstallResult.success & exits 1 on failure
# ---------------------------------------------------------------------------


def test_bug_3_6_plugin_uninstall_propagates_failure_status_and_exit_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 3.6: `eidos plugin uninstall` must display failure marker, omit Success!, and exit 1 when any target fails."""
    # 1. Real reproduction: install cursor + codex, hand-edit managed AGENTS.md block, uninstall cursor
    ws = tmp_path / "plugin_ws"
    ws.mkdir()
    install_plugin(target=["cursor", "codex"], project_dir=ws, force=True)
    agents_md = ws / AGENTS_MD_FILENAME
    assert agents_md.is_file()
    agents_md.write_text(
        agents_md.read_text(encoding="utf-8").replace("Living Specifications", "Hand-Edited Living Specifications"),
        encoding="utf-8",
    )

    res_fail = runner.invoke(app, ["plugin", "uninstall", "cursor", "--project-dir", str(ws)])
    assert res_fail.exit_code == 1, res_fail.output
    assert "✗" in res_fail.output
    assert "Success! Plugin cleanup complete." not in res_fail.output

    # 2. Idempotent uninstall of an already-absent target (success=True, removed=False) still exits 0
    empty_ws = tmp_path / "empty_plugin_ws"
    empty_ws.mkdir()
    res_noop = runner.invoke(app, ["plugin", "uninstall", "cursor", "--project-dir", str(empty_ws)])
    assert res_noop.exit_code == 0, res_noop.output
    assert "Success!" in res_noop.output

    # 3. Partial multi-target failure (one ok, one failed with Rich brackets in message) exits 1 safely
    import eidos.cli.plugin_commands as plugin_cmd_mod

    monkeypatch.setattr(
        plugin_cmd_mod,
        "uninstall_plugin",
        lambda **_kw: [
            types.SimpleNamespace(target="cursor", destination=ws, success=True, removed=True, message="Removed ok"),
            types.SimpleNamespace(
                target="codex",
                destination=ws,
                success=False,
                removed=False,
                message="Failed on [/bad] block",
            ),
        ],
    )
    res_partial = runner.invoke(app, ["plugin", "uninstall", "cursor", "codex", "--project-dir", str(ws)])
    assert res_partial.exit_code == 1, res_partial.output
    assert "✗" in res_partial.output
    assert "Failed on [/bad] block" in res_partial.output
    assert "Success! Plugin cleanup complete." not in res_partial.output


# ---------------------------------------------------------------------------
# Bug 3.7 [Medium]: _resolve_hint_file_eidos_dir blocks symlinked ancestor escape
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory symlink test")
def test_bug_3_7_resolve_hint_file_eidos_dir_stops_at_symlinked_ancestor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 3.7: Symlinked intermediate directory must not allow hint routing to escape into an external repo."""
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    billing_eidos = repo / "services" / "billing" / "eidos"
    _write_minimal_eidos(billing_eidos, system_id="SYS-BILLING")
    billing_src = repo / "services" / "billing" / "src"
    billing_src.mkdir(parents=True)

    other_repo = tmp_path / "other_repo"
    _init_git_repo(other_repo)
    other_eidos = other_repo / "eidos"
    _write_minimal_eidos(other_eidos, system_id="SYS-OTHER")
    (other_repo / "file.py").write_text("x = 1\n", encoding="utf-8")

    # Intermediate directory symlink pointing outside `repo` into `other_repo`
    ext_link = billing_src / "ext"
    ext_link.symlink_to(other_repo)

    # Also a leaf symlink and a symlink loop
    leaf_link = billing_src / "leaf.py"
    leaf_link.symlink_to(other_repo / "file.py")
    loop_link = billing_src / "loop"
    loop_link.symlink_to(loop_link)

    monkeypatch.chdir(repo)

    # 1. Existing file through symlinked intermediate dir routes to billing_eidos, NOT other_eidos
    resolved_existing = _resolve_hint_file_eidos_dir("services/billing/src/ext/file.py")
    assert resolved_existing == billing_eidos.resolve()
    assert resolved_existing != other_eidos.resolve()

    # 2. Planned non-existent file under symlinked intermediate dir also stays in billing_eidos
    resolved_planned = _resolve_hint_file_eidos_dir("services/billing/src/ext/sub/new_file.py")
    assert resolved_planned == billing_eidos.resolve()

    # 3. Absolute path through symlinked intermediate dir also stops at symlink parent
    resolved_abs = _resolve_hint_file_eidos_dir(str(ext_link / "file.py"))
    assert resolved_abs == billing_eidos.resolve()

    # 4. Leaf symlink and symlink loop stay safely inside billing_eidos with zero crashes
    assert _resolve_hint_file_eidos_dir("services/billing/src/leaf.py") == billing_eidos.resolve()
    assert _resolve_hint_file_eidos_dir("services/billing/src/loop/anything.py") == billing_eidos.resolve()

    # 5. Relative `..` path escaping cwd_git_root still returns None
    assert _resolve_hint_file_eidos_dir("../other_repo/file.py") is None


# ---------------------------------------------------------------------------
# Bug 3.8 [Medium]: repo-map raw Markdown & Rich markup escaping across CLI commands
# ---------------------------------------------------------------------------


def test_bug_3_8_repo_map_preserves_brackets_and_rich_cli_outputs_escape_markup(tmp_path: Path) -> None:
    """Bug 3.8: `index repo-map` preserves `[id]` & truncation markers; Rich CLI outputs never crash on `[/...]`."""
    repo = tmp_path / "rich_escape_repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_eidos(eidos_dir, system_title="Next.js [id] & [/bold] System")

    # Create a Next.js dynamic route `[id]` file and enough files to trigger truncation at low max-tokens
    route_dir = repo / "src" / "pages" / "[id]"
    route_dir.mkdir(parents=True)
    (route_dir / "page.tsx").write_text(
        "export function renderDetailPage(id: string): string {\n  return id;\n}\n",
        encoding="utf-8",
    )
    for i in range(6):
        (repo / "src" / f"module_{i}.py").write_text(
            f"def compute_metric_{i}(alpha: int, beta: int) -> int:\n    return alpha + beta + {i}\n",
            encoding="utf-8",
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
    rm_full = runner.invoke(app, ["index", "repo-map", "--path", str(eidos_dir), "--max-tokens", "2000"])
    assert rm_full.exit_code == 0, rm_full.output
    assert "src/pages/[id]/page.tsx" in rm_full.stdout

    rm_trunc = runner.invoke(app, ["index", "repo-map", "--path", str(eidos_dir), "--max-tokens", "20"])
    assert rm_trunc.exit_code == 0, rm_trunc.output
    assert "[remaining modules truncated" in rm_trunc.stdout

    # 2. `eidos index search "[/\\]"` and matching title with `[/bold]` never raise MarkupError
    res_search_miss = runner.invoke(app, ["index", "search", "[/\\]", "--no-semantic", "--path", str(eidos_dir)])
    assert res_search_miss.exit_code == 0, res_search_miss.output
    assert "[/\\]" in res_search_miss.output

    res_search_hit = runner.invoke(app, ["index", "search", "Route Handler", "--no-semantic", "--path", str(eidos_dir)])
    assert res_search_hit.exit_code == 0, res_search_hit.output
    assert "[id]" in res_search_hit.output

    # 3. `eidos index blast-radius` with `[/\\]` query and neighbor titles containing `[/bold]`
    res_br_miss = runner.invoke(app, ["index", "blast-radius", "[/\\]", "--path", str(eidos_dir)])
    assert res_br_miss.exit_code == 0, res_br_miss.output
    assert "[/\\]" in res_br_miss.output

    res_br_hit = runner.invoke(app, ["index", "blast-radius", "CMP-ROUTE", "--path", str(eidos_dir)])
    assert res_br_hit.exit_code == 0, res_br_hit.output
    assert "CNT-WEB" in res_br_hit.output

    # 4. `eidos index find-symbol` with `[/\\]` query and `[id]` file location
    res_sym_miss = runner.invoke(app, ["index", "find-symbol", "[/\\]", "--path", str(eidos_dir)])
    assert res_sym_miss.exit_code == 0, res_sym_miss.output
    assert "[/\\]" in res_sym_miss.output

    wide_env = {"COLUMNS": "200"}
    res_sym_hit = runner.invoke(
        app,
        ["index", "find-symbol", "renderDetailPage", "--path", str(eidos_dir)],
        env=wide_env,
    )
    assert res_sym_hit.exit_code == 0, res_sym_hit.output
    assert "src/pages/[id]/page.tsx" in res_sym_hit.output

    # 5. `eidos memory list` and `eidos memory search` with `[/bold]` & `[id]` in summary/query
    add_memory(
        eidos_dir,
        title="Next.js [id] [/bold] gotcha",
        category="feedback",
        summary="Always escape [/bold] and [id] brackets in CLI tables.",
        guidance="Use rich.markup.escape for dynamic Rich cells.",
        paths=["src/pages/[id]/page.tsx"],
        auto_entities=False,
    )
    res_mem_list = runner.invoke(app, ["memory", "list", "--path", str(eidos_dir)], env=wide_env)
    assert res_mem_list.exit_code == 0, res_mem_list.output
    assert "[/bold]" in res_mem_list.output

    res_mem_search = runner.invoke(
        app,
        ["memory", "search", "brackets", "--no-semantic", "--path", str(eidos_dir)],
        env=wide_env,
    )
    assert res_mem_search.exit_code == 0, res_mem_search.output
    assert "[/bold]" in res_mem_search.output

    res_mem_search_bad = runner.invoke(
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
            schema_errors={"eidos/pages/[id]/bad.adoc": ["Unexpected [/yellow] token"]},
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
                "spec_path": "eidos/[id]/spec.adoc",
                "observed_imports": 1,
                "max_imports": 3,
                "action": "lower [/max] to 1",
            }
        ],
        validation_warnings=["Advisory warning with [/yellow] and [id]"],
        ready_to_apply_deltas=[
            {
                "id": "DLT-2026-[/id]",
                "path": "eidos/deltas/[id].adoc",
                "status": "approved",
                "verified_mutations": 1,
                "total_mutations": 1,
            }
        ],
        untouched_consumers=[],
        affected_memories=[],
        affected_tests=[],
    )
    # Must render without raising rich.errors.MarkupError
    _render_rich_drift_report(fake_result, eff_fail_on_warnings=False)


# ---------------------------------------------------------------------------
# Bug 3.9 [Medium]: load_project(eidos_dir=...) on a repo directory named "eidos"
# ---------------------------------------------------------------------------


def test_bug_3_9_load_project_on_repo_named_eidos(tmp_path: Path) -> None:
    """Bug 3.9: `load_project(eidos_dir=<repo_named_eidos>)` must resolve `<repo>/eidos`, not `<repo>`."""
    repo_named_eidos = tmp_path / "eidos"
    _init_git_repo(repo_named_eidos)
    spec_dir = repo_named_eidos / "eidos"
    _write_minimal_eidos(spec_dir, system_id="SYS-NAMED-EIDOS", system_title="Named Eidos Repo")

    # 1. Passing repo root named "eidos" resolves to its inner spec_dir and loads system_id
    proj_from_root = load_project(eidos_dir=repo_named_eidos)
    assert proj_from_root.repo_root == repo_named_eidos.resolve()
    assert proj_from_root.eidos_dir == spec_dir.resolve()
    assert proj_from_root.system_id == "SYS-NAMED-EIDOS"

    # 2. Passing inner spec_dir directly still resolves identically
    proj_from_spec = load_project(eidos_dir=spec_dir)
    assert proj_from_spec.repo_root == repo_named_eidos.resolve()
    assert proj_from_spec.eidos_dir == spec_dir.resolve()
    assert proj_from_spec.system_id == "SYS-NAMED-EIDOS"

    # 3. Passing a nonexistent `eidos/` path under an ordinary repo still preserves that path
    uninit_repo = tmp_path / "uninit_repo"
    uninit_repo.mkdir()
    proj_uninit = load_project(eidos_dir=uninit_repo / "eidos")
    assert proj_uninit.eidos_dir == (uninit_repo / "eidos").resolve()
    assert proj_uninit.repo_root == uninit_repo.resolve()

    # 4. Live workspace check (this repo itself is named "eidos")
    workspace_root = Path(__file__).resolve().parents[1]
    if workspace_root.name == "eidos" and (workspace_root / "eidos" / "system.adoc").is_file():
        live_proj = load_project(eidos_dir=workspace_root)
        assert live_proj.eidos_dir == (workspace_root / "eidos").resolve()
        assert live_proj.repo_root == workspace_root.resolve()
        assert live_proj.system_id is not None


# ---------------------------------------------------------------------------
# Bug 3.10 [Medium]: eidos memory add --from-diff preserves leading dots on .spec/memory/
# ---------------------------------------------------------------------------


def test_bug_3_10_memory_add_from_diff_dot_prefixed_spec_dir_and_dot_memory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Bug 3.10: `--from-diff` excludes `.spec/memory/**` and does not falsely strip unrelated `.memory/**`."""
    # Case 1: Dot-prefixed spec dir `.spec/`
    repo_dot = tmp_path / "dot_spec_repo"
    _init_git_repo(repo_dot)
    spec_dir = repo_dot / ".spec"
    _write_minimal_eidos(spec_dir)
    (repo_dot / "src").mkdir()
    (repo_dot / "src" / "app.py").write_text("v = 1\n", encoding="utf-8")
    _git(repo_dot, "add", ".")
    _git(repo_dot, "commit", "-m", "initial")

    # Create uncommitted changes in BOTH `.spec/memory/notes.md` and `src/app.py`
    (spec_dir / "memory").mkdir(parents=True, exist_ok=True)
    (spec_dir / "memory" / "notes.md").write_text("# scratch\n", encoding="utf-8")
    (repo_dot / "src" / "app.py").write_text("v = 2\n", encoding="utf-8")

    monkeypatch.chdir(repo_dot)
    res_dot = runner.invoke(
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
    repo_flat = tmp_path / "flat_spec_repo"
    _init_git_repo(repo_flat)
    _write_minimal_eidos(repo_flat)
    (repo_flat / "src").mkdir()
    (repo_flat / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo_flat, "add", ".")
    _git(repo_flat, "commit", "-m", "initial")

    (repo_flat / "memory").mkdir(exist_ok=True)
    (repo_flat / "memory" / "existing.md").write_text("existing\n", encoding="utf-8")
    (repo_flat / ".memory").mkdir(exist_ok=True)
    (repo_flat / ".memory" / "config.json").write_text("{}\n", encoding="utf-8")

    monkeypatch.chdir(repo_flat)
    res_flat = runner.invoke(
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
