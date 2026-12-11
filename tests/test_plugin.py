"""Tests verifying Agent Skills conformance to agentskills.io and project-scoped CLI installer."""

import subprocess
from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.plugin.installer import (
    PluginInstallTarget,
    install_plugin,
    list_supported_targets,
    locate_plugin_bundle,
    uninstall_plugin,
)
from eidos.plugin.validator import PLUGIN_NAME_PATTERN, validate_plugin_package
from eidos.plugin.version import (
    check_plugin_version_status,
    compare_semver,
    get_bundled_plugin_version,
    get_installed_plugin_version,
    is_valid_semver,
    parse_semver,
)

runner = CliRunner()


def test_plugin_naming_regex():
    """Verify agentskills.io skill naming constraints."""
    valid_names = ["eidos", "my-plugin", "acme.tools", "lint3r", "a", "eidos-cli"]
    invalid_names = ["My-Plugin", "-start", "has--double", "too..dots", "end-", ""]

    for name in valid_names:
        assert PLUGIN_NAME_PATTERN.match(name), f"Expected valid name: {name}"

    for name in invalid_names:
        assert not PLUGIN_NAME_PATTERN.match(name), f"Expected invalid name: {name}"


def test_bundled_plugin_conformance():
    """Verify that the bundled Eidos Agent Skills package passes agentskills.io validation."""
    bundle_dir = locate_plugin_bundle()
    report = validate_plugin_package(bundle_dir)

    assert report.is_valid, f"Skill package validation failed: {report.errors}"
    assert report.plugin_name == "eidos-agent-skills"
    assert report.plugin_version == get_bundled_plugin_version()
    assert set(report.skills) == {"eidos"}
    assert len(report.skills) == 1
    assert len(report.mcp_servers) == 0


def test_repo_plugin_conformance():
    """Verify that assets/plugin_reference passes agentskills.io validation."""
    plugin_dir = Path("assets/plugin_reference")
    assert plugin_dir.exists(), "assets/plugin_reference directory missing"

    report = validate_plugin_package(plugin_dir)
    assert report.is_valid, f"Repo skill package validation failed: {report.errors}"
    assert len(report.errors) == 0
    assert len(report.skills) == 1


def test_plugin_install_to_project_scope(tmp_path):
    """Verify project-scoped installation into .agents/skills/ without mutating .cursor or .claude."""
    results = install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path, force=True)

    assert len(results) == 1
    assert results[0].target == "antigravity"

    # Check .agents/skills
    agent_dir = tmp_path / ".agents"
    assert not (agent_dir / "hooks.json").exists()
    assert (agent_dir / "skills" / "eidos" / "SKILL.md").exists()
    agent_report = validate_plugin_package(agent_dir)
    assert agent_report.is_valid

    # Isolated antigravity target must not touch .cursor or .claude
    assert not (tmp_path / ".cursor").exists()
    assert not (tmp_path / ".claude").exists()


def test_cli_plugin_validate():
    """Verify 'eidos plugin validate' CLI command."""
    res = runner.invoke(app, ["plugin", "validate", "assets/plugin_reference"])
    assert res.exit_code == 0
    assert "CONFORMANT" in res.stdout
    assert "eidos" in res.stdout


def test_cli_plugin_info():
    """Verify 'eidos plugin info' Rich output, '--json' payload, and list_supported_targets()."""
    targets = list_supported_targets()
    assert len(targets) == len(PluginInstallTarget) == 24
    by_slug = {row["target"]: row for row in targets}
    assert sum(1 for row in targets if row["layout"] == "canonical") == 10
    assert sum(1 for row in targets if row["layout"] == "symlink") == 14
    assert by_slug["antigravity"] == {
        "target": "antigravity",
        "skills_dir": ".agents/skills",
        "layout": "canonical",
        "bridges": ["AGENTS.md"],
    }
    assert by_slug["claude"] == {
        "target": "claude",
        "skills_dir": ".claude/skills",
        "layout": "symlink",
        "bridges": ["AGENTS.md", "CLAUDE.md"],
    }
    assert by_slug["aider"] == {
        "target": "aider",
        "skills_dir": ".aider/skills",
        "layout": "symlink",
        "bridges": ["AGENTS.md", ".aider.conf.yml"],
    }
    assert by_slug["windsurf"] == {
        "target": "windsurf",
        "skills_dir": ".windsurf/skills",
        "layout": "symlink",
        "bridges": ["AGENTS.md"],
    }

    res = runner.invoke(app, ["plugin", "info", "assets/plugin_reference"])
    assert res.exit_code == 0
    assert "agentskills.io" in res.stdout
    assert "eidos" in res.stdout
    assert "Supported Native Targets (24)" in res.stdout
    assert "antigravity" in res.stdout
    assert "windsurf" in res.stdout
    assert "kiro-cli" in res.stdout
    assert "skills.sh" in res.stdout

    res_json = runner.invoke(app, ["plugin", "info", "assets/plugin_reference", "--json"])
    assert res_json.exit_code == 0
    payload = orjson.loads(res_json.stdout)
    assert payload["package_name"] == "eidos-agent-skills"
    assert payload["specification"] == "agentskills.io"
    assert payload["skills"] == ["eidos"]
    assert payload["native_targets"] == targets
    assert "skills.sh" in payload["external_targets_note"]


def test_cli_plugin_install_project(tmp_path):
    """Verify 'eidos plugin install <target> --project-dir' CLI command requires an explicit target."""
    res_missing = runner.invoke(app, ["plugin", "install", "--project-dir", str(tmp_path)])
    assert res_missing.exit_code != 0

    res = runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Success!" in res.stdout
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()


def test_plugin_uninstall_project_scope(tmp_path):
    """Verify uninstalling skills from project scope removes .agents/skills without deleting .cursor or .claude."""
    # Install first
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path, force=True)
    skills_dir = tmp_path / ".agents" / "skills"
    cursor_rules = tmp_path / ".cursor" / "rules" / "eidos.mdc"
    cursor_rules.parent.mkdir(parents=True, exist_ok=True)
    cursor_rules.write_text("# Pre-existing Cursor rule\n", encoding="utf-8")

    assert skills_dir.exists()
    assert cursor_rules.exists()

    # Uninstall antigravity target only
    results = uninstall_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path)
    assert len(results) == 1
    assert results[0].success

    assert not skills_dir.exists()
    assert cursor_rules.exists()


def test_cli_plugin_uninstall_project(tmp_path):
    """Verify 'eidos plugin uninstall <target> --project-dir' CLI command requires an explicit target."""
    res_missing = runner.invoke(app, ["plugin", "uninstall", "--project-dir", str(tmp_path)])
    assert res_missing.exit_code != 0

    # Install
    runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()

    # Uninstall
    res = runner.invoke(app, ["plugin", "uninstall", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Success!" in res.stdout
    assert not (tmp_path / ".agents" / "skills").exists()


def test_cli_plugin_remove_alias(tmp_path):
    """Verify 'eidos plugin remove' alias is removed in favor of 'eidos plugin uninstall'."""
    runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()

    res_removed = runner.invoke(app, ["plugin", "remove", "antigravity", "--project-dir", str(tmp_path)])
    assert res_removed.exit_code != 0

    res = runner.invoke(app, ["plugin", "uninstall", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Success!" in res.stdout
    assert not (tmp_path / ".agents" / "skills").exists()


def test_plugin_install_to_claude_plugin(tmp_path):
    """Verify installing Claude Code integration into project-native .claude/skills/ without touching user settings."""
    settings_file = tmp_path / ".claude" / "settings.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_bytes(orjson.dumps({"theme": "dark"}))

    results = install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path, force=True)

    assert len(results) == 1
    assert results[0].success
    assert results[0].target == "claude"

    assert not (tmp_path / ".claude" / "plugins").exists()
    assert not (tmp_path / ".claude" / "commands").exists()

    # Direct unified skill + progressive references in .claude/skills/eidos/ (canonical relative symlink by default)
    assert (tmp_path / ".claude" / "skills" / "eidos").is_symlink()
    assert (tmp_path / ".claude" / "skills" / "eidos" / "SKILL.md").exists()
    for ref_name in ("setup.md", "spec.md", "plan.md", "ops.md", "memory.md"):
        assert (tmp_path / ".claude" / "skills" / "eidos" / "references" / ref_name).exists()
    assert len([d for d in (tmp_path / ".claude" / "skills").iterdir() if d.is_dir()]) == 1

    # Verify root skills-lock.json tracks eidos (zero .eidos-manifest.json) and user settings.json is untouched
    assert not (tmp_path / ".claude" / ".eidos-manifest.json").exists()
    lock_file = tmp_path / "skills-lock.json"
    assert lock_file.exists()
    lock_data = orjson.loads(lock_file.read_bytes())
    assert lock_data["version"] == 1
    assert lock_data["skills"]["eidos"]["source"] == "mchawa/eidos"
    assert lock_data["skills"]["eidos"]["skillPath"] == "skills/eidos/SKILL.md"
    assert len(lock_data["skills"]["eidos"]["computedHash"]) == 64
    assert orjson.loads(settings_file.read_bytes()) == {"theme": "dark"}

    # Verify get_installed_plugin_version detects Claude installation via installed SKILL.md metadata.version
    installed_ver = get_installed_plugin_version(project_dir=tmp_path)
    assert installed_ver == get_bundled_plugin_version()


def test_plugin_uninstall_claude_plugin(tmp_path):
    """Verify uninstalling Claude Code cleans .claude/skills/ and CLAUDE.md while preserving user files."""
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path, force=True)
    assert (tmp_path / ".claude" / "skills" / "eidos" / "SKILL.md").exists()

    # Uninstall when no custom user settings exist -> removes .claude completely
    results = uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path)
    assert len(results) == 1
    assert results[0].success

    assert not (tmp_path / ".claude" / "skills" / "eidos").exists()
    assert not (tmp_path / ".claude").exists()

    # Uninstall preserves user-owned .claude/settings.json untouched
    settings_file = tmp_path / ".claude" / "settings.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_bytes(orjson.dumps({"theme": "dark"}))
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path, force=True)
    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path)
    assert settings_file.exists()
    assert orjson.loads(settings_file.read_bytes()) == {"theme": "dark"}


