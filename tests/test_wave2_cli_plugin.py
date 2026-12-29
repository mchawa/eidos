"""Wave 2 Group F regression tests covering CLI-1 through CLI-13."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import orjson
import pytest
import typer
from typer.testing import CliRunner

from eidos.cli._shared import MAX_SAFE_CLI_INT, echo_json, fail_cli
from eidos.cli.delta_commands import _parse_changelog_output
from eidos.cli.doctor_commands import _detect_eidos_dir_access_issue
from eidos.cli.main import app
from eidos.core.lifecycle.initializer import init_repository
from eidos.plugin.managed_block import BlockStatus, read_managed_block, upsert_managed_block
from eidos.plugin.version import (
    _discover_installed_eidos_skills,
    _has_symlink_segment,
    _safe_is_dir,
    _safe_is_file,
    find_installed_eidos_skill,
    get_bundled_plugin_version,
    has_eidos_skills_lock_entry,
)

runner = CliRunner()
_IS_POSIX_NON_ROOT = os.name != "nt" and (not hasattr(os, "geteuid") or os.geteuid() != 0)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
    )


def _init_git_repo(repo: Path, *, with_eidos: bool = True, commit: bool = False, title: str = "Wave2 CLI Repo") -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init")
    _git(repo, "config", "user.email", "wave2@example.com")
    _git(repo, "config", "user.name", "Wave2 Tester")
    if with_eidos:
        ok, msg, _ = init_repository(repo, title=title)
        assert ok, msg
    if commit:
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "initial commit")
    return repo / "eidos"


def _install_matching_skill(root: Path, rel_dir: str = ".agents/skills/eidos") -> Path:
    ver = get_bundled_plugin_version()
    skill_dir = root / rel_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        f"---\nname: eidos\ndescription: Eidos workflow skill.\nmetadata:\n  version: '{ver}'\n---\n# Eidos\n",
        encoding="utf-8",
    )
    return skill_md


def _parse_json(result) -> dict:
    raw = result.stdout.strip()
    assert raw, f"Expected JSON on stdout, got empty stdout. Output:\n{result.output}"
    parsed = orjson.loads(raw)
    assert isinstance(parsed, dict)
    return parsed


# ---------------------------------------------------------------------------
# CLI-1: echo_json / fail_cli lone-surrogate sanitization
# ---------------------------------------------------------------------------


def test_cli1_echo_json_and_fail_cli_sanitize_lone_surrogates(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI-1: echo_json and fail_cli emit valid UTF-8 JSON (parseable by orjson & json) on lone surrogates."""
    huge_int = 10**25
    echo_json({"bad_path": "pkg_\udcff/package.json", "emoji": "café 🚀", "huge": huge_int})
    raw_out = capsys.readouterr().out
    raw_out.encode("utf-8")
    parsed_orjson = orjson.loads(raw_out)
    parsed_stdlib = json.loads(raw_out)
    assert parsed_orjson["bad_path"] == "pkg_\ufffd/package.json"
    assert parsed_orjson["emoji"] == "café 🚀"
    assert parsed_stdlib == {"bad_path": "pkg_\ufffd/package.json", "emoji": "café 🚀", "huge": huge_int}

    with pytest.raises(typer.Exit) as exc_json:
        fail_cli("Cannot read dir_\udcfe/eidos", json_output=True)
    assert exc_json.value.exit_code == 1
    err_payload = orjson.loads(capsys.readouterr().out)
    assert err_payload == {"error": "Cannot read dir_\ufffd/eidos"}

    with pytest.raises(typer.Exit) as exc_rich:
        fail_cli("Cannot read dir_\udcfe/eidos", json_output=False, label="Err\udcff")
    assert exc_rich.value.exit_code == 1
    capsys.readouterr()

    if sys.platform != "linux":
        return

    # Real subprocess repro: non-UTF-8 directory name inside normal UTF-8 repo + spec discover --json
    repo = tmp_path / "utf8_repo"
    _init_git_repo(repo, with_eidos=True, commit=False)
    bad_dir_bytes = os.fsencode(str(repo)) + b"/pkg_\xff"
    try:
        os.mkdir(bad_dir_bytes)
    except OSError:
        pytest.skip("Filesystem rejects raw non-UTF-8 byte directory names")
    with open(bad_dir_bytes + b"/package.json", "wb") as fh:
        fh.write(b'{"name": "bad-utf8-pkg"}\n')

    env = dict(os.environ, PYTHONUTF8="1", LC_ALL="C.UTF-8")
    proc = subprocess.run(
        [sys.executable, "-c", "from eidos.cli.main import app; app()", "spec", "discover", "--json"],
        cwd=str(repo),
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr!r}\nstdout={proc.stdout!r}"
    assert b"UnicodeEncodeError" not in proc.stderr
    bp = orjson.loads(proc.stdout)
    assert any("\ufffd" in str(c.get("source_path", "")) for c in bp.get("containers", []))

    # Real subprocess fail_cli JSON error inside a non-UTF-8 cwd (no UnicodeEncodeError traceback)
    bad_cwd_bytes = os.fsencode(str(tmp_path)) + b"/bad_cwd_\xff"
    os.mkdir(bad_cwd_bytes)
    proc_fail = subprocess.run(
        [sys.executable, "-c", "from eidos.cli.main import app; app()", "index", "status", "--json"],
        cwd=bad_cwd_bytes,
        capture_output=True,
        env=env,
        check=False,
    )
    assert proc_fail.returncode == 1, f"stderr={proc_fail.stderr!r}\nstdout={proc_fail.stdout!r}"
    assert b"UnicodeEncodeError" not in proc_fail.stderr
    assert "error" in orjson.loads(proc_fail.stdout)


