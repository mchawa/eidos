"""Bound invariant & regression tests for Track 2B (DLT-2026-236):
INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES.

Covers all 8 verified CLI Command Layer & Workspace Resolution findings (B1-B8):
- B1: resolve_cli_repo_root never falls back to CWD Git root when explicit -p and its parent do not exist
- B2: non-directory files (-p /etc/hosts, -p pyproject.toml) and non-spec sibling directories (-p docs)
      never crash with NotADirectoryError, never leak root eidos/ config/index, and never spawn spurious .cache/index.db
- B3: missing/file --path fails closed with exit_code=1 (and valid JSON under --json) across spec list,
      delta list/status/conflicts/changelog/archive, memory list/search/audit, config show, and doctor
- B4: eidos portal serve rejects out-of-range ports (<0 / >65535) and handles OverflowError/OSError/gaierror cleanly
- B5: conflicting --uncommitted + --base / --head and standalone --head rejected cleanly across drift, context, affected-tests
- B6: memory add/update --file normalizes CWD-relative globs via allow_cwd_glob_fallback=True
- B7: storage/IO errors across index, context, spec list, and delta commands emit structured JSON errors under --json
- B8: unvalidated/conflicting flags rejected cleanly (index semantic --model, blast-radius --depth, repo-map --max-tokens,
      delta list --status, delta changelog --stdout + --output/--docs)
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli._workspace import resolve_cli_repo_root
from eidos.cli.main import app

runner = CliRunner()


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)


def _seed_minimal_project(repo: Path) -> Path:
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "deltas").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DEMO\ntitle: Demo\nstatus: active\narchetypes:\n  - library\n---\n= Demo\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\ncontainer_type: service\nruntime: Python 3.12\nstatus: active\n"
        "source_path:\n  - src/\n---\n= App\n\n== Public Surface\n",
        encoding="utf-8",
    )
    (eidos_dir / "eidos.yaml").write_text(
        "version: 1\ndoctor:\n  updates_check: false\n",
        encoding="utf-8",
    )
    (repo / "src" / "sub").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "sub" / "mod.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    (repo / "docs").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
    (repo / "CHANGELOG.md").write_text("# Existing Changelog\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial"], cwd=str(repo), check=True)
    return eidos_dir


def test_inv_cli_workspace_containment_and_error_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INV-CLI-WORKSPACE-CONTAINMENT-AND-ERROR-BOUNDARIES: verifies all 8 Track 2B CLI hardening guarantees (B1-B8)."""
    repo = tmp_path / "repo"
    eidos_dir = _seed_minimal_project(repo)
    monkeypatch.chdir(repo)

    # ── B1: Missing -p parent never falls back to CWD Git root or overwrites CWD CHANGELOG.md ──
    missing_nested = tmp_path / "no_such_parent" / "specs"
    resolved_root = resolve_cli_repo_root(missing_nested)
    assert resolved_root != repo.resolve()
    assert resolved_root == missing_nested.parent.resolve()

    res_cl = runner.invoke(app, ["delta", "changelog", "-p", str(missing_nested)])
    assert res_cl.exit_code == 1
    assert (repo / "CHANGELOG.md").read_text(encoding="utf-8") == "# Existing Changelog\n"

    # ── B2: File -p & non-spec sibling dir (-p docs) never crash, leak root eidos/, or spawn docs/.cache ──
    regular_file = repo / "pyproject.toml"
    for cmd_args in (
        ["spec", "list", "-p", str(regular_file), "--json"],
        ["config", "show", "-p", str(regular_file), "--json"],
        ["index", "status", "-p", str(regular_file), "--json"],
        ["context", "-t", "demo", "-p", str(regular_file), "--json"],
        ["doctor", "-p", str(regular_file), "--json"],
        ["delta", "list", "-p", str(regular_file), "--json"],
        ["memory", "list", "-p", str(regular_file), "--json"],
    ):
        res = runner.invoke(app, cmd_args)
        assert res.exit_code == 1, f"Expected exit_code=1 for file -p on {cmd_args}: {res.output}"
        assert res.exception is None or isinstance(res.exception, SystemExit)
        payload = json.loads(res.stdout)
        assert "not a directory" in payload["error"].lower()

    docs_dir = repo / "docs"
    for cmd_args in (
        ["spec", "list", "-p", str(docs_dir), "--json"],
        ["config", "show", "-p", str(docs_dir), "--json"],
        ["index", "status", "-p", str(docs_dir), "--json"],
        ["index", "search", "demo", "-p", str(docs_dir), "--json"],
        ["index", "repo-map", "-p", str(docs_dir), "--json"],
        ["index", "find-symbol", "run", "-p", str(docs_dir), "--json"],
        ["index", "find-references", "run", "-p", str(docs_dir), "--json"],
        ["index", "blast-radius", "CNT-APP", "-p", str(docs_dir), "--json"],
        ["index", "health", "-p", str(docs_dir), "--json"],
        ["index", "semantic", "status", "-p", str(docs_dir), "--json"],
        ["index", "affected-tests", "-f", "src/sub/mod.py", "-p", str(docs_dir), "--json"],
        ["context", "-t", "demo", "-p", str(docs_dir), "--json"],
    ):
        res = runner.invoke(app, cmd_args)
        assert res.exit_code == 1, f"Expected exit_code=1 for non-spec -p docs on {cmd_args}: {res.output}"
        payload = json.loads(res.stdout)
        assert "not an eidos specifications directory" in payload["error"].lower()
    assert not (docs_dir / ".cache").exists(), "Spurious docs/.cache was created!"

    # Global -p missing/file also rejected cleanly on doctor & config show
    res_g_doc = runner.invoke(app, ["-p", str(missing_nested), "doctor", "--json"])
    assert res_g_doc.exit_code == 1
    assert "not found" in json.loads(res_g_doc.stdout)["error"].lower()

    res_g_cfg = runner.invoke(app, ["-p", str(missing_nested), "config", "show", "--json"])
    assert res_g_cfg.exit_code == 1
    assert "not found" in json.loads(res_g_cfg.stdout)["error"].lower()

    # ── B3: Missing --path fails closed across read/inspection commands (never false-green exit 0) ──
    missing_dir = repo / "nonexistent_specs"
    for cmd_args in (
        ["spec", "list", "-p", str(missing_dir), "--json"],
        ["delta", "list", "-p", str(missing_dir), "--json"],
        ["delta", "status", "-p", str(missing_dir), "--json"],
        ["delta", "conflicts", "--strict", "-p", str(missing_dir), "--json"],
        ["delta", "archive", "--dry-run", "-p", str(missing_dir), "--json"],
        ["memory", "list", "-p", str(missing_dir), "--json"],
        ["memory", "search", "foo", "-p", str(missing_dir), "--json"],
        ["memory", "audit", "-p", str(missing_dir), "--json"],
        ["config", "show", "-p", str(missing_dir), "--json"],
        ["doctor", "-p", str(missing_dir), "--json"],
    ):
        res = runner.invoke(app, cmd_args)
        assert res.exit_code == 1, f"False-green exit 0 for missing -p on {cmd_args}: {res.output}"
        payload = json.loads(res.stdout)
        assert "error" in payload

    # Uninitialized repo (no -p) still succeeds on config show and doctor
    fresh_repo = tmp_path / "fresh_repo"
    _init_git_repo(fresh_repo)
    monkeypatch.chdir(fresh_repo)
    res_fresh_cfg = runner.invoke(app, ["config", "show", "--json"])
    assert res_fresh_cfg.exit_code == 0, res_fresh_cfg.output
    assert json.loads(res_fresh_cfg.stdout)["status"] == "absent"
    res_fresh_doc = runner.invoke(app, ["doctor", "-p", str(fresh_repo), "--json"])
    assert res_fresh_doc.exit_code == 0, res_fresh_doc.output
    assert json.loads(res_fresh_doc.stdout)["checks"]["living_specs"]["exists"] is False
    monkeypatch.chdir(repo)

    # ── B4: eidos portal serve rejects out-of-range ports and catches bind/DNS/OverflowError cleanly ──
    for bad_port in ("-1", "70000"):
        res_p = runner.invoke(app, ["portal", "serve", "-p", str(eidos_dir), "--port", bad_port])
        assert res_p.exit_code == 1
        assert "0 and 65535" in res_p.output

    import eidos.cli.portal_commands as portal_cmds

    def _boom_bind(**_kw):
        raise OSError("Address already in use")

    monkeypatch.setattr(portal_cmds, "run_portal_server", _boom_bind)
    res_bind = runner.invoke(app, ["portal", "serve", "-p", str(eidos_dir), "--port", "3000"])
    assert res_bind.exit_code == 1
    assert "Address already in use" in res_bind.output
    assert res_bind.exception is None or isinstance(res_bind.exception, SystemExit)

    # ── B5: Conflicting & standalone Git diff flags rejected across drift, context, affected-tests ──
    for cmd_args in (
        ["drift", "--uncommitted", "--base", "main", "-p", str(eidos_dir), "--json"],
        ["drift", "--uncommitted", "--head", "HEAD~1", "-p", str(eidos_dir), "--json"],
        ["context", "--uncommitted", "--base", "main", "-p", str(eidos_dir), "--json"],
        ["context", "--uncommitted", "--head", "HEAD~1", "-p", str(eidos_dir), "--json"],
        ["context", "--head", "bad_ref", "-p", str(eidos_dir), "--json"],
        ["context", "--head", "HEAD", "-p", str(eidos_dir), "--json"],
        ["index", "affected-tests", "--uncommitted", "--base", "main", "-p", str(eidos_dir), "--json"],
        ["index", "affected-tests", "--uncommitted", "--head", "HEAD~1", "-p", str(eidos_dir), "--json"],
        ["index", "affected-tests", "--head", "bad_ref", "-p", str(eidos_dir), "--json"],
    ):
        res = runner.invoke(app, cmd_args)
        assert res.exit_code == 1, (
            f"Expected exit_code=1 for conflicting/standalone diff flags {cmd_args}: {res.output}"
        )
        payload = json.loads(res.stdout)
        assert "error" in payload

    # ── B6: memory add & update normalize CWD-relative globs from subdirectories ──
    monkeypatch.chdir(repo / "src" / "sub")
    res_m_add = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "Subdir Glob Memory",
            "--category",
            "project",
            "--summary",
            "Normalize CWD globs cleanly.",
            "--guidance",
            "Always resolve CWD globs relative to repo root.",
            "-f",
            "*.py",
            "--no-semantic",
            "--json",
        ],
    )
    assert res_m_add.exit_code == 0, res_m_add.output
    added_mem = json.loads(res_m_add.stdout)
    assert added_mem["targets"]["paths"] == ["src/sub/*.py"], added_mem

    res_m_upd = runner.invoke(
        app,
        [
            "memory",
            "update",
            added_mem["id"],
            "-f",
            "*.py",
            "--replace-targets",
            "--no-semantic",
            "--json",
        ],
    )
    assert res_m_upd.exit_code == 0, res_m_upd.output
    updated_mem = json.loads(res_m_upd.stdout)
    assert updated_mem["targets"]["paths"] == ["src/sub/*.py"], updated_mem
    monkeypatch.chdir(repo)

    # ── B7: Storage/IO errors emit structured JSON error envelopes under --json ──
    import eidos.cli.context_command as ctx_cmd
    import eidos.cli.delta_commands as delta_cmds
    import eidos.cli.index_commands as idx_cmds

    def _db_boom(**_kw):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    with monkeypatch.context() as mp:
        mp.setattr(idx_cmds, "get_architectural_index", _db_boom)
        mp.setattr(ctx_cmd, "get_architectural_index", _db_boom)
        for cmd_args in (
            ["index", "status", "-p", str(eidos_dir), "--json"],
            ["index", "sync", "--no-semantic", "-p", str(eidos_dir), "--json"],
            ["index", "search", "demo", "-p", str(eidos_dir), "--json"],
            ["index", "blast-radius", "CNT-APP", "-p", str(eidos_dir), "--json"],
            ["index", "repo-map", "-p", str(eidos_dir), "--json"],
            ["index", "find-symbol", "run", "-p", str(eidos_dir), "--json"],
            ["index", "find-references", "run", "-p", str(eidos_dir), "--json"],
            ["index", "semantic", "status", "-p", str(eidos_dir), "--json"],
            ["index", "health", "-p", str(eidos_dir), "--json"],
            ["index", "eval", "-p", str(eidos_dir), "--json"],
            ["index", "affected-tests", "-f", "src/sub/mod.py", "-p", str(eidos_dir), "--json"],
            ["context", "-t", "demo", "-p", str(eidos_dir), "--json"],
        ):
            res = runner.invoke(app, cmd_args)
            assert res.exit_code == 1, f"Expected exit_code=1 on DB error for {cmd_args}: {res.output}"
            payload = json.loads(res.stdout)
            assert "readonly database" in payload["error"]

    with monkeypatch.context() as mp:
        mp.setattr(
            delta_cmds, "apply_delta", lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("read-only delta"))
        )
        mp.setattr(
            delta_cmds, "set_delta_status", lambda *_a, **_k: (_ for _ in ()).throw(PermissionError("read-only status"))
        )
        res_apply = runner.invoke(app, ["delta", "apply", "DLT-2026-001", "-p", str(eidos_dir), "--json"])
        assert res_apply.exit_code == 1
        assert "read-only delta" in json.loads(res_apply.stdout)["error"]

        res_status = runner.invoke(app, ["delta", "status", "DLT-2026-001", "approved", "-p", str(eidos_dir), "--json"])
        assert res_status.exit_code == 1
        assert "read-only status" in json.loads(res_status.stdout)["error"]

    # ── B8: Unvalidated / conflicting CLI flags rejected cleanly ──
    for cmd_args, expected_substr in (
        (["index", "semantic", "status", "--model", "bogus", "-p", str(eidos_dir), "--json"], "invalid --model"),
        (["index", "blast-radius", "CNT-APP", "--depth", "-5", "-p", str(eidos_dir), "--json"], "invalid --depth"),
        (["index", "blast-radius", "CNT-APP", "--depth", "0", "-p", str(eidos_dir), "--json"], "invalid --depth"),
        (["index", "repo-map", "--max-tokens", "-10", "-p", str(eidos_dir), "--json"], "invalid --max-tokens"),
        (["index", "repo-map", "--max-tokens", "0", "-p", str(eidos_dir), "--json"], "invalid --max-tokens"),
        (["delta", "list", "--status", "bogus", "-p", str(eidos_dir), "--json"], "invalid --status"),
    ):
        res = runner.invoke(app, cmd_args)
        assert res.exit_code == 1, f"Expected exit_code=1 for invalid flag on {cmd_args}: {res.output}"
        assert expected_substr in json.loads(res.stdout)["error"].lower()

    # Valid pseudo-status 'active' still works in delta list
    res_d_active = runner.invoke(app, ["delta", "list", "--status", "active", "-p", str(eidos_dir), "--json"])
    assert res_d_active.exit_code == 0, res_d_active.output

    # Conflicting --stdout + --output or --docs/--no-docs in delta changelog
    res_cl_out = runner.invoke(
        app,
        ["delta", "changelog", "--stdout", "--output", str(repo / "OUT.md"), "-p", str(eidos_dir)],
    )
    assert res_cl_out.exit_code == 1
    assert "--stdout" in res_cl_out.output and "--output" in res_cl_out.output

    for docs_flag in ("--no-docs", "--docs"):
        res_cl_docs = runner.invoke(
            app,
            ["delta", "changelog", "--stdout", docs_flag, "-p", str(eidos_dir)],
        )
        assert res_cl_docs.exit_code == 1
        assert "--stdout" in res_cl_docs.output and "--docs" in res_cl_docs.output

    # ── Stage 2 regression hardening assertions ──
    import socket

    import typer

    from eidos.cli._shared import cli_error_boundary

    # cli_error_boundary must re-raise typer.Exit(0) without turning it into exit 1
    with pytest.raises(typer.Exit) as exit_info, cli_error_boundary(json_output=True):
        raise typer.Exit(code=0)
    assert exit_info.value.exit_code == 0

    # B1: relative missing parent & non-existent fallback_start
    rel_missing = Path("no_such_rel_parent/specs")
    assert resolve_cli_repo_root(rel_missing) == (repo / "no_such_rel_parent").resolve()
    assert resolve_cli_repo_root(missing_nested, fallback_start=tmp_path / "also_missing") == (
        missing_nested.parent.resolve()
    )

    # B2: drift -p docs, global -p docs, validate <regular_file>
    res_drift_docs = runner.invoke(app, ["drift", "--uncommitted", "-p", str(docs_dir), "--json"])
    assert res_drift_docs.exit_code == 1, res_drift_docs.output
    drift_docs_payload = json.loads(res_drift_docs.stdout)
    assert drift_docs_payload["is_clean"] is False
    assert "not an eidos specifications directory" in drift_docs_payload["error"].lower()
    assert not (docs_dir / ".cache").exists()

    res_global_docs = runner.invoke(app, ["-p", str(docs_dir), "index", "status", "--json"])
    assert res_global_docs.exit_code == 1
    assert "not an eidos specifications directory" in json.loads(res_global_docs.stdout)["error"].lower()

    res_val_file = runner.invoke(app, ["validate", str(regular_file), "--json"])
    assert res_val_file.exit_code == 1
    assert "not a directory" in json.loads(res_val_file.stdout)["error"].lower()

    # B3: explicit -p <uninitialized_git_repo> still works on config show
    res_cfg_fresh = runner.invoke(app, ["config", "show", "-p", str(fresh_repo), "--json"])
    assert res_cfg_fresh.exit_code == 0, res_cfg_fresh.output
    assert json.loads(res_cfg_fresh.stdout)["status"] == "absent"

    # B4: OverflowError & socket.gaierror in portal serve
    for exc_factory, expected in (
        (lambda **_kw: (_ for _ in ()).throw(OverflowError("port overflow")), "port overflow"),
        (lambda **_kw: (_ for _ in ()).throw(socket.gaierror("bad host")), "bad host"),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(portal_cmds, "run_portal_server", exc_factory)
            res_p_err = runner.invoke(app, ["portal", "serve", "-p", str(eidos_dir), "--port", "3000"])
            assert res_p_err.exit_code == 1
            assert expected in res_p_err.output

    # B5: drift JSON error includes is_clean=False, standalone drift --head HEAD allowed, affected-tests --head HEAD rejected
    res_drift_flag = runner.invoke(app, ["drift", "--uncommitted", "--head", "HEAD", "-p", str(eidos_dir), "--json"])
    assert res_drift_flag.exit_code == 1
    assert json.loads(res_drift_flag.stdout)["is_clean"] is False

    res_drift_head_ok = runner.invoke(app, ["drift", "--head", "HEAD", "-p", str(eidos_dir), "--json"])
    assert res_drift_head_ok.exit_code == 0, res_drift_head_ok.output

    res_at_head = runner.invoke(app, ["index", "affected-tests", "--head", "HEAD", "-p", str(eidos_dir), "--json"])
    assert res_at_head.exit_code == 1
    assert "--base" in json.loads(res_at_head.stdout)["error"]

    # B7: spec list OSError, delta verify/audit sqlite3 error, memory list sqlite3 error
    import eidos.cli.memory_commands as mem_cmds
    import eidos.cli.spec_commands as spec_cmds

    with monkeypatch.context() as mp:
        mp.setattr(spec_cmds, "list_specs", lambda *_a, **_k: (_ for _ in ()).throw(OSError("unreadable spec dir")))
        res_sl_err = runner.invoke(app, ["spec", "list", "-p", str(eidos_dir), "--json"])
        assert res_sl_err.exit_code == 1
        assert "unreadable spec dir" in json.loads(res_sl_err.stdout)["error"]

    with monkeypatch.context() as mp:
        mp.setattr(
            delta_cmds,
            "verify_delta_mutations",
            lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("locked verify db")),
        )
        res_dv_err = runner.invoke(app, ["delta", "verify", "DLT-2026-001", "-p", str(eidos_dir), "--json"])
        assert res_dv_err.exit_code == 1
        assert "locked verify db" in json.loads(res_dv_err.stdout)["error"]

    with monkeypatch.context() as mp:
        mp.setattr(
            mem_cmds,
            "list_memories",
            lambda *_a, **_k: (_ for _ in ()).throw(sqlite3.OperationalError("locked memory db")),
        )
        res_ml_err = runner.invoke(app, ["memory", "list", "-p", str(eidos_dir), "--json"])
        assert res_ml_err.exit_code == 1
        assert "locked memory db" in json.loads(res_ml_err.stdout)["error"]