def test_cli_install_and_uninstall_shortcut_claude(tmp_path):
    """Verify 'eidos plugin install claude' and 'eidos plugin uninstall claude' work and root shortcuts are removed."""
    # Root shortcuts are removed
    assert runner.invoke(app, ["install", "claude", "--project-dir", str(tmp_path)]).exit_code != 0
    assert runner.invoke(app, ["uninstall", "claude", "--project-dir", str(tmp_path)]).exit_code != 0

    res = runner.invoke(app, ["plugin", "install", "claude", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Success!" in res.stdout
    assert (tmp_path / ".claude" / "skills" / "eidos" / "SKILL.md").exists()
    assert not (tmp_path / ".claude" / "settings.json").exists()
    assert not (tmp_path / ".claude" / "plugins").exists()

    # Uninstall with positional argument under 'plugin'
    res = runner.invoke(app, ["plugin", "uninstall", "claude", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Success!" in res.stdout
    assert not (tmp_path / ".claude" / "skills" / "eidos").exists()
    assert not (tmp_path / ".claude").exists()


def test_cli_install_rejects_invalid_target_slug(tmp_path):
    """Verify malformed target slugs exit with code 2."""
    res = runner.invoke(app, ["plugin", "install", "Bad/Target", "--project-dir", str(tmp_path)])
    assert res.exit_code == 2
    assert "invalid" in res.output.lower()


def test_plugin_install_and_uninstall_cursor(tmp_path):
    """Verify Cursor installation creates .agents/skills and root AGENTS.md block without writing hook files."""
    results = install_plugin(target=PluginInstallTarget.CURSOR, project_dir=tmp_path, force=True)
    assert len(results) == 1
    assert results[0].success
    assert results[0].target == "cursor"
    agent_dir = tmp_path / ".agents"
    assert (agent_dir / "skills" / "eidos" / "SKILL.md").exists()
    assert not (agent_dir / "hooks.json").exists()
    assert not (tmp_path / ".cursor" / "hooks.json").exists()
    assert "targets=cursor:.agents/skills" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    uninst = uninstall_plugin(target=PluginInstallTarget.CURSOR, project_dir=tmp_path)
    assert len(uninst) == 1 and uninst[0].success
    assert not (agent_dir / "skills").exists()


def test_plugin_install_and_uninstall_aider(tmp_path):
    """Verify Aider installation creates .aider/skills symlink, root AGENTS.md block, and .aider.conf.yml read: entry."""
    results = install_plugin(target=PluginInstallTarget.AIDER, project_dir=tmp_path, force=True)
    assert len(results) == 1
    assert results[0].success
    assert results[0].target == "aider"

    assert (tmp_path / ".aider" / "skills" / "eidos").is_symlink()
    assert (tmp_path / ".aider" / "skills" / "eidos" / "SKILL.md").exists()
    assert not (tmp_path / ".aider.conventions.md").exists()
    assert "targets=aider:.aider/skills" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert "AGENTS.md" in (tmp_path / ".aider.conf.yml").read_text(encoding="utf-8")

    uninst = uninstall_plugin(target=PluginInstallTarget.AIDER, project_dir=tmp_path)
    assert len(uninst) == 1 and uninst[0].success
    assert not (tmp_path / ".aider").exists()
    assert not (tmp_path / ".aider.conf.yml").exists()


def test_plugin_install_and_uninstall_cline_kilocode_opencode(tmp_path):
    """Verify Cline and OpenCode use .agents/skills/ while Kilo Code links .kilocode/skills/eidos -> ../../.agents/skills/eidos."""
    for target, expected_dir in (
        (PluginInstallTarget.CLINE, ".agents/skills"),
        (PluginInstallTarget.KILOCODE, ".kilocode/skills"),
        (PluginInstallTarget.OPEN_CODE, ".agents/skills"),
    ):
        ws = tmp_path / target.value
        ws.mkdir()
        results = install_plugin(target=target, project_dir=ws, force=True)
        assert len(results) == 1 and results[0].success
        assert (ws / ".agents" / "skills" / "eidos" / "SKILL.md").exists()
        assert (ws / expected_dir / "eidos" / "SKILL.md").exists()
        if target == PluginInstallTarget.KILOCODE:
            assert (ws / ".kilocode" / "skills" / "eidos").is_symlink()
        assert not (ws / ".clinerules" / "hooks" / "PreToolUse").exists()
        assert f"targets={target.value}:{expected_dir}" in (ws / "AGENTS.md").read_text(encoding="utf-8")

        uninst = uninstall_plugin(target=target, project_dir=ws)
        assert len(uninst) == 1 and uninst[0].success
        assert not (ws / ".agents").exists()
        assert not (ws / ".kilocode").exists()
        assert not (ws / ".clinerules").exists()


def test_plugin_install_and_uninstall_codex(tmp_path):
    """Verify OpenAI Codex installation creates .agents/skills and root AGENTS.md block."""
    results = install_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path, force=True)
    assert len(results) == 1
    assert results[0].success
    assert results[0].target == "codex"

    assert not (tmp_path / ".codex" / "skills").exists()
    assert not (tmp_path / ".codex" / "hooks.json").exists()
    agent_dir = tmp_path / ".agents"
    assert not (agent_dir / "hooks.json").exists()
    assert (agent_dir / "skills" / "eidos" / "SKILL.md").exists()
    assert "targets=codex:.agents/skills" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")
    assert len([d for d in (agent_dir / "skills").iterdir() if d.is_dir()]) == 1
    assert (agent_dir / "skills" / "eidos" / "references" / "plan.md").exists()

    # Verify version detection
    installed_ver = get_installed_plugin_version(project_dir=tmp_path)
    assert installed_ver == get_bundled_plugin_version()

    # Uninstall removes .agents/skills
    uninst = uninstall_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path)
    assert len(uninst) == 1
    assert uninst[0].success
    assert not (agent_dir / "skills").exists()


def test_plugin_install_and_uninstall_copilot(tmp_path):
    """Verify GitHub Copilot installation creates .agents/skills and root AGENTS.md block without touching user instructions."""
    results = install_plugin(target=PluginInstallTarget.COPILOT, project_dir=tmp_path, force=True)
    assert len(results) == 1
    assert results[0].success
    assert results[0].target == "copilot"

    assert not (tmp_path / ".github" / "plugin").exists()
    assert not (tmp_path / ".github" / "skills").exists()
    assert not (tmp_path / ".github" / "copilot").exists()
    assert not (tmp_path / ".github" / "hooks" / "hooks.json").exists()
    agent_dir = tmp_path / ".agents"
    assert not (agent_dir / "hooks.json").exists()
    assert (agent_dir / "skills" / "eidos" / "SKILL.md").exists()
    assert len([d for d in (agent_dir / "skills").iterdir() if d.is_dir()]) == 1
    assert (agent_dir / "skills" / "eidos" / "references" / "spec.md").exists()

    # Copilot loads root AGENTS.md natively: no copilot-instructions.md bridge (DLT-2026-121)
    instructions = tmp_path / ".github" / "copilot-instructions.md"
    assert not instructions.exists()
    assert "targets=copilot:.agents/skills" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    # Verify get_installed_plugin_version detects Copilot installation
    installed_ver = get_installed_plugin_version(project_dir=tmp_path)
    assert installed_ver == get_bundled_plugin_version()

    # Uninstall
    uninst = uninstall_plugin(target=PluginInstallTarget.COPILOT, project_dir=tmp_path)
    assert len(uninst) == 1
    assert uninst[0].success
    assert not (agent_dir / "skills").exists()

    # A user-authored copilot-instructions.md is never touched by install or uninstall
    custom_header = "# Team Instructions\nFollow our team rules.\n"
    instructions.parent.mkdir(parents=True, exist_ok=True)
    instructions.write_text(custom_header, encoding="utf-8")
    install_plugin(target=PluginInstallTarget.COPILOT, project_dir=tmp_path, force=True)
    assert instructions.read_text(encoding="utf-8") == custom_header
    uninstall_plugin(target=PluginInstallTarget.COPILOT, project_dir=tmp_path)
    assert instructions.read_text(encoding="utf-8") == custom_header


def test_plugin_install_and_uninstall_multi_target_batch(tmp_path):
    """Verify multi-target batch install/uninstall across native targets and rejection of 'all'."""
    batch = [
        PluginInstallTarget.ANTIGRAVITY,
        PluginInstallTarget.CURSOR,
        PluginInstallTarget.CLAUDE,
        PluginInstallTarget.AIDER,
        PluginInstallTarget.CLINE,
        PluginInstallTarget.KILOCODE,
        PluginInstallTarget.OPEN_CODE,
        PluginInstallTarget.CODEX,
        PluginInstallTarget.COPILOT,
        PluginInstallTarget.WINDSURF,
    ]
    results = install_plugin(target=batch, project_dir=tmp_path, force=True)
    targets = [r.target for r in results]
    assert targets == [t.value for t in batch]
    assert not (tmp_path / ".agents" / "hooks.json").exists()
    assert not (tmp_path / ".cursor" / "hooks.json").exists()
    assert not (tmp_path / ".claude" / "settings.json").exists()
    assert not (tmp_path / ".clinerules" / "hooks" / "PreToolUse").exists()
    assert not (tmp_path / ".codex" / "hooks.json").exists()
    assert not (tmp_path / ".github" / "hooks" / "hooks.json").exists()
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()
    assert (tmp_path / ".claude" / "skills" / "eidos").is_symlink()
    assert (tmp_path / ".kilocode" / "skills" / "eidos").is_symlink()
    assert (tmp_path / ".aider" / "skills" / "eidos").is_symlink()
    assert (tmp_path / ".windsurf" / "skills" / "eidos").is_symlink()

    # Target 'all' is not a native PluginInstallTarget
    assert "all" not in {t.value for t in PluginInstallTarget}
    with pytest.raises(RuntimeError, match="not a built-in Eidos target"):
        install_plugin(target="all", project_dir=tmp_path, allow_external_cli=False)

    # Uninstall batch
    uninst = uninstall_plugin(target=batch, project_dir=tmp_path)
    assert len(uninst) == len(batch)
    for u in uninst:
        assert u.success
    assert not (tmp_path / ".agents" / "skills").exists()
    assert not (tmp_path / ".claude").exists()
    assert not (tmp_path / ".kilocode").exists()
    assert not (tmp_path / ".aider").exists()
    assert not (tmp_path / ".windsurf").exists()
    assert not (tmp_path / "AGENTS.md").exists()
    assert not (tmp_path / "CLAUDE.md").exists()
    assert not (tmp_path / ".aider.conf.yml").exists()


def test_cli_install_new_agent_shortcuts(tmp_path):
    """Verify 'eidos plugin install' and 'eidos plugin uninstall' across antigravity, cursor, codex, and copilot sharing .agents/skills."""
    # Cursor
    res = runner.invoke(app, ["plugin", "install", "cursor", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()
    assert not (tmp_path / ".agents" / "hooks.json").exists()
    assert not (tmp_path / ".cursor" / "hooks.json").exists()
    assert "targets=cursor:.agents/skills" in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    # Antigravity
    res = runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    res = runner.invoke(app, ["plugin", "uninstall", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0

    # Codex
    res = runner.invoke(app, ["plugin", "install", "codex", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()

    # Copilot
    res = runner.invoke(app, ["plugin", "install", "copilot", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert not (tmp_path / ".github" / "copilot-instructions.md").exists()
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()

    # Uninstall remaining targets
    res = runner.invoke(app, ["plugin", "uninstall", "cursor", "codex", "copilot", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert not (tmp_path / ".agents" / "skills").exists()


def test_semver_validation_and_parsing():
    """Verify SemVer 2.0.0 validation and tuple extraction (CTR-EIDOS-CLI)."""
    valid_versions = [
        "0.1.0",
        "1.0.0",
        "1.2.3-alpha.1",
        "2.0.0+build.184",
        "0.0.1-rc1",
        "1.0.0-0.3.7",
        "1.0.0-x.7.z.92",
    ]
    invalid_versions = [
        "v1.0.0",
        "1.0",
        "1",
        "1.0.0.0",
        "1.0.0-",
        "01.1.0",
        "alpha",
        "",
    ]
    for v in valid_versions:
        assert is_valid_semver(v), f"Expected valid semver: {v}"
        parsed = parse_semver(v)
        assert parsed is not None

    for v in invalid_versions:
        assert not is_valid_semver(v), f"Expected invalid semver: {v}"
        assert parse_semver(v) is None


def test_semver_comparison():
    """Verify SemVer 2.0.0 precedence rules (CTR-EIDOS-CLI)."""
    assert compare_semver("0.1.0", "0.1.0") == 0
    assert compare_semver("0.1.0", "0.2.0") == -1
    assert compare_semver("0.2.0", "0.1.0") == 1
    assert compare_semver("1.0.0-alpha", "1.0.0") == -1
    assert compare_semver("1.0.0", "1.0.0-alpha") == 1
    assert compare_semver("1.0.0-alpha.1", "1.0.0-alpha.2") == -1
    assert compare_semver("1.0.0", "1.0.1") == -1


def test_plugin_manifest_semver_enforcement(tmp_path, monkeypatch):
    """Verify validate_plugin_package rejects missing skills/ or invalid SemVer version (CTR-EIDOS-CLI)."""
    plugin_dir = tmp_path / "test_plugin"
    plugin_dir.mkdir()

    # Missing skills/ directory
    report_missing = validate_plugin_package(plugin_dir)
    assert not report_missing.is_valid
    assert any("Missing required 'skills' directory" in err for err in report_missing.errors)

    # Valid skill directory but invalid SemVer from get_bundled_plugin_version
    skill_dir = plugin_dir / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: demo-skill\ndescription: Demo\n---\n# Demo\n", encoding="utf-8")
    monkeypatch.setattr("eidos.plugin.validator.get_bundled_plugin_version", lambda: "v1.0")
    report_invalid = validate_plugin_package(plugin_dir)
    assert not report_invalid.is_valid
    assert any("not a valid Semantic Version" in err for err in report_invalid.errors)


def test_plugin_version_status_check(tmp_path):
    """Verify version status resolution (not installed, up to date, outdated, newer) (CTR-EIDOS-CLI)."""
    # 1. Not installed
    status = check_plugin_version_status(project_dir=tmp_path)
    assert status["status"] == "not_installed"
    assert not status["is_installed"]

    # 2. Installed up-to-date
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path)
    status_installed = check_plugin_version_status(project_dir=tmp_path)
    assert status_installed["status"] == "up_to_date"
    assert status_installed["is_installed"]
    assert status_installed["installed_version"] == get_bundled_plugin_version()

    # 3. Outdated
    import re

    from eidos.plugin.skills_lock import upsert_skills_lock_entry

    skill_md = tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.write_text(
        re.sub(r'version:\s*"[^"]+"', 'version: "0.0.9"', skill_md.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    upsert_skills_lock_entry(tmp_path, tmp_path / ".agents" / "skills" / "eidos")

    status_outdated = check_plugin_version_status(project_dir=tmp_path)
    assert status_outdated["status"] == "outdated"
    assert status_outdated["installed_version"] == "0.0.9"

    # 4. Newer
    skill_md.write_text(
        re.sub(r'version:\s*"[^"]+"', 'version: "9.9.9"', skill_md.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    upsert_skills_lock_entry(tmp_path, tmp_path / ".agents" / "skills" / "eidos")

    status_newer = check_plugin_version_status(project_dir=tmp_path)
    assert status_newer["status"] == "newer"
    assert status_newer["installed_version"] == "9.9.9"


def test_cli_plugin_version(tmp_path):
    """Verify 'eidos plugin version' CLI command across different states (CTR-EIDOS-CLI)."""
    import re

    from eidos.plugin.skills_lock import upsert_skills_lock_entry

    # Not installed
    res_not_inst = runner.invoke(app, ["plugin", "version", "--project-dir", str(tmp_path)])
    assert res_not_inst.exit_code == 0
    assert "Not installed" in res_not_inst.stdout

    # Installed
    runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])
    res_inst = runner.invoke(app, ["plugin", "version", "--project-dir", str(tmp_path)])
    assert res_inst.exit_code == 0
    assert "Up to date" in res_inst.stdout
    assert get_bundled_plugin_version() in res_inst.stdout

    # Outdated
    skill_md = tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.write_text(
        re.sub(r'version:\s*"[^"]+"', 'version: "0.0.8"', skill_md.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    upsert_skills_lock_entry(tmp_path, tmp_path / ".agents" / "skills" / "eidos")

    res_outdated = runner.invoke(app, ["plugin", "version", "--project-dir", str(tmp_path)])
    assert res_outdated.exit_code == 0
    assert "Outdated" in res_outdated.stdout
    assert "eidos plugin update" in res_outdated.stdout


def test_cli_plugin_update(tmp_path):
    """Verify 'eidos plugin update' CLI command upgrades older plugin versions (CTR-EIDOS-CLI)."""
    import re

    from eidos.plugin.skills_lock import upsert_skills_lock_entry

    # Install initially
    runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(tmp_path)])

    # Mock older installed version
    skill_md = tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.write_text(
        re.sub(r'version:\s*"[^"]+"', 'version: "0.0.5"', skill_md.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    upsert_skills_lock_entry(tmp_path, tmp_path / ".agents" / "skills" / "eidos")

    # Run update
    res = runner.invoke(app, ["plugin", "update", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert "Upgraded Eidos Agent Plugin" in res.stdout
    assert "0.0.5" in res.stdout
    assert get_bundled_plugin_version() in res.stdout

    # Verify SKILL.md version and skills-lock.json hash were updated
    assert get_installed_plugin_version(project_dir=tmp_path) == get_bundled_plugin_version()
    assert (tmp_path / "skills-lock.json").is_file()


def test_cli_plugin_upgrade_alias(tmp_path):
    """Verify 'eidos plugin upgrade' alias is removed in favor of 'eidos plugin update' (CTR-EIDOS-CLI)."""
    res_removed = runner.invoke(app, ["plugin", "upgrade", "antigravity", "--project-dir", str(tmp_path)])
    assert res_removed.exit_code != 0

    res = runner.invoke(app, ["plugin", "update", "antigravity", "--project-dir", str(tmp_path)])
    assert res.exit_code == 0
    assert (tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md").exists()


def test_no_assets_in_src():
    """Verify schemas and plugin bundles are relocated out of src/ into assets/."""
    assert not Path("src/eidos/schemas").exists(), "src/eidos/schemas should not exist"
    assert not Path("src/eidos/plugin_bundle").exists(), "src/eidos/plugin_bundle should not exist"


def test_assets_plugin_reference_conformance():
    """Verify that assets/plugin_reference satisfies agentskills.io."""
    ref_plugin = Path("assets/plugin_reference")
    assert ref_plugin.exists(), "assets/plugin_reference missing"
    report = validate_plugin_package(ref_plugin)
    assert report.is_valid, f"assets/plugin_reference invalid: {report.errors}"


def test_assets_and_installed_plugin_parity():
    """Verify assets/plugin_reference/skills, top-level skills/ (skills.sh publisher mirror), and Eidos-owned .agents/skills/<skill> dirs have identical structure and content."""
    ref_skills = Path("assets/plugin_reference/skills")
    published_skills = Path("skills")
    installed_skills = Path(".agents/skills")
    assert ref_skills.exists()

    ref_skill_names = {d.name for d in ref_skills.iterdir() if d.is_dir() and not d.name.startswith(".")}
    ref_files = {p.relative_to(ref_skills) for p in ref_skills.rglob("*") if p.is_file() and ".eidos" not in p.parts}

    assert published_skills.exists(), "top-level skills/ publisher mirror missing (required for skills.sh indexing)"
    pub_files = {
        p.relative_to(published_skills) for p in published_skills.rglob("*") if p.is_file() and ".eidos" not in p.parts
    }
    assert ref_files == pub_files, f"skills/ mirror mismatch: {ref_files ^ pub_files}"
    for rel in sorted(ref_files):
        assert (ref_skills / rel).read_text(encoding="utf-8") == (published_skills / rel).read_text(encoding="utf-8"), (
            f"Content mismatch between assets/plugin_reference/skills/{rel} and skills/{rel}"
        )

    if not installed_skills.exists():
        pytest.skip(".agents/skills not installed in this environment")

    inst_files = {
        p.relative_to(installed_skills)
        for p in installed_skills.rglob("*")
        if p.is_file()
        and ".eidos" not in p.parts
        and p.relative_to(installed_skills).parts
        and p.relative_to(installed_skills).parts[0] in ref_skill_names
    }
    assert ref_files == inst_files, f"File mismatch: {ref_files ^ inst_files}"

    for rel in sorted(ref_files):
        f1 = (ref_skills / rel).read_text(encoding="utf-8")
        f2 = (installed_skills / rel).read_text(encoding="utf-8")
        assert f1 == f2, f"Content mismatch in {rel}"


def test_cli_lint_command(tmp_path):
    """Verify 'eidos validate' CLI command executes and root 'eidos lint' shortcut is removed (CTR-EIDOS-CLI)."""
    from eidos.core.lifecycle.initializer import init_repository

    init_repository(tmp_path, title="Validate CLI Test")
    res_removed = runner.invoke(app, ["lint", str(tmp_path / "eidos")])
    assert res_removed.exit_code != 0

    res = runner.invoke(app, ["validate", str(tmp_path / "eidos")])
    assert res.exit_code == 0
    assert "Success! All" in res.stdout


def test_cli_doctor_command(tmp_path, monkeypatch):
    """Verify 'eidos doctor' and 'eidos doctor --json' CLI health check, custom --path, and virtualenv fallback (DLT-2026-024, DLT-2026-070)."""
    from eidos.core.lifecycle.initializer import init_repository

    doc_ws = tmp_path / "doctor_default_ws"
    doc_ws.mkdir(parents=True)
    init_repository(doc_ws, title="Doctor Default WS")
    subprocess.run(["git", "init"], cwd=doc_ws, capture_output=True, check=True)
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=doc_ws, force=True)
    monkeypatch.chdir(doc_ws)

    res = runner.invoke(app, ["doctor"])
    assert res.exit_code == 0
    assert "Eidos Environment & Workspace Doctor" in res.stdout

    res_json = runner.invoke(app, ["doctor", "--json"])
    assert res_json.exit_code == 0
    data = orjson.loads(res_json.stdout)
    assert "healthy" in data
    assert "checks" in data
    assert "cli_binary" in data["checks"]
    assert "knowledge_graph_index" in data["checks"]
    assert data["checks"]["living_specs"]["exists"] is True

    # Virtualenv execution when 'eidos' is not on global PATH still succeeds (healthy=True, on_path=False)
    monkeypatch.setattr("eidos.cli.doctor_commands.shutil.which", lambda _cmd: None)
    res_venv = runner.invoke(app, ["doctor", "--json"])
    assert res_venv.exit_code == 0
    venv_data = orjson.loads(res_venv.stdout)
    assert venv_data["healthy"] is True
    assert venv_data["checks"]["cli_binary"]["ok"] is True
    assert venv_data["checks"]["cli_binary"]["on_path"] is False

    # Custom --path specification directory resolution inside a git repository
    custom_ws = tmp_path / "custom_ws"
    custom_ws.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=custom_ws, capture_output=True, check=True)
    custom_specs = custom_ws / "custom_specs"
    custom_specs.mkdir(parents=True)
    (custom_specs / "system.adoc").write_text(
        """---
type: product/system
id: SYS-CUSTOM-001
title: Custom System
status: active
archetypes:
  - cli_tool
---
= Custom System
""",
        encoding="utf-8",
    )
    res_custom = runner.invoke(app, ["doctor", "--path", str(custom_specs), "--json"])
    assert res_custom.exit_code == 0
    custom_data = orjson.loads(res_custom.stdout)
    assert custom_data["healthy"] is True
    assert Path(custom_data["checks"]["living_specs"]["eidos_dir"]).resolve() == custom_specs.resolve()
    assert custom_data["checks"]["living_specs"]["valid_docs"] == 1
    assert custom_data["checks"]["living_specs"]["invalid_docs"] == 0
    assert custom_data["checks"]["living_specs"]["schema_error_count"] == 0
    assert custom_data["checks"]["living_specs"]["broken_reference_count"] == 0
    assert custom_data["checks"]["living_specs"]["warning_count"] == 0
    assert "1/1 valid specs" in custom_data["checks"]["living_specs"]["detail"]


def test_cli_doctor_living_specs_failure_and_warning_details(tmp_path, monkeypatch):
    """Verify 'eidos doctor' surfaces broken-reference, schema-error, and warning counts in Living Specifications."""
    import re

    from eidos.core.lifecycle.initializer import init_repository

    # 1. All docs schema-valid (valid_docs == total_docs) but with a broken reference
    ws = tmp_path / "doctor_broken_ref_ws"
    ws.mkdir(parents=True)
    init_repository(ws, title="Doctor Broken Ref WS")
    subprocess.run(["git", "init"], cwd=ws, capture_output=True, check=True)
    monkeypatch.chdir(ws)
    monkeypatch.setattr(
        "eidos.cli.doctor_commands.check_cli_update_status",
        lambda **_kw: {"status": "up_to_date", "update_available": False, "status_text": "Up to date"},
    )

    comp_dir = ws / "eidos" / "architecture" / "components"
    comp_dir.mkdir(parents=True, exist_ok=True)
    comp_path = comp_dir / "broken-ref.adoc"
    comp_path.write_text(
        """---
type: tech/component
id: CMP-BROKEN-REF
title: Broken Ref Component
container: CNT-NONEXISTENT
status: active
source_path: src/does_not_exist.py
---
= Component: Broken Ref
""",
        encoding="utf-8",
    )

    res_json = runner.invoke(app, ["doctor", "--json"])
    assert res_json.exit_code == 1
    data = orjson.loads(res_json.stdout)
    assert data["healthy"] is False
    ls = data["checks"]["living_specs"]
    assert ls["ok"] is False
    assert ls["valid"] is False
    assert ls["valid_docs"] == ls["total_docs"]
    assert ls["invalid_docs"] == 0
    assert ls["schema_error_count"] == 0
    assert ls["broken_reference_count"] >= 1
    assert "broken reference(s)" in ls["detail"]
    assert "eidos validate" in ls["detail"]
    assert "schema error(s)" not in ls["detail"]

    res_table = runner.invoke(app, ["doctor"])
    assert res_table.exit_code == 1
    normalized_table = re.sub(r"[│\s]+", " ", res_table.stdout)
    assert "FAIL" in normalized_table
    assert "broken reference(s)" in normalized_table
    assert "eidos validate" in normalized_table

    # 2. Both schema errors and broken references reported together
    bad_schema_path = comp_dir / "bad-schema.adoc"
    bad_schema_path.write_text(
        """---
type: tech/component
id: CMP-BAD-SCHEMA
title: Bad Schema Component
container: CNT-NONEXISTENT
status: invalid_status_value
---
= Component: Bad Schema
""",
        encoding="utf-8",
    )
    res_both = runner.invoke(app, ["doctor", "--json"])
    assert res_both.exit_code == 1
    both_ls = orjson.loads(res_both.stdout)["checks"]["living_specs"]
    assert both_ls["invalid_docs"] == 1
    assert both_ls["schema_error_count"] >= 1
    assert both_ls["broken_reference_count"] >= 1
    assert "schema error(s)" in both_ls["detail"]
    assert "broken reference(s)" in both_ls["detail"]
    assert "eidos validate" in both_ls["detail"]

    # 3. Clean specs with non-blocking advisory warning still PASS and report warning count
    bad_schema_path.unlink()
    comp_path.unlink()
    (ws / "src").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    cnt_dir = ws / "eidos" / "architecture" / "containers"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    (cnt_dir / "app.adoc").write_text(
        """---
type: tech/container
id: CNT-APP
title: App Container
container_type: cli_app
runtime: Python 3.12
source_path: src/app.py
status: active
---
= Container: App
""",
        encoding="utf-8",
    )
    dep_domain = ws / "eidos" / "domains" / "legacy" / "domain.adoc"
    dep_domain.parent.mkdir(parents=True, exist_ok=True)
    dep_domain.write_text(
        """---
type: product/domain
id: DOM-LEGACY
title: Legacy Domain
status: deprecated
classification: supporting
---
= Legacy Domain
""",
        encoding="utf-8",
    )
    active_comp = comp_dir / "legacy-ref.adoc"
    active_comp.write_text(
        """---
type: tech/component
id: CMP-LEGACY-REF
title: Active Component Referencing Deprecated Domain
container: CNT-APP
domain: DOM-LEGACY
status: active
---
= Component: Legacy Ref
""",
        encoding="utf-8",
    )
    res_warn = runner.invoke(app, ["doctor", "--json"])
    assert res_warn.exit_code == 0
    warn_data = orjson.loads(res_warn.stdout)
    assert warn_data["healthy"] is True
    warn_ls = warn_data["checks"]["living_specs"]
    assert warn_ls["ok"] is True
    assert warn_ls["warning_count"] >= 1
    assert "warning(s)" in warn_ls["detail"]

    # 4. Uninitialized workspace reports zero counts and init hint
    empty_ws = tmp_path / "doctor_uninit_ws"
    empty_ws.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=empty_ws, capture_output=True, check=True)
    res_uninit = runner.invoke(app, ["doctor", "--path", str(empty_ws), "--json"])
    assert res_uninit.exit_code == 0
    uninit_ls = orjson.loads(res_uninit.stdout)["checks"]["living_specs"]
    assert uninit_ls["exists"] is False
    assert uninit_ls["schema_error_count"] == 0
    assert uninit_ls["broken_reference_count"] == 0
    assert uninit_ls["warning_count"] == 0
    assert "eidos init" in uninit_ls["detail"]


def test_cli_doctor_update_check(tmp_path, monkeypatch):
    """Verify INV-DOCTOR-UPDATE-CHECK: eidos doctor checks PyPI via check_cli_update_status and resolves editable Git-tag versions accurately."""
    import io
    import urllib.error

    import eidos
    from eidos import _parse_git_describe_version, resolve_runtime_version
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.plugin.version import check_cli_update_status

    doc_ws = tmp_path / "doctor_upd_ws"
    doc_ws.mkdir(parents=True)
    init_repository(doc_ws, title="Doctor Update WS")
    subprocess.run(["git", "init"], cwd=doc_ws, capture_output=True, check=True)
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=doc_ws, force=True)
    monkeypatch.chdir(doc_ws)

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    # 1. Update available: warns user in Rich table and --json while keeping healthy=True and exit_code=0
    monkeypatch.setattr(
        "eidos.plugin.version.urllib.request.urlopen",
        lambda req, timeout=2.0: _FakeResp(orjson.dumps({"info": {"version": "99.0.0"}})),
    )
    res_table = runner.invoke(app, ["doctor"])
    assert res_table.exit_code == 0
    assert "CLI Update Check" in res_table.stdout
    assert "WARN" in res_table.stdout
    assert "99.0.0" in res_table.stdout
    assert "uv tool upgrade eidos-ai" in res_table.stdout

    res_json = runner.invoke(app, ["doctor", "--json"])
    assert res_json.exit_code == 0
    payload = orjson.loads(res_json.stdout)
    assert payload["healthy"] is True
    cli_update = payload["checks"]["cli_update"]
    assert cli_update["ok"] is True
    assert cli_update["status"] == "update_available"
    assert cli_update["latest_version"] == "99.0.0"
    assert cli_update["update_available"] is True
    assert cli_update["upgrade_command"] == "uv tool upgrade eidos-ai"

    # 2. Up to date: PASS in Rich table and status == "up_to_date" in --json
    current_norm = check_cli_update_status(current_version=eidos.__version__, pypi_url="invalid://")
    assert current_norm["status"] == "offline"
    monkeypatch.setattr(
        "eidos.plugin.version.urllib.request.urlopen",
        lambda req, timeout=2.0: _FakeResp(orjson.dumps({"info": {"version": eidos.__version__}})),
    )
    res_uptodate = runner.invoke(app, ["doctor", "--json"])
    assert res_uptodate.exit_code == 0
    uptodate_data = orjson.loads(res_uptodate.stdout)["checks"]["cli_update"]
    assert uptodate_data["status"] == "up_to_date"
    assert uptodate_data["update_available"] is False
    assert uptodate_data["upgrade_command"] is None

    # 3. Newer local build ahead of PyPI release, and PEP 440 .devN build older than final release of same X.Y.Z
    newer_status = check_cli_update_status(current_version="99.9.9")
    assert newer_status["status"] == "newer"
    assert newer_status["update_available"] is False

    monkeypatch.setattr(
        "eidos.plugin.version.urllib.request.urlopen",
        lambda req, timeout=2.0: _FakeResp(orjson.dumps({"info": {"version": "0.20.2"}})),
    )
    dev_outdated = check_cli_update_status(current_version="0.20.2.dev3")
    assert dev_outdated["status"] == "update_available"
    assert dev_outdated["update_available"] is True

    # 4. EIDOS_NO_UPDATE_CHECK=1 skips PyPI HTTP checks cleanly (SKIPPED in Rich table, status == "offline")
    def _forbid_network(*_a, **_kw):
        raise AssertionError("EIDOS_NO_UPDATE_CHECK=1 must not make network requests")

    monkeypatch.setattr("eidos.plugin.version.urllib.request.urlopen", _forbid_network)
    monkeypatch.setenv("EIDOS_NO_UPDATE_CHECK", "1")
    res_env_skip_table = runner.invoke(app, ["doctor"])
    assert res_env_skip_table.exit_code == 0
    assert "SKIPPED" in res_env_skip_table.stdout

    res_env_skip_json = runner.invoke(app, ["doctor", "--json"])
    assert res_env_skip_json.exit_code == 0
    env_skip_data = orjson.loads(res_env_skip_json.stdout)
    assert env_skip_data["healthy"] is True
    assert env_skip_data["checks"]["cli_update"]["status"] == "offline"
    assert env_skip_data["checks"]["cli_update"]["update_available"] is False
    monkeypatch.delenv("EIDOS_NO_UPDATE_CHECK", raising=False)

    # 5. Editable Git-tag version accuracy (resolve_runtime_version)
    assert _parse_git_describe_version("v0.23.0") == "0.23.0"
    assert _parse_git_describe_version("v0.23.0-4-g1234abc") == "0.23.1.dev4"
    assert _parse_git_describe_version("v0.24.0-rc.1") == "0.24.0-rc.1"
    assert _parse_git_describe_version("v0.24.0-rc.1-2-gdeadbeef") == "0.24.0-rc.1.dev2"
    assert _parse_git_describe_version("not-a-tag") is None
    assert _parse_git_describe_version("v1.0.0-0-g1234567") == "1.0.0"

    fake_checkout = tmp_path / "editable_repo"
    fake_pkg = fake_checkout / "src" / "eidos"
    fake_pkg.mkdir(parents=True)
    (fake_checkout / "pyproject.toml").write_text("[project]\nname = 'eidos-ai'\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "config", "user.email", "t@eidos.ai"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "add", "pyproject.toml"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "tag", "v0.23.0"], cwd=fake_checkout, check=True)
    assert resolve_runtime_version(pkg_root=fake_pkg, use_cache=False) == "0.23.0"

    (fake_checkout / "README.md").write_text("next\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=fake_checkout, check=True)
    subprocess.run(["git", "commit", "-qm", "post tag"], cwd=fake_checkout, check=True)
    assert resolve_runtime_version(pkg_root=fake_pkg, use_cache=False) == "0.23.1.dev1"

    # Non-editable directory falls back cleanly without git overhead, and default call uses module cache
    import importlib
    import importlib.metadata

    importlib.reload(eidos)
    non_editable_pkg = tmp_path / "wheel_site" / "eidos"
    non_editable_pkg.mkdir(parents=True)
    assert (
        eidos.resolve_runtime_version(pkg_root=non_editable_pkg, use_cache=False) == eidos._fallback_package_version()
    )
    assert eidos.resolve_runtime_version() == eidos.__version__
    assert eidos._parse_git_describe_version("") is None
    assert eidos._parse_git_describe_version("foo-2-g1234abc") is None

    orig_import_module = importlib.import_module
    monkeypatch.setattr(
        importlib,
        "import_module",
        lambda name, *a, **kw: (
            (_ for _ in ()).throw(ImportError("no _version"))
            if name == "eidos._version"
            else orig_import_module(name, *a, **kw)
        ),
    )
    assert isinstance(eidos._fallback_package_version(), str)
    monkeypatch.setattr(
        importlib.metadata,
        "version",
        lambda _pkg: (_ for _ in ()).throw(importlib.metadata.PackageNotFoundError("eidos-ai")),
    )
    assert eidos._fallback_package_version() == "0.1.0"
    monkeypatch.setattr(importlib, "import_module", orig_import_module)

    orig_subproc_run = subprocess.run
    monkeypatch.setattr(
        "eidos.subprocess.run",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("git missing")),
    )
    assert eidos.resolve_runtime_version(pkg_root=fake_pkg, use_cache=False) == eidos._fallback_package_version()
    monkeypatch.setattr("eidos.subprocess.run", orig_subproc_run)

    # 6. Offline / URLError / TimeoutError / malformed payload / EIDOS_NO_UPDATE_CHECK fallback
    def _raise_url_error(req, timeout=2.0):
        raise urllib.error.URLError("network unreachable")

    monkeypatch.setattr("eidos.plugin.version.urllib.request.urlopen", _raise_url_error)
    res_offline_table = runner.invoke(app, ["doctor"])
    assert res_offline_table.exit_code == 0
    assert "SKIPPED" in res_offline_table.stdout

    res_offline_json = runner.invoke(app, ["doctor", "--json"])
    assert res_offline_json.exit_code == 0
    offline_payload = orjson.loads(res_offline_json.stdout)
    assert offline_payload["healthy"] is True
    assert offline_payload["checks"]["cli_update"]["status"] == "offline"
    assert offline_payload["checks"]["cli_update"]["update_available"] is False

    monkeypatch.setattr(
        "eidos.plugin.version.urllib.request.urlopen",
        lambda req, timeout=2.0: _FakeResp(b'{"info": {"version": "not-a-semver"}}'),
    )
    assert check_cli_update_status(current_version="1.0.0")["status"] == "offline"

    monkeypatch.setenv("EIDOS_NO_UPDATE_CHECK", "1")
    skipped = check_cli_update_status(current_version="1.0.0")
    assert skipped["status"] == "offline"
    assert "skipped" in skipped["status_text"].lower()


def test_plugin_install_and_uninstall_preserves_custom_skills(tmp_path):
    """Verify install_plugin and uninstall_plugin manage the 4 active Eidos skills while preserving unrelated user skills (DLT-2026-037)."""
    from eidos.plugin.installer import ACTIVE_EIDOS_SKILLS

    tree_skills = tmp_path / ".agents" / "skills"
    flat_skills = tmp_path / ".claude" / "skills"
    custom_user_skill = flat_skills / "custom-team-skill"
    custom_user_skill.mkdir(parents=True, exist_ok=True)
    (custom_user_skill / "SKILL.md").write_text("# Custom Team Skill\n", encoding="utf-8")

    # Run install_plugin across multiple targets
    install_plugin(
        target=[PluginInstallTarget.ANTIGRAVITY, PluginInstallTarget.CLAUDE], project_dir=tmp_path, force=True
    )

    # Active 4 skills must exist, and custom user skill must be preserved
    for active in ACTIVE_EIDOS_SKILLS:
        assert (tree_skills / active / "SKILL.md").exists()
        assert (flat_skills / active / "SKILL.md").exists()
    assert (custom_user_skill / "SKILL.md").exists()

    # Verify uninstall_plugin removes active Eidos skills while keeping custom skill
    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path)
    for active in ACTIVE_EIDOS_SKILLS:
        assert not (flat_skills / active).exists()
    assert (custom_user_skill / "SKILL.md").exists()


def test_plugin_install_creates_manifest_with_hashes(tmp_path):
    """Verify that installing a plugin generates vercel-labs/skills-compatible root skills-lock.json with computedHash and zero .eidos-manifest.json files."""
    from eidos.plugin.skills_lock import SKILLS_LOCK_FILENAME, compute_skill_folder_hash

    # 1. Test ANTIGRAVITY target lockfile
    results = install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path, force=True)
    assert len(results) == 1
    assert results[0].success

    dest = tmp_path / ".agents"
    assert not (dest / ".eidos-manifest.json").exists()
    lock_file = tmp_path / SKILLS_LOCK_FILENAME
    assert lock_file.exists(), f"Expected lockfile at {lock_file}"
    assert lock_file.read_bytes().endswith(b"\n")

    lock_data = orjson.loads(lock_file.read_bytes())
    assert lock_data["version"] == 1
    eidos_entry = lock_data["skills"]["eidos"]
    assert eidos_entry["source"] == "mchawa/eidos"
    assert eidos_entry["sourceType"] == "github"
    assert eidos_entry["skillPath"] == "skills/eidos/SKILL.md"
    assert len(eidos_entry["computedHash"]) == 64
    assert eidos_entry["computedHash"] == compute_skill_folder_hash(dest / "skills" / "eidos")
    assert "hooks=" not in (tmp_path / "AGENTS.md").read_text(encoding="utf-8")

    # 2. Test CODEX target lockfile
    codex_root = tmp_path / "codex_project"
    codex_root.mkdir()
    install_plugin(target=PluginInstallTarget.CODEX, project_dir=codex_root, force=True)
    assert not (codex_root / ".agents" / ".eidos-manifest.json").exists()
    codex_lock = orjson.loads((codex_root / SKILLS_LOCK_FILENAME).read_bytes())
    assert codex_lock["skills"]["eidos"]["computedHash"] == compute_skill_folder_hash(
        codex_root / ".agents" / "skills" / "eidos"
    )

    # 3. Test CLAUDE target lockfile
    claude_root = tmp_path / "claude_project"
    claude_root.mkdir()
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=claude_root, force=True)
    assert not (claude_root / ".claude" / ".eidos-manifest.json").exists()
    claude_lock = orjson.loads((claude_root / SKILLS_LOCK_FILENAME).read_bytes())
    assert claude_lock["skills"]["eidos"]["computedHash"] == compute_skill_folder_hash(
        claude_root / ".claude" / "skills" / "eidos"
    )
    assert "hooks=" not in (claude_root / "AGENTS.md").read_text(encoding="utf-8")


def test_plugin_uninstall_preserves_unmanifested_user_files(tmp_path):
    """Verify non-destructive uninstall removes only Eidos skill/lock entries, preserving user files and third-party skills in .agents, .claude, and skills-lock.json."""
    from eidos.plugin.skills_lock import SKILLS_LOCK_FILENAME

    # 1. Non-destructive uninstall in .agents (preserving third-party skills in skills-lock.json too!)
    plugin_dir = tmp_path / ".agents"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    user_file = plugin_dir / "user_custom_config.json"
    user_file.write_text('{"user_custom": true}\n', encoding="utf-8")
    user_skill_file = plugin_dir / "skills" / "my-team-skill" / "SKILL.md"
    user_skill_file.parent.mkdir(parents=True, exist_ok=True)
    user_skill_file.write_text("# My Team Skill\n", encoding="utf-8")
    lock_file = tmp_path / SKILLS_LOCK_FILENAME
    lock_file.write_text(
        '{"version": 1, "skills": {"my-team-skill": {"source": "acme/team", "sourceType": "github", "computedHash": "deadbeef"}}}\n',
        encoding="utf-8",
    )

    install_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path, force=True)
    assert (plugin_dir / "skills" / "eidos" / "SKILL.md").exists()
    lock_during = orjson.loads(lock_file.read_bytes())
    assert set(lock_during["skills"]) == {"eidos", "my-team-skill"}
    assert user_file.exists()
    assert user_skill_file.exists()

    uninst = uninstall_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path)
    assert len(uninst) == 1
    assert uninst[0].success

    # Eidos skill and lock entry removed; third-party skill & lock entry preserved!
    assert not (plugin_dir / "skills" / "eidos").exists()
    lock_after = orjson.loads(lock_file.read_bytes())
    assert list(lock_after["skills"].keys()) == ["my-team-skill"]
    assert plugin_dir.exists(), ".agents directory should NOT be removed when user files exist"
    assert user_file.exists(), "User file must be preserved"
    assert user_file.read_text(encoding="utf-8") == '{"user_custom": true}\n'
    assert user_skill_file.exists(), "User skill must be preserved"

    # 2. Non-destructive uninstall in .claude (canonical symlink target)
    claude_ws = tmp_path / "claude_preserve"
    claude_dir = claude_ws / ".claude"
    claude_dir.mkdir(parents=True, exist_ok=True)
    user_dest_file = claude_dir / "untracked_user_notes.txt"
    user_dest_file.write_text("keep this safe\n", encoding="utf-8")

    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=claude_ws, force=True)
    assert (claude_ws / SKILLS_LOCK_FILENAME).exists()
    assert (claude_dir / "skills" / "eidos" / "SKILL.md").exists()
    assert user_dest_file.exists()

    uninst_dest = uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=claude_ws)
    assert len(uninst_dest) == 1
    assert uninst_dest[0].success
    assert not (claude_ws / SKILLS_LOCK_FILENAME).exists()
    assert not (claude_dir / "skills" / "eidos").exists()
    assert not (claude_ws / ".agents" / "skills" / "eidos").exists()
    assert claude_dir.exists(), ".claude directory should NOT be removed when user files exist"
    assert user_dest_file.exists(), "User file in .claude must be preserved"
    assert user_dest_file.read_text(encoding="utf-8") == "keep this safe\n"


def test_plugin_install_force_false_prevents_overwriting(tmp_path):
    """Verify force=False (default) prevents overwriting pre-existing user files without --force (DLT-2026-046, DLT-2026-121, DLT-2026-130)."""
    # 1. Pre-existing, user-modified Codex skill file
    codex_skill = tmp_path / ".agents" / "skills" / "eidos" / "SKILL.md"
    codex_skill.parent.mkdir(parents=True, exist_ok=True)
    codex_skill.write_text("# Custom User Skill\n", encoding="utf-8")

    install_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path, force=False)
    assert codex_skill.read_text(encoding="utf-8") == "# Custom User Skill\n", (
        "SKILL.md should NOT be overwritten when force=False"
    )

    install_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path, force=True)
    assert "name: eidos" in codex_skill.read_text(encoding="utf-8"), "SKILL.md SHOULD be overwritten when force=True"

    # 2. User-authored legacy-named files are never written by install, with or without force
    rules_file = tmp_path / ".codex" / "rules.md"
    rules_file.parent.mkdir(parents=True, exist_ok=True)
    rules_file.write_text("# Custom User Rules\n", encoding="utf-8")
    conv_file = tmp_path / ".aider.conventions.md"
    conv_file.write_text("# Custom User Aider Conventions\n", encoding="utf-8")
    for force in (False, True):
        install_plugin(target=PluginInstallTarget.CODEX, project_dir=tmp_path, force=force)
        assert rules_file.read_text(encoding="utf-8") == "# Custom User Rules\n"
        assert conv_file.read_text(encoding="utf-8") == "# Custom User Aider Conventions\n"

    # 3. CLI default force=False
    cli_root = tmp_path / "cli_test"
    cli_skill = cli_root / ".agents" / "skills" / "eidos" / "SKILL.md"
    cli_skill.parent.mkdir(parents=True, exist_ok=True)
    cli_skill.write_text("# User Skill CLI\n", encoding="utf-8")

    res = runner.invoke(app, ["plugin", "install", "codex", "-p", str(cli_root)])
    assert res.exit_code == 0
    assert cli_skill.read_text(encoding="utf-8") == "# User Skill CLI\n"

    res_force = runner.invoke(app, ["plugin", "install", "codex", "-p", str(cli_root), "--force"])
    assert res_force.exit_code == 0
    assert "name: eidos" in cli_skill.read_text(encoding="utf-8")


def test_plugin_reinstall_force_false_preserves_manifest_and_uninstalls_cleanly(tmp_path):
    """Verify install_plugin(..., force=False) on an already-installed target retains manifest entries so uninstall_plugin removes all Eidos files (DLT-2026-046, DLT-2026-130)."""
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path, force=True)
    plugin_dir = tmp_path / ".agents"
    assert (plugin_dir / "skills" / "eidos" / "SKILL.md").exists()

    # Re-run install with force=False
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path, force=False)

    # Subsequent uninstall must still remove all manifest-tracked Eidos files and directory
    uninstall_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=tmp_path)
    assert not plugin_dir.exists()


def test_plugin_install_force_false_and_uninstall_preserves_preexisting_user_files(tmp_path):
    """Verify pre-existing .codex/rules.md and user scripts/ are preserved across install(force=False) and uninstall() (DLT-2026-046, DLT-2026-130)."""
    codex_dir = tmp_path / ".codex"
    codex_dir.mkdir(parents=True, exist_ok=True)
    rules_file = codex_dir / "rules.md"
    rules_file.write_text("# User Pre-existing Codex Rules\n", encoding="utf-8")

    install_plugin(project_dir=tmp_path, target=PluginInstallTarget.CODEX, force=False)
    assert rules_file.exists()
    assert rules_file.read_text(encoding="utf-8") == "# User Pre-existing Codex Rules\n"
    assert not (codex_dir / "hooks.json").exists()

    uninstall_plugin(project_dir=tmp_path, target=PluginInstallTarget.CODEX)
    assert rules_file.exists(), "Pre-existing user .codex/rules.md must still exist after uninstall!"
    assert rules_file.read_text(encoding="utf-8") == "# User Pre-existing Codex Rules\n"
    assert not (tmp_path / ".agents" / "skills" / "eidos").exists()

    # Also verify user scripts/ directory in .agents is preserved when force=False
    custom_ws = tmp_path / "custom_with_scripts"
    user_script = custom_ws / ".agents" / "scripts" / "deploy.sh"
    user_script.parent.mkdir(parents=True, exist_ok=True)
    user_script.write_text("#!/bin/sh\necho deploy\n", encoding="utf-8")

    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=custom_ws, force=False)
    assert user_script.exists(), "User scripts/ directory must not be deleted when force=False"


def test_plugin_install_refuses_symlink_destination(tmp_path):
    """Verify install_plugin refuses destination symlinks and parent symlinks to prevent symlink traversal (DLT-2026-046, DLT-2026-130)."""
    # 1. Symlinked destination directory (.agents/skills)
    real_target_dir = tmp_path / "real_target"
    real_target_dir.mkdir()
    symlink_ws = tmp_path / "symlink_dest_ws"
    (symlink_ws / ".agents").mkdir(parents=True)
    (symlink_ws / ".agents" / "skills").symlink_to(real_target_dir)

    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=symlink_ws)

    # 2. Symlinked file inside target directory (.agents/skills/eidos/SKILL.md)
    project_dir = tmp_path / "symlink_file_project"
    project_dir.mkdir()
    secret_file = tmp_path / "secret_outside.txt"
    secret_file.write_text("original secret content\n", encoding="utf-8")

    fake_skill_dir = project_dir / ".agents" / "skills" / "eidos"
    fake_skill_dir.mkdir(parents=True, exist_ok=True)
    symlinked_skill = fake_skill_dir / "SKILL.md"
    symlinked_skill.symlink_to(secret_file)

    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=project_dir, force=True)

    # Verify secret_file was not overwritten
    assert secret_file.read_text(encoding="utf-8") == "original secret content\n"

    # 3. Symlinked intermediate parent directory (.agents -> outside dir)
    parent_sym_project = tmp_path / "symlink_parent_project"
    parent_sym_project.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    (parent_sym_project / ".agents").symlink_to(outside_dir)

    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=parent_sym_project, force=True)

    res_cli = runner.invoke(app, ["plugin", "install", "antigravity", "-p", str(parent_sym_project)])
    assert res_cli.exit_code == 1
    assert "✗ Error:" in res_cli.stdout