# ---------------------------------------------------------------------------
# CLI-2: Unreadable dot-directories skipped cleanly in plugin skill discovery & doctor
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _IS_POSIX_NON_ROOT, reason="Requires POSIX non-root chmod 000 enforcement")
def test_cli2_unreadable_dot_dirs_skipped_in_doctor_and_skill_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-2: chmod 000 dot-dirs (.secret, .agents, .agents/skills, .agents/skills/eidos) never crash doctor."""
    repo = tmp_path / "perm_repo"
    _init_git_repo(repo, with_eidos=True, commit=False)
    monkeypatch.chdir(repo)

    secret = repo / ".secret"
    secret.mkdir()
    agents_dir = repo / ".agents"
    skills_dir = agents_dir / "skills"
    eidos_skill = skills_dir / "eidos"
    eidos_skill.mkdir(parents=True)
    (eidos_skill / "SKILL.md").write_text("---\nmetadata:\n  version: '0.1.0'\n---\n", encoding="utf-8")

    # 1. chmod 000 .secret
    try:
        os.chmod(secret, 0o000)
        assert not _safe_is_dir(secret / "skills")
        assert not _safe_is_file(secret / "SKILL.md")
        assert _has_symlink_segment(repo, ".secret/skills") is True
        assert has_eidos_skills_lock_entry(secret) is False
        assert find_installed_eidos_skill(secret / "nested", resolve_git_root=False) is None

        # Remove .agents temporarily to verify clean healthy doctor with .secret chmod 000
        os.chmod(eidos_skill, 0o000)
        res_eidos_locked = runner.invoke(app, ["doctor", "--json"])
        assert res_eidos_locked.exit_code == 0, res_eidos_locked.output
        payload1 = _parse_json(res_eidos_locked)
        assert payload1["healthy"] is True
        assert payload1["checks"]["agent_plugin"]["status"] == "not_installed"

        # 2. chmod 000 .agents/skills
        os.chmod(eidos_skill, 0o755)
        os.chmod(skills_dir, 0o000)
        res_skills_locked = runner.invoke(app, ["doctor", "--json"])
        assert res_skills_locked.exit_code == 0, res_skills_locked.output
        assert _parse_json(res_skills_locked)["healthy"] is True

        # 3. chmod 000 .agents + valid skill in .cursor/skills/eidos still discovered cleanly
        os.chmod(skills_dir, 0o755)
        os.chmod(agents_dir, 0o000)
        cursor_skill = _install_matching_skill(repo, ".cursor/skills/eidos")
        upsert_managed_block(repo / "AGENTS.md", "agents-md", "Eidos rules.\n", root=repo)
        discovered = _discover_installed_eidos_skills(repo)
        assert discovered == [cursor_skill]

        res_agents_locked = runner.invoke(app, ["doctor", "--json"])
        assert res_agents_locked.exit_code == 0, res_agents_locked.output
        payload3 = _parse_json(res_agents_locked)
        assert payload3["healthy"] is True
        assert payload3["checks"]["agent_plugin"]["status"] == "up_to_date"
    finally:
        for p in (agents_dir, skills_dir, eidos_skill, secret):
            if p.exists():
                os.chmod(p, 0o755)


# ---------------------------------------------------------------------------
# CLI-3: Unclosed top-level fenced code blocks in AGENTS.md / CLAUDE.md
# ---------------------------------------------------------------------------


def test_cli3_unclosed_fence_in_agents_md_and_claude_md_refuses_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-3: EOF inside unclosed backtick/tilde fence returns BlockStatus.MALFORMED without duplicating blocks."""
    for idx, unclosed_body in enumerate(
        (
            "# Notes\n\n```bash\necho hi\n",
            "# Notes\n\n~~~python\nx = 1\n",
            "# Notes\r\n\r\n````md\r\n```\r\n",
            "# Notes\n\n```bash\necho hi\n    ```\n",
        )
    ):
        md = tmp_path / f"AGENTS_{idx}.md"
        md.write_bytes(unclosed_body.encode("utf-8"))
        res1 = upsert_managed_block(md, "agents-md", "managed\n", root=tmp_path)
        res2 = upsert_managed_block(md, "agents-md", "managed\n", force=True, root=tmp_path)
        assert res1.status is BlockStatus.MALFORMED
        assert res2.status is BlockStatus.MALFORMED
        assert "unclosed fenced code block" in res1.detail
        assert md.read_bytes() == unclosed_body.encode("utf-8")
        assert md.read_text(encoding="utf-8").count("eidos:begin") == 0

    # End-to-end CLI repro with AGENTS.md & CLAUDE.md + eidos init / init --force + eidos doctor --json
    repo = tmp_path / "fence_repo"
    _init_git_repo(repo, with_eidos=False)
    broken_agents = "# Notes\n\n```bash\necho hi\n"
    broken_claude = "# Claude Notes\n\n~~~bash\necho hi\n"
    (repo / "AGENTS.md").write_text(broken_agents, encoding="utf-8")
    (repo / "CLAUDE.md").write_text(broken_claude, encoding="utf-8")
    monkeypatch.chdir(repo)

    res_init1 = runner.invoke(app, ["init", "--title", "Fence Repo"])
    assert res_init1.exit_code == 0, res_init1.output
    res_init2 = runner.invoke(app, ["init", "--force", "--title", "Fence Repo"])
    assert res_init2.exit_code == 0, res_init2.output
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == broken_agents
    assert (repo / "CLAUDE.md").read_text(encoding="utf-8") == broken_claude

    _install_matching_skill(repo)
    res_doc = runner.invoke(app, ["doctor", "--json"])
    assert res_doc.exit_code == 1
    doc_payload = _parse_json(res_doc)
    assert doc_payload["healthy"] is False
    assert doc_payload["checks"]["agents_md"]["ok"] is False
    assert doc_payload["checks"]["agents_md"]["status"] == "malformed"
    assert "unclosed fenced code block" in doc_payload["checks"]["agents_md"]["detail"].lower()

    # Negative controls: valid closed fences, inline tilde spans, blockquote/list unclosed fences still append cleanly
    for name, valid_text in (
        ("closed.md", "# Notes\n\n```bash\necho hi\n```\n"),
        ("inline_tilde.md", "# Notes\n\n~~~strike~~~\n"),
        ("bq_unclosed.md", "> ```bash\n> echo hi\n"),
        ("list_unclosed.md", "- item\n\n  ```bash\n  echo hi\n"),
    ):
        p = tmp_path / name
        p.write_text(valid_text, encoding="utf-8")
        r_add = upsert_managed_block(p, "agents-md", "rules\n", root=tmp_path)
        assert r_add.status is BlockStatus.APPENDED, f"{name}: {r_add}"
        r_idem = upsert_managed_block(p, "agents-md", "rules\n", root=tmp_path)
        assert r_idem.status is BlockStatus.UNCHANGED
        parsed = read_managed_block(p, "agents-md")
        assert parsed is not None and parsed.inner == "rules\n"


