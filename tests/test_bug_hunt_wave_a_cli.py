"""Regression tests for Wave A CLI crashers and `--json` contract hardening (A7, A8, A9, A10)."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from eidos.cli._shared import (
    MAX_SAFE_CLI_INT,
    _looks_like_path_hint,
    _safe_is_symlink,
    cli_error_boundary,
    echo_json,
    normalize_cli_repo_paths,
)
from eidos.cli._workspace import _is_portal_spec_root, _is_repo_named_eidos
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.config import validate_config_data
from eidos.core.workspace.project_git import _has_eidos_markers
from eidos.vcs import GitResolutionError

runner = CliRunner()

_SKIP_POSIX_CHMOD = pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="POSIX non-root chmod permission enforcement required",
)


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Eidos Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Eidos Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )


def _scaffold_governed_repo(repo: Path, *, title: str = "Demo System", with_git: bool = True) -> Path:
    """Create a minimal clean governed repository with system, domain, capability, container, component, and test."""
    repo.mkdir(parents=True, exist_ok=True)
    if with_git:
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.email", "test@example.com")
        _git(repo, "config", "user.name", "Eidos Test")

    ok, msg, _ = init_repository(repo, title=title)
    assert ok, msg
    eidos_dir = repo / "eidos"

    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text(
        '"""Demo app."""\n\n\ndef compute_total(x: int) -> int:\n    return x + 1\n',
        encoding="utf-8",
    )
    (repo / "tests").mkdir(parents=True, exist_ok=True)
    (repo / "tests" / "test_app.py").write_text(
        'from src.app import compute_total\n\n\ndef test_app_invariant():\n    """Verifies INV-APP-001."""\n    assert compute_total(1) == 2\n',
        encoding="utf-8",
    )

    (eidos_dir / "domains" / "core" / "capabilities").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core Domain\nstatus: active\nclassification: core\n---\n# Domain: Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App Container\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\ndomain: DOM-CORE\n---\n"
        "# Container: App\n\n## Public Surface\n* `compute_total`\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "app.md").write_text(
        "---\ntype: tech/component\nid: CMP-APP\ntitle: App Component\ncontainer: CNT-APP\n"
        "status: active\nsource_path: src/app.py\n---\n"
        "# Component: App\n\n## Public Surface\n* `compute_total`\n",
        encoding="utf-8",
    )
    (eidos_dir / "domains" / "core" / "capabilities" / "app.md").write_text(
        "---\ntype: product/capability\nid: CAP-APP\ntitle: App Capability\ndomain: DOM-CORE\n"
        "status: active\ntechnical:\n  containers:\n    - CNT-APP\n  components:\n    - CMP-APP\n"
        "  invariants:\n    - id: INV-APP-001\n      rule: compute_total increments inputs.\n"
        '      test_binding: "tests/test_app.py::test_app_invariant"\n---\n'
        "# Capability: App\n\nVerifies `INV-APP-001`.\n",
        encoding="utf-8",
    )

    if with_git:
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "initial clean repo")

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
# A7: Read-only eidos/ / .cache/index.db & cli_error_boundary
# ---------------------------------------------------------------------------


def test_a7_cli_error_boundary_handles_sqlite_overflow_and_passthrough(capsys: pytest.CaptureFixture[str]) -> None:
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


def test_a7_drift_spec_list_validate_delta_portal_catch_sqlite_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """drift --json, spec list --json, validate --json, delta archive/changelog, and portal serve/build never leak sqlite3 tracebacks."""
    repo = tmp_path / "repo"
    eidos_dir = _scaffold_governed_repo(repo)
    monkeypatch.chdir(repo)

    ro_err = sqlite3.OperationalError("attempt to write a readonly database")

    # 1. spec list --json
    monkeypatch.setattr("eidos.cli.spec_commands.list_specs", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_list = runner.invoke(app, ["spec", "list", "--json"])
    assert res_list.exit_code == 1
    assert "readonly database" in _parse_json_stdout(res_list)["error"]

    # 2. drift --uncommitted --json (single-project)
    with monkeypatch.context() as mp:
        mp.setattr("eidos.cli.drift_commands._evaluate_project_drift", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
        res_drift = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift.exit_code == 1
        drift_payload = _parse_json_stdout(res_drift)
        assert drift_payload["is_clean"] is False
        assert "readonly database" in drift_payload["error"]

    # 2b. drift --uncommitted --json (route_git_diff_workspaces failure boundary)
    with monkeypatch.context() as mp:
        mp.setattr("eidos.cli.drift_commands.route_git_diff_workspaces", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
        res_route = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_route.exit_code == 1
        route_payload = _parse_json_stdout(res_route)
        assert route_payload["is_clean"] is False
        assert "readonly database" in route_payload["error"]

    # 2c. drift --base invalid --warn-only --json preserves GitResolutionError passthrough
    res_git_warn = runner.invoke(app, ["drift", "--base", "no-such-ref-xyz", "--warn-only", "--json"])
    assert res_git_warn.exit_code == 0
    git_warn_payload = _parse_json_stdout(res_git_warn)
    assert git_warn_payload["is_clean"] is False
    assert "error" in git_warn_payload

    # 3. validate --json
    monkeypatch.setattr(
        "eidos.cli.spec_commands.SpecValidator.validate_directory",
        lambda *a, **kw: (_ for _ in ()).throw(ro_err),
    )
    res_val = runner.invoke(app, ["validate", "--json"])
    assert res_val.exit_code == 1
    val_payload = _parse_json_stdout(res_val)
    assert val_payload["is_clean"] is False
    assert "readonly database" in val_payload["error"]

    # 4. portal build and portal serve
    monkeypatch.setattr("eidos.cli.portal_commands.build_static_portal", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_build = runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "out_site")])
    assert res_build.exit_code == 1
    _assert_no_unhandled_traceback(res_build)
    assert "readonly database" in res_build.output

    monkeypatch.setattr("eidos.cli.portal_commands.run_portal_server", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_serve = runner.invoke(app, ["portal", "serve", "--path", str(eidos_dir)])
    assert res_serve.exit_code == 1
    _assert_no_unhandled_traceback(res_serve)
    assert "readonly database" in res_serve.output

    # 5. delta archive --json & delta changelog
    monkeypatch.setattr("eidos.cli.delta_commands.archive_deltas", lambda *a, **kw: (_ for _ in ()).throw(ro_err))
    res_arch = runner.invoke(app, ["delta", "archive", "--dry-run", "--json"])
    assert res_arch.exit_code == 1
    assert "readonly database" in _parse_json_stdout(res_arch)["error"]

    monkeypatch.setattr(
        "eidos.cli.delta_commands.ChangelogGenerator.update_changelog_files",
        lambda *a, **kw: (_ for _ in ()).throw(ro_err),
    )
    res_cl = runner.invoke(app, ["delta", "changelog"])
    assert res_cl.exit_code == 1
    _assert_no_unhandled_traceback(res_cl)
    assert "readonly database" in res_cl.output


@_SKIP_POSIX_CHMOD
def test_a7_readonly_eidos_and_index_db_live_mount(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live chmod 444 index.db + chmod 555 .cache/eidos succeeds on pre-synced DB and fails closed with JSON when unsynced."""
    repo = tmp_path / "ro_repo"
    eidos_dir = _scaffold_governed_repo(repo)
    monkeypatch.chdir(repo)

    sync_res = runner.invoke(app, ["index", "sync", "--no-semantic", "--json"])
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
        res_spec = runner.invoke(app, ["spec", "list", "--json"])
        assert res_spec.exit_code == 0, res_spec.output
        assert _parse_json_stdout(res_spec)["count"] >= 1

        res_drift = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift.exit_code == 0, res_drift.output
        assert _parse_json_stdout(res_drift)["is_clean"] is True

        out_site = tmp_path / "ro_portal_out"
        res_portal = runner.invoke(app, ["portal", "build", "-o", str(out_site)])
        _assert_no_unhandled_traceback(res_portal)
        assert res_portal.exit_code == 0, res_portal.output
        assert (out_site / "index.html").is_file()
    finally:
        os.chmod(eidos_dir, 0o755)
        os.chmod(cache_dir, 0o755)
        for f in sidecars:
            os.chmod(f, 0o644)

    # Unsynced read-only eidos/ (no .cache/index.db): must emit structured JSON errors instead of empty stdout + traceback
    import shutil

    unsynced = tmp_path / "ro_unsynced"
    unsynced_eidos = _scaffold_governed_repo(unsynced, title="RO Unsynced")
    shutil.rmtree(unsynced_eidos / ".cache", ignore_errors=True)
    monkeypatch.chdir(unsynced)
    os.chmod(unsynced_eidos, 0o555)
    try:
        res_spec_u = runner.invoke(app, ["spec", "list", "--json"])
        assert res_spec_u.exit_code == 1
        assert "error" in _parse_json_stdout(res_spec_u)

        res_drift_u = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_drift_u.exit_code == 1
        drift_u_payload = _parse_json_stdout(res_drift_u)
        assert drift_u_payload["is_clean"] is False
        assert "error" in drift_u_payload

        res_portal_u = runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "ro_unsynced_portal")])
        _assert_no_unhandled_traceback(res_portal_u)
        assert res_portal_u.exit_code == 1
    finally:
        os.chmod(unsynced_eidos, 0o755)


