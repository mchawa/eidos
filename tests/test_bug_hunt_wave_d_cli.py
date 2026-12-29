"""Regression tests for Wave D CLI UX & Flag Parity fixes (D14, D15, D18, D19)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import eidos.cli.drift_commands as drift_cmds
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.workspace.config import CONFIG_FILENAME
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


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Eidos Test")


def _scaffold_clean_project(
    repo: Path,
    *,
    sys_id: str = "SYS-DEMO",
    title: str = "Demo System",
    with_git: bool = True,
) -> Path:
    """Create a minimal clean Eidos project (no synthetic INV-* needed)."""
    repo.mkdir(parents=True, exist_ok=True)
    if with_git:
        _init_git_repo(repo)
    ok, msg, _ = init_repository(repo, title=title)
    assert ok, msg
    eidos_dir = repo / "eidos"
    (eidos_dir / "system.md").write_text(
        f"---\ntype: product/system\nid: {sys_id}\ntitle: {title}\nstatus: active\narchetypes:\n  - library\n---\n"
        f"# System: {title}\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (eidos_dir / "domains" / "core").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "domains" / "core" / "domain.md").write_text(
        "---\ntype: product/domain\nid: DOM-CORE\ntitle: Core\nstatus: active\nclassification: core\n---\n# Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "app.md").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\n"
        "container_type: library\nruntime: Python 3.12\nsource_path: src\ndomain: DOM-CORE\n---\n"
        "# Container: App\n\n## Public Surface\n* `run`\n",
        encoding="utf-8",
    )
    if with_git:
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "initial commit")
    return eidos_dir


def _parse_json(res: Any) -> dict[str, Any]:
    assert res.exception is None or isinstance(res.exception, SystemExit), f"Unhandled exception: {res.exception!r}"
    assert res.stdout.strip(), f"Expected JSON stdout, got empty (exit_code={res.exit_code}, output={res.output!r})"
    parsed = json.loads(res.stdout)
    assert isinstance(parsed, dict)
    return parsed


# ---------------------------------------------------------------------------
# D14: `eidos drift` GitResolutionError honors drift.warn_only & EIDOS_DRIFT_WARN_ONLY
# ---------------------------------------------------------------------------


def test_d14_single_project_git_resolution_error_honors_config_and_env_warn_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D14: GitResolutionError honors committed drift.warn_only and EIDOS_DRIFT_WARN_ONLY, while --no-warn-only exits 1."""
    repo = tmp_path / "d14_single"
    eidos_dir = _scaffold_clean_project(repo)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # 1. Default (warn_only=false): GitResolutionError exits 1
    res_default = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_default.exit_code == 1
    assert _parse_json(res_default)["is_clean"] is False

    # 2. Uncommitted working-tree eidos.yaml MUST NOT leak into commit-range --base run
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    res_uncommitted_cfg = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_uncommitted_cfg.exit_code == 1
    (eidos_dir / CONFIG_FILENAME).unlink()

    # 3. EIDOS_DRIFT_WARN_ONLY=1 exits 0 on GitResolutionError (both missing --base and missing/unsafe --head)
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_env_json = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_env_json.exit_code == 0, res_env_json.output
        payload = _parse_json(res_env_json)
        assert payload["is_clean"] is False
        assert "error" in payload

        res_env_rich = runner.invoke(app, ["drift", "--base", "no-such-ref"])
        assert res_env_rich.exit_code == 0, res_env_rich.output
        assert "Git Resolution Error" in res_env_rich.output

        # Missing --head and unsafe --head still honor EIDOS_DRIFT_WARN_ONLY=1
        res_bad_head = runner.invoke(app, ["drift", "--base", "main", "--head", "no-such-head", "--json"])
        assert res_bad_head.exit_code == 0, res_bad_head.output
        res_unsafe_head = runner.invoke(app, ["drift", "--base", "main", "--head", "-unsafe-ref", "--json"])
        assert res_unsafe_head.exit_code == 0, res_unsafe_head.output

        # Explicit --no-warn-only overrides EIDOS_DRIFT_WARN_ONLY=1 and exits 1
        res_cli_override = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
        assert res_cli_override.exit_code == 1
        assert _parse_json(res_cli_override)["is_clean"] is False

    # 4. Committed eidos/eidos.yaml with drift.warn_only: true exits 0 on GitResolutionError
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "enable drift.warn_only")

    res_cfg_json = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_cfg_json.exit_code == 0, res_cfg_json.output
    cfg_payload = _parse_json(res_cfg_json)
    assert cfg_payload["is_clean"] is False
    assert "error" in cfg_payload

    res_cfg_rich = runner.invoke(app, ["drift", "--base", "no-such-ref"])
    assert res_cfg_rich.exit_code == 0, res_cfg_rich.output
    assert "Git Resolution Error" in res_cfg_rich.output

    # Explicit --no-warn-only overrides eidos.yaml drift.warn_only: true -> exits 1
    res_no_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
    assert res_no_warn.exit_code == 1

    # EIDOS_DRIFT_WARN_ONLY=0 overrides eidos.yaml drift.warn_only: true -> exits 1
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "0")
        res_env_false = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_env_false.exit_code == 1