# ---------------------------------------------------------------------------
# CLI-4: eidos doctor fails closed on unreadable eidos/ or regular file ./eidos
# ---------------------------------------------------------------------------


def test_cli4_doctor_fails_closed_on_unreadable_or_file_eidos_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-4: doctor reports healthy=False (exit 1) when ./eidos is a regular file or unreadable directory."""
    # 1. Regular file ./eidos blocking init
    file_repo = tmp_path / "file_eidos_repo"
    _init_git_repo(file_repo, with_eidos=False)
    (file_repo / "eidos").write_text("not a dir\n", encoding="utf-8")
    monkeypatch.chdir(file_repo)

    res_file_json = runner.invoke(app, ["doctor", "--json"])
    assert res_file_json.exit_code == 1
    fp = _parse_json(res_file_json)
    assert fp["healthy"] is False
    assert fp["checks"]["living_specs"]["ok"] is False
    assert "not a directory" in fp["checks"]["living_specs"]["detail"]

    res_file_rich = runner.invoke(app, ["doctor"])
    assert res_file_rich.exit_code == 1
    assert "not a directory" in res_file_rich.output

    # 2. Genuinely uninitialized repo stays healthy=True
    uninit_repo = tmp_path / "uninit_repo"
    _init_git_repo(uninit_repo, with_eidos=False)
    monkeypatch.chdir(uninit_repo)
    res_uninit = runner.invoke(app, ["doctor", "--json"])
    assert res_uninit.exit_code == 0, res_uninit.output
    assert _parse_json(res_uninit)["healthy"] is True

    if not _IS_POSIX_NON_ROOT:
        return

    # 3. chmod 000 and chmod 0444 eidos/ directory
    locked_repo = tmp_path / "locked_eidos_repo"
    eidos_dir = _init_git_repo(locked_repo, with_eidos=True)
    monkeypatch.chdir(locked_repo)
    try:
        for mode in (0o000, 0o444):
            os.chmod(eidos_dir, mode)
            for cmd in (["doctor", "--json"], ["doctor", "-p", "eidos", "--json"]):
                res_lock = runner.invoke(app, cmd)
                assert res_lock.exit_code == 1, f"mode={oct(mode)} cmd={cmd} out={res_lock.output}"
                lp = _parse_json(res_lock)
                assert lp["healthy"] is False
                assert lp["checks"]["living_specs"]["ok"] is False
                assert "unreadable" in lp["checks"]["living_specs"]["detail"].lower()

        # Direct stat() PermissionError branch on _detect_eidos_dir_access_issue
        os.chmod(eidos_dir, 0o755)
        locked_parent = tmp_path / "locked_parent"
        locked_parent.mkdir()
        os.chmod(locked_parent, 0o000)
        try:
            err = _detect_eidos_dir_access_issue(locked_parent / "eidos")
            assert err is not None and "unreadable" in err.lower()
        finally:
            os.chmod(locked_parent, 0o755)
    finally:
        if eidos_dir.exists():
            os.chmod(eidos_dir, stat.S_IRWXU)


# ---------------------------------------------------------------------------
# CLI-5: eidos doctor rejects bare repos and .git/ directories
# ---------------------------------------------------------------------------


def test_cli5_doctor_rejects_bare_repo_and_dot_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI-5: doctor requires git rev-parse --is-inside-work-tree stdout == 'true'."""
    bare = tmp_path / "bare.git"
    bare.mkdir()
    _git(bare, "init", "--bare")
    monkeypatch.chdir(bare)

    res_bare = runner.invoke(app, ["doctor", "--json"])
    assert res_bare.exit_code == 1
    bp = _parse_json(res_bare)
    assert bp["healthy"] is False
    assert bp["checks"]["git_repository"]["ok"] is False

    normal = tmp_path / "normal_repo"
    _init_git_repo(normal, with_eidos=True)
    monkeypatch.chdir(normal / ".git")

    res_dotgit = runner.invoke(app, ["doctor", "--json"])
    assert res_dotgit.exit_code == 1
    dp = _parse_json(res_dotgit)
    assert dp["healthy"] is False
    assert dp["checks"]["git_repository"]["ok"] is False

    monkeypatch.chdir(normal)
    res_dotgit_flag = runner.invoke(app, ["doctor", "-p", str(normal / ".git"), "--json"])
    assert res_dotgit_flag.exit_code == 1
    assert _parse_json(res_dotgit_flag)["checks"]["git_repository"]["ok"] is False