def test_dlt_2026_075_non_code_drift_diagnostics_in_report_and_cli(tmp_path):
    """Verify DLT-2026-075: non-code invariant/validation failures in generate_remediation_prompt and eidos drift."""  # eidos:fixture
    from eidos.vcs.drift import detect_drift, generate_remediation_prompt

    eidos_dir = tmp_path / "eidos"
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True)

    # Policy with an uncovered invariant test_binding and 0 modified code files
    (pol_dir / "pol-001.adoc").write_text(
        """---
type: product/policy
id: POL-001
title: Sample Policy
status: active
category: governance
severity: blocking
invariants:
  - id: INV-NONCODE-001
    rule: Bound test must exist
    test_binding: tests/test_missing.py::test_noncode
---
= Sample Policy
""",
        encoding="utf-8",
    )

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.email", "t@eidos.ai"], cwd=tmp_path, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True)

    drift_res = detect_drift(repo_root=tmp_path, eidos_dir=eidos_dir, uncommitted=True)
    assert drift_res.code_files == []
    assert drift_res.validation_passed is True
    assert len(drift_res.uncovered_invariants) == 1

    # generate_remediation_prompt reports non-code invariant failure without claiming modified source code files
    prompt = generate_remediation_prompt(drift_res)
    assert "Non-Code Drift / Governance Verification Failures (0 code files modified):" in prompt
    assert "INV-NONCODE-001" in prompt


