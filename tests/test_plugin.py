"""Tests verifying Agent Skills conformance to agentskills.io, CMP-AGENT-ONBOARDING, and bidirectional skew diagnostics."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.spec.parser import extract_frontmatter
from eidos.plugin.agents_md import (
    discover_monorepo_subproject_eidos_paths,
    locate_plugin_assets,
    project_agents_md_block,
    project_claude_import_block,
    refresh_agents_md_subprojects,
    render_agents_md_block,
    should_project_claude_import,
)
from eidos.plugin.managed_block import (
    BlockStatus,
    content_hash,
    read_managed_block,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.version import (
    EIDOS_SKILL_NAMES,
    SKILLS_LOCK_FILENAME,
    check_plugin_version_status,
    compare_semver,
    find_installed_eidos_skill,
    get_bundled_plugin_version,
    get_installed_plugin_version,
    has_eidos_skills_lock_entry,
    has_installed_eidos_skill,
    is_valid_semver,
    parse_semver,
    read_skill_version_metadata,
)

_SKILL_NAME_PATTERN = re.compile(r"^(?!.*(?:--|\.\.))[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_SKILL_REFERENCE_LINK_RE = re.compile(r"(?<![A-Za-z0-9_./-])references/([A-Za-z0-9_./-]+)")

runner = CliRunner()


def _write_eidos_skill(
    root: Path,
    *,
    rel_dir: str = ".agents/skills/eidos",
    version: str | None = None,
    min_cli_version: str | None = None,
    raw_frontmatter: str | None = None,
) -> Path:
    """Create an installed ``eidos/SKILL.md`` fixture under ``root / rel_dir``."""
    skill_dir = root / rel_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_md = skill_dir / "SKILL.md"
    if raw_frontmatter is not None:
        skill_md.write_text(raw_frontmatter, encoding="utf-8")
        return skill_md

    meta_lines: list[str] = []
    if version is not None:
        meta_lines.append(f'  version: "{version}"')
    if min_cli_version is not None:
        meta_lines.append(f'  min_cli_version: "{min_cli_version}"')
    meta_block = ("metadata:\n" + "\n".join(meta_lines) + "\n") if meta_lines else ""
    skill_md.write_text(
        f"---\nname: eidos\ndescription: Eidos living architecture skill.\n{meta_block}---\n# Eidos Skill\n",
        encoding="utf-8",
    )
    return skill_md


def _validate_skills_tree_conformance(skills_root: Path, *, expected_version: str | None = None) -> list[str]:
    """Validate canonical ``skills/`` against agentskills.io frontmatter, naming, SemVer, and 1-level ``references/`` rules."""
    errors: list[str] = []
    if skills_root.is_symlink() or not skills_root.is_dir():
        return [f"Skills directory '{skills_root}' is missing or a symlink."]
    root_res = skills_root.resolve()
    found_skills: list[str] = []
    for item in sorted(skills_root.iterdir()):
        if item.name.startswith("."):
            continue
        if item.is_symlink():
            errors.append(f"Skill entry '{item.name}' is a symlink.")
            continue
        if not item.is_dir():
            continue
        skill_md = item / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            errors.append(f"Skill '{item.name}' missing non-symlink SKILL.md.")
            continue
        if not skill_md.resolve().is_relative_to(root_res):
            errors.append(f"Skill '{item.name}' escapes skills root.")
            continue
        content = skill_md.read_text(encoding="utf-8")
        fm, body_text, fm_err = extract_frontmatter(content)
        if fm_err is not None or not isinstance(fm, dict):
            errors.append(f"Skill '{item.name}' frontmatter invalid: {fm_err}")
            continue
        s_name = fm.get("name")
        if not isinstance(s_name, str) or not _SKILL_NAME_PATTERN.match(s_name) or len(s_name) > 64:
            errors.append(f"Skill '{item.name}' has invalid frontmatter name: {s_name!r}")
        elif s_name != item.name:
            errors.append(f"Skill '{item.name}' frontmatter name '{s_name}' does not match directory name.")
        if not isinstance(fm.get("description"), str) or not fm["description"].strip():
            errors.append(f"Skill '{item.name}' missing description in frontmatter.")
        installed_ver, _min_cli, ver_err = read_skill_version_metadata(skill_md)
        if ver_err is not None:
            errors.append(f"Skill '{item.name}' metadata invalid: {ver_err}")
        elif expected_version is not None and installed_ver != expected_version:
            errors.append(
                f"Skill '{item.name}' metadata.version ({installed_ver!r}) != expected VERSION ({expected_version!r})."
            )
        refs_dir = item / "references"
        if refs_dir.is_symlink():
            errors.append(f"Skill '{item.name}' has symlinked references/ directory.")
        elif refs_dir.is_dir():
            for ref in sorted(refs_dir.iterdir()):
                if ref.name.startswith("."):
                    continue
                if ref.is_symlink() or ref.is_dir():
                    errors.append(f"Skill '{item.name}' has symlink or nested directory in references/{ref.name}.")
                elif not ref.read_text(encoding="utf-8").strip():
                    errors.append(f"Skill '{item.name}' reference references/{ref.name} is empty.")
        seen: set[str] = set()
        for match in _SKILL_REFERENCE_LINK_RE.finditer(body_text):
            raw_ref = match.group(1).rstrip(",;:")
            # Sentence-ending prose like "See all guides in references/." is punctuation, not a dot segment.
            if raw_ref == "." and (match.end() >= len(body_text) or body_text[match.end()].isspace()):
                continue
            if re.search(r"[^/.]\.{3,}$", raw_ref):
                raw_ref = raw_ref.rstrip(".")
            while (
                raw_ref.endswith(".") and not raw_ref.endswith("..") and not raw_ref.endswith("/.") and raw_ref != "."
            ):
                raw_ref = raw_ref[:-1]
            if not raw_ref or raw_ref in seen:
                continue
            seen.add(raw_ref)
            raw_segs = [seg for seg in raw_ref.replace("\\", "/").split("/") if seg != ""]
            parts = Path(f"references/{raw_ref}").parts
            if any(seg in (".", "..") for seg in raw_segs) or ".." in parts or len(parts) != 2:
                errors.append(f"Skill '{item.name}' reference 'references/{raw_ref}' must be 1 level deep.")
                continue
            target = item / "references" / raw_ref
            if target.is_symlink() or not target.is_file() or not target.resolve().is_relative_to(item.resolve()):
                errors.append(f"Skill '{item.name}' missing or escaping reference 'references/{raw_ref}'.")
        found_skills.append(item.name)
    if not found_skills:
        errors.append("No valid skills found.")
    return errors


def test_plugin_naming_regex():
    """Verify agentskills.io skill naming constraints."""
    valid_names = ["eidos", "my-plugin", "acme.tools", "lint3r", "a", "eidos-cli"]
    invalid_names = ["My-Plugin", "-start", "has--double", "too..dots", "end-", ""]

    for name in valid_names:
        assert _SKILL_NAME_PATTERN.match(name), f"Expected valid name: {name}"

    for name in invalid_names:
        assert not _SKILL_NAME_PATTERN.match(name), f"Expected invalid name: {name}"


def test_bundled_plugin_package_is_valid():
    """Verify canonical top-level skills/ passes agentskills.io conformance, VERSION parity, AGENTS.md cleanliness, and removal of the plugin CLI group."""
    skills_dir = Path("skills")
    assert skills_dir.exists(), "canonical skills/ directory missing"
    expected_ver = get_bundled_plugin_version()
    errors = _validate_skills_tree_conformance(skills_dir, expected_version=expected_ver)
    assert errors == [], f"Canonical skills/ conformance errors: {errors}"
    assert sorted(d.name for d in skills_dir.iterdir() if d.is_dir()) == sorted(EIDOS_SKILL_NAMES)

    # Root AGENTS.md and block template contain NO skill install command
    block_text = _AGENTS_MD_TEMPLATE.read_text(encoding="utf-8")
    assert "npx skills" not in block_text
    assert "npx-skills" not in block_text
    assert "install via" not in block_text
    root_agents_text = Path("AGENTS.md").read_text(encoding="utf-8")
    assert "npx skills" not in root_agents_text
    assert "install via" not in root_agents_text

    # Zero backward compatibility: entire retired plugin CLI group is removed
    for sub in ("", "validate", "version", "install", "uninstall", "update", "info"):
        args = ["plugin"] if not sub else ["plugin", sub]
        assert runner.invoke(app, args).exit_code != 0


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
        assert parse_semver(v) is not None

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


def test_skill_conformance_helper_rejects_malformed_metadata_and_references(tmp_path):
    """Verify test-suite skills conformance helper rejects floats/nulls, VERSION drift, broken references/, and symlinks."""
    bad_root = tmp_path / "bad_skills"
    (bad_root / "float-ver").mkdir(parents=True)
    (bad_root / "float-ver" / "SKILL.md").write_text(
        "---\nname: float-ver\ndescription: Float ver.\nmetadata:\n  version: 4.0\n  min_cli_version: 0.41\n---\n# Body\n",
        encoding="utf-8",
    )
    (bad_root / "null-min").mkdir(parents=True)
    (bad_root / "null-min" / "SKILL.md").write_text(
        '---\nname: null-min\ndescription: Null min.\nmetadata:\n  version: "4.0.0"\n  min_cli_version: null\n---\n# Body\n',
        encoding="utf-8",
    )
    (bad_root / "bad-ref" / "references").mkdir(parents=True)
    (bad_root / "bad-ref" / "references" / "setup.md").write_text("# Setup\n", encoding="utf-8")
    (bad_root / "bad-ref" / "SKILL.md").write_text(
        '---\nname: bad-ref\ndescription: Bad ref.\nmetadata:\n  version: "4.0.0"\n---\n'
        "See references/missing.md and references/.. and references/./setup.md and references/.\n",
        encoding="utf-8",
    )
    errs = _validate_skills_tree_conformance(bad_root, expected_version="4.0.0")
    assert any("float-ver" in e and "metadata.version" in e for e in errs)
    assert any("null-min" in e and "metadata.min_cli_version" in e for e in errs)
    assert any("bad-ref" in e and "references/missing.md" in e for e in errs)
    assert any("bad-ref" in e and "references/.." in e for e in errs)
    assert any("bad-ref" in e and "references/./setup.md" in e for e in errs)

    # Prose sentence-ending references/. and ellipsis references/setup.md... pass cleanly
    good_prose_root = tmp_path / "good_prose_skills"
    (good_prose_root / "demo" / "references").mkdir(parents=True)
    (good_prose_root / "demo" / "references" / "setup.md").write_text("# Setup\n", encoding="utf-8")
    (good_prose_root / "demo" / "SKILL.md").write_text(
        '---\nname: demo\ndescription: Demo prose.\nmetadata:\n  version: "4.0.0"\n---\n'
        "See guides in references/. Also read references/setup.md...\n",
        encoding="utf-8",
    )
    assert _validate_skills_tree_conformance(good_prose_root, expected_version="4.0.0") == []

    mismatch_root = tmp_path / "mismatch_skills"
    _write_eidos_skill(mismatch_root, rel_dir="eidos", version="3.9.0")
    assert any(
        "3.9.0" in e and "4.0.0" in e
        for e in _validate_skills_tree_conformance(mismatch_root, expected_version="4.0.0")
    )


def test_doctor_and_plugin_version_detect_bidirectional_skill_skew(tmp_path, monkeypatch):
    """Verify INV-DOCTOR-SKILL-SKEW-DETECTION: generic contained discovery, deterministic precedence
    (not_installed -> invalid -> cli_too_old -> outdated -> newer -> up_to_date), exact doctor/version
    exit codes, and clean JSON schemas free of legacy keys."""
    from eidos.core.lifecycle.initializer import init_repository

    monkeypatch.setattr(
        "eidos.cli.doctor_commands.check_cli_update_status",
        lambda **_kw: {"status": "up_to_date", "update_available": False, "status_text": "Up to date"},
    )
    expected_ver = get_bundled_plugin_version()
    legacy_keys = {
        "bundled_version",
        "skipped_files",
        "installed_targets",
        "configured_targets",
        "missing_configured_targets",
    }

    # 1. Generic contained discovery: .agents/skills/eidos prioritized ahead of alphabetically earlier .agent/
    disc_ws = tmp_path / "discover_ws"
    disc_ws.mkdir()
    _write_eidos_skill(disc_ws, rel_dir=".agent/skills/eidos", version="1.0.0")
    _write_eidos_skill(disc_ws, rel_dir=".agents/skills/eidos", version=expected_ver)
    discovered = find_installed_eidos_skill(disc_ws)
    assert discovered == (disc_ws / ".agents" / "skills" / "eidos" / "SKILL.md").resolve()

    # Fallback to sorted top-level .<client>/skills/eidos/SKILL.md excluding .git/.venv/.cache
    client_ws = tmp_path / "client_only_ws"
    client_ws.mkdir()
    _write_eidos_skill(client_ws, rel_dir=".git/skills/eidos", version="1.0.0")
    _write_eidos_skill(client_ws, rel_dir=".venv/skills/eidos", version="1.0.0")
    _write_eidos_skill(client_ws, rel_dir=".cache/skills/eidos", version="1.0.0")
    assert find_installed_eidos_skill(client_ws) is None
    assert has_installed_eidos_skill(client_ws) is False

    _write_eidos_skill(client_ws, rel_dir=".zcustom/skills/eidos", version="2.0.0")
    _write_eidos_skill(client_ws, rel_dir=".claude/skills/eidos", version="3.0.0")
    assert find_installed_eidos_skill(client_ws) == (client_ws / ".claude" / "skills" / "eidos" / "SKILL.md").resolve()
    assert has_installed_eidos_skill(client_ws) is True

    # Symlink rules (POSIX): internal relative symlink to .agents/skills/eidos allowed; escapes/leaves/parents rejected
    if os.name != "nt":
        sym_ok_ws = tmp_path / "sym_ok_ws"
        _write_eidos_skill(sym_ok_ws, rel_dir=".agents/skills/eidos", version=expected_ver)
        (sym_ok_ws / ".claude" / "skills").mkdir(parents=True)
        (sym_ok_ws / ".claude" / "skills" / "eidos").symlink_to("../../.agents/skills/eidos")
        assert (
            find_installed_eidos_skill(sym_ok_ws) == (sym_ok_ws / ".agents" / "skills" / "eidos" / "SKILL.md").resolve()
        )

        # Symlinked leaf SKILL.md rejected
        sym_leaf_ws = tmp_path / "sym_leaf_ws"
        outside_md = tmp_path / "outside_skill.md"
        outside_md.write_text('---\nname: eidos\nmetadata:\n  version: "4.0.0"\n---\n', encoding="utf-8")
        (sym_leaf_ws / ".agents" / "skills" / "eidos").mkdir(parents=True)
        (sym_leaf_ws / ".agents" / "skills" / "eidos" / "SKILL.md").symlink_to(outside_md)
        assert find_installed_eidos_skill(sym_leaf_ws) is None

        # Escaping skill dir symlink rejected
        sym_escape_ws = tmp_path / "sym_escape_ws"
        outside_dir = tmp_path / "outside_skill_dir"
        _write_eidos_skill(outside_dir, rel_dir="eidos", version=expected_ver)
        (sym_escape_ws / ".claude" / "skills").mkdir(parents=True)
        (sym_escape_ws / ".claude" / "skills" / "eidos").symlink_to(outside_dir / "eidos")
        assert find_installed_eidos_skill(sym_escape_ws) is None

        # Symlink loop rejected without crashing
        sym_loop_ws = tmp_path / "sym_loop_ws"
        (sym_loop_ws / ".claude" / "skills").mkdir(parents=True)
        (sym_loop_ws / ".claude" / "skills" / "eidos").symlink_to("eidos")
        assert find_installed_eidos_skill(sym_loop_ws) is None

        # Symlinked parent directories (.agents, .claude, .claude/skills) rejected
        for rel_parent in (".agents", ".claude", ".claude/skills"):
            sym_parent_ws = tmp_path / f"sym_parent_{rel_parent.replace('/', '_').lstrip('.')}"
            sym_parent_ws.mkdir()
            target_dir = tmp_path / f"target_{rel_parent.replace('/', '_').lstrip('.')}"
            if rel_parent == ".claude/skills":
                _write_eidos_skill(target_dir, rel_dir="eidos", version=expected_ver)
                (sym_parent_ws / ".claude").mkdir()
                (sym_parent_ws / ".claude" / "skills").symlink_to(target_dir)
            else:
                _write_eidos_skill(target_dir, rel_dir="skills/eidos", version=expected_ver)
                (sym_parent_ws / rel_parent).symlink_to(target_dir)
            assert find_installed_eidos_skill(sym_parent_ws) is None

        # Symlinked workspace root rejected before resolution
        sym_root_link = tmp_path / "sym_root_link"
        sym_root_link.symlink_to(disc_ws)
        assert find_installed_eidos_skill(sym_root_link) is None
        assert has_installed_eidos_skill(sym_root_link) is False
        assert check_plugin_version_status(sym_root_link)["status"] == "not_installed"

    # 2. Full doctor + check_plugin_version_status skew matrix across all 6 statuses
    ws = tmp_path / "skew_ws"
    ws.mkdir()
    init_repository(ws, title="Skew Workspace")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ws, check=True)
    project_agents_md_block(ws, force=True)

    # (a) not_installed: non-blocking exit 0 showing BOTH Node and Python install options
    st_none = check_plugin_version_status(project_dir=ws)
    assert st_none["status"] == "not_installed"
    assert st_none["expected_version"] == expected_ver
    assert st_none["installed_version"] is None
    assert st_none["skill_path"] is None
    assert "npx skills add mchawa/eidos" in st_none["status_text"]
    assert "uvx npx-skills add mchawa/eidos" in st_none["status_text"]
    assert legacy_keys.isdisjoint(st_none)

    res_doc_none = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc_none.exit_code == 0
    doc_none = orjson.loads(res_doc_none.stdout)
    assert doc_none["healthy"] is True
    assert doc_none["checks"]["agent_plugin"]["ok"] is True
    assert doc_none["checks"]["agent_plugin"]["status"] == "not_installed"
    assert legacy_keys.isdisjoint(doc_none["checks"]["agent_plugin"])

    # (b) up_to_date: non-blocking exit 0
    _write_eidos_skill(ws, version=expected_ver, min_cli_version="0.41.0")
    st_ok = check_plugin_version_status(project_dir=ws)
    assert st_ok["status"] == "up_to_date"
    assert st_ok["installed_version"] == expected_ver
    assert st_ok["min_cli_version"] == "0.41.0"
    assert st_ok["skill_path"] == ".agents/skills/eidos/SKILL.md"

    res_doc_ok = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc_ok.exit_code == 0
    doc_ok = orjson.loads(res_doc_ok.stdout)
    assert doc_ok["healthy"] is True
    assert doc_ok["checks"]["agent_plugin"]["ok"] is True
    assert doc_ok["checks"]["agent_plugin"]["status"] == "up_to_date"

    # (c) outdated: blocking exit 1 in doctor, advising BOTH Node and Python update commands
    _write_eidos_skill(ws, version="0.0.9", min_cli_version="0.41.0")
    st_out = check_plugin_version_status(project_dir=ws)
    assert st_out["status"] == "outdated"
    assert "npx skills update" in st_out["status_text"]
    assert "uvx npx-skills update" in st_out["status_text"]

    res_doc_out = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc_out.exit_code == 1
    doc_out = orjson.loads(res_doc_out.stdout)
    assert doc_out["healthy"] is False
    assert doc_out["checks"]["agent_plugin"]["ok"] is False
    assert doc_out["checks"]["agent_plugin"]["status"] == "outdated"

    res_doc_out_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_doc_out_txt.exit_code == 1
    assert "OUTDATED" in res_doc_out_txt.stdout

    # (d) cli_too_old takes precedence OVER outdated AND OVER newer!
    _write_eidos_skill(ws, version="0.0.9", min_cli_version="99.0.0")
    st_cli_over_outdated = check_plugin_version_status(project_dir=ws)
    assert st_cli_over_outdated["status"] == "cli_too_old"
    assert "uv tool upgrade eidos-ai" in st_cli_over_outdated["status_text"]

    _write_eidos_skill(ws, version="99.0.0", min_cli_version="99.0.0")
    assert check_plugin_version_status(project_dir=ws)["status"] == "cli_too_old"

    res_doc_old = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc_old.exit_code == 1
    doc_old = orjson.loads(res_doc_old.stdout)
    assert doc_old["healthy"] is False
    assert doc_old["checks"]["agent_plugin"]["ok"] is False
    assert doc_old["checks"]["agent_plugin"]["status"] == "cli_too_old"

    res_doc_old_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_doc_old_txt.exit_code == 1
    assert "CLI_TOO_OLD" in res_doc_old_txt.stdout

    # (e) newer (without violating min_cli_version): non-blocking WARN (exit 0, healthy=True)
    _write_eidos_skill(ws, version="99.0.0", min_cli_version="0.41.0")
    st_new = check_plugin_version_status(project_dir=ws)
    assert st_new["status"] == "newer"
    assert "uv tool upgrade eidos-ai" in st_new["status_text"]

    res_doc_new = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc_new.exit_code == 0
    doc_new = orjson.loads(res_doc_new.stdout)
    assert doc_new["healthy"] is True
    assert doc_new["checks"]["agent_plugin"]["ok"] is True
    assert doc_new["checks"]["agent_plugin"]["status"] == "newer"

    res_doc_new_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_doc_new_txt.exit_code == 0
    assert "NEWER" in res_doc_new_txt.stdout

    # (f) invalid: missing/malformed metadata.version OR malformed/null metadata.min_cli_version -> exit 1 in doctor
    for raw in (
        "---\nname: eidos\ndescription: Missing version\n---\nBody\n",
        '---\nname: eidos\ndescription: Bad ver\nmetadata:\n  version: "not-semver"\n---\nBody\n',
        "---\nname: eidos\ndescription: Float ver\nmetadata:\n  version: 4.0\n---\nBody\n",
        f'---\nname: eidos\ndescription: Bad min cli\nmetadata:\n  version: "{expected_ver}"\n  min_cli_version: "bad"\n---\nBody\n',
        f'---\nname: eidos\ndescription: Float min cli\nmetadata:\n  version: "{expected_ver}"\n  min_cli_version: 0.41\n---\nBody\n',
        f'---\nname: eidos\ndescription: Null min cli\nmetadata:\n  version: "{expected_ver}"\n  min_cli_version: null\n---\nBody\n',
        f'---\nname: eidos\ndescription: Bare min cli\nmetadata:\n  version: "{expected_ver}"\n  min_cli_version:\n---\nBody\n',
    ):
        _write_eidos_skill(ws, raw_frontmatter=raw)
        assert check_plugin_version_status(project_dir=ws)["status"] == "invalid"
        res_doc_inv = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
        assert res_doc_inv.exit_code == 1
        doc_inv = orjson.loads(res_doc_inv.stdout)
        assert doc_inv["healthy"] is False
        assert doc_inv["checks"]["agent_plugin"]["ok"] is False
        assert doc_inv["checks"]["agent_plugin"]["status"] == "invalid"
        res_doc_inv_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
        assert res_doc_inv_txt.exit_code == 1
        assert "INVALID" in res_doc_inv_txt.stdout

    # (f2) PEP 440 pre-release & .devN ordering against metadata.min_cli_version (no lexicographic inversion)
    import eidos as eidos_pkg

    _write_eidos_skill(ws, version=expected_ver, min_cli_version="0.41.0-alpha.1")
    with monkeypatch.context() as mp:
        mp.setattr(eidos_pkg, "__version__", "0.41.0a2")
        assert check_plugin_version_status(ws)["status"] == "up_to_date"
        mp.setattr(eidos_pkg, "__version__", "0.41.0.dev1")
        assert check_plugin_version_status(ws)["status"] == "cli_too_old"

    # (f3) Multi-skill companion skew: eidos up_to_date + skewed sibling companion skill escalates deterministically
    _write_eidos_skill(ws, version=expected_ver, min_cli_version="0.41.0")
    for companion in EIDOS_SKILL_NAMES[1:]:
        _write_eidos_skill(ws, rel_dir=f".agents/skills/{companion}", version=expected_ver, min_cli_version="0.41.0")
    st_all_ok = check_plugin_version_status(project_dir=ws)
    assert st_all_ok["status"] == "up_to_date"
    assert st_all_ok["skill_path"] == ".agents/skills/eidos/SKILL.md"

    # Companion outdated -> escalates to outdated pointing at the skewed companion skill
    _write_eidos_skill(ws, rel_dir=".agents/skills/eidos-plan", version="0.0.9", min_cli_version="0.41.0")
    st_comp_out = check_plugin_version_status(project_dir=ws)
    assert st_comp_out["status"] == "outdated"
    assert st_comp_out["skill_path"] == ".agents/skills/eidos-plan/SKILL.md"
    assert st_comp_out["installed_version"] == "0.0.9"
    assert runner.invoke(app, ["doctor", "--path", str(ws), "--json"]).exit_code == 1

    # Companion cli_too_old takes precedence over outdated companion
    _write_eidos_skill(ws, rel_dir=".agents/skills/eidos-ops", version=expected_ver, min_cli_version="99.0.0")
    st_comp_cli = check_plugin_version_status(project_dir=ws)
    assert st_comp_cli["status"] == "cli_too_old"
    assert st_comp_cli["skill_path"] == ".agents/skills/eidos-ops/SKILL.md"

    # Companion invalid takes highest precedence
    _write_eidos_skill(
        ws,
        rel_dir=".agents/skills/eidos-spec",
        raw_frontmatter="---\nname: eidos-spec\ndescription: Missing ver\n---\nBody\n",
    )
    st_comp_inv = check_plugin_version_status(project_dir=ws)
    assert st_comp_inv["status"] == "invalid"
    assert st_comp_inv["skill_path"] == ".agents/skills/eidos-spec/SKILL.md"

    # Restore companions cleanly, then verify missing/symlinked companion SKILL.md is safely skipped
    for companion in EIDOS_SKILL_NAMES[1:]:
        _write_eidos_skill(ws, rel_dir=f".agents/skills/{companion}", version=expected_ver, min_cli_version="0.41.0")
    assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"

    (ws / ".agents" / "skills" / "eidos-plan" / "SKILL.md").unlink()
    assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"
    if os.name != "nt":
        outside_comp = tmp_path / "outside_comp.md"
        outside_comp.write_text(
            "---\nname: eidos-plan\ndescription: Outside.\nmetadata:\n  version: 5.0.0\n---\n", encoding="utf-8"
        )
        (ws / ".agents" / "skills" / "eidos-plan" / "SKILL.md").symlink_to(outside_comp)
        assert check_plugin_version_status(project_dir=ws)["status"] == "up_to_date"
        (ws / ".agents" / "skills" / "eidos-plan" / "SKILL.md").unlink()
    _write_eidos_skill(ws, rel_dir=".agents/skills/eidos-plan", version=expected_ver, min_cli_version="0.41.0")

    # Non-relative skill_md path falls back cleanly to POSIX path in _evaluate_installed_skill
    from eidos.plugin.version import _evaluate_installed_skill

    ext_md = tmp_path / "external_skill" / "SKILL.md"
    _write_eidos_skill(tmp_path, rel_dir="external_skill", version=expected_ver)
    ext_eval = _evaluate_installed_skill(ext_md, ws, expected_ver, "0.42.0")
    assert ext_eval[0] == "up_to_date" and ext_eval[3] == ext_md.as_posix()

    # (g) Read-only skills-lock.json presence detection (valid, missing skills dict, companion-only, non-eidos, invalid JSON, symlinked)
    assert has_eidos_skills_lock_entry(ws) is False
    lock_file = ws / SKILLS_LOCK_FILENAME
    lock_file.write_text('{"version": 1}\n', encoding="utf-8")
    assert has_eidos_skills_lock_entry(ws) is False
    lock_file.write_text('{"version": 1, "skills": {"other": {}}}\n', encoding="utf-8")
    assert has_eidos_skills_lock_entry(ws) is False
    lock_file.write_text('{"version": 1, "skills": {"eidos-plan": {"source": "mchawa/eidos"}}}\n', encoding="utf-8")
    assert has_eidos_skills_lock_entry(ws) is True
    assert has_eidos_skills_lock_entry(ws, skill_name="eidos-plan") is True
    assert has_eidos_skills_lock_entry(ws, skill_name="eidos") is False
    lock_file.write_text("{corrupt json", encoding="utf-8")
    assert has_eidos_skills_lock_entry(ws) is False
    if os.name != "nt":
        outside_lock = tmp_path / "outside_skills_lock.json"
        outside_lock.write_text('{"version": 1, "skills": {"eidos": {}}}\n', encoding="utf-8")
        lock_file.unlink()
        lock_file.symlink_to(outside_lock)
        assert has_eidos_skills_lock_entry(ws) is False
        lock_file.unlink()
    lock_file.write_text('{"version": 1, "skills": {"eidos": {"source": "mchawa/eidos"}}}\n', encoding="utf-8")
    assert has_eidos_skills_lock_entry(ws) is True

    # (h) Monorepo sub-project uncommitted drift must NOT false-positive on sub-project AGENTS.md via Git-root skill ascent
    mono = tmp_path / "mono_sub_agents_drift"
    mono.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=mono, check=True)
    subprocess.run(["git", "config", "user.email", "test@eidos.dev"], cwd=mono, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=mono, check=True)
    _write_eidos_skill(mono, rel_dir=".agents/skills/eidos", version=expected_ver)
    project_agents_md_block(mono, force=True)
    sub_dir = mono / "services" / "billing"
    init_repository(sub_dir, title="Billing Service")
    (sub_dir / "AGENTS.md").write_text("# Billing local notes\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=mono, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init mono"], cwd=mono, check=True)
    (sub_dir / "AGENTS.md").write_text("# Billing local notes (updated)\n", encoding="utf-8")
    assert has_installed_eidos_skill(sub_dir, resolve_git_root=False) is False
    res_sub_drift = runner.invoke(app, ["drift", "--uncommitted", "-p", str(sub_dir / "eidos"), "--json"])
    assert res_sub_drift.exit_code == 0, res_sub_drift.output
    assert orjson.loads(res_sub_drift.stdout)["is_clean"] is True

    # Global -p / trailing eidos path normalization on eidos doctor
    _write_eidos_skill(ws, version=expected_ver, min_cli_version="0.41.0")
    res_global_p = runner.invoke(app, ["-p", str(ws / "eidos"), "doctor", "--json"])
    assert res_global_p.exit_code == 0
    assert orjson.loads(res_global_p.stdout)["checks"]["agent_plugin"]["status"] == "up_to_date"


def test_no_assets_in_src():
    """Verify schemas and onboarding assets live under assets/, and legacy plugin directories are gone."""
    assert not Path("src/eidos/schemas").exists(), "src/eidos/schemas should not exist"
    assert not Path("src/eidos/plugin_bundle").exists(), "src/eidos/plugin_bundle should not exist"
    assert not Path("plugins").exists(), "obsolete plugins/ symlink directory should be deleted"
    assert not Path("assets/plugin_reference").exists(), "legacy directory should be replaced by assets/onboarding"
    assert (Path("assets/onboarding") / "VERSION").is_file()
    assert (Path("assets/onboarding") / "agents-md.md").is_file()


def test_skills_and_installed_plugin_parity():
    """Verify top-level skills/ and repo-installed .agents/skills/ stay identical across all 5 Eidos skills."""
    published_skills = Path("skills")
    installed_skills = Path(".agents/skills")
    assert published_skills.exists(), "top-level skills/ canonical skill directory missing"

    pub_skill_names = {d.name for d in published_skills.iterdir() if d.is_dir() and not d.name.startswith(".")}
    assert pub_skill_names == set(EIDOS_SKILL_NAMES)
    pub_files = {
        p.relative_to(published_skills) for p in published_skills.rglob("*") if p.is_file() and ".eidos" not in p.parts
    }

    if not installed_skills.exists():
        pytest.skip(".agents/skills not installed in this environment")

    inst_files = {
        p.relative_to(installed_skills)
        for p in installed_skills.rglob("*")
        if p.is_file()
        and ".eidos" not in p.parts
        and p.relative_to(installed_skills).parts
        and p.relative_to(installed_skills).parts[0] in pub_skill_names
    }
    assert pub_files == inst_files, f"File mismatch: {pub_files ^ inst_files}"

    for rel in sorted(pub_files):
        f1 = (published_skills / rel).read_text(encoding="utf-8")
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
    project_agents_md_block(doc_ws, force=True)
    _write_eidos_skill(doc_ws, version=get_bundled_plugin_version(), min_cli_version="0.41.0")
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
    (custom_specs / "system.md").write_text(
        """---