# ---------------------------------------------------------------------------
# A8: Unreadable eidos/ (chmod 000) & 23 spec/delta/memory Path | None defaults
# ---------------------------------------------------------------------------


def test_a8_all_23_spec_delta_memory_subcommands_default_path_to_none() -> None:
    """All 23 spec/delta/memory subcommands declare path default None so Click never stats unused ./eidos."""
    root_cmd = typer.main.get_command(app)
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
def test_a8_unreadable_root_eidos_and_monorepo_global_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """chmod 000 ./eidos never raises raw PermissionError in _has_eidos_markers/find_git_root and never breaks global -p."""
    from eidos.core.workspace.project_git import find_git_root

    repo = tmp_path / "mono"
    root_eidos = _scaffold_governed_repo(repo, title="Mono Root")
    sub = repo / "packages" / "api"
    sub_eidos = _scaffold_governed_repo(sub, title="API Service", with_git=False)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add api subproject")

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
            res = runner.invoke(app, args)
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
                res = runner.invoke(app, args)
                _parse_json_stdout(res)

            res_portal = runner.invoke(app, ["portal", "build", "-o", str(tmp_path / "single_portal")])
            _assert_no_unhandled_traceback(res_portal)
            assert res_portal.exit_code == 1
        finally:
            os.chmod(single_eidos, 0o755)
    finally:
        os.chmod(root_eidos, 0o755)