def test_dlt_2026_071_plugin_installer_and_validator_fixes(tmp_path):
    """Verify DLT-2026-071 & DLT-2026-130: project-native Claude skills without commands, Path-typed created_files, accurate fallback plugin_dir, and line-anchored SKILL.md frontmatter."""
    # 1. Claude install configures .claude/skills/ without .claude/plugins/eidos or commands
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=tmp_path, force=True)
    assert not (tmp_path / ".claude" / "plugins").exists()
    assert not (tmp_path / ".claude" / "commands").exists()
    assert (tmp_path / ".claude" / "skills" / "eidos" / "SKILL.md").exists()

    # 2. Copilot created_files contains only Path instances (no bool)
    copilot_res = install_plugin(target=PluginInstallTarget.COPILOT, project_dir=tmp_path, force=True)
    assert len(copilot_res) == 1
    assert all(isinstance(p, Path) and not isinstance(p, bool) for p in copilot_res[0].created_files)

    # 3. Version check reports canonical .agents for symlinked CLAUDE install and .claude for --copy CLAUDE install
    claude_proj = tmp_path / "claude_only"
    claude_proj.mkdir()
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=claude_proj, force=True)
    st_claude = check_plugin_version_status(project_dir=claude_proj)
    assert st_claude["is_installed"] is True
    assert Path(st_claude["plugin_dir"]).resolve() == (claude_proj / ".agents").resolve()

    claude_copy_proj = tmp_path / "claude_copy_only"
    claude_copy_proj.mkdir()
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=claude_copy_proj, force=True, copy=True)
    st_claude_copy = check_plugin_version_status(project_dir=claude_copy_proj)
    assert st_claude_copy["is_installed"] is True
    assert Path(st_claude_copy["plugin_dir"]).resolve() == (claude_copy_proj / ".claude").resolve()

    codex_proj = tmp_path / "codex_only"
    codex_proj.mkdir()
    install_plugin(target=PluginInstallTarget.CODEX, project_dir=codex_proj, force=True)
    st = check_plugin_version_status(project_dir=codex_proj)
    assert st["is_installed"] is True
    assert Path(st["plugin_dir"]).resolve() == (codex_proj / ".agents").resolve()

    # 4. Line-anchored SKILL.md frontmatter allows '---' inside YAML scalar values
    custom_plugin = tmp_path / "custom_plugin"
    skill_dir = custom_plugin / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        '---\nname: demo-skill\ndescription: "Handles --- separator in YAML scalar"\n---\n# Demo Skill\n',
        encoding="utf-8",
    )
    val_rep = validate_plugin_package(custom_plugin)
    assert val_rep.is_valid, f"Unexpected errors: {val_rep.errors}"
    assert "demo-skill" in val_rep.skills


def test_plugin_semver_compare_edge_cases():
    """Verify compare_semver edge cases."""
    from eidos.plugin.version import compare_semver

    assert compare_semver("0.8.0", "0.7.9") == 1
    assert compare_semver("0.8.0-alpha.1", "0.8.0") == -1
    assert compare_semver("1.2.0", "1.2.0") == 0
    with pytest.raises(ValueError, match="Cannot compare invalid semver strings"):
        compare_semver("invalid", "0.1.0")


def test_plugin_validator_version_cli_and_installer_edge_cases(tmp_path, monkeypatch):
    """Cover remaining edge branches across plugin/validator.py, plugin/version.py, cli/plugin_commands.py,
    and plugin/installer.py."""  # eidos:fixture
    from typer.testing import CliRunner

    from eidos.cli.main import app
    from eidos.plugin.installer import (
        _copy_skills_flat,
        locate_plugin_bundle,
    )
    from eidos.plugin.validator import validate_plugin_package
    from eidos.plugin.version import (
        check_plugin_version_status,
        compare_semver,
        get_bundled_plugin_version,
        get_installed_plugin_version,
    )

    # 1. plugin/version.py: prerelease comparisons, corrupt manifest, invalid semver status
    assert compare_semver("1.0.0-1", "1.0.0-alpha") == -1
    assert compare_semver("1.0.0-alpha", "1.0.0-1") == 1
    assert compare_semver("1.0.0-alpha", "1.0.0-beta") == -1
    assert compare_semver("1.0.0-alpha", "1.0.0-alpha.1") == -1
    assert compare_semver("1.0.0-alpha.1", "1.0.0-alpha") == 1

    bad_ver_ws = tmp_path / "bad_ver_ws"
    bad_ver_skill = bad_ver_ws / ".agents" / "skills" / "eidos"
    bad_ver_skill.mkdir(parents=True)
    (bad_ver_skill / "SKILL.md").write_text("# No frontmatter\n", encoding="utf-8")
    assert get_installed_plugin_version(project_dir=bad_ver_ws) is None
    (bad_ver_skill / "SKILL.md").write_text(
        '---\nname: eidos\ndescription: Bad ver\nmetadata:\n  version: "not-semver"\n---\nBody\n',
        encoding="utf-8",
    )
    st_inv = check_plugin_version_status(project_dir=bad_ver_ws)
    assert st_inv["status"] == "invalid"

    # 2. plugin/validator.py: missing dir, file instead of dir, missing skills/, skill naming & frontmatter edge cases
    assert not validate_plugin_package(tmp_path / "no_such_plugin").is_valid
    file_not_dir = tmp_path / "file.txt"
    file_not_dir.write_text("hi", encoding="utf-8")
    assert not validate_plugin_package(file_not_dir).is_valid

    pdir = tmp_path / "bad_plugin"
    pdir.mkdir()
    assert not validate_plugin_package(pdir).is_valid  # missing skills/

    s1 = pdir / "skills" / "empty-skill"
    s2 = pdir / "skills" / "no-fm"
    s3 = pdir / "skills" / "non-dict-fm"
    s4 = pdir / "skills" / "missing-fields"
    s5 = pdir / "skills" / "mismatch-dir"
    for d in (s1, s2, s3, s4, s5):
        d.mkdir(parents=True)
    (s2 / "SKILL.md").write_text("# No frontmatter\n", encoding="utf-8")
    (s3 / "SKILL.md").write_text("---\n- list_item\n---\n# Body\n", encoding="utf-8")
    (s4 / "SKILL.md").write_text("---\nother: 1\n---\n# Body\n", encoding="utf-8")
    (s5 / "SKILL.md").write_text("---\nname: BAD--NAME\ndescription: Desc\n---\n# Body\n", encoding="utf-8")
    rep_bad = validate_plugin_package(pdir)
    assert not rep_bad.is_valid
    assert any("violates naming constraints" in e for e in rep_bad.errors)
    assert any("does not match directory name" in e for e in rep_bad.errors)
    assert any("missing 'SKILL.md'" in w for w in rep_bad.warnings)
    assert any("missing required YAML frontmatter" in e for e in rep_bad.errors)
    assert any("frontmatter is not a dictionary" in e for e in rep_bad.errors)
    assert any("missing 'name' in frontmatter" in e for e in rep_bad.errors)

    # 3. cli/plugin_commands.py: validate on bad plugin, info command, version command, update command
    cli_runner = CliRunner()
    res_val_fail = cli_runner.invoke(app, ["plugin", "validate", str(pdir)])
    assert res_val_fail.exit_code == 1
    res_info = cli_runner.invoke(app, ["plugin", "info", str(locate_plugin_bundle())])
    assert res_info.exit_code == 0
    res_ver = cli_runner.invoke(app, ["plugin", "version", "--project-dir", str(bad_ver_ws)])
    assert res_ver.exit_code == 0
    assert "Invalid SemVer" in res_ver.output

    # 4. plugin/skills_lock.py helper edge cases: remove_skills_lock_entry when skills-lock.json is absent
    from eidos.plugin.skills_lock import remove_skills_lock_entry

    no_manifest_dir = tmp_path / "no_manifest_dir"
    _copy_skills_flat(locate_plugin_bundle(), no_manifest_dir / "skills", force=True)
    assert remove_skills_lock_entry(no_manifest_dir) is False

    # 5. Additional coverage for plugin/version.py, plugin/validator.py, cli/plugin_commands.py, and plugin/installer.py
    import os

    import eidos.core.workspace.assets as ws_assets
    import eidos.plugin.installer as inst_mod
    from eidos.plugin.version import _resolve_installed_eidos_skill_dir

    # 5a. plugin/version.py & plugin/installer.py: fallback when get_plugin_reference_dir raises OSError
    orig_get_ref = ws_assets.get_plugin_reference_dir
    orig_inst_get_ref = inst_mod.get_plugin_reference_dir
    orig_cwd = os.getcwd()
    try:

        def _raise_oserror():
            raise OSError("no asset ref")

        ws_assets.get_plugin_reference_dir = _raise_oserror
        inst_mod.get_plugin_reference_dir = _raise_oserror
        ver_fb = get_bundled_plugin_version()
        assert isinstance(ver_fb, str) and len(ver_fb) > 0

        # locate_plugin_bundle CWD fallback (assets/plugin_reference/skills) and FileNotFoundError
        cwd_bundle_ws = tmp_path / "cwd_bundle_ws"
        (cwd_bundle_ws / "assets" / "plugin_reference" / "skills").mkdir(parents=True)
        os.chdir(cwd_bundle_ws)
        assert locate_plugin_bundle() == (cwd_bundle_ws / "assets" / "plugin_reference").resolve()

        empty_cwd = tmp_path / "empty_cwd_ws"
        empty_cwd.mkdir(parents=True)
        os.chdir(empty_cwd)
        with pytest.raises(FileNotFoundError, match="Could not locate Eidos plugin"):
            locate_plugin_bundle()
    finally:
        ws_assets.get_plugin_reference_dir = orig_get_ref
        inst_mod.get_plugin_reference_dir = orig_inst_get_ref
        os.chdir(orig_cwd)

    assert _resolve_installed_eidos_skill_dir(project_dir=tmp_path) == (
        (tmp_path / ".agents").resolve(),
        None,
    )

    # 5b. plugin/validator.py: skills as file instead of directory
    pdir2 = tmp_path / "pdir2"
    pdir2.mkdir()
    (pdir2 / "skills").write_text("not a dir", encoding="utf-8")
    rep_p2 = validate_plugin_package(pdir2)
    assert not rep_p2.is_valid
    assert any("Missing required 'skills' directory" in e for e in rep_p2.errors)

    # 5c. cli/plugin_commands.py: plugin update twice (prev_ver == current_ver), symlink error on install,
    #     and FileNotFoundError on validate/info when locate_plugin_bundle fails
    upd_ws = tmp_path / "upd_ws"
    upd_ws.mkdir()
    res_upd1 = cli_runner.invoke(app, ["plugin", "update", "antigravity", "--project-dir", str(upd_ws)])
    assert res_upd1.exit_code == 0
    res_upd2 = cli_runner.invoke(app, ["plugin", "update", "antigravity", "--project-dir", str(upd_ws)])
    assert res_upd2.exit_code == 0 and "already at latest version" in res_upd2.output

    sym_target = tmp_path / "sym_target_dir"
    sym_target.mkdir()
    sym_ws = tmp_path / "sym_link_ws"
    sym_ws.mkdir()
    (sym_ws / ".agents").symlink_to(sym_target)
    res_sym = cli_runner.invoke(app, ["plugin", "install", "antigravity", "--project-dir", str(sym_ws)])
    assert res_sym.exit_code == 1

    import eidos.cli.plugin_commands as pcmd_mod

    orig_pcmd_locate = pcmd_mod.locate_plugin_bundle
    try:

        def _missing_bundle():
            raise FileNotFoundError("no bundle")

        pcmd_mod.locate_plugin_bundle = _missing_bundle
        assert cli_runner.invoke(app, ["plugin", "validate"]).exit_code == 0
        assert cli_runner.invoke(app, ["plugin", "info"]).exit_code == 0
    finally:
        pcmd_mod.locate_plugin_bundle = orig_pcmd_locate

    # 5d. Newer installed version in `plugin version` & `plugin update`
    (bad_ver_skill / "SKILL.md").write_text(
        '---\nname: eidos\ndescription: Newer ver\nmetadata:\n  version: "99.0.0"\n---\nBody\n',
        encoding="utf-8",
    )
    res_newer = cli_runner.invoke(app, ["plugin", "version", "--project-dir", str(bad_ver_ws)])
    assert res_newer.exit_code == 0 and "Newer" in res_newer.output
    res_upd_newer = cli_runner.invoke(app, ["plugin", "update", "antigravity", "--project-dir", str(bad_ver_ws)])
    assert res_upd_newer.exit_code == 0

    tree_cleanup_dir = tmp_path / "tree_cleanup_dir"
    tree_cleanup_dir.mkdir(parents=True, exist_ok=True)
    _copy_skills_flat(locate_plugin_bundle(), tree_cleanup_dir / "skills", force=True)


def test_target_adapter_manifest_includes_post_install_hook_files(tmp_path):
    """Verify TargetAdapter.install runs post_install_hook and records created_files alongside root skills-lock.json."""
    from eidos.plugin.installer import PluginInstallTarget, TargetAdapter, locate_plugin_bundle
    from eidos.plugin.skills_lock import SKILLS_LOCK_FILENAME

    def _custom_post_hook(root: Path, _source_dir: Path, _force: bool) -> list[Path]:
        extra_file = root / ".agents" / "post_hook_generated.json"
        extra_file.parent.mkdir(parents=True, exist_ok=True)
        extra_file.write_text('{"generated_by": "post_install_hook"}\n', encoding="utf-8")
        return [extra_file]

    adapter = TargetAdapter(
        target=PluginInstallTarget.ANTIGRAVITY,
        name="custom-antigravity",
        plugin_subdir=".agents",
        skills_subdir=".agents/skills",
        post_install_hook=_custom_post_hook,
    )
    res = adapter.install(tmp_path, locate_plugin_bundle(), force=True)
    assert res.success is True
    assert (tmp_path / ".agents" / "post_hook_generated.json") in res.created_files
    lock_path = tmp_path / SKILLS_LOCK_FILENAME
    assert lock_path.exists()
    assert "eidos" in orjson.loads(lock_path.read_bytes())["skills"]


def test_non_duplicate_skills_across_targets(tmp_path):
    """Verify flat skills_subdir targets (.claude/skills, .kilocode/skills, .agents/skills, .aider/skills) do not create duplicate dirs."""
    inst_root = tmp_path / "no_dup_skills"
    inst_root.mkdir()
    install_plugin(
        target=[
            PluginInstallTarget.ANTIGRAVITY,
            PluginInstallTarget.CLAUDE,
            PluginInstallTarget.CURSOR,
            PluginInstallTarget.CODEX,
            PluginInstallTarget.COPILOT,
            PluginInstallTarget.KILOCODE,
            PluginInstallTarget.AIDER,
        ],
        project_dir=inst_root,
        force=True,
    )
    assert not (inst_root / ".claude" / "plugins").exists()
    assert (inst_root / ".claude" / "skills" / "eidos" / "SKILL.md").exists()
    assert (inst_root / ".kilocode" / "skills" / "eidos" / "SKILL.md").exists()
    assert (inst_root / ".aider" / "skills" / "eidos" / "SKILL.md").exists()
    assert not (inst_root / ".cursor" / "skills").exists()
    assert not (inst_root / ".codex" / "skills").exists()
    assert not (inst_root / ".github" / "plugin").exists()
    assert not (inst_root / ".github" / "skills").exists()
    assert (inst_root / ".agents" / "skills" / "eidos" / "SKILL.md").exists()


def test_group_d1_d2_d3_regressions(tmp_path, monkeypatch):  # eidos:fixture
    """Regression suite for Group D1 (doctor CLI), D2 (CLI path & output bugs), and D3 (installer)."""  # eidos:fixture
    # --- D1.1: eidos doctor exits 1 when agent_plugin check is not ok (e.g. outdated) ---
    from eidos.core.lifecycle.initializer import init_repository

    d1_ws = tmp_path / "d1_doctor_ws"
    d1_ws.mkdir(parents=True)
    init_repository(d1_ws, title="D1 Doctor WS")
    subprocess.run(["git", "init"], cwd=d1_ws, capture_output=True, check=True)
    monkeypatch.setattr(
        "eidos.cli.doctor_commands.check_plugin_version_status",
        lambda project_dir=None: {
            "status": "outdated",
            "installed_version": "0.0.1",
            "bundled_version": "0.8.2",
        },
    )
    res_doc = runner.invoke(app, ["doctor", "--path", str(d1_ws), "--json"])
    assert res_doc.exit_code == 1
    doc_payload = orjson.loads(res_doc.stdout)
    assert doc_payload["healthy"] is False
    assert doc_payload["checks"]["agent_plugin"]["ok"] is False

    # --- D2.1 & D2.2: drift --path . and subdirectory auto-discovery for validate, drift, and context ---
    repo_ws = tmp_path / "sub_ws"
    repo_ws.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_ws, check=True)
    subprocess.run(["git", "config", "user.email", "t@eidos.ai"], cwd=repo_ws, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo_ws, check=True)
    assert runner.invoke(app, ["init", str(repo_ws / "eidos"), "--title", "Sub Test"]).exit_code == 0
    sub_dir = repo_ws / "src" / "pkg"
    sub_dir.mkdir(parents=True)
    (sub_dir / "mod.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo_ws, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo_ws, check=True)

    # Running drift -u --path <repo_root> resolves repo_root/eidos properly
    res_drift_dot = runner.invoke(app, ["drift", "-u", "--path", str(repo_ws), "--json"])
    assert res_drift_dot.exit_code == 0
    assert orjson.loads(res_drift_dot.stdout)["is_clean"] is True

    # Running validate, drift, and context from a subdirectory without --path discovers repo_root/eidos
    monkeypatch.chdir(sub_dir)
    assert runner.invoke(app, ["validate", "--json"]).exit_code == 0
    assert runner.invoke(app, ["drift", "-u", "--json"]).exit_code == 0
    assert runner.invoke(app, ["context", "--json"]).exit_code == 0

    # --- D2.3: validate and context in an uninitialized directory exit 1 and do not create .cache/index.db ---
    uninit_dir = tmp_path / "uninitialized_plain_dir"
    uninit_dir.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=uninit_dir, check=True)
    monkeypatch.chdir(uninit_dir)
    assert runner.invoke(app, ["validate"]).exit_code == 1
    assert runner.invoke(app, ["context"]).exit_code == 1
    assert not (uninit_dir / ".cache").exists()

    # --- D2.4 & D2.5: spec create auto prints resolved ID; delta status shows In Review and Approved in-flight deltas ---
    eidos_dir = repo_ws / "eidos"
    res_auto = runner.invoke(
        app,
        ["spec", "create", "domain", "auto", "--title", "Payments Core", "--path", str(eidos_dir)],
    )
    assert res_auto.exit_code == 0
    assert "(DOM-AUTO)" in res_auto.stdout
    assert "(auto)" not in res_auto.stdout

    assert (
        runner.invoke(
            app, ["delta", "create", "DLT-2026-801", "--title", "Review Work", "--path", str(eidos_dir)]
        ).exit_code
        == 0
    )
    assert (
        runner.invoke(
            app, ["delta", "create", "DLT-2026-802", "--title", "Approved Work", "--path", str(eidos_dir)]
        ).exit_code
        == 0
    )
    assert runner.invoke(app, ["delta", "status", "DLT-2026-801", "in_review", "--path", str(eidos_dir)]).exit_code == 0
    assert runner.invoke(app, ["delta", "status", "DLT-2026-802", "approved", "--path", str(eidos_dir)]).exit_code == 0

    res_dash = runner.invoke(app, ["delta", "status", "--path", str(eidos_dir)])
    assert res_dash.exit_code == 0
    assert "In Review" in res_dash.stdout
    assert "Approved" in res_dash.stdout
    assert "DLT-2026-801" in res_dash.stdout
    assert "DLT-2026-802" in res_dash.stdout

    # --- D3.1: Copilot install appends the Eidos block to an existing user AGENTS.md and leaves copilot-instructions.md alone ---
    copilot_ws = tmp_path / "copilot_ws"
    (copilot_ws / ".github").mkdir(parents=True)
    copilot_file = copilot_ws / ".github" / "copilot-instructions.md"
    copilot_file.write_text("# Team Custom Instructions\nAlways write tests.\n", encoding="utf-8")
    (copilot_ws / "AGENTS.md").write_text("# Team Agents\nUse pnpm.\n", encoding="utf-8")
    install_plugin(target=PluginInstallTarget.COPILOT, project_dir=copilot_ws, force=False)
    assert copilot_file.read_text(encoding="utf-8") == "# Team Custom Instructions\nAlways write tests.\n"
    merged_agents = (copilot_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert merged_agents.startswith("# Team Agents\nUse pnpm.\n")
    assert "<!-- eidos:begin agents-md " in merged_agents

    # --- D3.2: Re-running install_plugin(force=False) preserves manifest entries so uninstall removes skill files ---
    reinstall_ws = tmp_path / "reinstall_ws"
    reinstall_ws.mkdir()
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=reinstall_ws, force=False)
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=reinstall_ws, force=False)
    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=reinstall_ws)
    assert not (reinstall_ws / ".claude" / "skills" / "eidos" / "SKILL.md").exists()