type: product/system
id: SYS-CUSTOM-001
title: Custom System
status: active
archetypes:
  - cli_tool
---
# Custom System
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
    comp_path = comp_dir / "broken-ref.md"
    comp_path.write_text(
        """---
type: tech/component
id: CMP-BROKEN-REF
title: Broken Ref Component
container: CNT-NONEXISTENT
status: active
source_path: src/does_not_exist.py
---
# Component: Broken Ref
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
    bad_schema_path = comp_dir / "bad-schema.md"
    bad_schema_path.write_text(
        """---
type: tech/component
id: CMP-BAD-SCHEMA
title: Bad Schema Component
container: CNT-NONEXISTENT
status: invalid_status_value
---
# Component: Bad Schema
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
    (cnt_dir / "app.md").write_text(
        """---
type: tech/container
id: CNT-APP
title: App Container
container_type: cli_app
runtime: Python 3.12
source_path: src/app.py
status: active
---
# Container: App
""",
        encoding="utf-8",
    )
    dep_domain = ws / "eidos" / "domains" / "legacy" / "domain.md"
    dep_domain.parent.mkdir(parents=True, exist_ok=True)
    dep_domain.write_text(
        """---
type: product/domain
id: DOM-LEGACY
title: Legacy Domain
status: deprecated
classification: supporting
---
# Legacy Domain
""",
        encoding="utf-8",
    )
    active_comp = comp_dir / "legacy-ref.md"
    active_comp.write_text(
        """---
type: tech/component
id: CMP-LEGACY-REF
title: Active Component Referencing Deprecated Domain
container: CNT-APP
domain: DOM-LEGACY
status: active
---
# Component: Legacy Ref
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
    project_agents_md_block(doc_ws, force=True)
    _write_eidos_skill(doc_ws, version=get_bundled_plugin_version(), min_cli_version="0.41.0")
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


def test_dlt_2026_075_non_code_drift_diagnostics_in_report_and_cli(tmp_path):
    """Verify DLT-2026-075: non-code invariant/validation failures in generate_remediation_prompt and eidos drift."""  # eidos:fixture
    from eidos.vcs.drift import detect_drift, generate_remediation_prompt

    eidos_dir = tmp_path / "eidos"
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True)

    (pol_dir / "pol-001.md").write_text(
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
# Sample Policy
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

    prompt = generate_remediation_prompt(drift_res)
    assert "Non-Code Drift / Governance Verification Failures (0 code files modified):" in prompt
    assert "INV-NONCODE-001" in prompt


def test_plugin_semver_and_validator_edge_cases(tmp_path, monkeypatch):
    """Verify compare_semver, validator, version, and agents_md edge branches for > 90% coverage."""
    import eidos.core.workspace.assets as ws_assets

    # 1. compare_semver edge cases
    assert compare_semver("0.8.0", "0.7.9") == 1
    assert compare_semver("0.8.0-alpha.1", "0.8.0") == -1
    assert compare_semver("1.2.0", "1.2.0") == 0
    assert compare_semver("1.0.0-1", "1.0.0-alpha") == -1
    assert compare_semver("1.0.0-alpha", "1.0.0-1") == 1
    assert compare_semver("1.0.0-alpha", "1.0.0-beta") == -1
    assert compare_semver("1.0.0-alpha", "1.0.0-alpha.1") == -1
    assert compare_semver("1.0.0-alpha.1", "1.0.0-alpha") == 1
    with pytest.raises(ValueError, match="Cannot compare invalid semver strings"):
        compare_semver("invalid", "0.1.0")

    # 2. read_skill_version_metadata & get_installed_plugin_version on missing / non-frontmatter / non-dict metadata
    bad_ws = tmp_path / "bad_ver_ws"
    bad_md = _write_eidos_skill(bad_ws, raw_frontmatter="# No frontmatter\n")
    ver_m, min_m, err_m = read_skill_version_metadata(bad_md)
    assert ver_m is None and min_m is None and err_m is not None
    assert get_installed_plugin_version(project_dir=bad_ws) is None

    bad_md.write_text("---\n- list_item\n---\nBody\n", encoding="utf-8")
    assert read_skill_version_metadata(bad_md)[2] is not None

    bad_md.write_text("---\nname: eidos\nmetadata: not-a-dict\n---\nBody\n", encoding="utf-8")
    assert read_skill_version_metadata(bad_md)[2] is not None

    bad_md.write_text('---\nname: eidos\nmetadata:\n  version: "4.0.0"\n---\nBody\n', encoding="utf-8")
    assert get_installed_plugin_version(project_dir=bad_ws) == "4.0.0"

    # 3. get_bundled_plugin_version OSError fallback + locate_plugin_assets CWD fallback & FileNotFoundError
    from eidos.plugin.version import get_cli_release_semver

    called = False

    def _raise_onboarding_oserror() -> Path:
        nonlocal called
        called = True
        raise OSError("no ref")

    with monkeypatch.context() as mp:
        mp.setattr(ws_assets, "get_onboarding_assets_dir", _raise_onboarding_oserror)
        assert get_bundled_plugin_version() == get_cli_release_semver()
        assert called is True

    fake_pkg = tmp_path / "fallback_pkg" / "sub" / "pkg" / "core" / "workspace" / "assets.py"
    fake_pkg.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ws_assets, "__file__", str(fake_pkg))

    cwd_bundle_ws = tmp_path / "cwd_bundle_ws"
    (cwd_bundle_ws / "assets" / "onboarding").mkdir(parents=True)
    (cwd_bundle_ws / "assets" / "onboarding" / "agents-md.md").write_text("rules\n", encoding="utf-8")
    monkeypatch.chdir(cwd_bundle_ws)
    assert locate_plugin_assets() == (cwd_bundle_ws / "assets" / "onboarding").resolve()

    empty_cwd = tmp_path / "empty_cwd_ws"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    with pytest.raises(FileNotFoundError):
        locate_plugin_assets()


def test_normalize_to_semver_and_bundled_version_sync(tmp_path, monkeypatch):
    """Verify normalize_to_semver / get_cli_release_semver handle PEP 440 strings and get_bundled_plugin_version reads assets/onboarding/VERSION."""
    import eidos
    import eidos.core.workspace.assets as ws_assets
    from eidos.plugin.version import _to_comparable_semver, get_cli_release_semver, normalize_to_semver

    assert normalize_to_semver("0.12.0") == "0.12.0"
    assert normalize_to_semver("v0.12.0") == "0.12.0"
    assert normalize_to_semver("V1.2.3-rc.1") == "1.2.3-rc.1"
    assert normalize_to_semver("0.12.1.dev13") == "0.12.1"
    assert normalize_to_semver("0.12.0.post1") == "0.12.0"
    assert normalize_to_semver("invalid") is None
    assert normalize_to_semver(None) is None  # type: ignore[arg-type]

    monkeypatch.setattr(eidos, "__version__", "99.1.0")
    assert get_cli_release_semver() == "99.1.0"
    expected_bundled_ver = (locate_plugin_assets() / "VERSION").read_text(encoding="utf-8").strip()
    assert get_bundled_plugin_version() == expected_bundled_ver

    monkeypatch.setattr(eidos, "__version__", "0.12.1.dev7")
    assert get_cli_release_semver() == "0.12.0"
    monkeypatch.setattr(eidos, "__version__", "0.29.1.dev1+g1190a73")
    assert get_cli_release_semver() == "0.29.0"
    monkeypatch.setattr(eidos, "__version__", "v0.29.1.dev1")
    assert get_cli_release_semver() == "0.29.0"
    monkeypatch.setattr(eidos, "__version__", "0.29.1.dev1+g1234_dirty")
    assert get_cli_release_semver() == "0.29.0"

    monkeypatch.setattr(eidos, "__version__", "0.24.0-rc.1.dev2")
    assert get_cli_release_semver() == "0.24.0-rc.1"
    monkeypatch.setattr(eidos, "__version__", "0.29.0a1.dev2")
    assert get_cli_release_semver() == "0.29.0-a.1"
    monkeypatch.setattr(eidos, "__version__", "0.29.0rc1.dev2")
    assert get_cli_release_semver() == "0.29.0-rc.1"
    monkeypatch.setattr(eidos, "__version__", "0.29.0b2.dev1+gabc")
    assert get_cli_release_semver() == "0.29.0-b.2"

    monkeypatch.setattr(eidos, "__version__", "0.29.0a1")
    assert get_cli_release_semver() == "0.29.0-a.1"
    monkeypatch.setattr(eidos, "__version__", "0.29.0-dev.1")
    assert get_cli_release_semver() == "0.29.0-dev.1"

    monkeypatch.setattr(eidos, "__version__", "0.12.0.dev3")
    assert get_cli_release_semver() == "0.12.0-dev.3"
    monkeypatch.setattr(eidos, "__version__", "0.12.0.dev3+gabc123")
    assert get_cli_release_semver() == "0.12.0-dev.3"
    assert _to_comparable_semver("0.29.1.dev1+g1234") == "0.29.1-dev.1"

    monkeypatch.setattr(eidos, "__version__", "0.12.0.post1")
    assert get_cli_release_semver() == "0.12.0"
    monkeypatch.setattr(eidos, "__version__", "not-a-version")
    assert get_cli_release_semver() == "0.2.0"

    custom_bundle = tmp_path / "custom_bundle"
    custom_bundle.mkdir()
    (custom_bundle / "VERSION").write_text("2.3.4\n", encoding="utf-8")
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "2.3.4"

    monkeypatch.setattr(eidos, "__version__", "0.31.0")
    (custom_bundle / "VERSION").write_text("not-semver\n", encoding="utf-8")
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "0.31.0"

    (custom_bundle / "VERSION").unlink()
    assert get_bundled_plugin_version(bundle_dir=custom_bundle) == "0.31.0"

    monkeypatch.setattr(
        ws_assets, "get_assets_path", lambda _sub="": (_ for _ in ()).throw(FileNotFoundError("missing"))
    )
    assert get_bundled_plugin_version() == "0.31.0"


def test_sdist_and_multi_root_onboarding_assets_resolution(tmp_path, monkeypatch):
    """Verify pyproject.toml sdist configuration preserves assets/onboarding and get_assets_path probes all candidate roots."""
    import tomllib

    import eidos.core.workspace.assets as ws_assets

    repo_root = Path(__file__).resolve().parent.parent
    pyproject_data = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    sdist_cfg = pyproject_data["tool"]["hatch"]["build"]["targets"]["sdist"]
    assert sdist_cfg.get("skip-excluded-dirs") is True
    assert "/.agents" in sdist_cfg.get("exclude", [])
    assert "/plugins" not in sdist_cfg.get("exclude", [])
    assert sdist_cfg.get("force-include", {}).get("assets") == "assets"

    fake_pkg = tmp_path / "decoy_ws" / "sub" / "pkg" / "core" / "workspace" / "assets.py"
    fake_pkg.parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "decoy_ws" / "sub" / "assets").mkdir(parents=True, exist_ok=True)
    valid_cwd = tmp_path / "valid_cwd"
    valid_onboarding = valid_cwd / "assets" / "onboarding"
    valid_onboarding.mkdir(parents=True, exist_ok=True)
    (valid_onboarding / "agents-md.md").write_text("rules\n", encoding="utf-8")

    monkeypatch.setattr(ws_assets, "__file__", str(fake_pkg))
    monkeypatch.chdir(valid_cwd)
    assert ws_assets.get_assets_root() == (valid_cwd / "assets").resolve()
    assert ws_assets.get_onboarding_assets_dir() == valid_onboarding.resolve()
    assert locate_plugin_assets() == valid_onboarding.resolve()


# ---------------------------------------------------------------------------
# Skill guardrails and the canonical AGENTS.md managed block
# ---------------------------------------------------------------------------

_SKILLS_DIR = Path(__file__).parent.parent / "skills"
_AGENTS_MD_TEMPLATE = Path(__file__).parent.parent / "assets" / "onboarding" / "agents-md.md"

_SKILL_WORD_CEILINGS = {
    "eidos": 2050,
    "eidos-spec": 2250,
    "eidos-plan": 1650,
    "eidos-ops": 850,
    "eidos-memory": 450,
}
_REFERENCE_WORD_CEILINGS = {"setup.md": 650}


def _skill_frontmatter_and_body(skill_md: Path) -> tuple[dict, str]:
    from eidos.core.spec.parser import safe_load_yaml, split_frontmatter_and_body

    fm_raw, body = split_frontmatter_and_body(skill_md.read_text(encoding="utf-8"))
    return safe_load_yaml(fm_raw), body


def test_bundled_skill_size_ceilings():
    """Verify INV-PLUGIN-SKILL-SIZE-CEILING: canonical skills/, eidos/references/setup.md, descriptions, and target-free AGENTS.md block cannot grow unchecked."""
    skill_dirs = sorted(d.name for d in _SKILLS_DIR.iterdir() if d.is_dir())
    assert skill_dirs == sorted(_SKILL_WORD_CEILINGS), "every canonical skill needs an explicit word ceiling"
    for name, ceiling in _SKILL_WORD_CEILINGS.items():
        fm, body = _skill_frontmatter_and_body(_SKILLS_DIR / name / "SKILL.md")
        words = len(body.split())
        assert words <= ceiling, f"{name}/SKILL.md body has {words} words (ceiling {ceiling})"
        assert len(fm["description"]) <= 400, f"{name} description is {len(fm['description'])} chars (max 400)"

    refs_dir = _SKILLS_DIR / "eidos" / "references"
    ref_files = sorted(p.name for p in refs_dir.iterdir() if p.is_file())
    assert ref_files == sorted(_REFERENCE_WORD_CEILINGS), "every reference guide needs an explicit word ceiling"
    for ref_name, ceiling in _REFERENCE_WORD_CEILINGS.items():
        ref_words = len((refs_dir / ref_name).read_text(encoding="utf-8").split())
        assert ref_words <= ceiling, f"eidos/references/{ref_name} has {ref_words} words (ceiling {ceiling})"

    template = _AGENTS_MD_TEMPLATE.read_text(encoding="utf-8")
    assert len(template.split()) <= 250, "assets/onboarding/agents-md.md template exceeds 250 words"
    rendered = render_agents_md_block(
        template,
        subprojects=["packages/api/eidos", "packages/web/eidos", "services/billing/eidos"],
    )
    assert len(rendered.split()) <= 320, "rendered AGENTS.md block exceeds 320 words"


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
                first_tok = tokens[tok_idx].rstrip(",.;:)") if tok_idx < len(tokens) else ""
                if first_tok in {"plugin", "hook"}:
                    violations.append(f"retired command: eidos {first_tok}")
                continue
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
    """Verify INV-PLUGIN-SKILL-CLI-PARITY: every eidos command and option in skills/eidos/SKILL.md, references/*.md, and AGENTS.md block exists."""
    sources = [*sorted(_SKILLS_DIR.rglob("*.md")), _AGENTS_MD_TEMPLATE]
    checked = 0
    for src in sources:
        text = src.read_text(encoding="utf-8")
        checked += text.count("eidos ")
        assert _cli_parity_violations(text) == [], f"stale CLI references in {src}"
    assert checked > 100, "parity scan unexpectedly found almost no eidos invocations"

    retired_plugin_cmd = " ".join(("eidos", "plugin", "install"))
    bad = (
        "Run `eidos context -f x --no-such-flag` then `eidos index frobnicate` "
        f"and `{retired_plugin_cmd} claude` "
        "and (eidos plugin) "
        "and `eidos -p packages/api/eidos context -f x --bogus-flag`."
    )
    assert _cli_parity_violations(bad) == [
        "unknown option: eidos context --no-such-flag",
        "unknown subcommand: eidos index frobnicate",
        "retired command: eidos plugin",
        "retired command: eidos plugin",
        "unknown option: eidos context --bogus-flag",
    ]
    ok = (
        "Use `uv run eidos drift --uncommitted --json`, `eidos -p packages/api/eidos index status --json`, "
        "`eidos init --no-agents-md`, `eidos doctor --json`, "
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
        "remove",
    ],
)
def test_managed_block_preserves_user_content(tmp_path, case):
    """Verify INV-PLUGIN-MANAGED-BLOCK-SAFETY: Eidos only touches text between its own markers in shared files."""
    path = tmp_path / "AGENTS.md"

    def render(targets):
        return "rules\n" + "".join(f"- {d}\n" for d in targets.values())

    if case == "create":
        res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        assert res.status is BlockStatus.CREATED
        text = path.read_text(encoding="utf-8")
        assert text.startswith("<!-- eidos:begin agents-md sha256:") and text.endswith("<!-- eidos:end agents-md -->\n")
        assert "targets=" not in text
        assert "managed by `eidos init`" in text

    elif case == "append":
        user = "# Team\nRun pnpm test.\n\n"
        path.write_text(user, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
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
        upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        first = path.read_bytes()
        mtime = path.stat().st_mtime_ns
        res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        assert res.status is BlockStatus.UNCHANGED
        assert path.read_bytes() == first and path.stat().st_mtime_ns == mtime

    elif case == "user_edit":
        upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        edited = path.read_text(encoding="utf-8").replace("rules\n", "rules (team tweak)\n")
        path.write_text(edited, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        assert res.status is BlockStatus.MODIFIED
        assert "eidos init --force" in res.detail
        assert path.read_text(encoding="utf-8") == edited
        res = upsert_managed_block(
            path, "agents-md", lambda _t: "rules\n", force=True, keep_target=lambda _t, _d: False
        )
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
        upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        assert path.read_bytes().startswith(b"\xef\xbb\xbf# Team\n\n<!-- eidos:begin agents-md")

    elif case == "opt_out":
        user = "# Team\n<!-- eidos:agents-md off -->\n"
        path.write_text(user, encoding="utf-8")
        res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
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
        res = upsert_managed_block(
            path, "agents-md", lambda _t: "rules\n", force=True, keep_target=lambda _t, _d: False
        )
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
            res = upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
            assert res.status is BlockStatus.MALFORMED and "line" in res.detail
            assert path.read_text(encoding="utf-8") == user

    elif case == "symlink":
        real = tmp_path / "real.md"
        real.write_text("# Real\n", encoding="utf-8")
        path.symlink_to(real)
        with pytest.raises(FileExistsError):
            upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        assert real.read_text(encoding="utf-8") == "# Real\n"

    elif case == "remove":
        # Direct unit coverage for remove_managed_block: absent, prune target, remove keeping user text, unlink empty, modified/malformed/symlink
        assert remove_managed_block(path, "agents-md").status is BlockStatus.UNCHANGED
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        upsert_managed_block(path, "agents-md", render, target="cursor", skills_dir=".agents/skills")
        res_prune = remove_managed_block(path, "agents-md", content=render, remove_target="claude")
        assert res_prune.status is BlockStatus.UPDATED
        assert "cursor" in path.read_text(encoding="utf-8") and "claude" not in path.read_text(encoding="utf-8")
        res_unlink = remove_managed_block(path, "agents-md", remove_target="cursor")
        assert res_unlink.status is BlockStatus.REMOVED
        assert not path.exists()

        # Keep user text when removing managed block
        user_prefix = "# My Project\nKeep this.\n"
        path.write_text(user_prefix, encoding="utf-8")
        upsert_managed_block(path, "agents-md", lambda _t: "rules\n", keep_target=lambda _t, _d: False)
        res_rem = remove_managed_block(path, "agents-md")
        assert res_rem.status is BlockStatus.REMOVED
        assert path.read_text(encoding="utf-8") == user_prefix

        # Modified block refuses pruning without force, prunes with force=True
        upsert_managed_block(path, "agents-md", render, target="claude", skills_dir=".claude/skills")
        upsert_managed_block(path, "agents-md", render, target="cursor", skills_dir=".agents/skills")
        path.write_text(path.read_text(encoding="utf-8").replace("rules\n", "edited\n"), encoding="utf-8")
        assert (
            remove_managed_block(path, "agents-md", content=render, remove_target="claude").status
            is BlockStatus.MODIFIED
        )
        assert (
            remove_managed_block(path, "agents-md", content=render, remove_target="claude", force=True).status
            is BlockStatus.UPDATED
        )
        assert remove_managed_block(path, "agents-md").status is BlockStatus.REMOVED
        assert path.read_text(encoding="utf-8") == user_prefix

        # Malformed block returns MALFORMED without altering content
        bad_txt = "<!-- eidos:begin agents-md -->\ndangling\n"
        path.write_text(bad_txt, encoding="utf-8")
        assert remove_managed_block(path, "agents-md").status is BlockStatus.MALFORMED
        assert path.read_text(encoding="utf-8") == bad_txt

        # Absent block in existing user file returns UNCHANGED
        path.write_text(user_prefix, encoding="utf-8")
        assert remove_managed_block(path, "agents-md").status is BlockStatus.UNCHANGED


def test_agents_md_and_conditional_claude_import_projection(tmp_path):
    """Verify target-free AGENTS.md projection, conditional CLAUDE.md @AGENTS.md import, monorepo refresh, and symlink safety."""
    # 1. Fresh repo without CLAUDE.md or .claude/: projects AGENTS.md only, skips CLAUDE.md
    plain = tmp_path / "plain"
    plain.mkdir()
    assert should_project_claude_import(plain) is False
    res_plain = project_agents_md_block(plain)
    assert res_plain.status is BlockStatus.CREATED
    text_plain = (plain / "AGENTS.md").read_text(encoding="utf-8")
    assert "targets=" not in text_plain
    assert "managed by `eidos init`" in text_plain
    assert not (plain / "CLAUDE.md").exists()

    # Idempotent re-projection
    snap = (plain / "AGENTS.md").read_bytes()
    assert project_agents_md_block(plain).status is BlockStatus.UNCHANGED
    assert (plain / "AGENTS.md").read_bytes() == snap

    # 2. Existing CLAUDE.md triggers conditional @AGENTS.md import without clobbering user content
    user_ws = tmp_path / "user_claude"
    user_ws.mkdir()
    user_claude = "# Project memory\nPrefer small PRs.\n"
    (user_ws / "CLAUDE.md").write_text(user_claude, encoding="utf-8")
    assert should_project_claude_import(user_ws) is True
    res_cl = project_claude_import_block(user_ws)
    assert res_cl.status is BlockStatus.APPENDED
    merged = (user_ws / "CLAUDE.md").read_text(encoding="utf-8")
    assert merged.startswith(user_claude) and "\n@AGENTS.md\n" in merged

    # Already imports @AGENTS.md outside fence -> no-op (returns None)
    already = tmp_path / "already"
    already.mkdir()
    existing = "# Memory\n@AGENTS.md\n"
    (already / "CLAUDE.md").write_text(existing, encoding="utf-8")
    assert project_claude_import_block(already) is None
    assert (already / "CLAUDE.md").read_text(encoding="utf-8") == existing

    # .claude/ directory present -> should_project_claude_import is True and creates CLAUDE.md
    dot_claude = tmp_path / "dot_claude"
    (dot_claude / ".claude").mkdir(parents=True)
    assert should_project_claude_import(dot_claude) is True
    assert project_claude_import_block(dot_claude).status is BlockStatus.CREATED
    assert "\n@AGENTS.md\n" in (dot_claude / "CLAUDE.md").read_text(encoding="utf-8")

    # 3. Monorepo subproject discovery & refresh_agents_md_subprojects (works without legacy targets=)
    mono = tmp_path / "mono"
    (mono / "packages" / "api" / "eidos").mkdir(parents=True)
    (mono / "packages" / "api" / "eidos" / "system.md").write_text("---\nid: SYS-API\n---\n", encoding="utf-8")
    assert discover_monorepo_subproject_eidos_paths(mono) == ["packages/api/eidos"]
    assert refresh_agents_md_subprojects(mono) is None  # not a git repo yet

    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=mono, check=True)
    assert refresh_agents_md_subprojects(mono) is None  # no AGENTS.md yet

    project_agents_md_block(mono)
    assert "`packages/api/eidos`" in (mono / "AGENTS.md").read_text(encoding="utf-8")
    (mono / "packages" / "web" / "eidos").mkdir(parents=True)
    (mono / "packages" / "web" / "eidos" / "system.md").write_text("---\nid: SYS-WEB\n---\n", encoding="utf-8")
    ref_res = refresh_agents_md_subprojects(mono)
    assert ref_res is not None and ref_res.status is BlockStatus.UPDATED
    assert "`packages/web/eidos`" in (mono / "AGENTS.md").read_text(encoding="utf-8")

    # 4. Symlinked CLAUDE.md -> AGENTS.md & symlinked AGENTS.md -> external file are left untouched safely
    if os.name != "nt":
        ws_cl = tmp_path / "claude_link"
        ws_cl.mkdir()
        (ws_cl / "AGENTS.md").write_text("# Team\n", encoding="utf-8")
        (ws_cl / "CLAUDE.md").symlink_to("AGENTS.md")
        assert project_agents_md_block(ws_cl, force=True).status is BlockStatus.APPENDED
        assert project_claude_import_block(ws_cl, force=True) is None
        assert (ws_cl / "CLAUDE.md").is_symlink()
        assert "claude-import" not in (ws_cl / "AGENTS.md").read_text(encoding="utf-8")

        ws_ag = tmp_path / "agents_link"
        ws_ag.mkdir()
        real = tmp_path / "shared_agents.md"
        real.write_text("# Shared\n", encoding="utf-8")
        (ws_ag / "AGENTS.md").symlink_to(real)
        ag_sym_res = project_agents_md_block(ws_ag, force=True)
        assert ag_sym_res.status is BlockStatus.SKIPPED
        assert real.read_text(encoding="utf-8") == "# Shared\n"
        assert refresh_agents_md_subprojects(ws_ag) is None


def test_eidos_plan_skill_blast_radius_reconciliation_rules():
    """Verify INV-PLUGIN-SKILL-DELTA-RECONCILIATION: canonical skills/eidos/SKILL.md and skills/eidos-plan/SKILL.md (and canonical DLT-2026-015)
    enforce bottom-up Implementation Plan file/glob reconciliation, SYS-*/ARCH-* non-coverage, 1-hop parent CNT-* and
    design/* coverage, UNMODIFIED-avoidance annotations, INV-* test pairing, live CLI/workspace verification,
    autonomous pre-presentation 5-Dimension review (fresh read-only subagent grounded by operating envelope/non-goals
    with self-review fallback, concrete reachability bar, zero-finding permission, and severity-based triage),
    pre-apply verify/audit/diff-review ordering, and a final post-apply eidos drift gate."""
    import re

    from eidos.core.spec.models import SpecDocument
    from eidos.core.spec.parser import safe_load_yaml, split_frontmatter_and_body
    from eidos.core.spec.validator import SpecValidator

    _, plan_body = _skill_frontmatter_and_body(_SKILLS_DIR / "eidos-plan" / "SKILL.md")
    _, core_body = _skill_frontmatter_and_body(_SKILLS_DIR / "eidos" / "SKILL.md")

    for label, text in (("eidos-plan", plan_body), ("eidos", core_body)):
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

    # Verify §2.1 end-to-end command ordering: verify & audit --strict before git diff/apply, and post-apply drift after apply
    workflow_match = re.search(
        r"### 2\.1 End-to-End SpecDelta Workflow\s+```bash\n(.*?)```",
        plan_body,
        flags=re.S,
    )
    assert workflow_match is not None, (
        "Expected §2.1 End-to-End SpecDelta Workflow bash fence in skills/eidos-plan/SKILL.md"
    )
    workflow_cmds = workflow_match.group(1)
    idx_verify = workflow_cmds.index("\neidos delta verify DLT-2026-015 --json\n")
    idx_audit = workflow_cmds.index("\neidos delta audit DLT-2026-015 --strict --json\n")
    idx_diff = workflow_cmds.index("\ngit diff\n")
    idx_apply = workflow_cmds.index("\neidos delta apply DLT-2026-015\n")
    idx_post_drift = workflow_cmds.index("\neidos drift --uncommitted --json\n", idx_apply)
    assert idx_verify < idx_audit < idx_diff < idx_apply < idx_post_drift, (
        "skills/eidos-plan/SKILL.md §2.1 must run verify -> audit --strict -> git diff -> apply -> post-apply drift"
    )

    # Verify skills/eidos/SKILL.md Workflow B and Stage 2 enforce fresh-review/fallback, scope-grounded materiality, severity triage, and post-apply drift
    workflow_b = core_body.split("### Workflow B:", 1)[1].split("## 5.", 1)[0]
    assert "fresh-context read-only subagent" in workflow_b and "without prompt rationale" in workflow_b
    wb_verify = workflow_b.index("eidos delta verify <DLT-ID> --json")
    wb_audit = workflow_b.index("eidos delta audit <DLT-ID> --strict --json")
    wb_stage5 = workflow_b.index("§5", wb_audit)
    wb_apply = workflow_b.index("eidos delta apply <DLT-ID>")
    wb_post_drift = workflow_b.index("eidos drift --uncommitted --json", wb_apply)
    assert wb_verify < wb_audit < wb_stage5 < wb_apply < wb_post_drift

    stage2 = core_body.split("### Stage 2:", 1)[1].split("## 6.", 1)[0]
    assert "fresh-context subagent" in stage2 and "Operating Envelope & Non-Goals" in stage2
    assert "without prompt rationale" in stage2 and "self-review pass without rationalizing" in stage2
    assert "concrete, reachable trigger path" in stage2 and "0 findings (`APPROVED`)" in stage2
    s2_fix = stage2.index("Triage findings by severity")
    assert "fix every `[BLOCKER]`" in stage2[s2_fix:]
    assert "dismiss out-of-scope ones" in stage2[s2_fix:]
    assert "treat `[NIT]`s as optional" in stage2[s2_fix:]
    s2_postfix_verify = stage2.index("eidos delta verify", s2_fix)
    s2_postfix_audit = stage2.index("eidos delta audit --strict", s2_postfix_verify)
    s2_rereview = stage2.index("re-review `BLOCKER` fixes fresh", s2_postfix_audit)
    s2_apply = stage2.index("eidos delta apply", s2_rereview)
    s2_post_drift = stage2.index("eidos drift --uncommitted --json", s2_apply)
    assert s2_fix < s2_postfix_verify < s2_postfix_audit < s2_rereview < s2_apply < s2_post_drift

    # Verify skills/eidos-plan/SKILL.md §3 enforces fresh review, operating envelope/non-goals, reachability bar, severity triage, and post-apply drift
    sec3 = plan_body.split("## 3. Staff Systems Architect 5-Dimension Review", 1)[1].split("```bash", 1)[0]
    assert "fresh read-only subagent" in sec3 and "operating envelope/non-goals" in sec3
    assert "no prompt rationale" in sec3 and "self-review without rationalizing" in sec3
    assert "concrete in-scope trigger paths" in sec3 and "`0` findings is valid" in sec3
    assert "fix `BLOCKER`s + reachable `WARNING`s or dismiss out-of-scope `WARNING`s" in sec3
    assert "`NIT`s optional" in sec3
    s3_apply = sec3.index("`apply`")
    assert sec3.index("eidos drift", s3_apply) > s3_apply

    dlt_blocks = re.findall(r"```yaml\n(---\ntype: delta/mutation\nid: DLT-2026-015\n.*?)```", plan_body, flags=re.S)
    assert len(dlt_blocks) == 1, (
        "Expected exactly one canonical DLT-2026-015 template block in skills/eidos-plan/SKILL.md"
    )
    dlt_fm_raw, dlt_body = split_frontmatter_and_body(dlt_blocks[0])
    dlt_fm = safe_load_yaml(dlt_fm_raw)

    validator = SpecValidator()
    dlt_doc = SpecDocument(
        file_path=Path("eidos/deltas/dlt-2026-015.md"),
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

    plan_section = dlt_body.split("## Implementation Plan", 1)[1]
    assert "CNT-BILLING-API" in plan_section
    assert "covered via `CMP-WEBHOOK-VERIFIER`" in plan_section or "covered via CMP-WEBHOOK-VERIFIER" in plan_section
    ps_verify = plan_section.index("eidos delta verify")
    ps_review = plan_section.index("diff review", ps_verify)
    ps_apply = plan_section.index("eidos delta apply", ps_review)
    ps_drift = plan_section.index("eidos drift", ps_apply)
    assert ps_verify < ps_review < ps_apply < ps_drift


def test_eidos_plan_skill_comprehension_and_zoom_out_lenses():
    """Verify INV-PLUGIN-SKILL-COMPREHENSION-AND-ZOOM-OUT: canonical skills/eidos-plan/SKILL.md and
    skills/eidos/SKILL.md enforce the opt-in Zero-Repo Comprehension Check (strictly dlt-*.md alone with zero repo
    files, zero eidos context slices, and zero conversation history plus zero-context self-read fallback) and the
    pre-draft/post-revision YAGNI Zoom-Out Gate while staying within INV-PLUGIN-SKILL-SIZE-CEILING budgets."""
    plan_fm, plan_body = _skill_frontmatter_and_body(_SKILLS_DIR / "eidos-plan" / "SKILL.md")
    core_fm, core_body = _skill_frontmatter_and_body(_SKILLS_DIR / "eidos" / "SKILL.md")

    # Preserve INV-PLUGIN-SKILL-SIZE-CEILING and bundled VERSION parity
    expected_ver = get_bundled_plugin_version()
    assert plan_fm["metadata"]["version"] == expected_ver
    assert core_fm["metadata"]["version"] == expected_ver
    assert len(plan_body.split()) <= _SKILL_WORD_CEILINGS["eidos-plan"]
    assert len(plan_fm["description"]) <= 400
    assert len(core_body.split()) <= _SKILL_WORD_CEILINGS["eidos"]
    assert len(core_fm["description"]) <= 400

    # §2.2 Pre-Draft YAGNI / Zoom-Out check before drafting mutations
    sec2_2 = plan_body.split("### 2.2", 1)[1].split("### 2.3", 1)[0]
    assert "Pre-Draft YAGNI / Zoom-Out" in sec2_2
    assert "CNT-*" in sec2_2 and "CMP-*" in sec2_2 and "library" in sec2_2
    assert "## Non-Goals" in sec2_2 and "decisions[].rejected_alternatives" in sec2_2

    # §3.1 Opt-In Zero-Repo Comprehension Check and YAGNI / Zoom-Out Gate
    sec3_1 = plan_body.split("### 3.1 Complementary Lenses", 1)[1].split("### Review Report Template", 1)[0]
    assert "Opt-In Zero-Repo Comprehension Check" in sec3_1
    assert "high-ambiguity" in sec3_1
    assert "strictly the `dlt-*.md` file alone" in sec3_1
    assert "fresh read-only subagent" in sec3_1
    assert "zero repo files" in sec3_1
    assert "zero `eidos context` slices" in sec3_1
    assert "zero conversation history" in sec3_1
    assert "paraphrase" in sec3_1
    assert "unstated assumption" in sec3_1 and "undefined edge case" in sec3_1 and "ambiguous term" in sec3_1
    assert "zero-context self-read" in sec3_1

    assert "YAGNI / Zoom-Out Gate" in sec3_1
    assert "pre-draft" in sec3_1 and "post-revision" in sec3_1
    assert "5-Dimension" in sec3_1
    assert "CNT-*" in sec3_1 and "CMP-*" in sec3_1 and "library" in sec3_1
    assert "newly introduced complexity" in sec3_1 and "pruning speculative bloat" in sec3_1
    assert "decisions[].rejected_alternatives" in sec3_1 and "## Non-Goals" in sec3_1

    # Review Report Template optional Comprehension & Zoom-Out summary line
    report_tpl = plan_body.split("### Review Report Template", 1)[1]
    assert "- **Comprehension & Zoom-Out** *(optional)*: PASS / SKIPPED / PRUNED" in report_tpl

    # skills/eidos/SKILL.md Workflow B Step 3 pointer
    workflow_b = core_body.split("### Workflow B:", 1)[1].split("## 5.", 1)[0]
    assert "pre-draft" in workflow_b and "post-revision" in workflow_b and "YAGNI Zoom-Out Gate" in workflow_b
    assert "opt-in Zero-Repo Comprehension Check" in workflow_b
    assert "dlt-*.md" in workflow_b and "zero repo/context/history" in workflow_b
    assert "`eidos-plan` §3.1" in workflow_b

    # Companion user documentation parity in docs/concepts/specdeltas.md
    specdeltas_doc = (Path(__file__).parent.parent / "docs" / "concepts" / "specdeltas.md").read_text(encoding="utf-8")
    assert "Zero-Repo Comprehension Check" in specdeltas_doc
    assert "YAGNI / Zoom-Out Gate" in specdeltas_doc


def test_skill_security_envelope_and_challenge_protocol():
    """Verify INV-PLUGIN-SKILL-SECURITY-ENVELOPE-PROTOCOL: canonical skills, assets/onboarding/agents-md.md,
    .agents/skills/, and root AGENTS.md enforce eidos/security.md (SEC-*), eidos context --envelope,
    the TB-* citation rule, non-blocking [ENVELOPE-CHALLENGE] calibration, word ceilings, CLI parity, and VERSION sync."""
    from eidos.core.spec.models import SpecDocument
    from eidos.core.spec.parser import safe_load_yaml, split_frontmatter_and_body
    from eidos.core.spec.validator import SpecValidator

    repo_root = Path(__file__).parent.parent
    expected_ver = get_bundled_plugin_version()
    assert expected_ver == "6.2.0"

    # 1. All 5 skills match bundled VERSION, stay within INV-PLUGIN-SKILL-SIZE-CEILING, pass CLI parity, and mirror .agents/skills/
    bodies: dict[str, str] = {}
    for name, ceiling in _SKILL_WORD_CEILINGS.items():
        skill_path = _SKILLS_DIR / name / "SKILL.md"
        fm, body = _skill_frontmatter_and_body(skill_path)
        assert fm["metadata"]["version"] == expected_ver, f"{name} version mismatch"
        assert len(body.split()) <= ceiling, f"{name} body exceeds ceiling {ceiling}"
        assert len(fm["description"]) <= 400, f"{name} description exceeds 400 chars"
        assert _cli_parity_violations(body) == [], f"{name} has CLI parity violations"
        mirror_path = repo_root / ".agents" / "skills" / name / "SKILL.md"
        if mirror_path.exists():
            assert mirror_path.read_text(encoding="utf-8") == skill_path.read_text(encoding="utf-8"), (
                f".agents/skills/{name}/SKILL.md out of sync with skills/{name}/SKILL.md"
            )
        bodies[name] = body

    # 2. skills/eidos/SKILL.md: security envelope routing, drift security_impact, TB-* citation rule, and non-blocking [ENVELOPE-CHALLENGE]
    core_body = bodies["eidos"]
    assert "eidos/security.md" in core_body and "SEC-*" in core_body
    assert "eidos context --envelope --uncommitted --json" in core_body
    assert "security_impact" in core_body
    stage2 = core_body.split("### Stage 2:", 1)[1].split("## 6.", 1)[0]
    assert "eidos context --envelope" in stage2
    assert "TB-*" in stage2 and "TRUST-*" in stage2 and "OOS-*" in stage2
    assert "[ENVELOPE-CHALLENGE]" in stage2 and "non-blocking" in stage2

    # 3. skills/eidos-plan/SKILL.md: SEC-* targets (add/modify), §3 --envelope + TB-* citation + [ENVELOPE-CHALLENGE] template line
    plan_body = bodies["eidos-plan"]
    assert "SEC-*" in plan_body
    assert "eidos context --envelope --uncommitted --json" in plan_body
    sec3 = plan_body.split("## 3. Staff Systems Architect 5-Dimension Review", 1)[1]
    assert "TB-*" in sec3 and "TRUST-*" in sec3 and "OOS-*" in sec3
    assert "[ENVELOPE-CHALLENGE]" in sec3 and "non-blocking" in sec3
    report_tpl = plan_body.split("### Review Report Template", 1)[1]
    assert "**[ENVELOPE-CHALLENGE]**" in report_tpl and "eidos/security.md" in report_tpl

    # 4. skills/eidos-spec/SKILL.md: 18 schemas, 16 creatable living types, tech/security schema-valid YAML example
    spec_body = bodies["eidos-spec"]
    assert "18" in spec_body and "16" in spec_body
    assert "eidos spec create security" in spec_body
    assert "eidos/security.md" in spec_body and "type: tech/security" in spec_body
    assert "eidos context --envelope" in spec_body and "[ENVELOPE-CHALLENGE]" in spec_body
    sec_blocks = re.findall(r"```yaml\n(---\ntype: tech/security\n.*?)```", spec_body, flags=re.S)
    assert len(sec_blocks) == 1, "Expected schema-valid tech/security YAML template in skills/eidos-spec/SKILL.md"
    sec_fm_raw, sec_body = split_frontmatter_and_body(sec_blocks[0])
    sec_fm = safe_load_yaml(sec_fm_raw)
    sec_doc = SpecDocument(
        file_path=Path("eidos/security.md"),
        frontmatter=sec_fm,
        body=sec_body,
        doc_type="tech/security",
        doc_id=sec_fm["id"],
        schema_ref="tech/security.schema.yaml",
    )
    assert SpecValidator().validate_document(sec_doc) == []

    # 5. skills/eidos-ops/SKILL.md: default eidos/security.md on init + brownfield Phase 2 SEC-* extraction
    ops_body = bodies["eidos-ops"]
    assert "eidos/security.md" in ops_body and "SEC-*" in ops_body
    assert "operating_envelope" in ops_body and "TB-*" in ops_body
    assert "eidos context --envelope --json" in ops_body

    # 6. assets/onboarding/agents-md.md & root AGENTS.md sync within ceilings
    tpl_text = _AGENTS_MD_TEMPLATE.read_text(encoding="utf-8")
    assert len(tpl_text.split()) <= 250
    assert _cli_parity_violations(tpl_text) == []
    for token in (
        "SEC-*",
        "eidos/security.md",
        "eidos context --envelope --uncommitted --json",
        "TB-*",
        "[ENVELOPE-CHALLENGE]",
    ):
        assert token in tpl_text, f"Missing {token!r} in assets/onboarding/agents-md.md"
    rendered_root = render_agents_md_block(tpl_text, subprojects=discover_monorepo_subproject_eidos_paths(repo_root))
    block = read_managed_block(repo_root / "AGENTS.md", "agents-md")
    assert block is not None, "Root AGENTS.md missing eidos managed block"
    assert block.inner == rendered_root, (
        "Root AGENTS.md managed block is out of sync with assets/onboarding/agents-md.md"
    )
    assert block.sha == content_hash(block.inner), "Root AGENTS.md managed block hash mismatch"


def test_doctor_detects_wiped_agents_md(tmp_path):
    """Verify INV-DOCTOR-ONBOARDING-INTEGRITY: eidos doctor verifies the root AGENTS.md managed block whenever
    installed eidos/SKILL.md or root skills-lock.json tracking 'eidos' exists (unless opted out via <!-- eidos:agents-md off -->),
    directing missing/wiped recovery to 'eidos init --force' while keeping malformed-marker repair distinct."""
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

    # Install eidos skill + project AGENTS.md -> healthy with valid managed block
    _write_eidos_skill(ws, version=get_bundled_plugin_version(), min_cli_version="0.41.0")
    project_agents_md_block(ws, force=True)
    res_ok = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_ok.exit_code == 0
    ok_data = orjson.loads(res_ok.stdout)
    assert ok_data["healthy"] is True
    assert ok_data["checks"]["agents_md"]["ok"] is True
    assert ok_data["checks"]["agents_md"]["status"] == "valid"
    assert ok_data["checks"]["agents_md"]["agents_md_ok"] is True

    # 1. Wiped AGENTS.md ("project\n") -> fails doctor and advises 'eidos init --force'
    (ws / "AGENTS.md").write_text("project\n", encoding="utf-8")
    res_wiped = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_wiped.exit_code == 1
    wiped_data = orjson.loads(res_wiped.stdout)
    assert wiped_data["healthy"] is False
    assert wiped_data["checks"]["agents_md"]["ok"] is False
    assert wiped_data["checks"]["agents_md"]["agents_md_ok"] is False
    assert wiped_data["checks"]["agents_md"]["status"] == "missing_block"
    assert "eidos init --force" in wiped_data["checks"]["agents_md"]["detail"]

    res_wiped_txt = runner.invoke(app, ["doctor", "--path", str(ws)])
    assert res_wiped_txt.exit_code == 1
    assert "Onboarding Governance" in res_wiped_txt.stdout
    assert "FAIL" in res_wiped_txt.stdout

    # 2. Missing AGENTS.md file -> fails doctor with missing_file and 'eidos init --force'
    (ws / "AGENTS.md").unlink()
    res_missing = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_missing.exit_code == 1
    missing_check = orjson.loads(res_missing.stdout)["checks"]["agents_md"]
    assert missing_check["status"] == "missing_file"
    assert "eidos init --force" in missing_check["detail"]

    # 3. Malformed AGENTS.md markers -> fails doctor with malformed and manual repair guidance (NOT --force)
    (ws / "AGENTS.md").write_text("<!-- eidos:begin agents-md v=1 -->\ndangling\n", encoding="utf-8")
    res_malformed = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_malformed.exit_code == 1
    mal_check = orjson.loads(res_malformed.stdout)["checks"]["agents_md"]
    assert mal_check["status"] == "malformed"
    assert "--force" not in mal_check["detail"]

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

    # 5. Restoring canonical AGENTS.md via eidos init --force restores full health
    (ws / "AGENTS.md").unlink()
    res_init_restore = runner.invoke(app, ["init", str(ws), "--force"])
    assert res_init_restore.exit_code == 0
    res_clean = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_clean.exit_code == 0
    assert orjson.loads(res_clean.stdout)["healthy"] is True

    # 6. Root skills-lock.json-only onboarding trigger (without eidos/SKILL.md on disk) + third-party lockfile non-trigger
    lock_only_ws = tmp_path / "doctor_lock_only_ws"
    lock_only_ws.mkdir()
    init_repository(lock_only_ws, title="Lock Only Workspace")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=lock_only_ws, check=True)
    # Third-party skills-lock.json without "eidos" keeps agents_md as not_installed (non-blocking)
    (lock_only_ws / SKILLS_LOCK_FILENAME).write_text('{"version": 1, "skills": {"other": {}}}\n', encoding="utf-8")
    res_other_lock = runner.invoke(app, ["doctor", "--path", str(lock_only_ws), "--json"])
    assert res_other_lock.exit_code == 0
    other_lock_data = orjson.loads(res_other_lock.stdout)
    assert other_lock_data["healthy"] is True
    assert other_lock_data["checks"]["agents_md"]["status"] == "not_installed"

    # Tracking "eidos" in skills-lock.json triggers agents_md failure when AGENTS.md is missing
    (lock_only_ws / SKILLS_LOCK_FILENAME).write_text('{"version": 1, "skills": {"eidos": {}}}\n', encoding="utf-8")
    res_eidos_lock = runner.invoke(app, ["doctor", "--path", str(lock_only_ws), "--json"])
    assert res_eidos_lock.exit_code == 1
    eidos_lock_data = orjson.loads(res_eidos_lock.stdout)
    assert eidos_lock_data["healthy"] is False
    assert eidos_lock_data["checks"]["agents_md"]["status"] == "missing_file"


def test_doctor_open_deltas_advisory_check(tmp_path, monkeypatch):
    """Verify DLT-2026-175: eidos doctor reports clean, in_progress, and non-blocking ready_to_apply open SpecDeltas."""
    from eidos.cli import doctor_commands as doc_mod
    from eidos.core.lifecycle.delta_engine import create_delta
    from eidos.core.lifecycle.initializer import init_repository
    from eidos.core.lifecycle.scaffolder import create_spec

    monkeypatch.setattr(
        doc_mod,
        "check_cli_update_status",
        lambda **_kw: {
            "status": "up_to_date",
            "installed_version": "0.41.0",
            "latest_version": "0.41.0",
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
            delta_rel_path="eidos/deltas/archive/dlt.md",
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


def test_agents_md_and_version_safety_edges(tmp_path, monkeypatch):
    """Cover symlink, unreadable file, malformed frontmatter, and lockfile edges across CMP-AGENT-ONBOARDING."""
    import eidos.plugin.agents_md as agents_md_mod
    from eidos.plugin.version import has_eidos_skills_lock_entry

    # 1. agents_md.py: missing template, non-AGENTS symlink CLAUDE.md, and refresh_agents_md_subprojects edge cases
    empty_tpl_dir = tmp_path / "empty_tpl"
    empty_tpl_dir.mkdir()
    ws = tmp_path / "onboarding_edges"
    ws.mkdir()
    assert project_agents_md_block(ws, source_dir=empty_tpl_dir) is None

    other_md = tmp_path / "other.md"
    other_md.write_text("# Other\n", encoding="utf-8")
    claude_link = ws / "CLAUDE.md"
    claude_link.symlink_to(other_md)
    claude_res = project_claude_import_block(ws)
    assert claude_res is not None and claude_res.status == BlockStatus.SKIPPED

    # init_command warning when CLAUDE.md block is skipped/malformed
    init_ws = tmp_path / "init_claude_warn"
    init_ws.mkdir()
    (init_ws / "CLAUDE.md").write_text("<!-- eidos:begin claude-import -->\ndangling\n", encoding="utf-8")
    res_init_warn = runner.invoke(app, ["init", str(init_ws)])
    assert res_init_warn.exit_code == 0
    assert "CLAUDE.md block not updated" in res_init_warn.stdout

    # refresh_agents_md_subprojects edges: malformed block, absent block, missing template, write error
    repo = tmp_path / "refresh_repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    (repo / "AGENTS.md").write_text("<!-- eidos:begin agents-md -->\ndangling\n", encoding="utf-8")
    assert refresh_agents_md_subprojects(repo) is None
    (repo / "AGENTS.md").write_text("# Plain user file\n", encoding="utf-8")
    assert refresh_agents_md_subprojects(repo) is None
    assert project_agents_md_block(repo) is not None
    monkeypatch.setattr(agents_md_mod, "_load_agents_md_template", lambda _src=None: None)
    assert refresh_agents_md_subprojects(repo) is None
    monkeypatch.undo()
    monkeypatch.setattr(
        agents_md_mod,
        "upsert_managed_block",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("readonly")),
    )
    assert refresh_agents_md_subprojects(repo) is None
    monkeypatch.undo()

    # 2. version.py: symlinked root in lock/discovery, unreadable SKILL.md, missing metadata.version
    real_root = tmp_path / "real_ver_root"
    real_root.mkdir()
    root_link = tmp_path / "link_ver_root"
    root_link.symlink_to(real_root)
    assert has_eidos_skills_lock_entry(root_link) is False

    bad_skill_ws = tmp_path / "bad_skill_read"
    md_bad_bytes = _write_eidos_skill(bad_skill_ws, raw_frontmatter="")
    md_bad_bytes.write_bytes(b"\xff\xfe")
    assert read_skill_version_metadata(md_bad_bytes)[2] is not None
    md_no_ver = _write_eidos_skill(
        tmp_path / "no_ver_key",
        raw_frontmatter="---\nname: eidos\nmetadata:\n  author: test\n---\nBody\n",
    )
    assert "missing 'metadata.version'" in (read_skill_version_metadata(md_no_ver)[2] or "")