# ---------------------------------------------------------------------------
# CLI-6: eidos delta status fails closed on empty-string positional arguments
# ---------------------------------------------------------------------------


def test_cli6_delta_status_rejects_empty_positional_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI-6: delta status checks is not None so empty delta_id or new_status fails closed with exit 1."""
    repo = tmp_path / "delta_status_repo"
    _init_git_repo(repo, with_eidos=True, commit=True)
    monkeypatch.chdir(repo)

    res_create = runner.invoke(app, ["delta", "create", "DLT-2026-001", "--title", "Status Check"])
    assert res_create.exit_code == 0, res_create.output

    res_empty_status = runner.invoke(app, ["delta", "status", "DLT-2026-001", "", "--json"])
    assert res_empty_status.exit_code == 1, res_empty_status.output
    p_es = _parse_json(res_empty_status)
    assert p_es["success"] is False
    assert p_es["requested_status"] == ""

    res_empty_id_trans = runner.invoke(app, ["delta", "status", "", "approved", "--json"])
    assert res_empty_id_trans.exit_code == 1, res_empty_id_trans.output
    p_empty_id = _parse_json(res_empty_id_trans)
    assert p_empty_id["success"] is False

    res_empty_id_only = runner.invoke(app, ["delta", "status", "", "--json"])
    assert res_empty_id_only.exit_code == 1, res_empty_id_only.output
    assert "error" in _parse_json(res_empty_id_only)

    # Positive controls still work
    assert runner.invoke(app, ["delta", "status", "--json"]).exit_code == 0
    res_insp = runner.invoke(app, ["delta", "status", "DLT-2026-001", "--json"])
    assert res_insp.exit_code == 0
    assert _parse_json(res_insp)["id"].startswith("DLT-2026-001")


# ---------------------------------------------------------------------------
# CLI-7: Bounded positive ints emit exit 1 + valid JSON (never Click exit 2 or git_error)
# ---------------------------------------------------------------------------


def test_cli7_int_bounds_emit_exit1_json_and_cap_eval_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI-7: --limit/--commits/--max-files/--top-k enforce 1..MAX_SAFE_CLI_INT via fail_cli (exit 1 + JSON)."""
    repo = tmp_path / "int_bounds_repo"
    _init_git_repo(repo, with_eidos=True, commit=True)
    monkeypatch.chdir(repo)

    over_cap = str(MAX_SAFE_CLI_INT + 1)
    huge = "99999999999999999999999"

    bad_invocations = (
        ["index", "search", "Wave2", "--limit", "0", "--json"],
        ["index", "search", "Wave2", "--limit", "-3", "--json"],
        ["index", "search", "Wave2", "--limit", over_cap, "--json"],
        ["index", "find-symbol", "foo", "--limit", "0", "--json"],
        ["index", "find-symbol", "foo", "--limit", huge, "--json"],
        ["index", "find-references", "foo", "--limit", "0", "--json"],
        ["index", "find-references", "foo", "--limit", huge, "--json"],
        ["index", "eval", "--commits", "0", "--json"],
        ["index", "eval", "--commits", huge, "--json"],
        ["index", "eval", "--max-files", "0", "--json"],
        ["index", "eval", "--max-files", over_cap, "--json"],
        ["index", "eval", "--top-k", "0", "--json"],
        ["index", "eval", "--top-k", over_cap, "--json"],
        ["memory", "search", "Wave2", "--limit", "0", "--json"],
        ["memory", "search", "Wave2", "--limit", "-1", "--json"],
        ["memory", "search", "Wave2", "--limit", over_cap, "--json"],
    )
    for argv in bad_invocations:
        res = runner.invoke(app, argv)
        assert res.exit_code == 1, f"Expected exit 1 for {argv}, got {res.exit_code}: {res.output}"
        payload = _parse_json(res)
        assert "error" in payload and str(MAX_SAFE_CLI_INT) in payload["error"]

    # Non-JSON also exits 1 cleanly
    res_plain = runner.invoke(app, ["index", "eval", "--commits", "0"])
    assert res_plain.exit_code == 1
    assert "--commits" in res_plain.output