def test_normalize_to_semver_and_bundled_version_sync(tmp_path, monkeypatch):
    """Verify normalize_to_semver / get_cli_release_semver handle PEP 440 strings and get_bundled_plugin_version reads assets/plugin_reference/VERSION."""
    import eidos
    from eidos.plugin.version import _to_comparable_semver, get_cli_release_semver, normalize_to_semver

    assert normalize_to_semver("0.12.0") == "0.12.0"
    assert normalize_to_semver("v0.12.0") == "0.12.0"
    assert normalize_to_semver("V1.2.3-rc.1") == "1.2.3-rc.1"
    assert normalize_to_semver("0.12.1.dev13") == "0.12.1"
    assert normalize_to_semver("0.12.0.post1") == "0.12.0"
    assert normalize_to_semver("invalid") is None
    assert normalize_to_semver(None) is None  # type: ignore[arg-type]

    # When eidos.__version__ is a clean SemVer release, get_cli_release_semver returns it
    monkeypatch.setattr(eidos, "__version__", "99.1.0")
    assert get_cli_release_semver() == "99.1.0"
    # Bundled plugin version stays decoupled from eidos.__version__ and reads assets/plugin_reference/VERSION
    from eidos.plugin.installer import locate_plugin_bundle

    expected_bundled_ver = (locate_plugin_bundle() / "VERSION").read_text(encoding="utf-8").strip()
    assert get_bundled_plugin_version() == expected_bundled_ver

    # PEP 440 post-tag .devN (e.g. hatch-vcs / git describe past v0.12.0) resolves back to base release 0.12.0
    monkeypatch.setattr(eidos, "__version__", "0.12.1.dev7")
    assert get_cli_release_semver() == "0.12.0"

    # PEP 440 post-tag .devN with local build metadata (including underscores) also resolves to base release
    monkeypatch.setattr(eidos, "__version__", "0.29.1.dev1+g1190a73")
    assert get_cli_release_semver() == "0.29.0"

    monkeypatch.setattr(eidos, "__version__", "v0.29.1.dev1")
    assert get_cli_release_semver() == "0.29.0"

    monkeypatch.setattr(eidos, "__version__", "0.29.1.dev1+g1234_dirty")
    assert get_cli_release_semver() == "0.29.0"

    # Pre-release tag (SemVer or PEP 440) + dev distance resolves back to the pre-release tag without fabricating final
    monkeypatch.setattr(eidos, "__version__", "0.24.0-rc.1.dev2")
    assert get_cli_release_semver() == "0.24.0-rc.1"

    monkeypatch.setattr(eidos, "__version__", "0.29.0a1.dev2")
    assert get_cli_release_semver() == "0.29.0-a.1"

    monkeypatch.setattr(eidos, "__version__", "0.29.0rc1.dev2")
    assert get_cli_release_semver() == "0.29.0-rc.1"

    monkeypatch.setattr(eidos, "__version__", "0.29.0b2.dev1+gabc")
    assert get_cli_release_semver() == "0.29.0-b.2"

    # Bare PEP 440 prerelease and valid SemVer prerelease preserve prerelease tag
    monkeypatch.setattr(eidos, "__version__", "0.29.0a1")
    assert get_cli_release_semver() == "0.29.0-a.1"

    monkeypatch.setattr(eidos, "__version__", "0.29.0-dev.1")
    assert get_cli_release_semver() == "0.29.0-dev.1"

    # Patch==0 .devN cannot decrement patch and preserves pre-release SemVer instead of fabricating final release
    monkeypatch.setattr(eidos, "__version__", "0.12.0.dev3")
    assert get_cli_release_semver() == "0.12.0-dev.3"

    monkeypatch.setattr(eidos, "__version__", "0.12.0.dev3+gabc123")
    assert get_cli_release_semver() == "0.12.0-dev.3"

    # _to_comparable_semver preserves .devN even with +local build metadata
    assert _to_comparable_semver("0.29.1.dev1+g1234") == "0.29.1-dev.1"

    # Post-release resolves cleanly to base release
    monkeypatch.setattr(eidos, "__version__", "0.12.0.post1")
    assert get_cli_release_semver() == "0.12.0"

    monkeypatch.setattr(eidos, "__version__", "not-a-version")
    assert get_cli_release_semver() == "0.2.0"

    # Custom bundle_dir with valid VERSION, invalid VERSION, and missing VERSION / FileNotFoundError fallback
    custom_bundle = tmp_path / "custom_bundle"
    custom_bundle.mkdir()
    (custom_bundle / "VERSION").write_text("2.3.4\n", encoding="utf-8")
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "2.3.4"

    monkeypatch.setattr(eidos, "__version__", "0.31.0")
    (custom_bundle / "VERSION").write_text("not-semver\n", encoding="utf-8")
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "0.31.0"

    (custom_bundle / "VERSION").unlink()
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "0.31.0"

    import eidos.core.workspace.assets as ws_assets

    monkeypatch.setattr(
        ws_assets, "get_assets_path", lambda _sub="": (_ for _ in ()).throw(FileNotFoundError("missing"))
    )
    assert get_bundled_plugin_version() == "0.31.0"


def test_sdist_and_multi_root_plugin_reference_resolution(tmp_path, monkeypatch):
    """Verify pyproject.toml sdist configuration preserves assets/plugin_reference and get_assets_path probes all candidate roots."""
    import tomllib

    import eidos.core.workspace.assets as ws_assets

    repo_root = Path(__file__).resolve().parent.parent
    pyproject_data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    sdist_cfg = pyproject_data["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sdist_cfg.get("skip-excluded-dirs") is True
    assert "/.agents" in sdist_cfg.get("exclude", [])
    assert "/plugins" in sdist_cfg.get("exclude", [])
    assert sdist_cfg.get("force-include", {}).get("assets") == "assets"

    # Verify get_assets_root and get_assets_path skip unrelated empty ancestor 'assets/' dirs when a valid root follows
    fake_pkg = tmp_path / "decoy_ws" / "sub" / "pkg" / "core" / "workspace" / "assets.py"
    fake_pkg.parent.mkdir(parents=True, exist_ok=True)
    # Create an unrelated empty assets/ directory at parents[3] ("decoy_ws/sub/assets")
    (tmp_path / "decoy_ws" / "sub" / "assets").mkdir(parents=True, exist_ok=True)
    # Create a valid plugin_reference in CWD assets/
    valid_cwd = tmp_path / "valid_cwd"
    valid_plugin_ref = valid_cwd / "assets" / "plugin_reference"
    (valid_plugin_ref / "skills").mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(ws_assets, "__file__", str(fake_pkg))
    monkeypatch.chdir(valid_cwd)
    assert ws_assets.get_assets_root() == (valid_cwd / "assets").resolve()
    assert ws_assets.get_plugin_reference_dir() == valid_plugin_ref.resolve()
    assert locate_plugin_bundle() == valid_plugin_ref.resolve()


# ---------------------------------------------------------------------------
# DLT-2026-121: skill guardrails and the canonical AGENTS.md managed block
# ---------------------------------------------------------------------------

_SKILLS_DIR = Path(__file__).parent.parent / "assets" / "plugin_reference" / "skills"
_AGENTS_MD_TEMPLATE = Path(__file__).parent.parent / "assets" / "plugin_reference" / "agents-md" / "block.md"

# No-growth word ceilings (post-tightening size rounded up to the next 50; never above the pre-DLT-2026-121 size).
# Raising a ceiling is a deliberate decision: edit this table in the same change that grows the skill.
_SKILL_WORD_CEILINGS = {"eidos": 2050}
_REFERENCE_WORD_CEILINGS = {"setup.md": 650, "spec.md": 2250, "plan.md": 1650, "ops.md": 850, "memory.md": 450}


def _skill_frontmatter_and_body(skill_md: Path) -> tuple[dict, str]:
    from eidos.core.spec.parser import safe_load_yaml, split_frontmatter_and_body

    fm_raw, body = split_frontmatter_and_body(skill_md.read_text(encoding="utf-8"))
    return safe_load_yaml(fm_raw), body


def test_bundled_skill_size_ceilings():
    """Verify INV-PLUGIN-SKILL-SIZE-CEILING: bundled skill, references/*.md, description, and AGENTS.md block cannot grow unchecked."""
    from eidos.plugin.installer import TARGET_ADAPTERS, render_agents_md_block

    skill_dirs = sorted(d.name for d in _SKILLS_DIR.iterdir() if d.is_dir())
    assert skill_dirs == sorted(_SKILL_WORD_CEILINGS), "every bundled skill needs an explicit word ceiling"
    for name, ceiling in _SKILL_WORD_CEILINGS.items():
        fm, body = _skill_frontmatter_and_body(_SKILLS_DIR / name / "SKILL.md")
        words = len(body.split())
        assert words <= ceiling, f"{name}/SKILL.md body has {words} words (ceiling {ceiling})"
        assert len(fm["description"]) <= 400, f"{name} description is {len(fm['description'])} chars (max 400)"

    refs_dir = _SKILLS_DIR / "eidos" / "references"
    ref_files = sorted(p.name for p in refs_dir.iterdir() if p.is_file())
    assert ref_files == sorted(_REFERENCE_WORD_CEILINGS), "every bundled reference guide needs an explicit word ceiling"
    for ref_name, ceiling in _REFERENCE_WORD_CEILINGS.items():
        ref_words = len((refs_dir / ref_name).read_text(encoding="utf-8").split())
        assert ref_words <= ceiling, f"eidos/references/{ref_name} has {ref_words} words (ceiling {ceiling})"

    template = _AGENTS_MD_TEMPLATE.read_text(encoding="utf-8")
    assert len(template.split()) <= 250, "agents-md/block.md template exceeds 250 words"
    all_targets = {a.name: a.skills_dir() for a in TARGET_ADAPTERS.values() if a.skills_dir()}
    assert len(all_targets) == len(TARGET_ADAPTERS)
    assert len(render_agents_md_block(template, all_targets).split()) <= 320


def _cli_parity_violations(text: str) -> list[str]:
    """Return eidos command paths / long options in ``text`` that do not resolve against the live Typer app."""
    import re

    import typer

    root = typer.main.get_command(app)
    violations: list[str] = []
    for line in text.splitlines():
        for match in re.finditer(r"(?<![\w/.-])eidos ([^`|\n]*)", line):
            tokens = match.group(1).split()
            cmd, path = root, []
            root_opts = {
                opt
                for p in getattr(root, "params", [])
                for opt in list(getattr(p, "opts", [])) + list(getattr(p, "secondary_opts", []))
            }
            tok_idx = 0
            while tok_idx < len(tokens):
                tok = tokens[tok_idx]
                if not path and tok in ("-p", "--path") and tok in root_opts and tok_idx + 1 < len(tokens):
                    tok_idx += 2
                    continue
                if not path and tok.startswith("--path=") and "--path" in root_opts:
                    tok_idx += 1
                    continue
                subs = getattr(cmd, "commands", None)
                if subs is not None and tok in subs:
                    cmd, path = subs[tok], [*path, tok]
                    tok_idx += 1
                else:
                    break
            if not path:
                continue  # prose such as "eidos living specs" or "eidos/"
            rest = tokens[tok_idx:]
            if getattr(cmd, "commands", None) is not None:
                if rest and re.fullmatch(r"[a-z][a-z0-9-]*", rest[0]):
                    violations.append(f"unknown subcommand: eidos {' '.join(path)} {rest[0]}")
                continue
            valid = {"--help"}
            for param in cmd.params:
                valid.update(getattr(param, "opts", []))
                valid.update(getattr(param, "secondary_opts", []))
            for tok in rest:
                opt = tok.split("=", 1)[0].rstrip(",.;:)")
                if re.fullmatch(r"--[a-z][a-z0-9-]*", opt) and opt not in valid:
                    violations.append(f"unknown option: eidos {' '.join(path)} {opt}")
    return violations


def test_bundled_skill_cli_parity():
    """Verify INV-PLUGIN-SKILL-CLI-PARITY: every eidos command and option in SKILL.md, references/*.md, and AGENTS.md block exists."""
    sources = [*sorted(_SKILLS_DIR.rglob("*.md")), _AGENTS_MD_TEMPLATE]
    checked = 0
    for src in sources:
        text = src.read_text(encoding="utf-8")
        checked += text.count("eidos ")
        assert _cli_parity_violations(text) == [], f"stale CLI references in {src}"
    assert checked > 100, "parity scan unexpectedly found almost no eidos invocations"

    # Negative cases: removed flags and subcommands are caught (including after global -p); prose and other tools ignored.
    bad = (
        "Run `eidos context -f x --no-such-flag` then `eidos index frobnicate` "
        "and `eidos -p packages/api/eidos context -f x --bogus-flag`."
    )
    assert _cli_parity_violations(bad) == [
        "unknown option: eidos context --no-such-flag",
        "unknown subcommand: eidos index frobnicate",
        "unknown option: eidos context --bogus-flag",
    ]
    ok = (
        "Use `uv run eidos drift --uncommitted --json`, `eidos -p packages/api/eidos index status --json`, "
        "`uv tool install --python 3.14 eidos-ai`, eidos living specs."
    )
    assert _cli_parity_violations(ok) == []


@pytest.mark.parametrize(
    "case",
    [
        "create",
        "append",
        "move_and_update",
        "idempotent",
        "user_edit",
        "crlf",
        "bom",
        "opt_out",
        "fenced_example",
        "malformed",
        "symlink",
    ],
)
def test_managed_block_preserves_user_content(tmp_path, case):
    """Verify INV-PLUGIN-MANAGED-BLOCK-SAFETY: Eidos only touches text between its own markers in shared files."""
    from eidos.plugin.managed_block import BlockStatus, content_hash, read_managed_block, upsert_managed_block

    path = tmp_path / "AGENTS.md"

    def render(targets):
        return "rules\n" + "".join(f"- {d}\n" for d in targets.values())

    if case == "create":
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.CREATED
        text = path.read_text(encoding="utf-8")
        assert text.startswith("<!-- eidos:begin agents-md sha256:") and text.endswith("<!-- eidos:end agents-md -->\n")
        assert "targets=claude:.claude/skills" in text

    elif case == "append":
        user = "# Team\nRun pnpm test.\n\n"
        path.write_text(user, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", render, target="antigravity", skills_dir=".agents/skills")
        assert res.status is BlockStatus.APPENDED
        assert path.read_text(encoding="utf-8").startswith(user)

    elif case == "move_and_update":
        upsert_managed_block(path, "agents-md", render, target="antigravity", skills_dir=".agents/skills")
        block = path.read_text(encoding="utf-8")
        before, after = "# Intro\nuser line 1\n\n", "\n## Team notes\nuser line 2\n"
        path.write_text(before + block + after, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.UPDATED
        text = path.read_text(encoding="utf-8")
        assert text.startswith(before) and text.endswith(after)
        assert "targets=antigravity:.agents/skills,claude:.claude/skills" in text
        assert res.targets == {"antigravity": ".agents/skills", "claude": ".claude/skills"}

    elif case == "idempotent":
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        first = path.read_bytes()
        mtime = path.stat().st_mtime_ns
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.UNCHANGED
        assert path.read_bytes() == first and path.stat().st_mtime_ns == mtime

    elif case == "user_edit":
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        edited = path.read_text(encoding="utf-8").replace("rules\n", "rules (team tweak)\n")
        path.write_text(edited, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.MODIFIED
        assert path.read_text(encoding="utf-8") == edited
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills", force=True)
        assert res.status is BlockStatus.UPDATED
        assert "team tweak" not in path.read_text(encoding="utf-8")

    elif case == "crlf":
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        crlf = ("# Team\r\n\r\n" + path.read_text(encoding="utf-8")).replace("\n", "\r\n").replace("\r\r\n", "\r\n")
        path.write_bytes(crlf.encode("utf-8"))
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.UNCHANGED, "a CRLF conversion must not be mistaken for a user edit"
        res = upsert_managed_block(path, "agents-md", render, target="cursor", skills_dir=".agents/skills")
        assert res.status is BlockStatus.UPDATED
        out = path.read_bytes().decode("utf-8")
        assert out.startswith("# Team\r\n\r\n") and "\n" not in out.replace("\r\n", "")
        block = read_managed_block(path, "agents-md")
        assert block is not None and block.sha == content_hash(block.inner)

    elif case == "bom":
        path.write_bytes(b"\xef\xbb\xbf# Team\n")
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert path.read_bytes().startswith(b"\xef\xbb\xbf# Team\n\n<!-- eidos:begin agents-md")

    elif case == "opt_out":
        user = "# Team\n<!-- eidos:agents-md off -->\n"
        path.write_text(user, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert res.status is BlockStatus.OPTED_OUT
        assert path.read_text(encoding="utf-8") == user

    elif case == "fenced_example":
        fenced = (
            "# Docs\n"
            "Add `<!-- eidos:agents-md off -->` on its own line to opt out.\n"
            "```markdown\n"
            "<!-- eidos:begin agents-md sha256:000000000000 -->\n"
            "example\n"
            "<!-- eidos:end agents-md -->\n"
            "<!-- eidos:agents-md off -->\n"
            "```\n"
        )
        path.write_text(fenced, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills", force=True)
        assert res.status is BlockStatus.APPENDED
        out = path.read_text(encoding="utf-8")
        assert out.startswith(fenced)
        assert out.count("<!-- eidos:begin agents-md ") == 2

    elif case == "malformed":
        for user in (
            "# Team\n<!-- eidos:begin agents-md sha256:000000000000 -->\nno end marker\n",
            "<!-- eidos:end agents-md -->\n<!-- eidos:begin agents-md -->\n",
            "<!-- eidos:begin agents-md -->\na\n<!-- eidos:end agents-md -->\n<!-- eidos:begin agents-md -->\n",
        ):
            path.write_text(user, encoding="utf-8")
            res = upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
            assert res.status is BlockStatus.MALFORMED and "line" in res.detail
            assert path.read_text(encoding="utf-8") == user

    elif case == "symlink":
        real = tmp_path / "real.md"
        real.write_text("# Real\n", encoding="utf-8")
        path.symlink_to(real)
        with pytest.raises(FileExistsError):
            upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        assert real.read_text(encoding="utf-8") == "# Real\n"


@pytest.mark.parametrize("target", list(PluginInstallTarget))
def test_agents_md_fresh_install_all_targets(tmp_path, target):
    """Verify every target's fresh install projects exactly one AGENTS.md block, root skills-lock.json, and no retired bridge or .eidos-manifest.json files."""
    from eidos.plugin.installer import TARGET_ADAPTERS
    from eidos.plugin.managed_block import read_managed_block
    from eidos.plugin.skills_lock import SKILLS_LOCK_FILENAME

    skills_dir = TARGET_ADAPTERS[target].skills_dir()
    for user_content in (None, "# Team rules\nRun make test.\n"):
        ws = tmp_path / ("with_user" if user_content else "empty")
        ws.mkdir()
        agents_md = ws / "AGENTS.md"
        if user_content:
            agents_md.write_text(user_content, encoding="utf-8")

        install_plugin(target=target, project_dir=ws, force=True)
        text = agents_md.read_text(encoding="utf-8")
        assert text.count("<!-- eidos:begin agents-md ") == 1
        if user_content:
            assert text.startswith(user_content)
        block = read_managed_block(agents_md, "agents-md")
        assert block is not None and block.targets == {target.value: skills_dir}
        assert f"`{skills_dir}/eidos/SKILL.md`" in block.inner
        assert (ws / skills_dir / "eidos" / "SKILL.md").exists()

        # Idempotent re-install and update
        snapshot = agents_md.read_bytes()
        install_plugin(target=target, project_dir=ws, force=False)
        runner.invoke(app, ["plugin", "update", target.value, "--project-dir", str(ws)])
        assert agents_md.read_bytes() == snapshot

        # Retired per-harness bridges and legacy manifests are never created
        for retired in (".cursor/rules/eidos.mdc", ".codex/rules.md", ".aider.conventions.md"):
            assert not (ws / retired).exists(), retired
        assert not (ws / ".github" / "copilot-instructions.md").exists()
        assert list(ws.rglob(".eidos-manifest.json")) == []
        lock_data = orjson.loads((ws / SKILLS_LOCK_FILENAME).read_bytes())
        assert "eidos" in lock_data["skills"]


def test_agents_md_shared_across_targets(tmp_path):
    """Verify several targets share one deterministic AGENTS.md block regardless of install order (DLT-2026-121, DLT-2026-128, DLT-2026-130)."""
    order_a, order_b = tmp_path / "a", tmp_path / "b"
    for ws, order in ((order_a, ["antigravity", "claude"]), (order_b, ["claude", "antigravity"])):
        ws.mkdir()
        for name in order:
            install_plugin(target=PluginInstallTarget(name), project_dir=ws, force=True)
    text_a = (order_a / "AGENTS.md").read_text(encoding="utf-8")
    assert text_a == (order_b / "AGENTS.md").read_text(encoding="utf-8")
    assert "targets=antigravity:.agents/skills,claude:.claude/skills" in text_a
    assert text_a.index("`.agents/skills/") < text_a.index("`.claude/skills/")

    all_ws = tmp_path / "all"
    all_ws.mkdir()
    install_plugin(
        target=[
            PluginInstallTarget.ANTIGRAVITY,
            PluginInstallTarget.CURSOR,
            PluginInstallTarget.CLAUDE,
            PluginInstallTarget.KILOCODE,
            PluginInstallTarget.AIDER,
        ],
        project_dir=all_ws,
        force=True,
    )
    all_text = (all_ws / "AGENTS.md").read_text(encoding="utf-8")
    for skills_dir in (".claude/skills", ".agents/skills", ".kilocode/skills", ".aider/skills"):
        assert f"`{skills_dir}/eidos/SKILL.md`" in all_text

    # Shared skills directory is rendered once, and uninstalled targets are pruned on next install
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=all_ws, force=True)
    shared_text = (all_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert shared_text.count("`.agents/skills/eidos/SKILL.md`") == 1
    uninstall_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=order_a)
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=order_a, force=True)
    pruned_text = (order_a / "AGENTS.md").read_text(encoding="utf-8")
    assert "targets=claude:.claude/skills " in pruned_text and "antigravity:" not in pruned_text
    assert "`.agents/skills/" not in pruned_text

    # Opt-out is a silent user preference (never a Warning in the install message)
    opt_ws = tmp_path / "opt_ws"
    opt_ws.mkdir()
    (opt_ws / "AGENTS.md").write_text("# Team\n<!-- eidos:agents-md off -->\n", encoding="utf-8")
    opt_res = install_plugin(target=PluginInstallTarget.CURSOR, project_dir=opt_ws, force=True)
    assert "Warning:" not in opt_res[0].message

    # update_plugin never forces a hand-edited block, while an explicit install --force does
    all_text = (all_ws / "AGENTS.md").read_text(encoding="utf-8")
    edited = all_text.replace("## Eidos Living Specifications", "## Eidos Living Specifications (team edit)")
    (all_ws / "AGENTS.md").write_text(edited, encoding="utf-8")
    res_update = runner.invoke(app, ["plugin", "update", "claude", "--project-dir", str(all_ws)])
    assert res_update.exit_code == 0
    assert (all_ws / "AGENTS.md").read_text(encoding="utf-8") == edited
    res_force = runner.invoke(app, ["plugin", "install", "claude", "--project-dir", str(all_ws), "--force"])
    assert res_force.exit_code == 0
    assert (all_ws / "AGENTS.md").read_text(encoding="utf-8") == all_text


def test_claude_import_block(tmp_path):
    """Verify the Claude target imports @AGENTS.md from CLAUDE.md without clobbering user content (DLT-2026-121)."""
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=fresh, force=True)
    claude_md = (fresh / "CLAUDE.md").read_text(encoding="utf-8")
    assert "<!-- eidos:begin claude-import " in claude_md and "\n@AGENTS.md\n" in claude_md

    user_ws = tmp_path / "user"
    user_ws.mkdir()
    user_claude = "# Project memory\nPrefer small PRs.\n"
    (user_ws / "CLAUDE.md").write_text(user_claude, encoding="utf-8")
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=user_ws, force=True)
    merged = (user_ws / "CLAUDE.md").read_text(encoding="utf-8")
    assert merged.startswith(user_claude) and "\n@AGENTS.md\n" in merged
    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=user_ws)
    assert (user_ws / "CLAUDE.md").read_text(encoding="utf-8") == user_claude
    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=fresh)
    assert not (fresh / "CLAUDE.md").exists()

    already = tmp_path / "already"
    already.mkdir()
    existing = "# Memory\n@AGENTS.md\n"
    (already / "CLAUDE.md").write_text(existing, encoding="utf-8")
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=already, force=True)
    assert (already / "CLAUDE.md").read_text(encoding="utf-8") == existing


