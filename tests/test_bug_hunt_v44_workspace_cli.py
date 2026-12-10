"""Regression tests for Track 1 Bug Hunt v4.4 (Workspace, Config & CLI — Bugs 1-5)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import eidos.cli.drift_commands as drift_cmd_mod
from eidos.cli._shared import resolve_cli_eidos_dir, resolve_cli_repo_root
from eidos.cli.main import app
from eidos.cli.spec_commands import _load_validate_repo_config
from eidos.core.index.graph.graph_index import _INDEX_INSTANCES
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.workspace.config import CONFIG_FILENAME
from eidos.core.workspace.project import (
    atomic_write_bytes,
    check_not_symlink,
    load_project,
)
from eidos.core.workspace.project_paths import match_path_pattern

runner = CliRunner()


def _close_index_singletons() -> None:
    for inst in list(_INDEX_INSTANCES.values()):
        inst.close()
    _INDEX_INSTANCES.clear()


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


def _write_minimal_eidos(eidos_dir: Path, *, system_id: str = "SYS-DEMO", title: str = "Demo System") -> None:
    eidos_dir.mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        f"---\ntype: product/system\nid: {system_id}\ntitle: {title}\nstatus: active\narchetypes: [service]\n---\n= {title}\n",
        encoding="utf-8",
    )
    arch_dir = eidos_dir / "architecture"
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / "system-architecture.adoc").write_text(
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo Architecture\nstatus: active\nc4_context:\n  actors: []\n---\n= Architecture\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# Bug 1: load_project, doctor, drift, validate, spec discover preserve symlinks
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_01_load_project_rejects_symlinked_eidos_and_preserves_valid_ancestors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 1: load_project keeps raw eidos_dir unresolved for config checks and never jumps repo_root outside."""
    outside = tmp_path / "outside_proj"
    outside_eidos = outside / "eidos"
    _write_minimal_eidos(outside_eidos, system_id="SYS-OUT", title="Outside")
    (outside_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n",
        encoding="utf-8",
    )

    # 1. External symlink: repo_ext/eidos -> outside/eidos
    repo_ext = tmp_path / "repo_ext"
    _init_git_repo(repo_ext)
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
    repo_int = tmp_path / "repo_int"
    _init_git_repo(repo_int)
    real_eidos = repo_int / "real_eidos"
    _write_minimal_eidos(real_eidos)
    (real_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n",
        encoding="utf-8",
    )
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
    repo_anc = tmp_path / "repo_anc"
    _init_git_repo(repo_anc)
    _write_minimal_eidos(repo_anc / "eidos")
    (repo_anc / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    (repo_anc / "sub").symlink_to(outside)

    proj_anc = load_project(eidos_dir=repo_anc / "sub" / "eidos")
    assert proj_anc.repo_root == repo_anc.resolve()
    assert proj_anc.repo_config.drift.warn_only is False

    proj_dotdot = load_project(eidos_dir=repo_anc / "sub" / ".." / "eidos", repo_root=repo_anc)
    assert proj_dotdot.repo_root == repo_anc.resolve()
    assert proj_dotdot.repo_config.drift.strict is False

    # 4. Symlink loop: repo_loop/eidos -> repo_loop/eidos (fails closed cleanly without ELOOP crash)
    repo_loop = tmp_path / "repo_loop"
    _init_git_repo(repo_loop)
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    for proj in (
        load_project(eidos_dir=repo_loop / "eidos"),
        load_project(repo_root=repo_loop),
    ):
        assert proj.repo_root == repo_loop.resolve()
        assert proj.repo_config.drift.warn_only is False

    # 5. Positive controls: normal repo, symlinked mount parent (explicit repo_root), and symlinked HOME/TMPDIR/cwd
    real_mount = tmp_path / "real_mount"
    mnt_link = tmp_path / "mnt_link"
    real_mount.mkdir()
    mnt_link.symlink_to(real_mount)
    valid_repo = real_mount / "valid_service"
    _write_minimal_eidos(valid_repo / "eidos", system_id="SYS-VALID")
    (valid_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")

    proj_mnt = load_project(repo_root=mnt_link / "valid_service", eidos_dir=Path("eidos"))
    assert proj_mnt.repo_config.drift.strict is True
    assert proj_mnt.system_id == "SYS-VALID"

    # Symlinked HOME
    real_home = tmp_path / "real_home"
    sym_home = tmp_path / "sym_home"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    home_repo = real_home / "home_proj"
    _write_minimal_eidos(home_repo / "eidos")
    (home_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    monkeypatch.setenv("HOME", str(sym_home))
    proj_home = load_project(eidos_dir=sym_home / "home_proj" / "eidos")
    assert proj_home.repo_config.drift.strict is True

    # Symlinked TMPDIR
    real_tmp = tmp_path / "real_tmp"
    sym_tmp = tmp_path / "sym_tmp"
    real_tmp.mkdir()
    sym_tmp.symlink_to(real_tmp)
    tmp_repo = real_tmp / "tmp_proj"
    _write_minimal_eidos(tmp_repo / "eidos")
    (tmp_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    proj_tmp = load_project(eidos_dir=sym_tmp / "tmp_proj" / "eidos")
    assert proj_tmp.repo_config.drift.strict is True


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_01_doctor_cli_rejects_symlinked_eidos_and_loop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 1: eidos doctor preserves symlinked eidos_dir for config checks and keeps repo_root inside the repo."""
    outside = tmp_path / "outside_doc"
    outside_eidos = outside / "eidos"
    _write_minimal_eidos(outside_eidos)
    (outside_eidos / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")

    # 1. External symlink: repo_ext/eidos -> outside/eidos
    repo_ext = tmp_path / "doc_repo_ext"
    _init_git_repo(repo_ext)
    (repo_ext / "eidos").symlink_to(outside_eidos)

    # 2. Internal symlink: repo_int/eidos -> repo_int/real_eidos
    repo_int = tmp_path / "doc_repo_int"
    _init_git_repo(repo_int)
    _write_minimal_eidos(repo_int / "real_eidos")
    (repo_int / "real_eidos" / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    # 3. Symlink loop: repo_loop/eidos -> repo_loop/eidos
    repo_loop = tmp_path / "doc_repo_loop"
    _init_git_repo(repo_loop)
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    try:
        for target_arg, expected_repo in (
            (repo_ext / "eidos", repo_ext),
            (repo_ext, repo_ext),
            (repo_int / "eidos", repo_int),
            (repo_loop / "eidos", repo_loop),
        ):
            res = runner.invoke(app, ["doctor", "--path", str(target_arg), "--json"])
            assert res.exit_code == 1, f"Expected exit 1 for {target_arg}: {res.output}"
            payload = json.loads(res.stdout)
            assert payload["healthy"] is False
            assert payload["checks"]["repo_config"]["ok"] is False
            assert payload["checks"]["repo_config"]["status"] == "invalid"
            assert any("symbolic link" in e.lower() for e in payload["checks"]["repo_config"]["errors"])
            assert Path(payload["checks"]["git_repository"]["repo_root"]).resolve() == expected_repo.resolve()

        # Must not have written index.db through the external symlink
        assert not (outside_eidos / ".cache" / "index.db").exists()

        # Positive control: valid non-symlink repo under symlinked cwd passes config check
        real_cwd = tmp_path / "doc_real_cwd"
        sym_cwd = tmp_path / "doc_sym_cwd"
        _init_git_repo(real_cwd)
        _write_minimal_eidos(real_cwd / "eidos")
        (real_cwd / "eidos" / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
        sym_cwd.symlink_to(real_cwd)
        monkeypatch.chdir(sym_cwd)
        res_ok = runner.invoke(app, ["doctor", "--path", "eidos", "--json"])
        payload_ok = json.loads(res_ok.stdout)
        assert payload_ok["checks"]["repo_config"]["ok"] is True
        assert payload_ok["checks"]["repo_config"]["status"] == "valid"
    finally:
        _close_index_singletons()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_01_drift_cli_refuses_warn_only_from_symlinked_eidos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 1: eidos drift keeps eidos_dir unresolved for config loading, never honoring warn_only via symlink."""
    outside = tmp_path / "outside_drift"
    outside_eidos = outside / "eidos"
    _write_minimal_eidos(outside_eidos)
    (outside_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n",
        encoding="utf-8",
    )

    # 1. External symlink + uncommitted structural code change
    repo_ext = tmp_path / "drift_repo_ext"
    _init_git_repo(repo_ext)
    (repo_ext / "src").mkdir()
    (repo_ext / "src" / "app.py").write_text("def hello() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo_ext, "add", ".")
    _git(repo_ext, "commit", "-m", "init")
    (repo_ext / "eidos").symlink_to(outside_eidos)
    (repo_ext / "src" / "app.py").write_text(
        "def hello() -> int:\n    return 1\n\ndef added_api() -> int:\n    return 2\n",
        encoding="utf-8",
    )

    # 2. Internal symlink + uncommitted structural code change
    repo_int = tmp_path / "drift_repo_int"
    _init_git_repo(repo_int)
    _write_minimal_eidos(repo_int / "real_eidos")
    (repo_int / "real_eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n",
        encoding="utf-8",
    )
    (repo_int / "src").mkdir()
    (repo_int / "src" / "app.py").write_text("def hello() -> int:\n    return 1\n", encoding="utf-8")
    _git(repo_int, "add", ".")
    _git(repo_int, "commit", "-m", "init")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")
    (repo_int / "src" / "app.py").write_text(
        "def hello() -> int:\n    return 1\n\ndef added_api() -> int:\n    return 2\n",
        encoding="utf-8",
    )

    try:
        # Spy on detect_drift arguments to confirm unresolved eidos_dir and non-escaped repo_root are passed
        captured: list[dict[str, Any]] = []
        orig_detect_drift = drift_cmd_mod.detect_drift

        def _spy_detect_drift(**kwargs: Any) -> Any:
            captured.append(kwargs)
            return orig_detect_drift(**kwargs)

        monkeypatch.setattr(drift_cmd_mod, "detect_drift", _spy_detect_drift)

        res_ext = runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_ext / "eidos"), "--json"])
        assert res_ext.exit_code == 1, res_ext.output
        assert json.loads(res_ext.stdout)["is_clean"] is False
        assert captured[-1]["repo_root"] == repo_ext.resolve()
        assert captured[-1]["eidos_dir"] == repo_ext / "eidos"
        assert captured[-1]["eidos_dir"].is_symlink()

        res_int = runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_int / "eidos"), "--json"])
        assert res_int.exit_code == 1, res_int.output
        assert json.loads(res_int.stdout)["is_clean"] is False
        assert captured[-1]["repo_root"] == repo_int.resolve()
        assert captured[-1]["eidos_dir"] == repo_int / "eidos"
        assert captured[-1]["eidos_dir"].is_symlink()

        # Positive control: real non-symlink eidos/eidos.yaml with warn_only: true still exits 0
        repo_ok = tmp_path / "drift_repo_ok"
        _init_git_repo(repo_ok)
        _write_minimal_eidos(repo_ok / "eidos")
        (repo_ok / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")
        (repo_ok / "src").mkdir()
        (repo_ok / "src" / "app.py").write_text("def a() -> int:\n    return 1\n", encoding="utf-8")
        _git(repo_ok, "add", ".")
        _git(repo_ok, "commit", "-m", "init")
        (repo_ok / "src" / "app.py").write_text(
            "def a() -> int:\n    return 1\n\ndef b() -> int:\n    return 2\n",
            encoding="utf-8",
        )
        res_ok = runner.invoke(app, ["drift", "--uncommitted", "-p", str(repo_ok / "eidos"), "--json"])
        assert res_ok.exit_code == 0, res_ok.output
    finally:
        _close_index_singletons()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_01_validate_and_spec_discover_reject_symlinked_eidos(tmp_path: Path) -> None:
    """Bug 1: eidos validate and eidos spec discover fail closed on external, internal, and looping eidos/ symlinks."""
    outside = tmp_path / "outside_spec"
    outside_eidos = outside / "eidos"
    _write_minimal_eidos(outside_eidos)
    (outside_eidos / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )

    repo_ext = tmp_path / "spec_repo_ext"
    _init_git_repo(repo_ext)
    (repo_ext / "eidos").symlink_to(outside_eidos)

    repo_int = tmp_path / "spec_repo_int"
    _init_git_repo(repo_int)
    _write_minimal_eidos(repo_int / "real_eidos")
    (repo_int / "real_eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    repo_anc = tmp_path / "spec_repo_anc"
    _init_git_repo(repo_anc)
    (repo_anc / "sub").symlink_to(outside)

    repo_loop = tmp_path / "spec_repo_loop"
    _init_git_repo(repo_loop)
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
        res_v = runner.invoke(app, ["validate", str(val_target), "--json"])
        assert res_v.exit_code == 1, f"Expected exit 1 for validate {val_target}: {res_v.output}"
        payload_v = json.loads(res_v.stdout)
        assert payload_v["is_clean"] is False

    # 3. Positive control: real subdir repo/eidos/architecture still loads repo/eidos/eidos.yaml
    repo_valid = tmp_path / "spec_repo_valid"
    _init_git_repo(repo_valid)
    _write_minimal_eidos(repo_valid / "eidos")
    (repo_valid / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )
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
        res_d = runner.invoke(app, ["spec", "discover", "-p", str(disc_target), "--json"])
        assert res_d.exit_code == 1, f"Expected exit 1 for spec discover {disc_target}: {res_d.output}"
        payload_d = json.loads(res_d.stdout)
        assert "symbolic link" in payload_d.get("error", "").lower()

    # 5. Positive control: valid repo succeeds in spec discover
    (repo_valid / "src").mkdir()
    (repo_valid / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    res_d_ok = runner.invoke(app, ["spec", "discover", "-p", str(repo_valid / "eidos"), "--json"])
    assert res_d_ok.exit_code == 0, res_d_ok.output
    assert Path(json.loads(res_d_ok.stdout)["repo_root"]).resolve() == repo_valid.resolve()


# ---------------------------------------------------------------------------
# Bug 2: check_not_symlink and atomic_write_bytes reject relative ./tmp|var|etc
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
@pytest.mark.parametrize("dir_name", ["tmp", "var", "etc"])
def test_bug_02_check_not_symlink_and_atomic_write_reject_relative_tmp_var_etc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dir_name: str
) -> None:
    """Bug 2: Relative ./tmp, ./var, ./etc symlinks cannot bypass check_not_symlink or atomic_write_bytes."""
    ws = tmp_path / f"ws_rel_{dir_name}"
    outside = tmp_path / f"outside_rel_{dir_name}"
    ws.mkdir()
    outside.mkdir()
    (ws / dir_name).symlink_to(outside)

    monkeypatch.chdir(ws)

    # Nested and direct relative paths under ./tmp|var|etc symlink must fail closed
    with pytest.raises(ValueError, match="symlink"):
        check_not_symlink(Path(dir_name) / "sub" / "file.txt")
    with pytest.raises(FileExistsError, match="symlink"):
        check_not_symlink(Path(dir_name) / "file.txt", error_cls=FileExistsError)

    with pytest.raises(ValueError, match="symlink"):
        atomic_write_bytes(Path(dir_name) / "escaped.txt", b"should not write")
    with pytest.raises(ValueError, match="symlink"):
        atomic_write_bytes(Path(dir_name) / "sub" / "escaped.txt", b"should not write")

    assert list(outside.iterdir()) == []

    # Positive controls: real non-symlink relative ./tmp|var|etc and real absolute path under tmp_path succeed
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


# ---------------------------------------------------------------------------
# Bug 3: resolve_cli_eidos_dir returns target_path / ".spec" with precedence
# ---------------------------------------------------------------------------


def test_bug_03_resolve_cli_eidos_dir_handles_dot_spec_and_precedence(tmp_path: Path) -> None:
    """Bug 3: resolve_cli_eidos_dir returns <target>/.spec with eidos/ > .spec/ > specs/ > .git precedence."""
    # 1. Git repo with initialized .spec/
    dot_git = tmp_path / "dot_spec_git"
    _init_git_repo(dot_git)
    _write_minimal_eidos(dot_git / ".spec", system_id="SYS-DOTSPEC", title="Dot Spec System")
    assert resolve_cli_eidos_dir(dot_git) == dot_git / ".spec"
    assert resolve_cli_repo_root(dot_git / ".spec") == dot_git.resolve()

    # End-to-end CLI commands route cleanly to <repo>/.spec
    res_val = runner.invoke(app, ["validate", str(dot_git), "--json"])
    assert res_val.exit_code == 0, res_val.output
    val_payload = json.loads(res_val.stdout)
    assert val_payload["is_clean"] is True
    assert val_payload["total_docs"] == 2

    res_cfg = runner.invoke(app, ["-p", str(dot_git), "config", "init", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert (dot_git / ".spec" / CONFIG_FILENAME).is_file()
    assert not (dot_git / CONFIG_FILENAME).exists()

    try:
        res_doc = runner.invoke(app, ["doctor", "-p", str(dot_git), "--json"])
        doc_payload = json.loads(res_doc.stdout)
        assert doc_payload["checks"]["living_specs"]["exists"] is True
        assert doc_payload["checks"]["living_specs"]["valid"] is True
        assert doc_payload["checks"]["repo_config"]["status"] == "valid"
    finally:
        _close_index_singletons()

    # 2. Non-git directory with Eidos .spec/ markers or eidos.yaml -> returns .spec/,
    #    whereas unrelated/empty .spec/ MUST NOT hijack resolve_cli_eidos_dir (Finding 3)
    dot_nongit = tmp_path / "dot_spec_nongit"
    _write_minimal_eidos(dot_nongit / ".spec")
    assert resolve_cli_eidos_dir(dot_nongit) == dot_nongit / ".spec"

    dot_nongit_cfg = tmp_path / "dot_spec_nongit_cfg"
    (dot_nongit_cfg / ".spec").mkdir(parents=True)
    (dot_nongit_cfg / ".spec" / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
    assert resolve_cli_eidos_dir(dot_nongit_cfg) == dot_nongit_cfg / ".spec"

    dot_empty = tmp_path / "dot_spec_empty"
    (dot_empty / ".spec").mkdir(parents=True)
    assert resolve_cli_eidos_dir(dot_empty) != dot_empty / ".spec"

    # Unrelated .spec/kiro.json + Eidos specs/system.adoc -> must resolve to specs/
    unrelated_dot_and_specs = tmp_path / "unrelated_dot_and_specs"
    _init_git_repo(unrelated_dot_and_specs)
    (unrelated_dot_and_specs / ".spec").mkdir(parents=True)
    (unrelated_dot_and_specs / ".spec" / "kiro.json").write_text('{"tool": "kiro"}\n', encoding="utf-8")
    _write_minimal_eidos(unrelated_dot_and_specs / "specs")
    assert resolve_cli_eidos_dir(unrelated_dot_and_specs) == unrelated_dot_and_specs / "specs"
    res_disc_specs = runner.invoke(app, ["spec", "discover", "-p", str(unrelated_dot_and_specs), "--json"])
    assert res_disc_specs.exit_code == 0, res_disc_specs.output

    # Uninitialized .git repo with unrelated .spec/tool.md -> resolves to eidos/ so config init fails safely
    uninit_dot = tmp_path / "uninit_dot_spec_repo"
    _init_git_repo(uninit_dot)
    (uninit_dot / ".spec").mkdir(parents=True)
    (uninit_dot / ".spec" / "tool.md").write_text("# unrelated tool\n", encoding="utf-8")
    assert resolve_cli_eidos_dir(uninit_dot) == uninit_dot / "eidos"
    res_uninit_cfg = runner.invoke(app, ["-p", str(uninit_dot), "config", "init", "--json"])
    assert res_uninit_cfg.exit_code == 1
    assert "run 'eidos init' first" in res_uninit_cfg.output.lower()
    assert not (uninit_dot / ".spec" / CONFIG_FILENAME).exists()

    # 3. Precedence: .spec/ beats specs/ (even when specs/ has Eidos markers)
    both_dot_and_specs = tmp_path / "both_dot_and_specs"
    _init_git_repo(both_dot_and_specs)
    _write_minimal_eidos(both_dot_and_specs / ".spec")
    _write_minimal_eidos(both_dot_and_specs / "specs")
    assert resolve_cli_eidos_dir(both_dot_and_specs) == both_dot_and_specs / ".spec"

    # 4. Precedence: eidos/ still beats .spec/
    both_eidos_and_dot = tmp_path / "both_eidos_and_dot"
    _init_git_repo(both_eidos_and_dot)
    _write_minimal_eidos(both_eidos_and_dot / "eidos")
    _write_minimal_eidos(both_eidos_and_dot / ".spec")
    assert resolve_cli_eidos_dir(both_eidos_and_dot) == both_eidos_and_dot / "eidos"

    # 5. Regular file named .spec is NOT treated as a directory
    file_dot_spec = tmp_path / "file_dot_spec"
    _init_git_repo(file_dot_spec)
    (file_dot_spec / ".spec").write_text("not a dir\n", encoding="utf-8")
    assert resolve_cli_eidos_dir(file_dot_spec) == file_dot_spec / "eidos"


# ---------------------------------------------------------------------------
# Bug 4: match_path_pattern brace-glob directory prefixes & exact specificity
# ---------------------------------------------------------------------------


def test_bug_04_match_path_pattern_brace_glob_prefixes_and_specificity() -> None:
    """Bug 4: Brace globs match directory prefixes and score by the matching branch without sibling inflation."""
    # Directory prefixes with and without trailing slash and /** match with identical specificity (508)
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing}") == 508
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing}/") == 508
    assert match_path_pattern("src/auth/login.py", "src/{auth,billing,payments}/**") == 508
    assert match_path_pattern("src/auth/login.py", "src/auth/**") == 508

    # More specific child component must beat broader multi-branch brace glob
    specific_score = match_path_pattern("src/auth/login/handler.py", "src/auth/login/**")
    broad_brace_score = match_path_pattern("src/auth/login/handler.py", "src/{auth,billing,payments}/**")
    assert specific_score == 514
    assert broad_brace_score == 508
    assert specific_score > broad_brace_score

    # Non-matching siblings and shared-prefix dirs must NOT falsely match
    assert match_path_pattern("src/auth_extra/login.py", "src/{auth,billing}") == 0
    assert match_path_pattern("src/other/login.py", "src/{auth,billing}/") == 0

    # Nested braces, multi-group braces, empty alternatives, overlapping branches
    assert match_path_pattern("src/payments/a.py", "src/{auth,{billing,payments}}") == 512
    assert match_path_pattern("src/a/c/x.py", "src/{a,b}/{c,d}") == 507
    assert match_path_pattern("src/other.py", "src/{auth,}") == 503
    assert match_path_pattern("src/auth/login.py", "src/{auth,}") == 508
    assert match_path_pattern("src/auth/sub/x.py", "src/{auth,auth/sub}") == 512
    assert match_path_pattern("src/auth/sub/login.py", "src/{auth,billing}/**/*.py") == match_path_pattern(
        "src/auth/sub/login.py", "src/auth/**/*.py"
    )

    # Single-option / unclosed braces remain literal paths with no infinite recursion
    assert match_path_pattern("src/{single}/a.py", "src/{single}") == 512
    assert match_path_pattern("src/{unclosed/a.py", "src/{unclosed") == 513
    assert match_path_pattern("src/a.py", "{,}") == 0

    # Literal bracketed route segments (MEM-PRESERVE-LITERAL-BRACKETED-ROUTE-79D7) preserved inside brace globs
    assert match_path_pattern("src/app/[id]/auth/page.tsx", "src/app/[id]/{auth,billing}") == 517
    assert match_path_pattern("src/app/[id]/route.ts", "src/app/[id]/{page,route}.{ts,tsx}") == 2021
    assert match_path_pattern("src/v1/api.ts", "src/v[12]/{api,rpc}.ts") > 500

    # Huge (>256) cartesian brace-glob directory prefix falls back cleanly without truncating branches
    huge_pat = "{a,b}/{c,d}/{e,f}/{g,h}/{i,j}/{k,l}/{m,n}/{o,p}/{q,r}"
    assert match_path_pattern("b/d/f/h/j/l/n/p/r/file.py", huge_pat) > 0
    assert match_path_pattern("b/d/f/h/j/l/n/p/z/file.py", huge_pat) == 0


# ---------------------------------------------------------------------------
# Bug 5: eidos delta changelog catches ValueError & OSError via fail_cli
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_05_delta_changelog_cli_handles_value_and_os_errors_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 5: eidos delta changelog converts ValueError and OSError from update_changelog_files into clean CLI errors."""
    repo = tmp_path / "cl_cli_repo"
    _init_git_repo(repo)
    _write_minimal_eidos(repo / "eidos")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: add initial changelog baseline")

    outside = tmp_path / "outside_cl_cli"
    outside.mkdir()
    outside_secret = outside / "secret.md"

    # 1. Symlinked output file -> ValueError caught cleanly via fail_cli
    sym_out = repo / "sym_changelog.md"
    sym_out.symlink_to(outside_secret)
    res_sym = runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(sym_out)],
    )
    assert res_sym.exit_code == 1
    assert res_sym.exception is None or isinstance(res_sym.exception, SystemExit)
    assert "error:" in res_sym.output.lower()
    assert "symbolic link" in res_sym.output.lower()
    assert not outside_secret.exists()

    # 2. Relative ./tmp symlink ancestor -> ValueError caught cleanly via fail_cli
    (repo / "tmp").symlink_to(outside)
    monkeypatch.chdir(repo)
    res_rel_sym = runner.invoke(
        app,
        ["delta", "changelog", "-p", "eidos", "--no-docs", "-o", "tmp/CHANGELOG.md"],
    )
    assert res_rel_sym.exit_code == 1
    assert res_rel_sym.exception is None or isinstance(res_rel_sym.exception, SystemExit)
    assert "symbolic link" in res_rel_sym.output.lower()
    assert not (outside / "CHANGELOG.md").exists()

    # 3. OSError (output path is an existing directory -> IsADirectoryError) caught cleanly via fail_cli
    existing_dir = repo / "already_a_dir"
    existing_dir.mkdir()
    res_dir = runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(existing_dir)],
    )
    assert res_dir.exit_code == 1
    assert res_dir.exception is None or isinstance(res_dir.exception, SystemExit)
    assert "error:" in res_dir.output.lower()

    # 4. Explicit PermissionError (OSError) from update_changelog_files caught cleanly
    def _raise_perm(self: ChangelogGenerator, **_kw: Any) -> dict[str, Any]:
        raise PermissionError("Read-only filesystem")

    with monkeypatch.context() as mp:
        mp.setattr(ChangelogGenerator, "update_changelog_files", _raise_perm)
        res_perm = runner.invoke(
            app,
            ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(repo / "OUT.md")],
        )
    assert res_perm.exit_code == 1
    assert res_perm.exception is None or isinstance(res_perm.exception, SystemExit)
    assert "read-only filesystem" in res_perm.output.lower()

    # 5. Positive control: valid output path succeeds
    valid_out = repo / "release" / "CHANGELOG.md"
    res_ok = runner.invoke(
        app,
        ["delta", "changelog", "-p", str(repo / "eidos"), "--no-docs", "-o", str(valid_out)],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert valid_out.is_file()
    assert "Add initial changelog baseline" in valid_out.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Review Finding 1 [HIGH]: doctor skips deltas & memories through symlinked eidos/
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_review_f1_doctor_symlink_eidos_skips_deltas_and_memories_without_external_writes(
    tmp_path: Path,
) -> None:
    """Finding 1: doctor never reads external deltas/memories or writes outside/eidos/.cache/index.db via symlink."""
    outside = tmp_path / "outside_f1_doc"
    outside_eidos = outside / "eidos"
    _write_minimal_eidos(outside_eidos)
    (outside_eidos / "deltas").mkdir(parents=True, exist_ok=True)
    (outside_eidos / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-001\n"
        "title: External Active Delta\n"
        "status: active\n"
        "mutations: []\n"
        "---\n"
        "= External Delta\n",
        encoding="utf-8",
    )
    (outside_eidos / "memory").mkdir(parents=True, exist_ok=True)
    (outside_eidos / "memory" / "mem-ext-001.adoc").write_text(
        "---\n"
        "type: agent/memory\n"
        "id: MEM-EXT-001\n"
        "title: External Memory\n"
        "status: active\n"
        "category: gotcha\n"
        "verified_at: '2026-12-09'\n"
        "targets:\n"
        "  entities: [SYS-DEMO]\n"
        "---\n"
        "== Guidance\nDo not leak external memory.\n",
        encoding="utf-8",
    )

    repo_ext = tmp_path / "f1_repo_ext"
    _init_git_repo(repo_ext)
    (repo_ext / "eidos").symlink_to(outside_eidos)

    try:
        # Both zero-config (no eidos.yaml) and with eidos.yaml must skip external reads and writes
        for with_cfg in (False, True):
            if with_cfg:
                (outside_eidos / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
            for target_arg in (repo_ext / "eidos", repo_ext):
                res = runner.invoke(app, ["doctor", "--path", str(target_arg), "--json"])
                assert res.exit_code == 1, res.output
                payload = json.loads(res.stdout)
                assert payload["healthy"] is False
                assert payload["checks"]["open_deltas"]["active_count"] == 0
                assert payload["checks"]["open_deltas"]["status"] == "clean"
                assert payload["checks"]["team_memories"]["total_active"] == 0
                assert payload["checks"]["team_memories"]["status"] == "empty"
                assert not (outside_eidos / ".cache" / "index.db").exists()
    finally:
        _close_index_singletons()


# ---------------------------------------------------------------------------
# Review Finding 2 [HIGH]: load_project, _load_validate_repo_config, zero-config symlink fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_review_f2_symlink_bypasses_and_ambient_mount_parent_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finding 2: Subdir/config-only load_project, _load_validate_repo_config, zero-config validate/discover/drift, and mount parents."""
    # 1. load_project & _load_validate_repo_config on subdir (repo/src) and config-only symlinked eidos/
    outside_cfg = tmp_path / "f2_outside_cfg"
    _write_minimal_eidos(outside_cfg / "eidos", system_id="SYS-F2OUT")
    (outside_cfg / "eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )

    repo_ext = tmp_path / "f2_repo_ext"
    _init_git_repo(repo_ext)
    (repo_ext / "src").mkdir()
    (repo_ext / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo_ext / "eidos").symlink_to(outside_cfg / "eidos")

    repo_int = tmp_path / "f2_repo_int"
    _init_git_repo(repo_int)
    _write_minimal_eidos(repo_int / "real_eidos", system_id="SYS-F2INT")
    (repo_int / "real_eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n  fail_on_warnings: true\n",
        encoding="utf-8",
    )
    (repo_int / "src").mkdir()
    (repo_int / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo_int / "eidos").symlink_to(repo_int / "real_eidos")

    repo_int_cfgonly = tmp_path / "f2_repo_int_cfgonly"
    _init_git_repo(repo_int_cfgonly)
    (repo_int_cfgonly / "real_eidos").mkdir()
    (repo_int_cfgonly / "real_eidos" / CONFIG_FILENAME).write_text(
        "version: 1\ndrift:\n  warn_only: true\n  strict: true\n",
        encoding="utf-8",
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
    _write_minimal_eidos(outside_nocfg / "eidos")

    repo_ext_nocfg = tmp_path / "f2_repo_ext_nocfg"
    _init_git_repo(repo_ext_nocfg)
    (repo_ext_nocfg / "src").mkdir()
    (repo_ext_nocfg / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo_ext_nocfg, "add", ".")
    _git(repo_ext_nocfg, "commit", "-m", "init")
    (repo_ext_nocfg / "eidos").symlink_to(outside_nocfg / "eidos")

    repo_int_nocfg = tmp_path / "f2_repo_int_nocfg"
    _init_git_repo(repo_int_nocfg)
    _write_minimal_eidos(repo_int_nocfg / "real_eidos")
    (repo_int_nocfg / "src").mkdir()
    (repo_int_nocfg / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo_int_nocfg, "add", ".")
    _git(repo_int_nocfg, "commit", "-m", "init")
    (repo_int_nocfg / "eidos").symlink_to(repo_int_nocfg / "real_eidos")

    repo_anc_nocfg = tmp_path / "f2_repo_anc_nocfg"
    _init_git_repo(repo_anc_nocfg)
    (repo_anc_nocfg / "sub").symlink_to(outside_nocfg)

    try:
        for val_target in (
            repo_ext_nocfg / "eidos",
            repo_ext_nocfg,
            repo_int_nocfg / "eidos",
            repo_anc_nocfg / "sub" / "eidos",
        ):
            res_v = runner.invoke(app, ["validate", str(val_target), "--json"])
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
            res_d = runner.invoke(app, ["spec", "discover", "-p", str(disc_target), "--json"])
            assert res_d.exit_code == 1, f"Zero-config spec discover should fail for {disc_target}: {res_d.output}"
            assert "symbolic link" in json.loads(res_d.stdout).get("error", "").lower()

        for drift_target in (repo_ext_nocfg / "eidos", repo_int_nocfg / "eidos", repo_anc_nocfg / "sub" / "eidos"):
            res_dr = runner.invoke(app, ["drift", "--uncommitted", "-p", str(drift_target), "--json"])
            assert res_dr.exit_code == 1, f"Zero-config drift should fail for {drift_target}: {res_dr.output}"
            assert json.loads(res_dr.stdout)["is_clean"] is False

        # Positive controls under symlinked $TMPDIR, $HOME, and cwd (zero-config)
        real_env_root = tmp_path / "f2_real_env_root"
        sym_env_root = tmp_path / "f2_sym_env_root"
        real_env_root.mkdir()
        sym_env_root.symlink_to(real_env_root)
        env_repo = real_env_root / "env_proj"
        _init_git_repo(env_repo)
        _write_minimal_eidos(env_repo / "eidos")
        (env_repo / "src").mkdir()
        (env_repo / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
        _git(env_repo, "add", ".")
        _git(env_repo, "commit", "-m", "init")

        with monkeypatch.context() as mp:
            mp.setenv("HOME", str(sym_env_root))
            assert runner.invoke(app, ["validate", str(sym_env_root / "env_proj" / "eidos"), "--json"]).exit_code == 0
            assert (
                runner.invoke(app, ["spec", "discover", "-p", str(sym_env_root / "env_proj"), "--json"]).exit_code == 0
            )
            assert (
                runner.invoke(
                    app, ["drift", "--uncommitted", "-p", str(sym_env_root / "env_proj" / "eidos"), "--json"]
                ).exit_code
                == 0
            )

        with monkeypatch.context() as mp:
            mp.setenv("TMPDIR", str(sym_env_root))
            mp.setattr(tempfile, "tempdir", None)
            assert runner.invoke(app, ["validate", str(sym_env_root / "env_proj" / "eidos"), "--json"]).exit_code == 0

        with monkeypatch.context() as mp:
            mp.chdir(sym_env_root / "env_proj")
            assert runner.invoke(app, ["validate", "eidos", "--json"]).exit_code == 0
            assert runner.invoke(app, ["spec", "discover", "--json"]).exit_code == 0
            assert runner.invoke(app, ["drift", "--uncommitted", "--json"]).exit_code == 0

        # 3. Positive controls: valid non-symlink repos under symlinked mount parent (sym_amb/plain_repo/eidos) PASS cleanly
        real_amb = tmp_path / "real_amb"
        sym_amb = tmp_path / "sym_amb"
        real_amb.mkdir()
        sym_amb.symlink_to(real_amb)

        plain_repo = real_amb / "plain_repo"
        _write_minimal_eidos(plain_repo / "eidos", system_id="SYS-PLAIN")
        (plain_repo / "src").mkdir()
        (plain_repo / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")

        res_plain_val = runner.invoke(app, ["validate", str(sym_amb / "plain_repo" / "eidos"), "--json"])
        assert res_plain_val.exit_code == 0, res_plain_val.output
        assert json.loads(res_plain_val.stdout)["is_clean"] is True

        res_plain_disc1 = runner.invoke(app, ["spec", "discover", "-p", str(sym_amb / "plain_repo"), "--json"])
        assert res_plain_disc1.exit_code == 0, res_plain_disc1.output
        res_plain_disc2 = runner.invoke(
            app, ["spec", "discover", "-p", str(sym_amb / "plain_repo" / "eidos"), "--json"]
        )
        assert res_plain_disc2.exit_code == 0, res_plain_disc2.output

        (plain_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
        proj_amb1 = load_project(eidos_dir=sym_amb / "plain_repo" / "eidos")
        assert proj_amb1.repo_config.drift.strict is True
        assert proj_amb1.system_id == "SYS-PLAIN"
        proj_amb2 = load_project(eidos_dir=sym_amb / "plain_repo")
        assert proj_amb2.repo_config.drift.strict is True
        proj_amb_src = load_project(eidos_dir=sym_amb / "plain_repo" / "src")
        assert proj_amb_src.repo_config.drift.strict is True
        assert proj_amb_src.eidos_dir == (plain_repo / "eidos").resolve()

        git_under_amb = real_amb / "git_under_amb"
        _init_git_repo(git_under_amb)
        _write_minimal_eidos(git_under_amb / "eidos")
        _git(git_under_amb, "add", ".")
        _git(git_under_amb, "commit", "-m", "init")
        res_amb_drift = runner.invoke(
            app, ["drift", "--uncommitted", "-p", str(sym_amb / "git_under_amb" / "eidos"), "--json"]
        )
        assert res_amb_drift.exit_code == 0, res_amb_drift.output
        assert json.loads(res_amb_drift.stdout)["is_clean"] is True

        # Symlinked eidos/ inside a plain repo under symlinked mount parent STILL fails closed
        plain_bad = real_amb / "plain_bad"
        plain_bad.mkdir()
        (plain_bad / "eidos").symlink_to(outside_nocfg / "eidos")
        res_bad_val = runner.invoke(app, ["validate", str(sym_amb / "plain_bad" / "eidos"), "--json"])
        assert res_bad_val.exit_code == 1
        assert json.loads(res_bad_val.stdout)["is_clean"] is False
        res_bad_disc = runner.invoke(app, ["spec", "discover", "-p", str(sym_amb / "plain_bad"), "--json"])
        assert res_bad_disc.exit_code == 1
    finally:
        _close_index_singletons()