# ---------------------------------------------------------------------------
# CLI-8: Rootless monorepo validates EIDOS_* env vars before clean early-return
# ---------------------------------------------------------------------------


def test_cli8_rootless_monorepo_validates_env_vars_before_empty_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-8: context --uncommitted and index affected-tests --uncommitted fail closed on bad EIDOS_* in clean rootless monorepos."""
    mono = tmp_path / "rootless_mono"
    _init_git_repo(mono, with_eidos=False)
    for sub in ("svc-a", "svc-b"):
        ok, msg, _ = init_repository(mono / sub, title=f"Service {sub}")
        assert ok, msg
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "init rootless monorepo")
    monkeypatch.chdir(mono)

    monkeypatch.setenv("EIDOS_CONTEXT_TIER", "invalid_tier")
    monkeypatch.setenv("EIDOS_COCHANGE_ENABLED", "notabool")

    for argv in (
        ["context", "--uncommitted", "--json"],
        ["index", "affected-tests", "--uncommitted", "--json"],
        ["index", "affected-tests", "--uncommitted", "--format", "json"],
    ):
        res = runner.invoke(app, argv)
        assert res.exit_code == 1, f"Expected exit 1 for {argv}, got {res.exit_code}: {res.output}"
        payload = _parse_json(res)
        assert "error" in payload and payload.get("errors")

    res_plain_ctx = runner.invoke(app, ["context", "--uncommitted"])
    assert res_plain_ctx.exit_code == 1
    res_plain_at = runner.invoke(app, ["index", "affected-tests", "--uncommitted"])
    assert res_plain_at.exit_code == 1

    # Valid env overrides are respected on the clean early-return path
    monkeypatch.setenv("EIDOS_CONTEXT_TIER", "deep")
    monkeypatch.setenv("EIDOS_COCHANGE_ENABLED", "false")
    res_ctx_ok = runner.invoke(app, ["context", "--uncommitted", "--json"])
    assert res_ctx_ok.exit_code == 0, res_ctx_ok.output
    assert _parse_json(res_ctx_ok)["tier"] == "deep"

    res_at_ok = runner.invoke(app, ["index", "affected-tests", "--uncommitted", "--json"])
    assert res_at_ok.exit_code == 0, res_at_ok.output
    assert _parse_json(res_at_ok)["include_cochange"] is False


# ---------------------------------------------------------------------------
# CLI-9 & CLI-10: affected-tests --file "" and index semantic ""
# ---------------------------------------------------------------------------


def test_cli9_and_cli10_empty_file_and_empty_semantic_action_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-9 & CLI-10: affected-tests --file '' and index semantic '' fail closed with exit 1."""
    repo = tmp_path / "empty_arg_repo"
    _init_git_repo(repo, with_eidos=True, commit=True)
    (repo / "dirty.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(repo)

    # CLI-9: empty/whitespace/comma-only --file never falls back to --uncommitted
    for bad_file in ("", "   ", ",,,"):
        res = runner.invoke(app, ["index", "affected-tests", "--file", bad_file, "--json"])
        assert res.exit_code == 1, f"Expected exit 1 for --file {bad_file!r}, got {res.output}"
        assert "error" in _parse_json(res)

    res_at_plain = runner.invoke(app, ["index", "affected-tests", "--file", ""])
    assert res_at_plain.exit_code == 1

    # Omitting --file still defaults to --uncommitted and picks up dirty.py
    res_default = runner.invoke(app, ["index", "affected-tests", "--json"])
    assert res_default.exit_code == 0, res_default.output
    assert "dirty.py" in _parse_json(res_default)["changed_files"]

    # CLI-10: index semantic "" fails closed identically to "   "
    for bad_action in ("", "   "):
        res_sem = runner.invoke(app, ["index", "semantic", bad_action, "--json"])
        assert res_sem.exit_code == 1, f"Expected exit 1 for semantic {bad_action!r}: {res_sem.output}"
        assert "Unknown semantic action" in _parse_json(res_sem)["error"]

    # Omitting action still defaults to status
    res_sem_ok = runner.invoke(app, ["index", "semantic", "--json"])
    assert res_sem_ok.exit_code == 0, res_sem_ok.output


# ---------------------------------------------------------------------------
# CLI-11: spec discover -p <uninitialized non-git dir named specs/eidos/.spec>
# ---------------------------------------------------------------------------


def test_cli11_spec_discover_uninitialized_specs_or_eidos_dir_scans_target_not_parent(
    tmp_path: Path,
) -> None:
    """CLI-11: uninitialized non-git dirs named specs/eidos/.spec scan themselves instead of parent."""
    for dirname in ("specs", "eidos", ".spec"):
        base = tmp_path / f"case_{dirname.strip('.')}"
        base.mkdir()
        (base / "package.json").write_text('{"name": "parent-pkg"}\n', encoding="utf-8")
        child = base / dirname
        child.mkdir()
        (child / "pyproject.toml").write_text('[project]\nname = "child-pkg"\n', encoding="utf-8")

        res = runner.invoke(app, ["spec", "discover", "-p", str(child), "--json"])
        assert res.exit_code == 0, f"{dirname}: {res.output}"
        bp = _parse_json(res)
        assert Path(bp["repo_root"]).resolve() == child.resolve()
        ids = [c["suggested_id"] for c in bp["containers"]]
        assert "CNT-CHILD-PKG" in ids
        assert "CNT-PARENT-PKG" not in ids

    # Positive control: initialized parent/eidos (with Eidos markers) still resolves repo_root to parent
    init_parent = tmp_path / "initialized_parent"
    init_eidos = _init_git_repo(init_parent, with_eidos=True)
    (init_parent / "package.json").write_text('{"name": "parent-init"}\n', encoding="utf-8")
    res_init = runner.invoke(app, ["spec", "discover", "-p", str(init_eidos), "--json"])
    assert res_init.exit_code == 0, res_init.output
    bp_init = _parse_json(res_init)
    assert Path(bp_init["repo_root"]).resolve() == init_parent.resolve()


# ---------------------------------------------------------------------------
# CLI-12: delta changelog rejects whitespace-only / empty / NUL-byte --output
# ---------------------------------------------------------------------------


def test_cli12_delta_changelog_rejects_whitespace_empty_or_nul_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-12: delta changelog -o rejects empty, whitespace-only, and NUL-byte paths without writing literal files."""
    repo = tmp_path / "changelog_repo"
    _init_git_repo(repo, with_eidos=True, commit=True)
    monkeypatch.chdir(repo)

    for bad_out in ("   ", "", "\t\n"):
        res = runner.invoke(app, ["delta", "changelog", "-o", bad_out, "--no-docs"])
        assert res.exit_code == 1, f"Expected exit 1 for -o {bad_out!r}: {res.output}"
        assert "Invalid --output" in res.output
    assert "   " not in {p.name for p in repo.iterdir()}

    with pytest.raises(typer.Exit) as exc_nul:
        _parse_changelog_output("bad\x00.md")
    assert exc_nul.value.exit_code == 1
    with pytest.raises(typer.Exit) as exc_path_ws:
        _parse_changelog_output(Path("   "))
    assert exc_path_ws.value.exit_code == 1
    assert _parse_changelog_output(Path("OUT.md")) == Path("OUT.md")

    # Positive control: valid custom output succeeds
    res_ok = runner.invoke(app, ["delta", "changelog", "-o", "CUSTOM_CHANGELOG.md", "--no-docs"])
    assert res_ok.exit_code == 0, res_ok.output
    assert (repo / "CUSTOM_CHANGELOG.md").is_file()


# ---------------------------------------------------------------------------
# CLI-13: spec show rejects agent/memory & spec schema --help states all 17 schemas
# ---------------------------------------------------------------------------


def test_cli13_spec_show_rejects_agent_memory_and_schema_help_says_17(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CLI-13: eidos spec show rejects MEM-* / agent/memory docs and spec schema --help says 17 schemas."""
    repo = tmp_path / "spec_mem_repo"
    _init_git_repo(repo, with_eidos=True, commit=True)
    monkeypatch.chdir(repo)

    res_add = runner.invoke(
        app,
        ["memory", "add", "--title", "Remember Cache", "--guidance", "Clear cache before rebuild.", "--json"],
    )
    assert res_add.exit_code == 0, res_add.output
    mem_payload = _parse_json(res_add)
    mem_id = mem_payload["id"]
    mem_rel = mem_payload["relative_path"]

    for target in (mem_id, mem_rel):
        res_show = runner.invoke(app, ["spec", "show", target])
        assert res_show.exit_code == 1, f"Expected exit 1 for spec show {target!r}: {res_show.output}"
        assert f"eidos memory show {mem_id}" in res_show.output

    res_help = runner.invoke(app, ["spec", "schema", "--help"])
    assert res_help.exit_code == 0, res_help.output
    assert "all 17 schemas" in res_help.output
    assert "all 16 schemas" not in res_help.output

    res_schemas = runner.invoke(app, ["spec", "schema", "--json"])
    assert res_schemas.exit_code == 0, res_schemas.output
    assert _parse_json(res_schemas)["count"] == 17