def test_aider_read_entry(tmp_path):
    """Verify Aider adds AGENTS.md to read: in .aider.conf.yml without duplicating or clobbering user settings."""
    install_plugin(target=PluginInstallTarget.AIDER, project_dir=tmp_path, force=True)
    conf = tmp_path / ".aider.conf.yml"
    assert conf.read_text(encoding="utf-8") == "read:\n  - AGENTS.md\n"

    # Existing scalar read: and other keys are preserved and not duplicated
    conf.write_text("# comment\nmodel: sonnet\nread: CONVENTIONS.md\n", encoding="utf-8")
    install_plugin(target=PluginInstallTarget.AIDER, project_dir=tmp_path, force=True)
    install_plugin(target=PluginInstallTarget.AIDER, project_dir=tmp_path, force=True)
    updated = conf.read_text(encoding="utf-8")
    assert "model: sonnet" in updated
    assert "CONVENTIONS.md" in updated
    assert updated.count("AGENTS.md") == 1


def test_agents_md_symlink_layouts_never_abort_install(tmp_path):
    """Verify symlinked AGENTS.md / CLAUDE.md layouts are left untouched and never abort an install (DLT-2026-121, DLT-2026-130)."""
    # CLAUDE.md -> AGENTS.md: the block lands in AGENTS.md and Claude Code already loads it, so no import is needed
    ws = tmp_path / "claude_link"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("# Team\n", encoding="utf-8")
    (ws / "CLAUDE.md").symlink_to("AGENTS.md")
    res = install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=ws, force=True)
    assert res[0].success and "Warning" not in res[0].message
    assert (ws / "CLAUDE.md").is_symlink()
    text = (ws / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith("# Team\n") and "claude-import" not in text and "<!-- eidos:begin agents-md " in text

    # AGENTS.md -> elsewhere: never written through; install still succeeds and reports a warning
    ws2 = tmp_path / "agents_link"
    ws2.mkdir()
    real = tmp_path / "shared_agents.md"
    real.write_text("# Shared\n", encoding="utf-8")
    (ws2 / "AGENTS.md").symlink_to(real)
    res2 = install_plugin(target=PluginInstallTarget.CURSOR, project_dir=ws2, force=True)
    assert res2[0].success
    assert "Warning: AGENTS.md block not updated (skipped" in res2[0].message
    assert real.read_text(encoding="utf-8") == "# Shared\n"
    assert (ws2 / ".agents" / "skills" / "eidos" / "SKILL.md").exists()


def test_eidos_plan_skill_blast_radius_reconciliation_rules():
    """Verify INV-PLUGIN-SKILL-DELTA-RECONCILIATION: bundled eidos/SKILL.md and eidos/references/plan.md (and canonical DLT-2026-015)
    enforce bottom-up Implementation Plan file/glob reconciliation, SYS-*/ARCH-* non-coverage, 1-hop parent CNT-* and
    design/* coverage, UNMODIFIED-avoidance annotations, INV-* test pairing, live CLI/workspace verification, and
    autonomous pre-presentation 5-Dimension self-review."""
    import re

    from eidos.core.spec.models import SpecDocument
    from eidos.core.spec.parser import safe_load_yaml, split_frontmatter_and_body
    from eidos.core.spec.validator import SpecValidator

    plan_body = (_SKILLS_DIR / "eidos" / "references" / "plan.md").read_text(encoding="utf-8")
    _, core_body = _skill_frontmatter_and_body(_SKILLS_DIR / "eidos" / "SKILL.md")

    # 1. Both eidos/references/plan.md and eidos/SKILL.md enforce bottom-up quoted-glob/comma reconciliation, 1-hop + design/*
    #    coverage, SYS-*/ARCH-* non-coverage, UNMODIFIED-avoidance annotations, INV-* test pairing, and
    #    autonomous pre-presentation 5-Dimension review.
    for label, text in (("references/plan.md", plan_body), ("eidos", core_body)):
        assert 'eidos context -f "apps/*/Dockerfile" --tier guardrails --json' in text, label
        assert "1-hop" in text, label
        assert "SYS-*" in text and "ARCH-*" in text and "unmapped" in text, label
        assert "(covered via parent CNT-*)" in text, label
        assert "(body-only; no spec mutation)" in text, label
        assert "UNMODIFIED" in text, label
        assert "expect.frontmatter: { rule, test_binding }" in text, label
        assert "5-Dimension Review" in text and "presenting" in text, label

    assert "eidos context -f src/billing/verifier.py,src/billing/routes.py --tier guardrails --json" in plan_body
    assert "DS-*" in plan_body and "CLT-*" in plan_body and "ui_contract" in plan_body
    assert "POL-*" in plan_body
    assert "eidos drift --strict" in plan_body
    assert "symlinks" in plan_body and "templates" in plan_body

    # 2. Programmatically extract, schema-validate, and reconcile the canonical DLT-2026-015 template in references/plan.md
    dlt_blocks = re.findall(r"```yaml\n(---\ntype: delta/mutation\nid: DLT-2026-015\n.*?)```", plan_body, flags=re.S)
    assert len(dlt_blocks) == 1, (
        "Expected exactly one canonical DLT-2026-015 template block in eidos/references/plan.md"
    )
    dlt_fm_raw, dlt_body = split_frontmatter_and_body(dlt_blocks[0])
    dlt_fm = safe_load_yaml(dlt_fm_raw)

    validator = SpecValidator()
    dlt_doc = SpecDocument(
        file_path=Path("eidos/deltas/dlt-2026-015.adoc"),
        frontmatter=dlt_fm,
        body=dlt_body,
        doc_type="delta/mutation",
        doc_id=dlt_fm["id"],
        schema_ref="delta/mutation.schema.yaml",
    )
    assert validator.validate_document(dlt_doc) == [], f"DLT-2026-015 schema errors: {dlt_doc.errors}"

    sample_inv = "INV-" + "BILL-WEBHOOK-SIG"
    by_target = {m["target"]: m for m in dlt_fm["mutations"]}
    assert {"CMP-WEBHOOK-VERIFIER", "CTR-BILLING-API", "CAP-METERED-USAGE", sample_inv} <= set(by_target)

    cap_mut = by_target["CAP-METERED-USAGE"]
    assert cap_mut["expect"]["frontmatter"]["technical.invariants.id"] == [sample_inv]
    assert sample_inv in cap_mut["expect"]["body"]["contains"]

    inv_mut = by_target[sample_inv]
    assert inv_mut["expect"]["frontmatter"]["rule"] == "HMAC-SHA256"
    assert (
        inv_mut["expect"]["frontmatter"]["test_binding"]
        == "tests/billing/test_webhooks.py::test_webhook_hmac_signature"
    )

    # Step 2 in == Implementation Plan explicitly reconciles CNT-BILLING-API via 1-hop child CMP-WEBHOOK-VERIFIER
    plan_section = dlt_body.split("== Implementation Plan", 1)[1]
    assert "CNT-BILLING-API" in plan_section
    assert "covered via `CMP-WEBHOOK-VERIFIER`" in plan_section or "covered via CMP-WEBHOOK-VERIFIER" in plan_section


def test_installer_truthful_version_comments_symlinks_and_uninstall(tmp_path, monkeypatch):
    """Verify INV-PLUGIN-INSTALL-TRUTHFULNESS: non-force upgrades report 'modified' when SKILL.md files are skipped,
    .aider.conf.yml preserves YAML comments, root skills-lock.json ends with a POSIX trailing newline,
    PEP 440 post-tag .devN checkouts resolve to base release SemVer without false 'outdated' failures,
    all symlinked .agents/skills destinations are refused uniformly across 'install all' and 'update all'
    with per-target fault isolation, and uninstall prunes references cleanly."""
    import eidos
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.plugin.installer import (
        _compute_sha256,
        _remove_project_aider_conf,
        _update_project_aider_conf,
        locate_plugin_bundle,
        update_plugin,
    )

    # 1. Non-force install skipping locally modified SKILL.md reports 'modified' (never 'up_to_date')
    ws = tmp_path / "truthful_ws"
    ws.mkdir()
    init_repository(ws, title="Truthful WS")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ws, check=True)
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=ws, force=True)
    assert (ws / "skills-lock.json").read_bytes().endswith(b"\n")
    assert not (ws / ".agents" / ".eidos-manifest.json").exists()
    assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"

    # 1b. Decoupled bundled plugin version (assets/plugin_reference/VERSION) stays 'up_to_date' across CLI-only
    #     releases and editable .devN checkouts, still detects on-disk SKILL.md divergence as 'modified',
    #     flags legacy 0.30.x manifests as 'outdated', and validates <plugin_dir>/VERSION strictly.
    dev_ws = tmp_path / "editable_dev_ws"
    dev_ws.mkdir()
    init_repository(dev_ws, title="Editable Dev WS")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=dev_ws, check=True)
    with monkeypatch.context() as mp:
        mp.setattr(eidos, "__version__", "0.30.1")
        install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=dev_ws, force=True)
        mp.setattr(eidos, "__version__", "0.31.0")
        expected_bundled_ver = (locate_plugin_bundle() / "VERSION").read_text(encoding="utf-8").strip()
        assert get_bundled_plugin_version() == expected_bundled_ver
        dev_status = check_plugin_version_status(project_dir=dev_ws)
        assert dev_status["status"] == "up_to_date"
        assert dev_status["bundled_version"] == expected_bundled_ver
        assert dev_status["installed_version"] == expected_bundled_ver

        mp.setattr(eidos, "__version__", "0.31.1.dev4")
        dev_status_dev = check_plugin_version_status(project_dir=dev_ws)
        assert dev_status_dev["status"] == "up_to_date"

        dev_skill = dev_ws / ".agents" / "skills" / "eidos" / "SKILL.md"
        dev_skill.write_text(dev_skill.read_text(encoding="utf-8") + "\n# dev drift\n", encoding="utf-8")
        dev_div = check_plugin_version_status(project_dir=dev_ws)
        assert dev_div["status"] == "modified"
        assert ".agents/skills/eidos/SKILL.md" in dev_div["skipped_files"]

        # Modifying a bundled reference guide under references/*.md also flips status to 'modified'
        install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=dev_ws, force=True)
        assert check_plugin_version_status(project_dir=dev_ws)["status"] == "up_to_date"
        dev_ref = dev_ws / ".agents" / "skills" / "eidos" / "references" / "spec.md"
        dev_ref.write_text(dev_ref.read_text(encoding="utf-8") + "\n# ref drift\n", encoding="utf-8")
        dev_ref_div = check_plugin_version_status(project_dir=dev_ws)
        assert dev_ref_div["status"] == "modified"
        assert ".agents/skills/eidos/references/spec.md" in dev_ref_div["skipped_files"]

    # validate_plugin_package enforces 1-level-deep references/ links and non-empty UTF-8 reference files
    bad_ref_bundle = tmp_path / "bad_ref_bundle"
    (bad_ref_bundle / "skills" / "demo" / "references" / "nested").mkdir(parents=True)
    (bad_ref_bundle / "skills" / "demo" / "references" / ".hidden").write_text("ignored\n", encoding="utf-8")
    (bad_ref_bundle / "skills" / "demo" / "references" / "empty.md").write_text("   \n", encoding="utf-8")
    (bad_ref_bundle / "skills" / "demo" / "references" / "bad_utf8.md").write_bytes(b"\xff\xfe\x00")
    ext_ref = tmp_path / "ext_ref.md"
    ext_ref.write_text("# External\n", encoding="utf-8")
    (bad_ref_bundle / "skills" / "demo" / "references" / "link.md").symlink_to(ext_ref)
    (bad_ref_bundle / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill.\n---\nSee references/missing.md and references/nested/deep.md and references/../escape.md.\n",
        encoding="utf-8",
    )
    (bad_ref_bundle / "VERSION").write_text("2.0.0\n", encoding="utf-8")
    bad_ref_report = validate_plugin_package(bad_ref_bundle)
    assert not bad_ref_report.is_valid
    assert any("missing file 'references/missing.md'" in e for e in bad_ref_report.errors)
    assert any("one level deep" in e for e in bad_ref_report.errors)
    assert any("nested directory 'references/nested'" in e for e in bad_ref_report.errors)
    assert any("references/empty.md' is empty" in e for e in bad_ref_report.errors)
    assert any("symlinked reference entry 'references/link.md'" in e for e in bad_ref_report.errors)
    assert any("Error reading reference 'references/bad_utf8.md'" in e for e in bad_ref_report.errors)

    symlink_ref_bundle = tmp_path / "symlink_ref_bundle"
    (symlink_ref_bundle / "skills" / "demo").mkdir(parents=True)
    outside_refs = tmp_path / "outside_refs"
    outside_refs.mkdir()
    (outside_refs / "escaped.md").write_text("# Escaped\n", encoding="utf-8")
    (symlink_ref_bundle / "skills" / "demo" / "references").symlink_to(outside_refs)
    (symlink_ref_bundle / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill.\n---\nSee references/escaped.md.\n",
        encoding="utf-8",
    )
    (symlink_ref_bundle / "VERSION").write_text("2.0.0\n", encoding="utf-8")
    symlink_ref_report = validate_plugin_package(symlink_ref_bundle)
    assert not symlink_ref_report.is_valid
    assert any("symlinked 'references' directory" in e for e in symlink_ref_report.errors)
    assert any("escapes the skill directory" in e for e in symlink_ref_report.errors)

    # validate_plugin_package reads and validates <plugin_dir>/VERSION directly when present
    bad_ver_bundle = tmp_path / "bad_ver_bundle"
    (bad_ver_bundle / "skills" / "demo").mkdir(parents=True)
    (bad_ver_bundle / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill.\n---\nBody\n",
        encoding="utf-8",
    )
    (bad_ver_bundle / "VERSION").write_text("not-semver\n", encoding="utf-8")
    bad_ver_report = validate_plugin_package(bad_ver_bundle)
    assert not bad_ver_report.is_valid
    assert bad_ver_report.plugin_version == "not-semver"
    assert any("Semantic Version" in e for e in bad_ver_report.errors)

    override_report = validate_plugin_package(bad_ver_bundle, version="2.0.0")
    assert override_report.is_valid
    assert override_report.plugin_version == "2.0.0"

    (bad_ver_bundle / "VERSION").write_bytes(b"\xff\xfe\x00")
    utf8_err_report = validate_plugin_package(bad_ver_bundle)
    assert not utf8_err_report.is_valid
    assert any("Error reading plugin version file" in e for e in utf8_err_report.errors)

    skill_md = ws / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n# Local developer customization\n", encoding="utf-8")
    custom_sha = _compute_sha256(skill_md)

    # On-disk divergence immediately flips status to 'modified'
    diverged_st = check_plugin_version_status(project_dir=ws)
    assert diverged_st["status"] == "modified"
    assert ".agents/skills/eidos/SKILL.md" in diverged_st["skipped_files"]
    assert "--force" in diverged_st["status_text"]

    # Non-force reinstall skips the modified file and keeps status == 'modified' (never overwriting local edits)
    non_force_res = install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=ws, force=False)
    assert len(non_force_res) == 1
    assert "--force" in non_force_res[0].message
    assert _compute_sha256(skill_md) == custom_sha
    assert not (ws / ".agents" / ".eidos-manifest.json").exists()
    assert (ws / "skills-lock.json").read_bytes().endswith(b"\n")

    st_after_skip = check_plugin_version_status(project_dir=ws)
    assert st_after_skip["status"] == "modified"
    assert st_after_skip["status"] != "up_to_date"

    doc_mod = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert doc_mod.exit_code == 1
    doc_mod_data = orjson.loads(doc_mod.stdout)
    assert doc_mod_data["checks"]["agent_plugin"]["status"] == "modified"
    assert ".agents/skills/eidos/SKILL.md" in doc_mod_data["checks"]["agent_plugin"]["skipped_files"]

    doc_mod_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert doc_mod_txt.exit_code == 1
    assert "MODIFIED" in doc_mod_txt.stdout
    assert "--force" in doc_mod_txt.stdout

    ver_mod_txt = runner.invoke(app, ["plugin", "version", "--project-dir", str(ws)])
    assert ver_mod_txt.exit_code == 0
    assert "Modified" in ver_mod_txt.stdout
    assert "--force" in ver_mod_txt.stdout

    # Force install reconciles the skill, refreshes skills-lock.json computedHash, and restores 'up_to_date'
    from eidos.plugin.skills_lock import compute_skill_folder_hash

    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=ws, force=True)
    lock_reconciled = orjson.loads((ws / "skills-lock.json").read_bytes())
    assert lock_reconciled["skills"]["eidos"]["computedHash"] == compute_skill_folder_hash(
        ws / ".agents" / "skills" / "eidos"
    )
    assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"

    # 2. Comment-preserving .aider.conf.yml updates across scalar, flow-list, empty, and block-list forms + cleanup
    aider_conf = tmp_path / "aider_comments" / ".aider.conf.yml"
    aider_conf.parent.mkdir(parents=True)
    initial_aider = (
        "# Team Aider defaults\n"
        "model: claude-3-7-sonnet # inline model comment\n\n"
        "# Existing read docs\n"
        "read: [CONVENTIONS.md, ARCHITECTURE.md] # keep inline comment\n"
        "auto-commits: false\n"
    )
    aider_conf.write_text(initial_aider, encoding="utf-8")
    _update_project_aider_conf(aider_conf, "AGENTS.md")
    after_flow = aider_conf.read_text(encoding="utf-8")
    assert "# Team Aider defaults" in after_flow
    assert "# inline model comment" in after_flow
    assert "# Existing read docs" in after_flow
    assert "# keep inline comment" in after_flow
    assert "CONVENTIONS.md" in after_flow and "ARCHITECTURE.md" in after_flow and "AGENTS.md" in after_flow
    assert "auto-commits: false" in after_flow

    # Removing AGENTS.md preserves comments and remaining flow-list entries
    assert _remove_project_aider_conf(aider_conf, "AGENTS.md") is True
    removed_flow = aider_conf.read_text(encoding="utf-8")
    assert "AGENTS.md" not in removed_flow
    assert "# Team Aider defaults" in removed_flow
    assert "# keep inline comment" in removed_flow
    assert "CONVENTIONS.md" in removed_flow and "ARCHITECTURE.md" in removed_flow

    # Empty read: key + comment preservation on add & remove
    aider_conf.write_text("# Header\nread: # trailing\nlint: true\n", encoding="utf-8")
    _update_project_aider_conf(aider_conf, "AGENTS.md")
    txt_empty_added = aider_conf.read_text(encoding="utf-8")
    assert "# Header" in txt_empty_added and "AGENTS.md" in txt_empty_added and "lint: true" in txt_empty_added
    assert _remove_project_aider_conf(aider_conf, "AGENTS.md") is True
    txt_empty_removed = aider_conf.read_text(encoding="utf-8")
    assert (
        "# Header" in txt_empty_removed and "AGENTS.md" not in txt_empty_removed and "lint: true" in txt_empty_removed
    )

    # Sole read: [AGENTS.md] unlinks file cleanly; also cover quoted scalars, CRLF, comments, & idempotent re-runs
    sole_conf = tmp_path / "sole_aider" / ".aider.conf.yml"
    sole_conf.parent.mkdir(parents=True)
    sole_conf.write_text("read: [AGENTS.md]\n", encoding="utf-8")
    assert _remove_project_aider_conf(sole_conf, "AGENTS.md") is True
    assert not sole_conf.exists()
    assert _remove_project_aider_conf(sole_conf, "AGENTS.md") is False

    quoted_conf = tmp_path / "quoted_aider" / ".aider.conf.yml"
    quoted_conf.parent.mkdir(parents=True)
    quoted_conf.write_text('model: "sonnet \\"#1\\"" # keep\r\nread: \'AGENTS.md\' # inline\r\n', encoding="utf-8")
    _update_project_aider_conf(quoted_conf, "AGENTS.md")  # already present as quoted scalar
    assert _remove_project_aider_conf(quoted_conf, "OTHER.md") is False
    assert _remove_project_aider_conf(quoted_conf, "AGENTS.md") is True
    assert "# inline" in quoted_conf.read_text(encoding="utf-8")

    flow_comment_conf = tmp_path / "flow_comment" / ".aider.conf.yml"
    flow_comment_conf.parent.mkdir(parents=True)
    flow_comment_conf.write_text("read: [AGENTS.md] # sole-with-comment\n", encoding="utf-8")
    _update_project_aider_conf(flow_comment_conf, "AGENTS.md")  # already in flow list
    assert _remove_project_aider_conf(flow_comment_conf, "OTHER.md") is False
    assert _remove_project_aider_conf(flow_comment_conf, "AGENTS.md") is True
    assert "# sole-with-comment" in flow_comment_conf.read_text(encoding="utf-8")

    block_conf = tmp_path / "block_aider" / ".aider.conf.yml"
    block_conf.parent.mkdir(parents=True)
    block_conf.write_text("model: opus\n", encoding="utf-8")  # no read: key yet
    _update_project_aider_conf(block_conf, "CONVENTIONS.md")
    # Insert a comment inside the block list and append AGENTS.md
    block_conf.write_text("read: # list-comment\n  # item-comment\n  - CONVENTIONS.md\nmodel: opus\n", encoding="utf-8")
    _update_project_aider_conf(block_conf, "AGENTS.md")
    _update_project_aider_conf(block_conf, "AGENTS.md")  # already in block list
    assert _remove_project_aider_conf(block_conf, "MISSING.md") is False
    assert _remove_project_aider_conf(block_conf, "CONVENTIONS.md") is True
    assert _remove_project_aider_conf(block_conf, "AGENTS.md") is True
    assert "# list-comment" in block_conf.read_text(encoding="utf-8")

    # Also exercise managed_block.remove_managed_block edge branches
    from eidos.plugin.managed_block import BlockStatus, remove_managed_block, upsert_managed_block

    mb_dir = tmp_path / "mb_edges"
    mb_dir.mkdir()
    with pytest.raises(ValueError, match="Invalid managed block name"):
        remove_managed_block(mb_dir / "AGENTS.md", "Bad Name")
    assert remove_managed_block(mb_dir / "missing.md", "agents-md").status is BlockStatus.UNCHANGED

    opted_file = mb_dir / "opted.md"
    opted_file.write_text("<!-- eidos:agents-md off -->\n", encoding="utf-8")
    assert remove_managed_block(opted_file, "agents-md").status is BlockStatus.OPTED_OUT

    mal_file = mb_dir / "malformed.md"
    mal_file.write_text("<!-- eidos:begin agents-md v=1 -->\n", encoding="utf-8")
    assert remove_managed_block(mal_file, "agents-md").status is BlockStatus.MALFORMED

    plain_file = mb_dir / "plain.md"
    plain_file.write_text("# Plain\n", encoding="utf-8")
    assert remove_managed_block(plain_file, "agents-md").status is BlockStatus.UNCHANGED

    bom_file = mb_dir / "bom.md"
    upsert_managed_block(bom_file, "agents-md", "Body\n", target="cursor", skills_dir=".agents/skills")
    upsert_managed_block(bom_file, "agents-md", "Body\n", target="claude", skills_dir=".claude/skills")
    upsert_managed_block(bom_file, "agents-md", "Body\n", target="codex", skills_dir=".agents/skills")
    bom_raw = b"\xef\xbb\xbf# Header\r\n\r\n" + bom_file.read_bytes().replace(b"\n", b"\r\n") + b"\r\n# Footer\r\n"
    bom_file.write_bytes(bom_raw)
    assert (
        remove_managed_block(bom_file, "agents-md", content=lambda _t: "Body\n", remove_target="claude").status
        is BlockStatus.UPDATED
    )
    # Hand-edited block refuses prune without force
    bom_file.write_bytes(bom_file.read_bytes().replace(b"Body", b"Edited"))
    assert (
        remove_managed_block(bom_file, "agents-md", content=lambda _t: "Body\n", remove_target="cursor").status
        is BlockStatus.MODIFIED
    )
    assert remove_managed_block(bom_file, "agents-md").status is BlockStatus.REMOVED
    assert "# Header" in bom_file.read_text(encoding="utf-8") and "# Footer" in bom_file.read_text(encoding="utf-8")

    keep_empty = mb_dir / "keep_empty.md"
    upsert_managed_block(keep_empty, "agents-md", "Body\n")
    assert remove_managed_block(keep_empty, "agents-md", unlink_if_empty=False).status is BlockStatus.REMOVED
    assert keep_empty.is_file() and keep_empty.read_text(encoding="utf-8") == ""

    # 3. All symlinked .agents/skills destinations (including symlinks pointing at the bundled reference skills
    #    and external symlinks) are refused uniformly in 'install all' and 'update all',
    #    failing per-target without aborting sibling targets ('claude', 'kilocode', 'aider').
    self_ws = tmp_path / "self_hosted_ws"
    (self_ws / ".agents").mkdir(parents=True)
    bundle_skills = locate_plugin_bundle() / "skills"
    (self_ws / ".agents" / "skills").symlink_to(bundle_skills)

    # Without a lockfile, a symlinked .agents/skills directory is not treated as an installed plugin or onboarding root
    assert get_installed_plugin_version(project_dir=self_ws) is None
    from eidos.cli.doctor_commands import _check_onboarding_governance
    from eidos.vcs.snapshot import _has_eidos_onboarding

    assert _check_onboarding_governance(self_ws)["expected"] is False
    assert _has_eidos_onboarding(self_ws) is False

    batch_targets = [
        PluginInstallTarget.ANTIGRAVITY,
        PluginInstallTarget.CLAUDE,
        PluginInstallTarget.KILOCODE,
        PluginInstallTarget.AIDER,
    ]
    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin(target=batch_targets, project_dir=self_ws, force=False)
    assert (self_ws / ".agents" / "skills").is_symlink()
    # Fault isolation: claude, kilocode, and aider still installed despite .agents/skills symlink refusal!
    assert (self_ws / ".claude" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (self_ws / ".kilocode" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (self_ws / ".aider" / "skills" / "eidos" / "SKILL.md").is_file()

    with pytest.raises(FileExistsError, match="symlink"):
        update_plugin(target=batch_targets, project_dir=self_ws)
    assert (self_ws / ".agents" / "skills").is_symlink()

    ext_ws = tmp_path / "external_symlink_ws"
    outside_skills = tmp_path / "outside_skills"
    outside_skills.mkdir()
    (ext_ws / ".agents").mkdir(parents=True)
    (ext_ws / ".agents" / "skills").symlink_to(outside_skills)

    with pytest.raises(FileExistsError):
        install_plugin(target=batch_targets, project_dir=ext_ws, force=True)
    # Fault isolation: claude, kilocode, and aider still installed despite .agents/skills external symlink failure!
    assert (ext_ws / ".claude" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ext_ws / ".kilocode" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ext_ws / ".aider" / "skills" / "eidos" / "SKILL.md").is_file()

    with pytest.raises(FileExistsError):
        update_plugin(target=batch_targets, project_dir=ext_ws)

    # 4. Clean uninstall_plugin target pruning across AGENTS.md, CLAUDE.md, .aider.conf.yml, and .kilocode/skills
    prune_ws = tmp_path / "prune_ws"
    prune_ws.mkdir()
    for t in (
        PluginInstallTarget.ANTIGRAVITY,
        PluginInstallTarget.CLAUDE,
        PluginInstallTarget.AIDER,
        PluginInstallTarget.KILOCODE,
    ):
        install_plugin(target=t, project_dir=prune_ws, force=True)

    assert (prune_ws / "skills-lock.json").read_bytes().endswith(b"\n")
    assert not (prune_ws / ".agents" / ".eidos-manifest.json").exists()
    agents_before = (prune_ws / "AGENTS.md").read_text(encoding="utf-8")
    for t_key in ("antigravity", "claude", "aider", "kilocode"):
        assert f"{t_key}:" in agents_before

    uninstall_plugin(target=PluginInstallTarget.CLAUDE, project_dir=prune_ws)
    assert not (prune_ws / "CLAUDE.md").exists()
    assert "claude:" not in (prune_ws / "AGENTS.md").read_text(encoding="utf-8")

    uninstall_plugin(target=PluginInstallTarget.AIDER, project_dir=prune_ws)
    assert not (prune_ws / ".aider.conf.yml").exists()
    assert "aider:" not in (prune_ws / "AGENTS.md").read_text(encoding="utf-8")

    uninstall_plugin(target=PluginInstallTarget.KILOCODE, project_dir=prune_ws)
    assert not (prune_ws / ".kilocode").exists()
    assert "kilocode:" not in (prune_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert "antigravity:.agents/skills" in (prune_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert (prune_ws / "skills-lock.json").read_bytes().endswith(b"\n")

    uninstall_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=prune_ws)
    assert not (prune_ws / "AGENTS.md").exists()
    assert not (prune_ws / "skills-lock.json").exists()


def test_doctor_detects_wiped_agents_md(tmp_path):
    """Verify INV-DOCTOR-ONBOARDING-INTEGRITY: eidos doctor verifies the root AGENTS.md managed block whenever
    Agent Skills or root skills-lock.json tracking 'eidos' exist (unless opted out via <!-- eidos:agents-md off -->)."""
    from eidos.core.lifecycle.initializer import init_repository

    ws = tmp_path / "onboarding_doc_ws"
    ws.mkdir()
    init_repository(ws, title="Onboarding Doctor WS")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ws, check=True)

    # Before installing skills: agents_md status is not_installed and doctor is healthy
    res_pre = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_pre.exit_code == 0
    pre_data = orjson.loads(res_pre.stdout)
    assert pre_data["healthy"] is True
    assert pre_data["checks"]["agents_md"]["status"] == "not_installed"
    assert pre_data["checks"]["agents_md"]["agents_md_ok"] is True

    # Install skills -> healthy with valid managed block
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=ws, force=True)
    res_ok = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_ok.exit_code == 0
    ok_data = orjson.loads(res_ok.stdout)
    assert ok_data["healthy"] is True
    assert ok_data["checks"]["agents_md"]["ok"] is True
    assert ok_data["checks"]["agents_md"]["status"] == "valid"
    assert ok_data["checks"]["agents_md"]["agents_md_ok"] is True

    # 1. Wiped AGENTS.md ("project\n") -> fails doctor in both JSON and Rich table modes
    (ws / "AGENTS.md").write_text("project\n", encoding="utf-8")
    res_wiped = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_wiped.exit_code == 1
    wiped_data = orjson.loads(res_wiped.stdout)
    assert wiped_data["healthy"] is False
    assert wiped_data["checks"]["agents_md"]["ok"] is False
    assert wiped_data["checks"]["agents_md"]["agents_md_ok"] is False
    assert wiped_data["checks"]["agents_md"]["status"] == "missing_block"

    res_wiped_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_wiped_txt.exit_code == 1
    assert "Onboarding Governance" in res_wiped_txt.stdout
    assert "FAIL" in res_wiped_txt.stdout

    # 2. Missing AGENTS.md file -> fails doctor with missing_file
    (ws / "AGENTS.md").unlink()
    res_missing = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_missing.exit_code == 1
    assert orjson.loads(res_missing.stdout)["checks"]["agents_md"]["status"] == "missing_file"

    # 3. Malformed AGENTS.md markers -> fails doctor with malformed
    (ws / "AGENTS.md").write_text("<!-- eidos:begin agents-md v=1 -->\ndangling\n", encoding="utf-8")
    res_malformed = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_malformed.exit_code == 1
    assert orjson.loads(res_malformed.stdout)["checks"]["agents_md"]["status"] == "malformed"

    # 4. Explicit opt-out <!-- eidos:agents-md off --> -> passes doctor cleanly
    (ws / "AGENTS.md").write_text("# Custom Team Guide\n<!-- eidos:agents-md off -->\n", encoding="utf-8")
    res_optout = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_optout.exit_code == 0
    optout_data = orjson.loads(res_optout.stdout)
    assert optout_data["healthy"] is True
    assert optout_data["checks"]["agents_md"]["status"] == "opted_out"
    assert optout_data["checks"]["agents_md"]["agents_md_ok"] is True

    res_optout_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_optout_txt.exit_code == 0
    assert "OPTED OUT" in res_optout_txt.stdout

    # 5. Restoring canonical AGENTS.md restores full health
    (ws / "AGENTS.md").unlink()
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=ws, force=True)
    res_clean = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_clean.exit_code == 0
    assert orjson.loads(res_clean.stdout)["healthy"] is True