def test_d14_git_resolution_error_fails_closed_on_config_errors_and_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D14: Config validation errors, invalid env vars, non-UTF-8 config, or symlinks always fail closed (exit 1)."""
    repo = tmp_path / "d14_invalid_cfg"
    eidos_dir = _scaffold_clean_project(repo)
    monkeypatch.chdir(repo)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # 1. Committed invalid eidos.yaml fails closed even with EIDOS_DRIFT_WARN_ONLY=1
    (eidos_dir / CONFIG_FILENAME).write_text(
        "version: 1\nunknown_bad_key: true\ndrift:\n  warn_only: true\n",
        encoding="utf-8",
    )
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit invalid config")

    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_invalid_yaml = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_invalid_yaml.exit_code == 1

        # Explicit CLI --warn-only still overrides
        res_explicit_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--warn-only", "--json"])
        assert res_explicit_warn.exit_code == 0

    # 2. Valid committed eidos.yaml + invalid EIDOS_DRIFT_WARN_ONLY env value fails closed
    (eidos_dir / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit valid warn_only config")

    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "not-a-bool")
        res_bad_env = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_bad_env.exit_code == 1

    # 3. Committed non-UTF-8 eidos.yaml fails closed even with EIDOS_DRIFT_WARN_ONLY=1
    (eidos_dir / CONFIG_FILENAME).write_bytes(b"version: 1\n# \xff\xfe\n")
    _git(repo, "add", "eidos/eidos.yaml")
    _git(repo, "commit", "-m", "commit non-utf8 config")
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

    # 4. Committed symlinked eidos.yaml and symlinked portal.build.out_dir fail closed
    if os.name != "nt":
        outside = tmp_path / "outside_dir"
        outside.mkdir()
        (eidos_dir / CONFIG_FILENAME).unlink()
        (eidos_dir / CONFIG_FILENAME).symlink_to("version: 1\ndrift:\n  warn_only: true\n")
        _git(repo, "add", "eidos/eidos.yaml")
        _git(repo, "commit", "-m", "commit symlink config")
        with monkeypatch.context() as mp:
            mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
            assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

        # Symlinked portal.build.out_dir
        (eidos_dir / CONFIG_FILENAME).unlink()
        (repo / "out_link").symlink_to(outside)
        (eidos_dir / CONFIG_FILENAME).write_text(
            "version: 1\ndrift:\n  warn_only: true\nportal:\n  build:\n    out_dir: out_link/site\n",
            encoding="utf-8",
        )
        _git(repo, "add", "out_link", "eidos/eidos.yaml")
        _git(repo, "commit", "-m", "commit symlink out_dir")
        assert runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"]).exit_code == 1

        # Working-tree symlinked eidos/ fails closed in _resolve_project_cfg_warn_only
        sym_repo = tmp_path / "sym_eidos_repo"
        _init_git_repo(sym_repo)
        (outside / "eidos").mkdir()
        (outside / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
        (sym_repo / "eidos").symlink_to(outside / "eidos")
        assert drift_cmds._resolve_project_cfg_warn_only(sym_repo / "eidos", head="HEAD", uncommitted=True) is False

    # 5. Defensive unit checks for _load_head_commit_warn_only / _resolve_project_cfg_warn_only fail-closed branches
    assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos\x00bad", "HEAD") is False
    with monkeypatch.context() as mp:
        mp.setattr(drift_cmds, "resolve_cli_workspace", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
        assert drift_cmds._resolve_project_cfg_warn_only(eidos_dir, head="HEAD", uncommitted=True) is False

    with monkeypatch.context() as mp:
        calls = {"n": 0}

        def _fake_run(cmd: list[str], **kw: Any) -> subprocess.CompletedProcess[bytes]:
            calls["n"] += 1
            if cmd[1:3] == ["-c", "core.quotePath=false"] and "ls-tree" in cmd:
                if calls["n"] == 1:
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=b"040000 tree abc\teidos/eidos.yaml\x00", stderr=b""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout=b"100644 blob abc\teidos/eidos.yaml\x00", stderr=b"")
            return subprocess.CompletedProcess(cmd, 128, stdout=b"", stderr=b"show failed")

        mp.setattr(subprocess, "run", _fake_run)
        mp.setattr("eidos.vcs.snapshot._head_tree_has_symlink", lambda *a, **kw: False)
        assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos", "HEAD") is False
        assert drift_cmds._load_head_commit_warn_only(repo, repo, "eidos", "HEAD") is False


def test_d14_monorepo_route_and_multi_project_git_resolution_error_warn_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D14: Monorepo route_git_diff_workspaces and multi-project loop GitResolutionError honor config/env warn_only."""
    mono = tmp_path / "d14_mono"
    _init_git_repo(mono)
    ed_a = _scaffold_clean_project(mono / "packages" / "a", sys_id="SYS-A", title="Pkg A", with_git=False)
    ed_b = _scaffold_clean_project(mono / "packages" / "b", sys_id="SYS-B", title="Pkg B", with_git=False)
    (ed_a / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init mono with partial warn_only")
    monkeypatch.chdir(mono)
    monkeypatch.delenv("EIDOS_DRIFT_WARN_ONLY", raising=False)

    # Site 1 (route_git_diff_workspaces): only pkg A has warn_only=true -> pkg B requires exit 1
    res_partial = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_partial.exit_code == 1

    # Site 1: EIDOS_DRIFT_WARN_ONLY=1 covers both valid sub-projects -> exits 0
    with monkeypatch.context() as mp:
        mp.setenv("EIDOS_DRIFT_WARN_ONLY", "1")
        res_mono_env = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
        assert res_mono_env.exit_code == 0, res_mono_env.output
        assert _parse_json(res_mono_env)["is_clean"] is False

    # Site 1: both pkg A and pkg B commit drift.warn_only: true -> exits 0 (and --no-warn-only exits 1)
    (ed_b / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
    _git(mono, "add", "packages/b/eidos/eidos.yaml")
    _git(mono, "commit", "-m", "enable warn_only on pkg b")

    res_both_cfg = runner.invoke(app, ["drift", "--base", "no-such-ref", "--json"])
    assert res_both_cfg.exit_code == 0, res_both_cfg.output
    assert _parse_json(res_both_cfg)["is_clean"] is False

    res_both_no_warn = runner.invoke(app, ["drift", "--base", "no-such-ref", "--no-warn-only", "--json"])
    assert res_both_no_warn.exit_code == 1

    # Site 2 (multi-project loop _evaluate_project_drift raises GitResolutionError on pkg b in --uncommitted mode)
    orig_eval = drift_cmds._evaluate_project_drift

    def _boom_on_b(ed: Path, **kw: Any) -> Any:
        if ed.as_posix().endswith("packages/b/eidos"):
            raise GitResolutionError("simulated pkg-b git failure")
        return orig_eval(ed, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(drift_cmds, "_evaluate_project_drift", _boom_on_b)

        # pkg b working-tree config has warn_only: true -> exits 0
        res_mp_ok = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mp_ok.exit_code == 0, res_mp_ok.output
        mp_data = _parse_json(res_mp_ok)
        assert mp_data["is_clean"] is False
        assert any(p.get("error") == "simulated pkg-b git failure" for p in mp_data["monorepo_projects"])

        # Explicit --no-warn-only -> exits 1
        res_mp_no_warn = runner.invoke(app, ["drift", "--uncommitted", "--no-warn-only", "--json"])
        assert res_mp_no_warn.exit_code == 1

        # Invalid working-tree config in pkg b -> fails closed with exit 1
        (ed_b / CONFIG_FILENAME).write_text("version: 1\nbad_uncommitted_key: 1\n", encoding="utf-8")
        res_mp_bad_cfg = runner.invoke(app, ["drift", "--uncommitted", "--json"])
        assert res_mp_bad_cfg.exit_code == 1


# ---------------------------------------------------------------------------
# D15: `eidos config init -p <dir>` rejects uninitialized dirs without orphaned eidos.yaml
# ---------------------------------------------------------------------------


def test_d15_config_init_uninitialized_dirs_fail_cleanly_without_orphaned_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D15: config init -p <uninit_subproject> and -p . fail cleanly with eidos-dir missing error and write nothing."""
    # 1. Git monorepo with initialized root eidos/ and uninitialized packages/svc/
    mono = tmp_path / "d15_mono"
    _scaffold_clean_project(mono, sys_id="SYS-MONO", title="Mono")
    svc_dir = mono / "packages" / "svc"
    svc_dir.mkdir(parents=True)
    (svc_dir / "pyproject.toml").write_text('[project]\nname = "svc"\n', encoding="utf-8")
    monkeypatch.chdir(mono)

    res_sub = runner.invoke(app, ["config", "init", "-p", "packages/svc", "--json"])
    assert res_sub.exit_code == 1
    sub_err = _parse_json(res_sub)["error"]
    assert "does not exist" in sub_err
    assert "Run 'eidos init' first." in sub_err
    assert "eidos" in sub_err
    assert not (svc_dir / CONFIG_FILENAME).exists()
    assert not (mono / "eidos" / CONFIG_FILENAME).exists()

    # Global -p behaves identically
    res_global_sub = runner.invoke(app, ["-p", "packages/svc", "config", "init", "--json"])
    assert res_global_sub.exit_code == 1
    assert "Run 'eidos init' first." in _parse_json(res_global_sub)["error"]
    assert not (svc_dir / CONFIG_FILENAME).exists()

    # 2. Empty non-git directory with `-p .`
    empty_nongit = tmp_path / "d15_empty_nongit"
    empty_nongit.mkdir()
    monkeypatch.chdir(empty_nongit)

    res_dot_json = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_dot_json.exit_code == 1
    dot_err = _parse_json(res_dot_json)["error"]
    assert "does not exist" in dot_err
    assert "Run 'eidos init' first." in dot_err
    assert not (empty_nongit / CONFIG_FILENAME).exists()

    res_dot_rich = runner.invoke(app, ["config", "init", "-p", "."])
    assert res_dot_rich.exit_code == 1
    assert "Run 'eidos init' first." in res_dot_rich.output
    assert not (empty_nongit / CONFIG_FILENAME).exists()

    # 3. Uninitialized directory with unrelated specs/ and .spec/ folders (no Eidos markers)
    unrelated_dir = tmp_path / "d15_unrelated"
    (unrelated_dir / "specs").mkdir(parents=True)
    (unrelated_dir / "specs" / "openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    (unrelated_dir / ".spec").mkdir(parents=True)
    (unrelated_dir / ".spec" / "notes.md").write_text("# plain notes\n", encoding="utf-8")
    res_unrel = runner.invoke(app, ["config", "init", "-p", str(unrelated_dir), "--json"])
    assert res_unrel.exit_code == 1
    assert not (unrelated_dir / CONFIG_FILENAME).exists()
    assert not (unrelated_dir / "specs" / CONFIG_FILENAME).exists()
    assert not (unrelated_dir / ".spec" / CONFIG_FILENAME).exists()

    # 4. Positive controls: initialized subproject, custom spec dir, .spec/, specs/, empty eidos/ dir
    ok, msg, _ = init_repository(svc_dir, title="Svc")
    assert ok, msg
    res_svc_ok = runner.invoke(app, ["config", "init", "-p", str(svc_dir), "--json"])
    assert res_svc_ok.exit_code == 0, res_svc_ok.output
    assert (svc_dir / "eidos" / CONFIG_FILENAME).is_file()
    assert not (svc_dir / CONFIG_FILENAME).exists()

    custom_specs = tmp_path / "d15_custom_specs"
    custom_specs.mkdir()
    (custom_specs / "system.md").write_text(
        "---\ntype: product/system\nid: SYS-CUSTOM\ntitle: Custom\nstatus: active\n---\n# Custom\n",
        encoding="utf-8",
    )
    res_custom_ok = runner.invoke(app, ["config", "init", "-p", str(custom_specs), "--json"])
    assert res_custom_ok.exit_code == 0, res_custom_ok.output
    assert (custom_specs / CONFIG_FILENAME).is_file()

    # Empty dir named `eidos` (not a git repo) with `-p .` succeeds inside eidos/
    plain_eidos_dir = tmp_path / "d15_plain_holder" / "eidos"
    plain_eidos_dir.mkdir(parents=True)
    monkeypatch.chdir(plain_eidos_dir)
    res_eidos_dot = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_eidos_dot.exit_code == 0, res_eidos_dot.output
    assert (plain_eidos_dir / CONFIG_FILENAME).is_file()

    # Uninitialized git repo literally named `eidos` with `-p .` still fails closed
    repo_named_eidos = tmp_path / "d15_repo_holder" / "eidos"
    _init_git_repo(repo_named_eidos)
    monkeypatch.chdir(repo_named_eidos)
    res_named_git = runner.invoke(app, ["config", "init", "-p", ".", "--json"])
    assert res_named_git.exit_code == 1
    assert not (repo_named_eidos / CONFIG_FILENAME).exists()


# ---------------------------------------------------------------------------
# D18: Unreadable/corrupt spec & delta fail-closed + accurate rejected delta status JSON
# ---------------------------------------------------------------------------


@_SKIP_POSIX_CHMOD
def test_d18_spec_show_and_delta_fail_closed_on_unreadable_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D18.1 & D18.2: chmod 000 living spec / SpecDelta fail closed with real read errors."""
    repo = tmp_path / "d18_unreadable"
    eidos_dir = _scaffold_clean_project(repo, with_git=False)
    monkeypatch.chdir(repo)

    sys_file = eidos_dir / "system.md"
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    dlt_file = deltas_dir / "dlt-2026-001.md"
    dlt_file.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Demo\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\n"
        "mutations:\n  - operation: add\n    target: CMP-NONE\n    details: test\n---\n# Demo\n",
        encoding="utf-8",
    )

    os.chmod(sys_file, 0o000)
    os.chmod(dlt_file, 0o000)
    try:
        res_spec = runner.invoke(app, ["spec", "show", "eidos/system.md"])
        assert res_spec.exit_code == 1, f"Expected exit 1 on unreadable spec, got 0:\n{res_spec.output}"
        assert "Type: unknown" not in res_spec.output
        assert "permission denied" in res_spec.output.lower() or "failed to read" in res_spec.output.lower()

        res_dlt_show = runner.invoke(app, ["delta", "show", "eidos/deltas/dlt-2026-001.md", "--json"])
        assert res_dlt_show.exit_code == 1
        show_err = _parse_json(res_dlt_show)["error"]
        assert "living specification" not in show_err.lower()
        assert "permission denied" in show_err.lower() or "failed to read" in show_err.lower()

        res_dlt_status = runner.invoke(app, ["delta", "status", "eidos/deltas/dlt-2026-001.md", "--json"])
        assert res_dlt_status.exit_code == 1
        status_err = _parse_json(res_dlt_status)["error"]
        assert "living specification" not in status_err.lower()
        assert "permission denied" in status_err.lower() or "failed to read" in status_err.lower()
    finally:
        os.chmod(sys_file, 0o644)
        os.chmod(dlt_file, 0o644)


def test_d18_corrupt_spec_unknown_delta_and_rejected_status_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D18.1, D18.2 & D18.3: Corrupt specs/deltas fail closed and rejected delta status preserves actual on-disk status."""
    repo = tmp_path / "d18_corrupt_and_status"
    eidos_dir = _scaffold_clean_project(repo, with_git=False)
    monkeypatch.chdir(repo)

    # 1. Corrupt YAML frontmatter & invalid UTF-8 fail closed in `spec show`
    bad_spec = eidos_dir / "architecture" / "containers" / "broken.md"
    bad_spec.write_text("---\n: [broken yaml\n---\n# Broken\n", encoding="utf-8")
    res_bad_spec = runner.invoke(app, ["spec", "show", str(bad_spec), "-p", str(eidos_dir)])
    assert res_bad_spec.exit_code == 1
    assert "parse error" in res_bad_spec.output.lower()

    non_utf8_spec = eidos_dir / "architecture" / "containers" / "bin.md"
    non_utf8_spec.write_bytes(b"\xff\xfe\x00invalid")
    res_bin_spec = runner.invoke(app, ["spec", "show", str(non_utf8_spec), "-p", str(eidos_dir)])
    assert res_bin_spec.exit_code == 1
    assert "utf-8" in res_bin_spec.output.lower()

    # 2. Corrupt & missing-type deltas fail closed without misclassifying as living specification (unknown)
    deltas_dir = eidos_dir / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    bad_delta = deltas_dir / "dlt-2026-002.md"
    bad_delta.write_text("---\n: [invalid\n---\n# Bad Delta\n", encoding="utf-8")
    res_bad_dlt = runner.invoke(app, ["delta", "show", str(bad_delta), "-p", str(eidos_dir), "--json"])
    assert res_bad_dlt.exit_code == 1
    bad_dlt_err = _parse_json(res_bad_dlt)["error"]
    assert "living specification" not in bad_dlt_err.lower()
    assert "parse error" in bad_dlt_err.lower()

    notype_delta = deltas_dir / "dlt-2026-003.md"
    notype_delta.write_text("---\nid: DLT-2026-003\ntitle: No Type\n---\n# Missing Type\n", encoding="utf-8")
    res_notype_dlt = runner.invoke(app, ["delta", "show", str(notype_delta), "-p", str(eidos_dir), "--json"])
    assert res_notype_dlt.exit_code == 1
    notype_err = _parse_json(res_notype_dlt)["error"]
    assert "living specification" not in notype_err.lower()
    assert "unrecognized specification type" in notype_err.lower()

    # Positive control: genuine living spec still reports living specification redirect
    res_living = runner.invoke(app, ["delta", "show", "SYS-DEMO", "-p", str(eidos_dir), "--json"])
    assert res_living.exit_code == 1
    assert "living specification (product/system)" in _parse_json(res_living)["error"]

    # 3. Rejected `delta status <ID> applied --json` reports actual on-disk status + requested_status
    unverified_delta = deltas_dir / "dlt-2026-001.md"
    unverified_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Unverified\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\n"
        "mutations:\n  - operation: add\n    target: CMP-MISSING\n    details: Not created yet\n---\n# Unverified\n",
        encoding="utf-8",
    )

    res_rej = runner.invoke(app, ["delta", "status", "DLT-2026-001", "applied", "-p", str(eidos_dir), "--json"])
    assert res_rej.exit_code == 1
    rej_payload = _parse_json(res_rej)
    assert rej_payload["success"] is False
    assert rej_payload["previous_status"] == "proposed"
    assert rej_payload["status"] == "proposed"
    assert rej_payload["requested_status"] == "applied"

    # Invalid status value reports status=None and requested_status="bogus"
    res_bogus = runner.invoke(app, ["delta", "status", "DLT-2026-001", "BOGUS", "-p", str(eidos_dir), "--json"])
    assert res_bogus.exit_code == 1
    bogus_payload = _parse_json(res_bogus)
    assert bogus_payload["success"] is False
    assert bogus_payload["previous_status"] is None
    assert bogus_payload["status"] is None
    assert bogus_payload["requested_status"] == "bogus"

    # Valid transition reports new status and omits requested_status
    res_ok = runner.invoke(app, ["delta", "status", "DLT-2026-001", "in_review", "-p", str(eidos_dir), "--json"])
    assert res_ok.exit_code == 0, res_ok.output
    ok_payload = _parse_json(res_ok)
    assert ok_payload["success"] is True
    assert ok_payload["previous_status"] == "proposed"
    assert ok_payload["status"] == "in_review"
    assert "requested_status" not in ok_payload


# ---------------------------------------------------------------------------
# D19: `eidos validate` supports `-p` / `--path` parity and rejects conflicts
# ---------------------------------------------------------------------------


def test_d19_validate_path_option_parity_and_conflict_rejection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-CLI-VALIDATE-PATH-AND-PORTAL-SAFE-EXPORT (D19): validate supports -p/--path, global -p, positional, default, override precedence, and conflict rejection."""
    # 1. Single-project repo: all 4 valid invocations succeed; positional + --path fails closed
    single = tmp_path / "d19_single"
    _scaffold_clean_project(single, with_git=False)
    monkeypatch.chdir(single)

    for argv in (
        ["validate", "-p", "eidos", "--json"],
        ["validate", "--path", "eidos", "--json"],
        ["-p", "eidos", "validate", "--json"],
        ["validate", "eidos", "--json"],
        ["validate", "--json"],
    ):
        res = runner.invoke(app, argv)
        assert res.exit_code == 0, f"{argv} failed:\n{res.output}"
        data = _parse_json(res)
        assert data["is_clean"] is True
        assert data["total_docs"] >= 3

    # Conflicting positional + --path/-p fails closed in both JSON and Rich modes
    res_conflict_json = runner.invoke(app, ["validate", "eidos", "-p", "eidos", "--json"])
    assert res_conflict_json.exit_code == 1
    conflict_payload = _parse_json(res_conflict_json)
    assert conflict_payload["is_clean"] is False
    assert "cannot combine" in conflict_payload["error"].lower()

    res_conflict_rich = runner.invoke(app, ["validate", "eidos", "--path", "other"])
    assert res_conflict_rich.exit_code == 1
    assert "cannot combine" in res_conflict_rich.output.lower()

    # 2. Hybrid monorepo: root eidos/ (clean), packages/api/eidos (broken), packages/billing/eidos (clean)
    mono = tmp_path / "d19_mono"
    _init_git_repo(mono)
    _scaffold_clean_project(mono, sys_id="SYS-ROOT", title="Root", with_git=False)
    api_ed = _scaffold_clean_project(mono / "packages" / "api", sys_id="SYS-API", title="API", with_git=False)
    _scaffold_clean_project(mono / "packages" / "billing", sys_id="SYS-BILL", title="Billing", with_git=False)

    # Break packages/api/eidos/system.md
    (api_ed / "system.md").write_text(
        "---\ntype: product/system\nid: BAD_ID\ntitle: Broken API\nstatus: active\n---\n# Broken\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(mono)

    # Default `eidos validate --json` aggregates all 3 projects and fails due to broken api
    res_all = runner.invoke(app, ["validate", "--json"])
    assert res_all.exit_code == 1
    all_payload = _parse_json(res_all)
    assert "monorepo_projects" in all_payload
    assert len(all_payload["monorepo_projects"]) == 3

    # `eidos validate -p eidos --json` scopes strictly to root eidos (clean!)
    res_root_p = runner.invoke(app, ["validate", "-p", "eidos", "--json"])
    assert res_root_p.exit_code == 0, res_root_p.output
    root_payload = _parse_json(res_root_p)
    assert root_payload["is_clean"] is True
    assert "monorepo_projects" not in root_payload

    # `eidos validate -p packages/api/eidos --json` scopes strictly to broken api -> exits 1
    res_api_p = runner.invoke(app, ["validate", "-p", "packages/api/eidos", "--json"])
    assert res_api_p.exit_code == 1
    api_payload = _parse_json(res_api_p)
    assert api_payload["is_clean"] is False
    assert "monorepo_projects" not in api_payload

    # `eidos -p packages/api/eidos validate --json` uses global -p -> exits 1
    res_global_api = runner.invoke(app, ["-p", "packages/api/eidos", "validate", "--json"])
    assert res_global_api.exit_code == 1
    assert _parse_json(res_global_api)["is_clean"] is False

    # Subcommand `-p` overrides global `-p` (api broken, billing clean -> exits 0!)
    res_sub_override = runner.invoke(
        app,
        ["-p", "packages/api/eidos", "validate", "-p", "packages/billing/eidos", "--json"],
    )
    assert res_sub_override.exit_code == 0, res_sub_override.output
    sub_ov_payload = _parse_json(res_sub_override)
    assert sub_ov_payload["is_clean"] is True
    assert "monorepo_projects" not in sub_ov_payload

    # Positional overrides global `-p` (api broken, billing clean -> exits 0!)
    res_pos_override = runner.invoke(
        app,
        ["-p", "packages/api/eidos", "validate", "packages/billing/eidos", "--json"],
    )
    assert res_pos_override.exit_code == 0, res_pos_override.output
    assert _parse_json(res_pos_override)["is_clean"] is True

    # 3. Rootless monorepo with a single nested sub-project auto-routes `eidos validate --json` cleanly
    single_nested = tmp_path / "d19_single_nested"
    _init_git_repo(single_nested)
    _scaffold_clean_project(single_nested / "services" / "solo", sys_id="SYS-SOLO", title="Solo", with_git=False)
    monkeypatch.chdir(single_nested)
    res_solo = runner.invoke(app, ["validate", "--json"])
    assert res_solo.exit_code == 0, res_solo.output
    solo_payload = _parse_json(res_solo)
    assert solo_payload["is_clean"] is True
    assert "monorepo_projects" not in solo_payload


def test_d11_spec_create_cli_renders_clean_warning_without_raw_python_stackline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wave F D11: CLI spec create captures create_spec UserWarning into clean Rich warning output without Python stacklines."""
    repo = tmp_path / "d11_cli_warn"
    repo.mkdir()
    monkeypatch.chdir(repo)
    res_init = runner.invoke(app, ["init", "--title", "Demo App", "--no-agents-md"])
    assert res_init.exit_code == 0, res_init.output

    res_create = runner.invoke(app, ["spec", "create", "capability", "CAP-CHECKOUT", "--title", "Checkout"])
    assert res_create.exit_code == 0, res_create.output
    assert "Warning:" in res_create.output
    assert "DOM-DEMO-APP" in res_create.output
    assert "UserWarning:" not in res_create.output