# ---------------------------------------------------------------------------
# A9: Symlink loops (RuntimeError) & ENAMETOOLONG (OSError)
# ---------------------------------------------------------------------------


def test_a9_symlink_loop_glob_and_enametoolong_args(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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

        res_ctx = runner.invoke(app, ["context", "-f", "../loop_a/*.py", "--json"])
        assert res_ctx.exit_code == 0, res_ctx.output
        assert "components" in _parse_json_stdout(res_ctx)

        res_aff = runner.invoke(app, ["index", "affected-tests", "-f", "../loop_a/*.py", "--json"])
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
    (custom_arch_root / "architecture").mkdir(parents=True)
    (custom_arch_root / "architecture" / "overview.md").write_text(
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo\nstatus: active\n---\n# Arch\n",
        encoding="utf-8",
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
        res = runner.invoke(app, json_args)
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

    res_aff_long = runner.invoke(app, ["index", "affected-tests", "-f", f"{long_a}*", "--json"])
    assert res_aff_long.exit_code == 0, res_aff_long.output
    assert "tests" in _parse_json_stdout(res_aff_long)

    for rich_args in (
        ["spec", "show", long_x],
        ["spec", "show", f"DLT-{long_x}"],
        ["portal", "build", "-p", long_a, "-o", str(tmp_path / "long_portal")],
        ["init", long_a],
    ):
        res = runner.invoke(app, rich_args)
        _assert_no_unhandled_traceback(res)
        assert res.exit_code == 1


# ---------------------------------------------------------------------------
# A10: orjson >64-bit int fallback, SQLite/timedelta OverflowError, schema caps
# ---------------------------------------------------------------------------


def test_a10_config_schema_integer_maximum_bounds() -> None:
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


def test_a10_echo_json_fallback_and_cli_overflow_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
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
    (bad_eidos / "eidos.yaml").write_text(
        f"version: 1\ncontext:\n  repo_map_max_tokens: {huge_str}\nmemory:\n  default_expiry_days: 9999999999\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(bad_repo)
    res_cfg = runner.invoke(app, ["config", "show", "--json"])
    assert res_cfg.exit_code == 1
    cfg_payload = _parse_json_stdout(res_cfg)
    assert "error" in cfg_payload and cfg_payload.get("errors")

    res_mem_yaml = runner.invoke(app, ["memory", "add", "--title", "T", "--guidance", "G", "--json"])
    assert res_mem_yaml.exit_code == 1
    assert "error" in _parse_json_stdout(res_mem_yaml)

    # 3. Clean repo for CLI flags + env var + programmatic timedelta/keep_recent guards
    repo = tmp_path / "ok_repo"
    _scaffold_governed_repo(repo, title="OK Repo")
    monkeypatch.chdir(repo)

    # Out-of-range EIDOS_SEMANTIC_MAX_INLINE_REFRESH (>9007199254740991 schema cap) fails closed with valid JSON
    monkeypatch.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", huge_str)
    res_env_cfg = runner.invoke(app, ["config", "show", "--json"])
    assert res_env_cfg.exit_code == 1, res_env_cfg.output
    env_err_payload = _parse_json_stdout(res_env_cfg)
    assert "error" in env_err_payload and any(
        "EIDOS_SEMANTIC_MAX_INLINE_REFRESH" in e for e in env_err_payload.get("errors", [])
    )
    monkeypatch.setenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", "9007199254740991")
    res_env_cap = runner.invoke(app, ["config", "show", "--json"])
    assert res_env_cap.exit_code == 0, res_env_cap.output
    assert _parse_json_stdout(res_env_cap)["config"]["context"]["semantic"]["max_inline_refresh"] == 9007199254740991
    monkeypatch.delenv("EIDOS_SEMANTIC_MAX_INLINE_REFRESH", raising=False)

    # Huge SQLite --limit on index search / find-symbol / find-references caught by cli_error_boundary
    for args in (
        ["index", "search", "Demo", "--limit", huge_str, "--no-semantic", "--json"],
        ["index", "find-symbol", "compute_total", "--limit", huge_str, "--json"],
        ["index", "find-references", "compute_total", "--limit", huge_str, "--json"],
        ["memory", "search", "Demo", "--limit", huge_str, "--no-semantic", "--json"],
        ["delta", "archive", "--keep-recent", huge_str, "--dry-run", "--json"],
    ):
        res = runner.invoke(app, args)
        assert res.exit_code == 1, f"Expected exit 1 for {args[:2]}, got {res.exit_code}: {res.output}"
        assert "error" in _parse_json_stdout(res)

    # Huge --depth / --max-tokens echoed cleanly via echo_json fallback (no TypeError traceback)
    res_br = runner.invoke(app, ["index", "blast-radius", "CNT-APP", "--depth", huge_str, "--json"])
    assert res_br.exit_code == 0, res_br.output
    assert _parse_json_stdout(res_br)["depth"] == huge_int

    res_rm = runner.invoke(app, ["index", "repo-map", "--max-tokens", huge_str, "--json"])
    assert res_rm.exit_code == 0, res_rm.output
    assert _parse_json_stdout(res_rm)["max_tokens"] == huge_int

    # Direct timedelta OverflowError guard in memory_add_cmd when config bypasses YAML validation
    from dataclasses import replace

    from eidos.cli._workspace import resolve_cli_workspace as orig_resolve_ws

    def _huge_expiry_ws(*a: Any, **kw: Any) -> Any:
        ws = orig_resolve_ws(*a, **kw)
        new_mem = replace(ws.config.memory, default_expiry_days=9999999999)
        return replace(ws, config=replace(ws.config, memory=new_mem))

    monkeypatch.setattr("eidos.cli.memory_commands.resolve_cli_workspace", _huge_expiry_ws)
    res_mem_ovf = runner.invoke(app, ["memory", "add", "--title", "Overflow", "--guidance", "Test", "--json"])
    assert res_mem_ovf.exit_code == 1
    assert "default_expiry_days" in _parse_json_stdout(res_mem_ovf)["error"]

    # Direct eff_keep_recent upper-bound guard in delta_archive_cmd when config bypasses YAML validation
    def _huge_keep_ws(*a: Any, **kw: Any) -> Any:
        ws = orig_resolve_ws(*a, **kw)
        new_arch = replace(ws.config.lifecycle.archive, keep_recent=huge_int)
        return replace(ws, config=replace(ws.config, lifecycle=replace(ws.config.lifecycle, archive=new_arch)))

    monkeypatch.setattr("eidos.cli.delta_commands.resolve_cli_workspace", _huge_keep_ws)
    res_arch_ovf = runner.invoke(app, ["delta", "archive", "--dry-run", "--json"])
    assert res_arch_ovf.exit_code == 1
    assert "keep_recent" in _parse_json_stdout(res_arch_ovf)["error"]