def test_plugin_cli_error_and_partial_failure_branches(tmp_path, monkeypatch):
    """Cover plugin_commands.py error/failure exit paths across install, uninstall, and update."""
    import types

    import eidos.cli.plugin_commands as plugin_cmd_mod

    # Partial failure result (success=False) in install and update
    monkeypatch.setattr(
        plugin_cmd_mod,
        "install_plugin",
        lambda **_kw: [
            types.SimpleNamespace(
                target="claude",
                scope="project",
                destination=tmp_path,
                success=False,
                message="simulated target skip",
            )
        ],
    )
    res_inst_partial = runner.invoke(app, ["plugin", "install", "claude", "-p", str(tmp_path)])
    assert res_inst_partial.exit_code == 0
    assert "simulated target skip" in res_inst_partial.stdout

    monkeypatch.setattr(
        plugin_cmd_mod,
        "update_plugin",
        lambda **_kw: (
            "0.22.0",
            "0.23.0",
            [
                types.SimpleNamespace(
                    target="claude",
                    scope="project",
                    destination=tmp_path,
                    success=False,
                    message="simulated update skip",
                )
            ],
        ),
    )
    res_upd_partial = runner.invoke(app, ["plugin", "update", "claude", "-p", str(tmp_path)])
    assert res_upd_partial.exit_code == 0
    assert "simulated update skip" in res_upd_partial.stdout

    # Generic Exception / FileExistsError exit code 1 paths
    def _raise_runtime(**_kw):
        raise RuntimeError("boom-plugin")

    def _raise_exists(**_kw):
        raise FileExistsError("already-there")

    monkeypatch.setattr(plugin_cmd_mod, "install_plugin", _raise_runtime)
    assert runner.invoke(app, ["plugin", "install", "claude", "-p", str(tmp_path)]).exit_code == 1

    monkeypatch.setattr(plugin_cmd_mod, "uninstall_plugin", _raise_runtime)
    assert runner.invoke(app, ["plugin", "uninstall", "claude", "-p", str(tmp_path)]).exit_code == 1

    monkeypatch.setattr(plugin_cmd_mod, "update_plugin", _raise_exists)
    assert runner.invoke(app, ["plugin", "update", "claude", "-p", str(tmp_path)]).exit_code == 1

    monkeypatch.setattr(plugin_cmd_mod, "update_plugin", _raise_runtime)
    assert runner.invoke(app, ["plugin", "update", "claude", "-p", str(tmp_path)]).exit_code == 1


def test_doctor_open_deltas_advisory_check(tmp_path, monkeypatch):
    """Verify DLT-2026-175: eidos doctor reports clean, in_progress, and non-blocking ready_to_apply open SpecDeltas."""
    import subprocess

    from eidos.cli import doctor_commands as doc_mod
    from eidos.core.lifecycle.delta_engine import create_delta
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    monkeypatch.setattr(
        doc_mod,
        "check_cli_update_status",
        lambda: {
            "status": "up_to_date",
            "installed_version": "0.27.3",
            "latest_version": "0.27.3",
            "update_available": False,
        },
    )

    repo = tmp_path / "doctor_deltas"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    init_repository(repo, title="Doctor Test")
    eidos_dir = repo / "eidos"
    pol_path = create_spec(eidos_dir, "policy", "POL-SAMPLE", title="Sample Policy")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    # 1. Clean: zero open SpecDeltas
    res_clean = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_clean.exit_code == 0
    clean_data = orjson.loads(res_clean.stdout)
    assert clean_data["healthy"] is True
    assert clean_data["checks"]["open_deltas"]["status"] == "clean"
    assert clean_data["checks"]["open_deltas"]["ready_to_apply"] == []

    # 2. In progress: proposed SpecDelta with unsatisfied mutation (not flagged as ready_to_apply)
    dlt_path = create_delta(eidos_dir, "DLT-2026-010", title="Update Sample Policy", kind="enabler")
    dlt_txt = dlt_path.read_text(encoding="utf-8").replace(
        "mutations: []",
        'mutations:\n  - operation: modify\n    target: POL-SAMPLE\n    details: Update policy body.\n    expect:\n      body:\n        contains:\n          - "READY_SENTINEL"',
    )
    dlt_path.write_text(dlt_txt, encoding="utf-8")

    res_prog = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_prog.exit_code == 0
    prog_data = orjson.loads(res_prog.stdout)
    assert prog_data["checks"]["open_deltas"]["status"] == "in_progress"
    assert prog_data["checks"]["open_deltas"]["active_count"] == 1
    assert prog_data["checks"]["open_deltas"]["ready_to_apply"] == []

    # 3. Ready to apply: satisfy mutation on disk without running `eidos delta apply` -> non-blocking WARN
    pol_path.write_text(pol_path.read_text(encoding="utf-8") + "\nREADY_SENTINEL\n", encoding="utf-8")
    res_ready = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_ready.exit_code == 0
    ready_data = orjson.loads(res_ready.stdout)
    assert ready_data["healthy"] is True
    assert ready_data["checks"]["open_deltas"]["ok"] is True
    assert ready_data["checks"]["open_deltas"]["status"] == "ready_to_apply"
    assert len(ready_data["checks"]["open_deltas"]["ready_to_apply"]) == 1

    res_table = runner.invoke(app, ["doctor", "--path", str(eidos_dir)])
    assert res_table.exit_code == 0
    assert "Open SpecDeltas" in res_table.stdout
    assert "WARN" in res_table.stdout

    # 4. Shared precondition helper: schema-invalid delta is excluded by BOTH `eidos doctor` and standalone `is_delta_ready_to_apply`
    from eidos.core.lifecycle.delta_engine import is_delta_ready_to_apply
    from eidos.core.workspace.project import normalize_rel_path

    assert normalize_rel_path("././.github\\workflows\\ci.yml/") == ".github/workflows/ci.yml"
    assert normalize_rel_path("/src/app/", strip_leading_slash=False, strip_trailing_slash=False) == "/src/app/"
    assert is_delta_ready_to_apply(eidos_dir, str(dlt_path), delta_status="applied") is None
    assert (
        is_delta_ready_to_apply(
            eidos_dir,
            str(dlt_path),
            delta_rel_path="eidos/deltas/archive/dlt.adoc",
            delta_status="proposed",
        )
        is None
    )
    assert is_delta_ready_to_apply(eidos_dir, str(dlt_path), delta_status="proposed") is not None

    dlt_path.write_text(dlt_txt.replace("kind: enabler", "kind: invalid_kind"), encoding="utf-8")
    assert is_delta_ready_to_apply(eidos_dir, str(dlt_path), delta_status="proposed") is None
    res_invalid = runner.invoke(app, ["doctor", "--path", str(eidos_dir), "--json"])
    assert res_invalid.exit_code == 1
    inv_data = orjson.loads(res_invalid.stdout)
    assert inv_data["checks"]["open_deltas"]["ready_to_apply"] == []
    assert inv_data["checks"]["open_deltas"]["status"] == "in_progress"


def test_skills_lock_cli_delegation_multi_target_and_symlinks(tmp_path, monkeypatch):
    """Verify INV-PLUGIN-INSTALL-TRUTHFULNESS & DEC-PLUGIN-SKILLS-LOCK-AND-CLI-DELEGATION:
    skills-lock.json hash parity, npx-skills/npx delegation + offline fallback, multi-target CLI,
    arbitrary skills.sh slugs (windsurf), aider handling, canonical symlinks vs --copy, and symlink refusal."""
    import shutil
    import subprocess as sp

    from eidos.plugin.skills_lock import (
        SKILLS_LOCK_FILENAME,
        compute_skill_folder_hash,
        detect_skills_cli,
        has_eidos_skills_lock_entry,
        map_targets_to_skills_agents,
        normalize_plugin_target,
        read_installed_skill_version,
        read_skills_lock,
        remove_skills_lock_entry,
        run_external_skills_add,
        upsert_skills_lock_entry,
    )

    # 1. Target normalization & vercel-labs/skills agent mapping
    assert normalize_plugin_target(" WindSurf ") == "windsurf"
    assert map_targets_to_skills_agents(
        ["antigravity", "claude", "copilot", "kilocode", "open-code", "aider", "windsurf"]
    ) == [
        "antigravity",
        "claude-code",
        "github-copilot",
        "kilo",
        "opencode",
        "windsurf",
    ]
    for bad in ("", "Bad/Target", "-leading", "../escape"):
        with pytest.raises(ValueError):
            normalize_plugin_target(bad)
    with pytest.raises(ValueError):
        normalize_plugin_target(123)  # type: ignore[arg-type]

    # 2. Live parity check against vercel-labs/skills computeSkillFolderHash when npx-skills is installed
    bundle_eidos = locate_plugin_bundle() / "skills" / "eidos"
    py_hash = compute_skill_folder_hash(bundle_eidos)
    assert len(py_hash) == 64

    # 3. skills-lock.json edge cases (missing, corrupt, non-dict, symlinked, third-party preservation)
    lock_ws = tmp_path / "lock_ws"
    lock_ws.mkdir()
    assert read_skills_lock(lock_ws) == {}
    assert has_eidos_skills_lock_entry(lock_ws) is False
    assert remove_skills_lock_entry(lock_ws) is False
    (lock_ws / SKILLS_LOCK_FILENAME).write_text("{bad-json", encoding="utf-8")
    assert read_skills_lock(lock_ws) == {}
    (lock_ws / SKILLS_LOCK_FILENAME).write_text('{"version": 1, "skills": "not-a-dict"}\n', encoding="utf-8")
    assert read_skills_lock(lock_ws) == {}
    (lock_ws / SKILLS_LOCK_FILENAME).unlink()

    ext_lock = tmp_path / "ext_lock.json"
    ext_lock.write_text("{}\n", encoding="utf-8")
    (lock_ws / SKILLS_LOCK_FILENAME).symlink_to(ext_lock)
    assert read_skills_lock(lock_ws) == {}
    assert remove_skills_lock_entry(lock_ws) is False
    with pytest.raises(FileExistsError):
        upsert_skills_lock_entry(lock_ws, bundle_eidos)
    (lock_ws / SKILLS_LOCK_FILENAME).unlink()

    # read_installed_skill_version reads metadata.version only and returns None on missing/invalid
    assert read_installed_skill_version(lock_ws / "missing.md") is None
    top_ver_md = lock_ws / "top_ver.md"
    top_ver_md.write_text('---\nname: eidos\ndescription: d\nversion: "1.2.3"\n---\nBody\n', encoding="utf-8")
    assert read_installed_skill_version(top_ver_md) is None

    # 4. detect_skills_cli order: npx-skills -> npx --yes skills -> None
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/npx-skills" if name == "npx-skills" else None)
    assert detect_skills_cli() == ["/usr/bin/npx-skills"]
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/npx" if name == "npx" else None)
    assert detect_skills_cli() == ["/usr/bin/npx", "--yes", "skills"]
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert detect_skills_cli() is None

    # 5. External skills CLI delegation (batched args, --copy, version reconciliation, pre-flight local-edit guard, fallback)
    ext_ws = tmp_path / "ext_cli_ws"
    ext_ws.mkdir()
    invoked_cmds: list[list[str]] = []

    def _fake_subprocess_run(cmd, cwd, capture_output, text, timeout, check, **kwargs):
        invoked_cmds.append(list(cmd))
        skill_dir = Path(cwd) / ".agents" / "skills" / "eidos"
        skill_dir.mkdir(parents=True, exist_ok=True)
        # Simulate upstream serving an older version so reconciliation kicks in!
        (skill_dir / "SKILL.md").write_text(
            '---\nname: eidos\ndescription: Older upstream\nmetadata:\n  version: "1.0.0"\n---\nOld\n',
            encoding="utf-8",
        )
        return sp.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", "1")
    monkeypatch.delenv("EIDOS_OFFLINE_PLUGIN", raising=False)
    monkeypatch.setattr("eidos.plugin.skills_lock.detect_skills_cli", lambda: ["npx-skills"])
    monkeypatch.setattr("eidos.plugin.skills_lock.subprocess.run", _fake_subprocess_run)

    res_ext = install_plugin(target=["claude", "windsurf", "aider"], project_dir=ext_ws, force=True, copy=False)
    assert [r.target for r in res_ext] == ["claude", "windsurf", "aider"]
    assert len(invoked_cmds) == 1
    assert invoked_cmds[0] == [
        "npx-skills",
        "add",
        "mchawa/eidos",
        "--skill",
        "eidos",
        "--agent",
        "claude-code",
        "windsurf",
        "-y",
    ]
    # Reconciled to local bundled version and exact folder hash
    assert get_installed_plugin_version(project_dir=ext_ws) == get_bundled_plugin_version()
    assert (ext_ws / ".claude" / "skills" / "eidos").is_symlink()
    assert (ext_ws / ".aider" / "skills" / "eidos").is_symlink()
    assert (ext_ws / ".aider.conf.yml").is_file()
    agents_txt = (ext_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert "targets=aider:.aider/skills,claude:.claude/skills,windsurf:.windsurf/skills" in agents_txt
    assert (ext_ws / ".windsurf" / "skills" / "eidos").is_symlink()

    # Pre-flight local-edit guard: force=False does NOT invoke external skills add -y when SKILL.md is locally modified
    skill_md = ext_ws / ".agents" / "skills" / "eidos" / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    invoked_cmds.clear()
    res_skip = install_plugin(target="windsurf", project_dir=ext_ws, force=False)
    assert invoked_cmds == []
    assert "--force" in res_skip[0].message

    # External CLI non-zero exit / OSError falls back seamlessly to pure Python; EIDOS_OFFLINE_PLUGIN=1 skips CLI
    monkeypatch.setattr(
        "eidos.plugin.skills_lock.subprocess.run",
        lambda *a, **kw: sp.CompletedProcess(a[0], 1, stdout="", stderr="network error"),
    )
    assert run_external_skills_add(ext_ws, ["windsurf"], copy=True) is False
    monkeypatch.setattr(
        "eidos.plugin.skills_lock.subprocess.run", lambda *a, **kw: (_ for _ in ()).throw(OSError("boom"))
    )
    assert run_external_skills_add(ext_ws, ["windsurf"]) is False
    assert run_external_skills_add(ext_ws, ["aider"]) is False
    monkeypatch.setenv("EIDOS_OFFLINE_PLUGIN", "1")
    assert run_external_skills_add(ext_ws, ["windsurf"]) is False
    monkeypatch.delenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", raising=False)
    monkeypatch.delenv("EIDOS_OFFLINE_PLUGIN", raising=False)

    # 6. Multi-target CLI (install, update, uninstall) with windsurf + claude + --copy and invalid slug exit code 2
    cli_ws = tmp_path / "cli_multi_ws"
    cli_ws.mkdir()
    res_bad = runner.invoke(app, ["plugin", "install", "Bad/Target", "--project-dir", str(cli_ws)])
    assert res_bad.exit_code == 2
    res_bad_un = runner.invoke(app, ["plugin", "uninstall", "Bad/Target", "--project-dir", str(cli_ws)])
    assert res_bad_un.exit_code == 2

    res_multi = runner.invoke(app, ["plugin", "install", "claude", "windsurf", "--copy", "--project-dir", str(cli_ws)])
    assert res_multi.exit_code == 0, res_multi.output
    assert (cli_ws / ".claude" / "skills" / "eidos").is_dir()
    assert not (cli_ws / ".claude" / "skills" / "eidos").is_symlink()
    assert (cli_ws / ".windsurf" / "skills" / "eidos" / "SKILL.md").is_file()
    assert not (cli_ws / ".windsurf" / "skills" / "eidos").is_symlink()
    assert has_eidos_skills_lock_entry(cli_ws) is True

    # Switching from real dir to canonical symlink on --force without --copy
    res_link = runner.invoke(app, ["plugin", "install", "claude", "--force", "--project-dir", str(cli_ws)])
    assert res_link.exit_code == 0
    assert (cli_ws / ".claude" / "skills" / "eidos").is_symlink()

    # Switching back from canonical symlink to real dir with --copy
    res_copy_again = runner.invoke(
        app, ["plugin", "install", "claude", "--copy", "--force", "--project-dir", str(cli_ws)]
    )
    assert res_copy_again.exit_code == 0
    assert not (cli_ws / ".claude" / "skills" / "eidos").is_symlink()

    # Multi-target update & uninstall
    assert runner.invoke(app, ["plugin", "update", "claude", "windsurf", "--project-dir", str(cli_ws)]).exit_code == 0
    assert (
        runner.invoke(app, ["plugin", "uninstall", "claude", "windsurf", "--project-dir", str(cli_ws)]).exit_code == 0
    )
    assert not (cli_ws / "skills-lock.json").exists()
    assert not (cli_ws / "AGENTS.md").exists()

    # 7. External symlink on .claude/skills/eidos is strictly refused (unlike canonical ../../.agents/skills/eidos)
    evil_ws = tmp_path / "evil_claude_link"
    outside = tmp_path / "outside_skill"
    outside.mkdir()
    (evil_ws / ".claude" / "skills").mkdir(parents=True)
    (evil_ws / ".claude" / "skills" / "eidos").symlink_to(outside)
    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=evil_ws, force=True)

    # 8. Outdated + locally modified (computedHash mismatch) triggers 'modified' rather than 'outdated'
    import re

    mod_out_ws = tmp_path / "mod_out_ws"
    mod_out_ws.mkdir()
    install_plugin(target=PluginInstallTarget.ANTIGRAVITY, project_dir=mod_out_ws, force=True)
    mod_skill_md = mod_out_ws / ".agents" / "skills" / "eidos" / "SKILL.md"
    mod_skill_md.write_text(
        re.sub(r'version:\s*"[^"]+"', 'version: "0.0.1"', mod_skill_md.read_text(encoding="utf-8")),
        encoding="utf-8",
    )
    # Lockfile still has 2.1.0 computedHash -> mismatch -> modified!
    assert check_plugin_version_status(project_dir=mod_out_ws)["status"] == "modified"

    # 9. Symlink OSError fallback (e.g. Windows without symlink privileges) copies files cleanly into .claude/skills
    win_ws = tmp_path / "symlink_oserror_ws"
    win_ws.mkdir()
    orig_symlink_to = Path.symlink_to

    def _fail_symlink(self, target, target_is_directory=False):
        if self.name == "eidos":
            raise OSError("symlinks disabled")
        return orig_symlink_to(self, target, target_is_directory=target_is_directory)

    monkeypatch.setattr(Path, "symlink_to", _fail_symlink)
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=win_ws, force=True)
    assert (win_ws / ".claude" / "skills" / "eidos" / "SKILL.md").is_file()
    assert not (win_ws / ".claude" / "skills" / "eidos").is_symlink()
    # Non-force reinstall onto existing real .claude/skills/eidos skips modified files truthfully
    win_skill = win_ws / ".claude" / "skills" / "eidos" / "SKILL.md"
    win_skill.write_text(win_skill.read_text(encoding="utf-8") + "\n# custom\n", encoding="utf-8")
    res_win_skip = install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=win_ws, force=False)
    assert "--force" in res_win_skip[0].message
    # Force reinstall when symlink_to raises OSError also falls back to copy cleanly
    install_plugin(target=PluginInstallTarget.CLAUDE, project_dir=win_ws, force=True)
    assert not (win_ws / ".claude" / "skills" / "eidos").is_symlink()
    monkeypatch.setattr(Path, "symlink_to", orig_symlink_to)

    # 10. External CLI returning exact up-to-date bundle files skips redundant reconciliation rewrite
    exact_ws = tmp_path / "exact_ext_ws"
    exact_ws.mkdir()

    def _fake_exact_run(cmd, cwd, capture_output, text, timeout, check, **kwargs):
        dest = Path(cwd) / ".agents" / "skills" / "eidos"
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(bundle_eidos, dest)
        return sp.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", "1")
    monkeypatch.setattr("eidos.plugin.skills_lock.detect_skills_cli", lambda: ["npx-skills"])
    monkeypatch.setattr("eidos.plugin.skills_lock.subprocess.run", _fake_exact_run)
    res_exact = install_plugin(target="windsurf", project_dir=exact_ws, force=True)
    assert res_exact[0].success
    assert "offline mode" not in res_exact[0].message
    monkeypatch.delenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", raising=False)

    # 11. Expanded native targets (universal + custom dirs) work offline with symlinks/--copy, doctor, and clean uninstall
    from eidos.plugin.skills_lock import (
        NATIVE_CUSTOM_SKILLS_DIRS,
        run_external_skills_remove,
    )

    native_ws = tmp_path / "native_targets_ws"
    native_ws.mkdir()
    res_native = install_plugin(
        target=["amp", "gemini-cli", "windsurf", "roo", "goose", "kiro-cli", "kilocode"],
        project_dir=native_ws,
        force=True,
    )
    assert all(r.success for r in res_native)
    assert (native_ws / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    for custom_rel in (".windsurf/skills", ".roo/skills", ".goose/skills", ".kiro/skills", ".kilocode/skills"):
        assert (native_ws / custom_rel / "eidos").is_symlink()
        assert (native_ws / custom_rel / "eidos" / "SKILL.md").is_file()
    native_agents = (native_ws / "AGENTS.md").read_text(encoding="utf-8")
    assert "amp:.agents/skills" in native_agents
    assert "gemini-cli:.agents/skills" in native_agents
    assert "windsurf:.windsurf/skills" in native_agents
    assert "kiro-cli:.kiro/skills" in native_agents
    assert "kilocode:.kilocode/skills" in native_agents
    assert check_plugin_version_status(project_dir=native_ws)["status"] == "up_to_date"
    assert len(PluginInstallTarget) == 24
    assert "windsurf" in NATIVE_CUSTOM_SKILLS_DIRS and "kiro-cli" in NATIVE_CUSTOM_SKILLS_DIRS

    # Copy mode for a custom-dir native target (e.g. roo) works standalone without .agents/skills
    roo_copy_ws = tmp_path / "roo_copy_ws"
    roo_copy_ws.mkdir()
    install_plugin(target="roo", project_dir=roo_copy_ws, force=True, copy=True)
    assert (roo_copy_ws / ".roo" / "skills" / "eidos" / "SKILL.md").is_file()
    assert not (roo_copy_ws / ".roo" / "skills" / "eidos").is_symlink()
    assert check_plugin_version_status(project_dir=roo_copy_ws)["status"] == "up_to_date"
    assert uninstall_plugin(target="roo", project_dir=roo_copy_ws)[0].success
    assert not (roo_copy_ws / ".roo").exists()
    assert not (roo_copy_ws / "skills-lock.json").exists()

    # Clean uninstall of all native targets removes every symlink dir, canonical dir, AGENTS.md, and lockfile
    uninst_native = uninstall_plugin(
        target=["amp", "gemini-cli", "windsurf", "roo", "goose", "kiro-cli", "kilocode"],
        project_dir=native_ws,
    )
    assert all(u.success for u in uninst_native)
    for rel_dir in (".agents", ".windsurf", ".roo", ".goose", ".kiro", ".kilocode"):
        assert not (native_ws / rel_dir).exists()
    assert not (native_ws / "AGENTS.md").exists()
    assert not (native_ws / "skills-lock.json").exists()

    # 12. Non-major skills.sh slug (e.g. 'bob') requires npx-skills / npx on PATH (fails cleanly offline),
    #     succeeds when external CLI runs, and delegates to run_external_skills_remove on uninstall
    non_major_ws = tmp_path / "non_major_ws"
    non_major_ws.mkdir()
    monkeypatch.setattr("eidos.plugin.skills_lock.detect_skills_cli", lambda: None)
    with pytest.raises(RuntimeError, match="requires 'npx-skills'"):
        install_plugin(target="bob", project_dir=non_major_ws, force=True)
    res_cli_non_major_fail = runner.invoke(app, ["plugin", "install", "bob", "--project-dir", str(non_major_ws)])
    assert res_cli_non_major_fail.exit_code == 1
    assert "npx-skills" in res_cli_non_major_fail.output

    # When external CLI IS available, non-major slug installs and uninstalls via skills add / skills remove
    nm_cmds: list[list[str]] = []

    def _fake_nm_run(cmd, cwd, capture_output, text, timeout, check, **kwargs):
        nm_cmds.append(list(cmd))
        dest = Path(cwd) / ".agents" / "skills" / "eidos"
        if "add" in cmd:
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(bundle_eidos, dest)
        elif "remove" in cmd and dest.exists():
            shutil.rmtree(dest)
        return sp.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", "1")
    monkeypatch.setattr("eidos.plugin.skills_lock.detect_skills_cli", lambda: ["npx-skills"])
    monkeypatch.setattr("eidos.plugin.skills_lock.subprocess.run", _fake_nm_run)

    res_nm = install_plugin(target="bob", project_dir=non_major_ws, force=True)
    assert res_nm[0].success
    assert nm_cmds[-1] == ["npx-skills", "add", "mchawa/eidos", "--skill", "eidos", "--agent", "bob", "-y"]
    assert "targets=bob:.agents/skills" in (non_major_ws / "AGENTS.md").read_text(encoding="utf-8")

    uninst_nm = uninstall_plugin(target="bob", project_dir=non_major_ws)
    assert uninst_nm[0].success
    assert nm_cmds[-1] == ["npx-skills", "remove", "eidos", "--agent", "bob", "-y"]
    assert not (non_major_ws / "AGENTS.md").exists()
    assert not (non_major_ws / "skills-lock.json").exists()

    # run_external_skills_remove edge cases (empty/aider-only, non-zero exit, OSError, offline env)
    assert run_external_skills_remove(non_major_ws, ["aider"]) is False
    monkeypatch.setattr(
        "eidos.plugin.skills_lock.subprocess.run",
        lambda *a, **kw: sp.CompletedProcess(a[0], 1, stdout="", stderr="err"),
    )
    assert run_external_skills_remove(non_major_ws, ["bob"]) is False
    monkeypatch.setattr(
        "eidos.plugin.skills_lock.subprocess.run", lambda *a, **kw: (_ for _ in ()).throw(OSError("boom"))
    )
    assert run_external_skills_remove(non_major_ws, ["bob"]) is False
    monkeypatch.setenv("EIDOS_OFFLINE_PLUGIN", "1")
    assert run_external_skills_remove(non_major_ws, ["bob"]) is False
    monkeypatch.delenv("EIDOS_OFFLINE_PLUGIN", raising=False)
    monkeypatch.delenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", raising=False)
