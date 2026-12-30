"""Consolidated regression tests for lifecycle, plugin/managed-block, workspace config, CLI guards, and dialect fixes."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import warnings
from io import BytesIO
from pathlib import Path
from typing import Any

import orjson
import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

import eidos.cli.config_commands as config_cmd_mod
import eidos.cli.index_commands as index_cmd_mod
import eidos.cli.portal_commands as portal_cmd_mod
import eidos.plugin.agents_md as agents_md_mod
from eidos.cli._shared import MAX_SAFE_CLI_INT, echo_json, fail_cli, resolve_cli_eidos_dir
from eidos.cli.delta_commands import _parse_changelog_output
from eidos.cli.doctor_commands import _check_onboarding_governance, _detect_eidos_dir_access_issue
from eidos.cli.index_commands import _is_php_fqcn_query
from eidos.cli.main import app
from eidos.core.lifecycle.archiver import archive_deltas
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.blueprint_discovery import discover_repository_blueprint
from eidos.core.lifecycle.catalog import (
    _build_spec_catalog_with_invariants,
    find_references_to_spec,
    find_spec_by_id_or_path,
    resolve_safe_archive_dest,
)
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import apply_delta, create_delta
from eidos.core.lifecycle.delta_verifier import (
    _resolve_delta_lookup,
    _resolve_target_path_and_id,
    detect_delta_conflicts,
    is_delta_ready_to_apply,
    verify_delta_mutations,
)
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory import add_memory, update_memory
from eidos.core.lifecycle.memory.format import (
    _derive_memory_summary,
    _resolve_repo_root,
    sanitize_memory_markdown_body,
)
from eidos.core.lifecycle.scaffolder import (
    _is_source_path_mapped,
    create_spec,
    list_specs,
)
from eidos.core.spec.markdown_dialect import (
    _FOOTNOTE_RE,
    _WIKILINK_RE,
    _has_pandoc_attr_list,
    _is_pure_html_comment,
    lint_markdown_dialect,
)
from eidos.core.spec.mermaid_validator import _validate_mermaid_structural, extract_mermaid_blocks
from eidos.core.spec.parser import dump_spec_document, parse_spec_file
from eidos.core.spec.validator import SpecValidator, ValidationReport
from eidos.core.workspace.config import (
    CONFIG_FILENAME,
    ConfigValidationError,
    find_config_file,
    load_repo_config,
    load_repo_config_with_errors,
    validate_config_file,
)
from eidos.core.workspace.project import resolve_spec_and_repo_roots
from eidos.core.workspace.project_git import discover_polyglot_test_files
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import (
    BlockStatus,
    _mask_fenced_code_blocks,
    find_managed_block,
    is_managed_block_opted_out,
    read_managed_block,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.version import (
    _discover_installed_eidos_skills,
    _has_symlink_segment,
    _safe_is_dir,
    _safe_is_file,
    _to_comparable_semver,
    check_cli_update_status,
    check_plugin_version_status,
    compare_semver,
    find_installed_eidos_skill,
    get_bundled_plugin_version,
    get_installed_plugin_version,
    has_eidos_skills_lock_entry,
    has_installed_eidos_skill,
)
from tests._helpers import commit_all, init_git_repo, run_git, write_minimal_eidos, write_text

runner = CliRunner()
_IS_POSIX_NON_ROOT = os.name != "nt" and (not hasattr(os, "geteuid") or os.geteuid() != 0)


def _write_delta(
    path: Path,
    delta_id: str,
    *,
    title: str = "Sample Delta",
    status: str = "applied",
    target: str = "CNT-CORE",
    operation: str = "add",
    extra_yaml: str = "",
) -> Path:
    return write_text(
        path,
        "---\n"
        "type: delta/mutation\n"
        f"id: {delta_id}\n"
        f"title: {title}\n"
        f"status: {status}\n"
        "intent:\n"
        "  kind: enabler\n"
        f"  motivation: {title}\n"
        f"{extra_yaml}"
        "mutations:\n"
        f"  - operation: {operation}\n"
        f"    target: {target}\n"
        "---\n"
        f"# SpecDelta: {title}\n",
    )


def _write_skill(
    root: Path,
    rel_dir: str = ".agents/skills/eidos",
    *,
    name: str = "eidos",
    version: str | None = None,
    min_cli_version: str | None = None,
    raw_frontmatter: str | None = None,
) -> Path:
    skill_md = root / rel_dir / "SKILL.md"
    if raw_frontmatter is not None:
        return write_text(skill_md, raw_frontmatter)
    ver = get_bundled_plugin_version() if version is None else version
    lines = ["---", f"name: {name}", "description: Test skill", "metadata:", f'  version: "{ver}"']
    if min_cli_version is not None:
        lines.append(f'  min_cli_version: "{min_cli_version}"')
    lines.extend(["---", f"# {name}", ""])
    return write_text(skill_md, "\n".join(lines))


def _write_spec_root(spec_dir: Path, *, system_id: str = "SYS-DEMO", title: str = "Demo System") -> Path:
    """Write minimal system.md + architecture/system-architecture.md directly inside a custom spec root."""
    write_text(
        spec_dir / "system.md",
        f"---\ntype: product/system\nid: {system_id}\ntitle: {title}\nstatus: active\narchetypes: [service]\n---\n# {title}\n",
    )
    write_text(
        spec_dir / "architecture" / "system-architecture.md",
        "---\ntype: tech/architecture\nid: ARCH-DEMO\ntitle: Demo Architecture\nstatus: active\nc4_context:\n  actors: []\n---\n# Architecture\n",
    )
    return spec_dir


def _init_repo_with_eidos(
    repo: Path,
    *,
    with_eidos: bool = True,
    commit: bool = False,
    title: str = "Test CLI Repo",
) -> Path:
    init_git_repo(repo)
    if with_eidos:
        ok, msg, _ = init_repository(repo, title=title)
        assert ok, msg
    if commit:
        commit_all(repo, "initial commit")
    return repo / "eidos"


def _set_spec_status(spec_path: Path, status: str) -> None:
    doc = parse_spec_file(spec_path)
    doc.frontmatter["status"] = status
    spec_path.write_text(dump_spec_document(doc.frontmatter, doc.body), encoding="utf-8")


def _parse_json(result: Any) -> dict[str, Any]:
    raw = result.stdout.strip()
    assert raw, f"Expected JSON on stdout, got empty stdout. Output:\n{result.output}"
    parsed = orjson.loads(raw)
    assert isinstance(parsed, dict)
    return parsed


# ---------------------------------------------------------------------------
# Section 1: Plugin skill discovery, version / SemVer & managed blocks
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_skill_discovery_never_traverses_symlinked_plugin_parents(tmp_path: Path) -> None:
    """Skill discovery must never traverse symlinked parent dirs or external skill symlinks."""
    # 1. Symlinked parent directory: proj/.claude -> outside_claude
    outside_claude = tmp_path / "outside_claude"
    write_text(
        outside_claude / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\nmetadata:\n  version: '4.0.0'\n---\n# Outside\n",
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".claude").symlink_to(outside_claude)

    assert find_installed_eidos_skill(proj) is None
    assert has_installed_eidos_skill(proj) is False
    assert get_installed_plugin_version(proj) is None

    # 2. Non-canonical custom skill symlink escaping project root: proj/.windsurf/skills/eidos -> outside_skill
    outside_ws_skill = tmp_path / "outside_ws_skill"
    write_text(
        outside_ws_skill / "SKILL.md",
        "---\nname: eidos\nmetadata:\n  version: '4.0.0'\n---\n# External\n",
    )

    (proj / ".windsurf" / "skills").mkdir(parents=True)
    (proj / ".windsurf" / "skills" / "eidos").symlink_to(outside_ws_skill)

    assert find_installed_eidos_skill(proj) is None
    assert has_installed_eidos_skill(proj) is False

    # 3. Symlinked .agents parent directory: proj_agents/.agents -> outside_agents
    outside_agents = tmp_path / "outside_agents"
    write_text(
        outside_agents / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\nmetadata:\n  version: '4.0.0'\n---\n# Outside\n",
    )

    proj_agents = tmp_path / "proj_agents"
    proj_agents.mkdir()
    (proj_agents / ".agents").symlink_to(outside_agents)

    assert find_installed_eidos_skill(proj_agents) is None
    assert has_installed_eidos_skill(proj_agents) is False

    # 4. Positive control: real in-project .agents/skills/eidos/SKILL.md discovery works cleanly
    clean_ws = tmp_path / "clean_ws"
    clean_skill = write_text(
        clean_ws / ".agents" / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\nmetadata:\n  version: '4.0.0'\n---\n# Eidos\n",
    )
    assert get_installed_plugin_version(clean_ws) == "4.0.0"
    assert find_installed_eidos_skill(clean_ws) == clean_skill.resolve()


def test_doctor_detects_outdated_and_invalid_skills_across_secondary_client_dirs(tmp_path: Path) -> None:
    """check_plugin_version_status and eidos doctor evaluate non-symlinked Eidos skills across all .*/skills/ dirs."""
    expected_ver = get_bundled_plugin_version()

    # 1. Primary .claude up-to-date + secondary .cursor outdated -> doctor fails reporting .cursor copy
    ws = tmp_path / "multi_client_ws"
    init_git_repo(ws)
    init_repository(ws, title="Multi Client WS")
    project_agents_md_block(ws, force=True)
    _write_skill(ws, ".claude/skills/eidos", version=expected_ver, min_cli_version="0.41.0")
    _write_skill(ws, ".cursor/skills/eidos", version="1.0.0", min_cli_version="0.41.0")

    st_out = check_plugin_version_status(ws)
    assert st_out["status"] == "outdated"
    assert st_out["skill_path"] == ".cursor/skills/eidos/SKILL.md"
    assert st_out["installed_version"] == "1.0.0"

    res_doc = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc.exit_code == 1
    doc_payload = _parse_json(res_doc)
    assert doc_payload["healthy"] is False
    assert doc_payload["checks"]["agent_plugin"]["status"] == "outdated"
    assert doc_payload["checks"]["agent_plugin"]["skill_path"] == ".cursor/skills/eidos/SKILL.md"

    # 2. Companion skill with cli_too_old in secondary .cursor dir escalates above outdated
    _write_skill(ws, ".cursor/skills/eidos-plan", name="eidos-plan", version=expected_ver, min_cli_version="99.0.0")
    st_cli = check_plugin_version_status(ws)
    assert st_cli["status"] == "cli_too_old"
    assert st_cli["skill_path"] == ".cursor/skills/eidos-plan/SKILL.md"

    # 3. Canonical .agents up-to-date + corrupt .gemini copy -> escalates to highest precedence 'invalid'
    _write_skill(ws, ".agents/skills/eidos", version=expected_ver, min_cli_version="0.41.0")
    _write_skill(
        ws,
        ".gemini/skills/eidos",
        raw_frontmatter="---\nname: eidos\nmetadata:\n  author: broken\n---\n# Broken\n",
    )
    st_inv = check_plugin_version_status(ws)
    assert st_inv["status"] == "invalid"
    assert st_inv["skill_path"] == ".gemini/skills/eidos/SKILL.md"

    # 4. All copies up-to-date -> preserves canonical .agents/skills/eidos/SKILL.md on tie
    _write_skill(ws, ".cursor/skills/eidos", version=expected_ver, min_cli_version="0.41.0")
    _write_skill(ws, ".cursor/skills/eidos-plan", name="eidos-plan", version=expected_ver, min_cli_version="0.41.0")
    _write_skill(ws, ".gemini/skills/eidos", version=expected_ver, min_cli_version="0.41.0")
    st_ok = check_plugin_version_status(ws)
    assert st_ok["status"] == "up_to_date"
    assert st_ok["skill_path"] == ".agents/skills/eidos/SKILL.md"
    assert find_installed_eidos_skill(ws) == (ws / ".agents" / "skills" / "eidos" / "SKILL.md").resolve()

    # 5. Excluded dot-dirs (.git, .venv, .cache) and symlinked secondary client copies are skipped
    _write_skill(ws, ".git/skills/eidos", version="0.0.1")
    _write_skill(ws, ".venv/skills/eidos", version="0.0.1")
    _write_skill(ws, ".cache/skills/eidos", version="0.0.1")
    if os.name != "nt":
        outside_stale = tmp_path / "outside_stale"
        _write_skill(outside_stale, "eidos", version="0.0.1")
        (ws / ".windsurf" / "skills").mkdir(parents=True)
        (ws / ".windsurf" / "skills" / "eidos").symlink_to(outside_stale / "eidos")
    st_clean = check_plugin_version_status(ws)
    assert st_clean["status"] == "up_to_date"
    assert st_clean["skill_path"] == ".agents/skills/eidos/SKILL.md"


@pytest.mark.skipif(not _IS_POSIX_NON_ROOT, reason="Requires POSIX non-root chmod 000 enforcement")
def test_unreadable_dot_dirs_skipped_in_doctor_and_skill_discovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """chmod 000 dot-dirs (.secret, .agents, .agents/skills, .agents/skills/eidos) never crash doctor."""
    repo = tmp_path / "perm_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=False)
    monkeypatch.chdir(repo)

    secret = repo / ".secret"
    secret.mkdir()
    agents_dir = repo / ".agents"
    skills_dir = agents_dir / "skills"
    eidos_skill = skills_dir / "eidos"
    write_text(eidos_skill / "SKILL.md", "---\nmetadata:\n  version: '0.1.0'\n---\n")

    try:
        os.chmod(secret, 0o000)
        assert not _safe_is_dir(secret / "skills")
        assert not _safe_is_file(secret / "SKILL.md")
        assert _has_symlink_segment(repo, ".secret/skills") is True
        assert has_eidos_skills_lock_entry(secret) is False
        assert find_installed_eidos_skill(secret / "nested", resolve_git_root=False) is None

        # 1. chmod 000 .agents/skills/eidos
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
        cursor_skill = _write_skill(repo, ".cursor/skills/eidos")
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


def test_to_comparable_semver_semver_and_pep440_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """_to_comparable_semver preserves both SemVer 2.0.0 pre-release and PEP 440 pre/post/dev precedence."""
    # 1. SemVer 2.0.0 §11.4 official precedence order
    semver_chain = [
        "1.0.0-0.3.7",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.1",
        "1.0.0-beta.1.2",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-canary.1",
        "1.0.0-rc.1",
        "1.0.0-rc.1.2",
        "1.0.0-x.7.z.92",
        "1.0.0",
    ]
    sv_comp = [_to_comparable_semver(v) for v in semver_chain]
    assert all(c is not None for c in sv_comp)
    for i in range(len(sv_comp) - 1):
        left, right = sv_comp[i], sv_comp[i + 1]
        assert left is not None and right is not None
        assert compare_semver(left, right) == -1, (
            f"Expected {semver_chain[i]} ({left}) < {semver_chain[i + 1]} ({right})"
        )

    # 2. Full PEP 440 dev / pre / pre-post / final / post / next-patch precedence chain
    pep440_chain = [
        "1.0.0.dev0",
        "1.0.0.dev1",
        "1.0.0a0.dev1",
        "1.0.0a0",
        "1.0.0a0.post0",
        "1.0.0a0.post1",
        "1.0.0a1.dev1",
        "1.0.0a1",
        "1.0.0a1.post0.dev1",
        "1.0.0a1.post0",
        "1.0.0a1.post1.dev1",
        "1.0.0a1.post1",
        "1.0.0a1.post2",
        "1.0.0a2",
        "1.0.0b1",
        "1.0.0b1.post1",
        "1.0.0rc1",
        "1.0.0rc1.post1",
        "1.0.0",
        "1.0.0.post0.dev1",
        "1.0.0.post0",
        "1.0.0.post1.dev1",
        "1.0.0.post1",
        "1.0.0.post2",
        "1.0.1-0",
        "1.0.1.dev0",
        "1.0.1a0",
        "1.0.1",
    ]
    p_comp = [_to_comparable_semver(v) for v in pep440_chain]
    assert all(c is not None for c in p_comp)
    for i in range(len(p_comp) - 1):
        left, right = p_comp[i], p_comp[i + 1]
        assert left is not None and right is not None
        assert compare_semver(left, right) == -1, (
            f"Expected {pep440_chain[i]} ({left}) < {pep440_chain[i + 1]} ({right})"
        )

    # 3. Canonical equalities and invalid local metadata rejection
    assert _to_comparable_semver("1.0.0-alpha.1") == _to_comparable_semver("1.0.0-a1")
    assert _to_comparable_semver("1.0.0-a1") == _to_comparable_semver("1.0.0a01")
    assert _to_comparable_semver("1.0.0c1") == _to_comparable_semver("1.0.0rc1")
    assert _to_comparable_semver("0.29.1.dev1+g1234") == "0.29.1-dev.1"
    assert _to_comparable_semver("1.0.0a1+bad!chars") is None
    assert compare_semver(_to_comparable_semver("1.0.0-a.1") or "", _to_comparable_semver("1.0.0-a.beta") or "") == -1

    # 4. End-to-end check_cli_update_status with PEP 440 post-releases
    def _mock_urlopen(latest: str) -> Any:
        payload = json.dumps({"info": {"version": latest}}).encode("utf-8")
        return lambda _req, timeout=2.0: BytesIO(payload)

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen("1.0.0"))
    st1 = check_cli_update_status(current_version="1.0.0a1.post1", allow_network=True)
    assert st1["status"] == "update_available" and st1["update_available"] is True

    monkeypatch.setattr(urllib.request, "urlopen", _mock_urlopen("1.0.0.post1"))
    st2 = check_cli_update_status(current_version="1.0.0", allow_network=True)
    assert st2["status"] == "update_available" and st2["update_available"] is True


def test_get_cli_release_semver_never_leaks_sort_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_cli_release_semver returns display SemVer, never synthetic _to_comparable_semver sort tags."""
    import eidos
    from eidos.plugin.version import get_cli_release_semver

    cases = {
        "0.29.0.post1.dev2": "0.29.0",
        "0.29.0.post0.dev1": "0.29.0",
        "0.29.0a1.post1.dev2": "0.29.0",
        "0.29.0a1.dev2": "0.29.0-a.1",
        "0.29.0a1dev2": "0.29.0",
        "0.29.0a1-dev2": "0.29.0",
        "0.29.1.dev3": "0.29.0",
    }
    for raw_ver, expected in cases.items():
        monkeypatch.setattr(eidos, "__version__", raw_ver)
        got = get_cli_release_semver()
        assert got == expected, f"{raw_ver} -> {got!r} (expected {expected!r})"
        assert "pre-" not in got and "zdev" not in got and "0post" not in got


def test_remove_managed_block_preserves_remaining_targets_and_absent_target_noop(tmp_path: Path) -> None:
    """Pruning one target with content=None preserves sibling targets; removing an absent target is always an UNCHANGED no-op."""
    ws = tmp_path / "managed_block_ws"
    ws.mkdir()
    agents_md = ws / "AGENTS.md"
    upsert_managed_block(
        agents_md, "agents-md", "## Eidos Living Specifications\n", target="cursor", skills_dir=".agents/skills"
    )
    upsert_managed_block(
        agents_md, "agents-md", "## Eidos Living Specifications\n", target="claude", skills_dir=".claude/skills"
    )
    before_block = read_managed_block(agents_md, "agents-md")
    assert before_block is not None
    assert before_block.targets == {"claude": ".claude/skills", "cursor": ".agents/skills"}

    # 1. Direct remove_managed_block(..., content=None, remove_target="claude") preserves block + cursor target
    res = remove_managed_block(agents_md, "agents-md", remove_target="claude")
    assert res.status is BlockStatus.UPDATED
    assert res.targets == {"cursor": ".agents/skills"}
    assert agents_md.is_file()
    after_block = read_managed_block(agents_md, "agents-md")
    assert after_block is not None
    assert after_block.targets == {"cursor": ".agents/skills"}
    assert after_block.inner == before_block.inner
    assert after_block.sha == before_block.sha

    # Removing an absent target with content=None returns UNCHANGED without wiping block
    res_noop = remove_managed_block(agents_md, "agents-md", remove_target="windsurf")
    assert res_noop.status is BlockStatus.UNCHANGED
    assert res_noop.targets == {"cursor": ".agents/skills"}

    # 2. Hand-edited block with remaining targets and content=None returns MODIFIED (does not delete)
    ws_mod = tmp_path / "managed_block_mod_ws"
    ws_mod.mkdir()
    mod_agents = ws_mod / "AGENTS.md"
    upsert_managed_block(
        mod_agents, "agents-md", "## Eidos Living Specifications\n", target="cursor", skills_dir=".agents/skills"
    )
    upsert_managed_block(
        mod_agents, "agents-md", "## Eidos Living Specifications\n", target="claude", skills_dir=".claude/skills"
    )
    mod_agents.write_text(
        mod_agents.read_text(encoding="utf-8").replace("Living Specifications", "Hand-Edited Specs"),
        encoding="utf-8",
    )
    res_mod = remove_managed_block(mod_agents, "agents-md", remove_target="claude")
    assert res_mod.status is BlockStatus.MODIFIED
    assert mod_agents.is_file()
    assert "Hand-Edited Specs" in mod_agents.read_text(encoding="utf-8")

    # 3. Hand-edited block + absent remove_target + renderer callable -> UNCHANGED, file untouched
    edited_md = tmp_path / "EDITED_ABSENT.md"
    upsert_managed_block(
        edited_md,
        "agents-md",
        "Original managed content.\n",
        target="cursor",
        skills_dir=".agents/skills",
        root=tmp_path,
    )
    edited_text = edited_md.read_text(encoding="utf-8").replace("Original managed content.", "Hand-edited content.")
    edited_md.write_text(edited_text, encoding="utf-8")

    res_absent = remove_managed_block(
        edited_md,
        "agents-md",
        content=lambda _t: "Should never overwrite!\n",
        remove_target="claude",
        root=tmp_path,
    )
    assert res_absent.status is BlockStatus.UNCHANGED
    assert edited_md.read_text(encoding="utf-8") == edited_text

    # 4. Clean block + absent remove_target + different renderer -> still UNCHANGED, file NOT rewritten
    clean_md = tmp_path / "CLEAN_ABSENT.md"
    upsert_managed_block(
        clean_md,
        "agents-md",
        "V1 managed content.\n",
        target="cursor",
        skills_dir=".agents/skills",
        root=tmp_path,
    )
    v1_bytes = clean_md.read_bytes()
    res_clean_absent = remove_managed_block(
        clean_md,
        "agents-md",
        content=lambda _t: "V2 rewritten content!\n",
        remove_target="windsurf",
        root=tmp_path,
    )
    assert res_clean_absent.status is BlockStatus.UNCHANGED
    assert clean_md.read_bytes() == v1_bytes


def test_remove_managed_block_protects_hand_edited_content_on_full_removal(tmp_path: Path) -> None:
    """remove_managed_block(..., force=False) returns MODIFIED and preserves hand-edited content instead of unlinking."""
    agents_md = tmp_path / "AGENTS.md"
    upsert_managed_block(agents_md, "agents-md", "orig\n", target="claude", skills_dir=".claude/skills")
    edited = agents_md.read_text(encoding="utf-8").replace("orig\n", "HAND EDIT\n")
    agents_md.write_text(edited, encoding="utf-8")

    # Last-target removal with force=False must refuse and preserve the file
    res_last = remove_managed_block(agents_md, "agents-md", remove_target="claude", force=False)
    assert res_last.status is BlockStatus.MODIFIED
    assert agents_md.is_file()
    assert agents_md.read_text(encoding="utf-8") == edited

    # Direct full removal with force=False must also refuse and preserve the file
    res_direct = remove_managed_block(agents_md, "agents-md", force=False)
    assert res_direct.status is BlockStatus.MODIFIED
    assert agents_md.is_file()
    assert "HAND EDIT" in agents_md.read_text(encoding="utf-8")

    # Non-matching target removal remains a no-op (UNCHANGED)
    res_noop = remove_managed_block(agents_md, "agents-md", remove_target="cursor", force=False)
    assert res_noop.status is BlockStatus.UNCHANGED
    assert agents_md.read_text(encoding="utf-8") == edited

    # Missing sha256 header is treated as hand-edited when force=False
    no_sha_path = tmp_path / "NO_SHA_AGENTS.md"
    no_sha_text = "<!-- eidos:begin agents-md -->\ncustom manual content\n<!-- eidos:end agents-md -->\n"
    write_text(no_sha_path, no_sha_text)
    res_no_sha = remove_managed_block(no_sha_path, "agents-md", force=False)
    assert res_no_sha.status is BlockStatus.MODIFIED
    assert no_sha_path.read_text(encoding="utf-8") == no_sha_text

    # Explicit force=True removes the hand-edited block and unlinks when empty
    res_forced = remove_managed_block(agents_md, "agents-md", remove_target="claude", force=True)
    assert res_forced.status is BlockStatus.REMOVED
    assert not agents_md.exists()

    # Unmodified single-target block still removes cleanly with force=False
    clean_md = tmp_path / "CLEAN_AGENTS.md"
    upsert_managed_block(clean_md, "agents-md", "orig\n", target="claude", skills_dir=".claude/skills")
    res_clean = remove_managed_block(clean_md, "agents-md", remove_target="claude", force=False)
    assert res_clean.status is BlockStatus.REMOVED
    assert not clean_md.exists()

    # Pruning one of two targets with static string content updates cleanly
    two_tgt = tmp_path / "TWO_TGT_AGENTS.md"
    upsert_managed_block(two_tgt, "agents-md", "orig\n", target="claude", skills_dir=".claude/skills")
    upsert_managed_block(two_tgt, "agents-md", "orig\n", target="cursor", skills_dir=".cursor/skills")
    res_static = remove_managed_block(two_tgt, "agents-md", content="pruned\n", remove_target="claude", force=False)
    assert res_static.status is BlockStatus.UPDATED
    assert res_static.targets == {"cursor": ".cursor/skills"}
    assert "pruned\n" in two_tgt.read_text(encoding="utf-8")


def test_managed_block_masks_indented_and_list_fences_and_preserves_multicomment_text(tmp_path: Path) -> None:
    """List-nested fences, 4-space indented code blocks, and multi-comment begin lines never corrupt user docs."""
    assert _mask_fenced_code_blocks("") == ""

    # 1. 4-space list-nested fenced example is preserved intact on upsert_managed_block and eidos init --force
    list_doc = (
        "# Team Guide\n\n"
        "- Example:\n\n"
        "    ```html\n"
        "    <!-- eidos:begin agents-md -->\n"
        "    example\n"
        "    <!-- eidos:end agents-md -->\n"
        "    <!-- eidos:agents-md off -->\n"
        "    ```\n"
    )
    masked_list = _mask_fenced_code_blocks(list_doc)
    assert len(masked_list) == len(list_doc)
    assert "eidos:begin" not in masked_list
    assert "eidos:agents-md off" not in masked_list

    agents_md = write_text(tmp_path / "list_repo" / "AGENTS.md", list_doc)
    assert is_managed_block_opted_out(agents_md, "agents-md") is False
    assert find_managed_block(list_doc, "agents-md") is None

    res = upsert_managed_block(agents_md, "agents-md", "managed rules\n", force=True)
    assert res.status is BlockStatus.APPENDED
    updated_text = agents_md.read_text(encoding="utf-8")
    assert updated_text.startswith(list_doc)
    parsed = find_managed_block(updated_text, "agents-md")
    assert parsed is not None
    assert parsed.inner == "managed rules\n"

    # End-to-end eidos init --force + eidos doctor on repo with list-nested fence example
    doc_repo = init_git_repo(tmp_path / "doctor_list_repo")
    write_text(doc_repo / "AGENTS.md", list_doc)
    _write_skill(doc_repo, ".agents/skills/eidos", version=get_bundled_plugin_version(), min_cli_version="0.41.0")
    res_init = runner.invoke(app, ["init", str(doc_repo), "--title", "List Fence App", "--force"])
    assert res_init.exit_code == 0, res_init.output
    assert (doc_repo / "AGENTS.md").read_text(encoding="utf-8").startswith(list_doc)
    res_doc = runner.invoke(app, ["doctor", "--path", str(doc_repo), "--json"])
    assert res_doc.exit_code == 0, res_doc.output
    assert _parse_json(res_doc)["checks"]["agents_md"]["status"] == "valid"

    # 2. 4-space indented and tab-indented code blocks are masked and ignored as markers
    indented_doc = (
        "# Notes\n\n"
        "    <!-- eidos:begin agents-md -->\n"
        "    indented body\n"
        "    <!-- eidos:end agents-md -->\n\n"
        "\t<!-- eidos:agents-md off -->\n"
    )
    assert len(_mask_fenced_code_blocks(indented_doc)) == len(indented_doc)
    assert find_managed_block(indented_doc, "agents-md") is None
    indented_path = write_text(tmp_path / "indented_agents.md", indented_doc)
    assert is_managed_block_opted_out(indented_path, "agents-md") is False
    res_ind = upsert_managed_block(indented_path, "agents-md", "real rules\n", force=True)
    assert res_ind.status is BlockStatus.APPENDED
    assert indented_path.read_text(encoding="utf-8").startswith(indented_doc)

    # 4-space indented marker without preceding blank line is also rejected by <=3-space rule
    lazy_indented = "Paragraph\n    <!-- eidos:begin agents-md -->\n    body\n    <!-- eidos:end agents-md -->\n"
    assert find_managed_block(lazy_indented, "agents-md") is None

    # <=3 spaces indentation still works as a real top-level managed block
    three_space = write_text(
        tmp_path / "three_space.md",
        "   <!-- eidos:begin agents-md sha256:000000000000 -->\nold\n   <!-- eidos:end agents-md -->\n",
    )
    res_3sp = upsert_managed_block(three_space, "agents-md", "fresh\n", force=True)
    assert res_3sp.status is BlockStatus.UPDATED
    assert "fresh\n" in three_space.read_text(encoding="utf-8")

    # 3. Multi-comment begin line must never swallow inline user text across the first '-->'
    multi_comment_with_end = (
        "<!-- eidos:begin agents-md --> KEEP THIS USER TEXT <!-- user comment -->\n"
        "inner\n"
        "<!-- eidos:end agents-md -->\n"
    )
    mc_path = write_text(tmp_path / "multi_comment.md", multi_comment_with_end)
    res_mc = upsert_managed_block(mc_path, "agents-md", "rules\n", force=True)
    assert res_mc.status is BlockStatus.MALFORMED
    assert "KEEP THIS USER TEXT" in mc_path.read_text(encoding="utf-8")

    multi_comment_only = "<!-- eidos:begin agents-md --> KEEP THIS USER TEXT <!-- user comment -->\n"
    mc_only_path = write_text(tmp_path / "multi_comment_only.md", multi_comment_only)
    res_mc_only = upsert_managed_block(mc_only_path, "agents-md", "rules\n", force=True)
    assert res_mc_only.status is BlockStatus.APPENDED
    assert "KEEP THIS USER TEXT" in mc_only_path.read_text(encoding="utf-8")

    # 4. CRLF preservation with list-nested fence and no trailing newline on final line
    crlf_doc = "- Ex:\r\n\r\n    ```html\r\n    <!-- eidos:begin agents-md -->\r\n    ```\r\nTrailing"
    masked_crlf = _mask_fenced_code_blocks(crlf_doc)
    assert len(masked_crlf) == len(crlf_doc)
    assert masked_crlf.endswith("\r\nTrailing")

    # 5. CLAUDE.md @AGENTS.md inside 4-space indented or list-nested fence is not treated as an active import
    claude_ws = tmp_path / "claude_indented_ws"
    write_text(
        claude_ws / "CLAUDE.md",
        "# Claude\n\n- Example:\n\n    ```markdown\n    @AGENTS.md\n    ```\n\n    @AGENTS.md\n",
    )
    res_cl = project_claude_import_block(claude_ws)
    assert res_cl is not None and res_cl.status is BlockStatus.APPENDED
    assert "<!-- eidos:begin claude-import" in (claude_ws / "CLAUDE.md").read_text(encoding="utf-8")


def test_unclosed_fence_in_agents_md_and_claude_md_refuses_duplication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """EOF inside unclosed backtick/tilde fence returns BlockStatus.MALFORMED without duplicating blocks."""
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
    repo = init_git_repo(tmp_path / "fence_repo")
    broken_agents = "# Notes\n\n```bash\necho hi\n"
    broken_claude = "# Claude Notes\n\n~~~bash\necho hi\n"
    write_text(repo / "AGENTS.md", broken_agents)
    write_text(repo / "CLAUDE.md", broken_claude)
    monkeypatch.chdir(repo)

    res_init1 = runner.invoke(app, ["init", "--title", "Fence Repo"])
    assert res_init1.exit_code == 0, res_init1.output
    res_init2 = runner.invoke(app, ["init", "--force", "--title", "Fence Repo"])
    assert res_init2.exit_code == 0, res_init2.output
    assert (repo / "AGENTS.md").read_text(encoding="utf-8") == broken_agents
    assert (repo / "CLAUDE.md").read_text(encoding="utf-8") == broken_claude

    _write_skill(repo)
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
        p = write_text(tmp_path / name, valid_text)
        r_add = upsert_managed_block(p, "agents-md", "rules\n", root=tmp_path)
        assert r_add.status is BlockStatus.APPENDED, f"{name}: {r_add}"
        r_idem = upsert_managed_block(p, "agents-md", "rules\n", root=tmp_path)
        assert r_idem.status is BlockStatus.UNCHANGED
        parsed = read_managed_block(p, "agents-md")
        assert parsed is not None and parsed.inner == "rules\n"


def test_agents_md_and_claude_md_non_utf8_and_directory_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Non-UTF-8 or directory AGENTS.md/CLAUDE.md return MALFORMED/SKIPPED warnings instead of crashing eidos init."""
    # 1. Windows-1252 non-UTF-8 AGENTS.md -> MALFORMED + eidos init succeeds with warning & intact bytes
    cp_repo = tmp_path / "cp1252_repo"
    cp_repo.mkdir()
    raw_cp1252 = b"# Agents \x97 cp1252\n"
    (cp_repo / "AGENTS.md").write_bytes(raw_cp1252)

    res_ag = project_agents_md_block(cp_repo)
    assert res_ag is not None
    assert res_ag.status is BlockStatus.MALFORMED
    assert "UTF-8" in res_ag.detail
    assert (cp_repo / "AGENTS.md").read_bytes() == raw_cp1252

    res_init_cp = runner.invoke(app, ["init", str(cp_repo), "--title", "CP1252 App"])
    assert res_init_cp.exit_code == 0, res_init_cp.output
    assert "AGENTS.md block not updated" in res_init_cp.output
    assert (cp_repo / "eidos" / "system.md").is_file()
    assert (cp_repo / "AGENTS.md").read_bytes() == raw_cp1252

    # 2. Non-UTF-8 CLAUDE.md -> MALFORMED + eidos init succeeds with warning
    cl_cp_repo = tmp_path / "claude_cp1252_repo"
    cl_cp_repo.mkdir()
    (cl_cp_repo / "CLAUDE.md").write_bytes(raw_cp1252)
    res_cl = project_claude_import_block(cl_cp_repo)
    assert res_cl is not None
    assert res_cl.status is BlockStatus.MALFORMED
    assert "UTF-8" in res_cl.detail

    res_init_cl = runner.invoke(app, ["init", str(cl_cp_repo), "--title", "Claude CP1252"])
    assert res_init_cl.exit_code == 0, res_init_cl.output
    assert "CLAUDE.md block not updated" in res_init_cl.output

    # 3. Directory AGENTS.md and directory CLAUDE.md -> SKIPPED + eidos init succeeds with warnings
    dir_repo = tmp_path / "dir_onboarding_repo"
    (dir_repo / "AGENTS.md").mkdir(parents=True)
    (dir_repo / "CLAUDE.md").mkdir(parents=True)
    res_dir_ag = project_agents_md_block(dir_repo)
    assert res_dir_ag is not None and res_dir_ag.status is BlockStatus.SKIPPED
    assert "directory" in res_dir_ag.detail
    res_dir_cl = project_claude_import_block(dir_repo)
    assert res_dir_cl is not None and res_dir_cl.status is BlockStatus.SKIPPED
    assert "directory" in res_dir_cl.detail

    res_init_dir = runner.invoke(app, ["init", str(dir_repo), "--title", "Dir Onboarding"])
    assert res_init_dir.exit_code == 0, res_init_dir.output
    assert "AGENTS.md block not updated" in res_init_dir.output
    assert "CLAUDE.md block not updated" in res_init_dir.output

    # 4. TOCTOU race guards when upsert_managed_block raises IsADirectoryError or UnicodeDecodeError
    race_repo = tmp_path / "race_repo"
    race_repo.mkdir()

    def _raise_is_dir(*_args: object, **_kwargs: object) -> object:
        raise IsADirectoryError("became a directory")

    def _raise_unicode(*_args: object, **_kwargs: object) -> object:
        raise UnicodeDecodeError("utf-8", b"\x97", 0, 1, "invalid start byte")

    monkeypatch.setattr(agents_md_mod, "upsert_managed_block", _raise_is_dir)
    res_race_ag_dir = project_agents_md_block(race_repo)
    assert res_race_ag_dir is not None and res_race_ag_dir.status is BlockStatus.SKIPPED
    res_race_cl_dir = project_claude_import_block(race_repo)
    assert res_race_cl_dir is not None and res_race_cl_dir.status is BlockStatus.SKIPPED

    monkeypatch.setattr(agents_md_mod, "upsert_managed_block", _raise_unicode)
    res_race_ag_uni = project_agents_md_block(race_repo)
    assert res_race_ag_uni is not None and res_race_ag_uni.status is BlockStatus.MALFORMED
    res_race_cl_uni = project_claude_import_block(race_repo)
    assert res_race_cl_uni is not None and res_race_cl_uni.status is BlockStatus.MALFORMED


# ---------------------------------------------------------------------------
# Section 2: Lifecycle — Initializer, scaffolder, design engine & blueprint discovery
# ---------------------------------------------------------------------------


def test_initializer_prevalidates_in_memory_and_rolls_back_on_validation_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """init_repository rejects invalid titles in-memory with zero disk writes and rolls back newly created files on failure."""
    # 1. Invalid raw HTML in title fails in-memory with zero disk writes
    bad_repo = tmp_path / "bad_title_repo"
    bad_repo.mkdir()
    ok, msg, created = init_repository(bad_repo, title="My App <Beta>")
    assert ok is False
    assert "raw_html" in msg
    assert created == []
    assert not (bad_repo / "eidos").exists()

    # Subsequent init without --force succeeds cleanly
    ok_retry, _msg_retry, created_retry = init_repository(bad_repo, title="My App Beta")
    assert ok_retry is True
    assert (bad_repo / "eidos" / "system.md").is_file()
    assert created_retry

    # 2. Invalid dialect syntax (wikilink) via CLI also writes zero eidos/ or AGENTS.md files
    cli_bad = tmp_path / "cli_bad_title"
    cli_bad.mkdir()
    res_bad = runner.invoke(app, ["init", str(cli_bad), "--title", "My App [[Wiki]]"])
    assert res_bad.exit_code == 1
    assert not (cli_bad / "eidos").exists()
    assert not (cli_bad / "AGENTS.md").exists()

    # 3. Post-write validate_directory failure rolls back newly created skeleton and .cache on fresh repo
    rb_repo = tmp_path / "rollback_fresh"
    rb_repo.mkdir()

    def _fake_dirty_report(self: SpecValidator, directory: Path, **_kw: object) -> ValidationReport:
        cache_dir = directory / ".cache" / "sub"
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "temp.db").write_bytes(b"x")
        return ValidationReport(
            schema_errors={"system.md": ["synthetic validation error"]},
            broken_references=["SYS-MISSING"],
        )

    monkeypatch.setattr(SpecValidator, "validate_directory", _fake_dirty_report)
    ok_rb, msg_rb, created_rb = init_repository(rb_repo, title="Fresh Rollback")
    assert ok_rb is False
    assert "synthetic validation error" in msg_rb
    assert "Broken ref: SYS-MISSING" in msg_rb
    assert created_rb == []
    assert not (rb_repo / "eidos").exists()

    # 4. Rollback under --force preserves pre-existing user files while removing newly created skeleton artifacts
    existing_repo = tmp_path / "rollback_existing"
    existing_eidos = existing_repo / "eidos"
    user_spec = write_text(existing_eidos / "system.md", "# Pre-existing broken file\n")
    ok_force_rb, _msg_f, created_f = init_repository(existing_repo, force=True)
    assert ok_force_rb is False
    assert created_f == []
    assert user_spec.read_text(encoding="utf-8") == "# Pre-existing broken file\n"
    assert not (existing_eidos / "policies" / ".gitkeep").exists()
    assert not (existing_eidos / ".gitignore").exists()


def test_create_spec_duplicate_id_and_empty_system_placeholder(tmp_path: Path) -> None:
    """create_spec overwrites empty system.md placeholders and rejects duplicate entity IDs across all types."""
    # 1. Bare init_repository creates 0-byte system.md; create_spec("system", ...) must succeed
    ws = tmp_path / "bare_init_ws"
    ok, _msg, _created = init_repository(ws)
    assert ok is True
    eidos_dir = ws / "eidos"
    sys_file = eidos_dir / "system.md"
    assert sys_file.is_file() and sys_file.stat().st_size == 0

    created_sys = create_spec(eidos_dir, "system", "SYS-APP", "My App")
    assert created_sys == sys_file
    assert parse_spec_file(sys_file).doc_id == "SYS-APP"

    # Once populated, create_spec("system", ...) must raise FileExistsError (both same ID and different ID)
    with pytest.raises(FileExistsError):
        create_spec(eidos_dir, "system", "SYS-APP", "Duplicate App")
    with pytest.raises(FileExistsError):
        create_spec(eidos_dir, "system", "SYS-OTHER", "Other App")
    assert parse_spec_file(sys_file).doc_id == "SYS-APP"

    # Whitespace-only placeholder system.md is also replaceable, while prose-only system.md is protected
    ws_blank = tmp_path / "blank_sys_ws"
    write_text(ws_blank / "eidos" / "system.md", "   \n\t\n")
    create_spec(ws_blank / "eidos", "system", "SYS-BLANK", "Blank Replaced")
    assert parse_spec_file(ws_blank / "eidos" / "system.md").doc_id == "SYS-BLANK"

    ws_prose = tmp_path / "prose_sys_ws"
    write_text(ws_prose / "eidos" / "system.md", "# User Notes\nDo not overwrite.\n")
    with pytest.raises(FileExistsError):
        create_spec(ws_prose / "eidos", "system", "SYS-PROSE", "Should Fail")
    assert "Do not overwrite." in (ws_prose / "eidos" / "system.md").read_text(encoding="utf-8")

    # 2. Duplicate entity IDs rejected across distinct target paths (screens across clients, components, UI components)
    create_spec(eidos_dir, "design-system", "DS-MAIN", "Main Design")
    create_spec(eidos_dir, "design-system", "DS-ALT", "Alt Design")
    create_spec(eidos_dir, "client", "CLT-WEB", "Web Client")
    create_spec(eidos_dir, "client", "CLT-MOBILE", "Mobile Client")

    create_spec(eidos_dir, "screen", "SCR-LOGIN", "Web Login", client="web")
    with pytest.raises(FileExistsError, match="SCR-LOGIN"):
        create_spec(eidos_dir, "screen", "SCR-LOGIN", "Mobile Login", client="mobile")
    with pytest.raises(FileExistsError, match="SCR-LOGIN"):
        create_spec(eidos_dir, "screen", "scr-login", "Lowercase Dup", client="mobile")

    create_spec(eidos_dir, "ui-component", "UIC-BTN", "Main Button", design_system="DS-MAIN")
    with pytest.raises(FileExistsError, match="UIC-BTN"):
        create_spec(eidos_dir, "ui-component", "UIC-BTN", "Alt Button", design_system="DS-ALT")

    write_text(
        eidos_dir / "architecture" / "components" / "custom-auth-file.md",
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-APP\nstatus: active\nsource_path: src\n---\n# Auth\n",
    )
    with pytest.raises(FileExistsError, match="CMP-AUTH"):
        create_spec(eidos_dir, "component", "CMP-AUTH", "Auth Duplicate")


def test_scaffolder_skips_deprecated_retired_parents_and_validates_parent_existence(tmp_path: Path) -> None:
    """create_spec ignores deprecated/retired specs when auto-picking parents and warns/rejects nonexistent parents."""
    repo = tmp_path / "scaf_parent_repo"
    init_repository(repo, title="Demo App")
    eidos_dir = repo / "eidos"

    # 1. Nonexistent parents: require_existing_parent=True raises ValueError with zero disk writes;
    #    require_existing_parent=False emits UserWarning while keeping backward compatibility.
    for kind, sid, expected_parent in (
        ("capability", "CAP-CHECKOUT", "DOM-DEMO-APP"),
        ("component", "CMP-BILLING", "CNT-DEMO-APP"),
        ("contract", "CTR-BILLING", "CNT-DEMO-APP"),
        ("client", "CLT-WEB", "DS-DEMO-APP"),
        ("ui-component", "UIC-BTN", "DS-DEMO-APP"),
    ):
        with pytest.raises(ValueError, match=expected_parent):
            create_spec(eidos_dir, kind, sid, f"Test {kind}", require_existing_parent=True)

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            created_p = create_spec(eidos_dir, kind, sid, f"Test {kind}")
        assert any(expected_parent in str(w.message) for w in caught), f"Expected missing-parent warning for {kind}"
        assert created_p.is_file()
        created_p.unlink()

    # 2. Retired-only matching fallback parent is also flagged (warn or ValueError under require_existing_parent=True)
    retired_dom = create_spec(eidos_dir, "domain", "DOM-DEMO-APP", "Retired Demo Domain")
    _set_spec_status(retired_dom, "retired")
    with pytest.raises(ValueError, match="retired"):
        create_spec(eidos_dir, "capability", "CAP-RETIRED-PARENT", "Retired Parent Cap", require_existing_parent=True)
    with warnings.catch_warnings(record=True) as caught_ret:
        warnings.simplefilter("always")
        cap_ret = create_spec(eidos_dir, "capability", "CAP-RETIRED-PARENT", "Retired Parent Cap")
    assert any("retired" in str(w.message) for w in caught_ret)
    cap_ret.unlink()

    # 3. Auto-picking skips alphabetically earlier deprecated/retired specs and selects active parents cleanly
    dep_dom = create_spec(eidos_dir, "domain", "DOM-AAA-OLD", "Old Domain")
    _set_spec_status(dep_dom, "deprecated")
    live_dom = create_spec(eidos_dir, "domain", "DOM-ZZZ-LIVE", "Live Domain")
    _set_spec_status(live_dom, "active")

    ret_cnt = create_spec(eidos_dir, "container", "CNT-AAA-OLD", "Old Container")
    _set_spec_status(ret_cnt, "retired")
    live_cnt = create_spec(eidos_dir, "container", "CNT-ZZZ-LIVE", "Live Container")
    _set_spec_status(live_cnt, "active")

    dep_ds = create_spec(eidos_dir, "design-system", "DS-AAA-OLD", "Old Design System")
    _set_spec_status(dep_ds, "deprecated")
    live_ds = create_spec(eidos_dir, "design-system", "DS-ZZZ-LIVE", "Live Design System")
    _set_spec_status(live_ds, "active")

    ret_per = create_spec(eidos_dir, "persona", "PER-AAA-OLD", "Old Persona")
    _set_spec_status(ret_per, "retired")
    live_per = create_spec(eidos_dir, "persona", "PER-ZZZ-LIVE", "Live Persona")
    _set_spec_status(live_per, "active")

    with warnings.catch_warnings(record=True) as clean_warns:
        warnings.simplefilter("always")
        arch_p = create_spec(eidos_dir, "architecture", "ARCH-DEMO", "Demo Arch", require_existing_parent=True)
        cap_p = create_spec(eidos_dir, "capability", "CAP-LIVE", "Live Cap", require_existing_parent=True)
        cmp_p = create_spec(eidos_dir, "component", "CMP-LIVE", "Live Comp", require_existing_parent=True)
        ctr_p = create_spec(eidos_dir, "contract", "CTR-LIVE", "Live Contract", require_existing_parent=True)
        clt_p = create_spec(eidos_dir, "client", "CLT-LIVE", "Live Client", require_existing_parent=True)
        uic_p = create_spec(eidos_dir, "ui-component", "UIC-LIVE", "Live Button", require_existing_parent=True)
    assert clean_warns == []
    assert parse_spec_file(arch_p).frontmatter["c4_context"]["actors"] == ["PER-ZZZ-LIVE"]
    assert parse_spec_file(cap_p).frontmatter["domain"] == "DOM-ZZZ-LIVE"
    assert parse_spec_file(cap_p).frontmatter["technical"]["containers"] == ["CNT-ZZZ-LIVE"]
    assert parse_spec_file(cap_p).frontmatter["business"]["personas"] == ["PER-ZZZ-LIVE"]
    assert parse_spec_file(cmp_p).frontmatter["container"] == "CNT-ZZZ-LIVE"
    assert parse_spec_file(ctr_p).frontmatter["container"] == "CNT-ZZZ-LIVE"
    assert parse_spec_file(clt_p).frontmatter["design_system"] == "DS-ZZZ-LIVE"
    assert parse_spec_file(uic_p).frontmatter["design_system"] == "DS-ZZZ-LIVE"

    # Duplicate-ID collision still catches deprecated/retired existing IDs
    with pytest.raises(FileExistsError, match="DOM-AAA-OLD"):
        create_spec(eidos_dir, "domain", "DOM-AAA-OLD", "Duplicate Old Domain")

    # Boundary validation: unknown type, memory type, empty --design-system, and missing list_specs dir
    with pytest.raises(ValueError, match="Unknown specification type"):
        create_spec(eidos_dir, "bogus-type", "BOG-1", "Bogus")
    with pytest.raises(ValueError, match="eidos memory add"):
        create_spec(eidos_dir, "memory", "MEM-1", "Memory")
    with pytest.raises(ValueError, match="Invalid --design-system"):
        create_spec(eidos_dir, "client", "CLT-EMPTY-DS", "Empty DS", design_system="   ")
    assert list_specs(tmp_path / "missing_eidos_dir") == []


def test_design_engine_preserves_prefixed_and_mixed_case_parent_dirs(tmp_path: Path) -> None:
    """Existing ds-/clt- and mixed-case parent folder names are preserved for both ID and .md path refs."""
    ws = tmp_path / "design_case_ws"
    eidos_dir = write_minimal_eidos(ws, system_id="SYS-DEMO", title="Demo System")

    # 1. Existing prefixed directories: clt-web/client.md and ds-core/system.md
    write_text(
        eidos_dir / "design" / "clients" / "clt-web" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\nplatform: web\ndesign_system: DS-CORE\n---\n# Web Client\n",
    )
    write_text(
        eidos_dir / "design" / "systems" / "ds-core" / "system.md",
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core DS\nstatus: active\ntokens:\n  spec_format: w3c_design_tokens\n  manifest: tokens.json\n---\n# Core DS\n",
    )

    scr_from_path = create_spec(
        eidos_dir,
        "screen",
        "SCR-LOGIN",
        "Login Screen",
        client="eidos/design/clients/clt-web/client.md",
    )
    assert scr_from_path == eidos_dir / "design" / "clients" / "clt-web" / "screens" / "login.md"

    uic_from_path = create_spec(
        eidos_dir,
        "ui-component",
        "UIC-BUTTON",
        "Button",
        design_system="eidos/design/systems/ds-core/system.md",
    )
    assert uic_from_path == eidos_dir / "design" / "systems" / "ds-core" / "components" / "button.md"
    assert parse_spec_file(uic_from_path).frontmatter["design_system"] == "DS-CORE"

    # 2. Existing mixed-case directories: WebPortal/system.md and WebPortal/client.md
    write_text(
        eidos_dir / "design" / "systems" / "WebPortal" / "system.md",
        "---\ntype: design/system\nid: DS-WEB-PORTAL\ntitle: WebPortal DS\nstatus: active\ntokens:\n  spec_format: w3c_design_tokens\n  manifest: tokens.json\n---\n# WebPortal DS\n",
    )
    write_text(
        eidos_dir / "design" / "clients" / "WebPortal" / "client.md",
        "---\ntype: design/client\nid: CLT-WEB-PORTAL\ntitle: WebPortal Client\nstatus: active\nplatform: web\ndesign_system: DS-WEB-PORTAL\n---\n# WebPortal Client\n",
    )

    uic_by_id = create_spec(eidos_dir, "ui-component", "UIC-CARD", "Card", design_system="DS-WEB-PORTAL")
    assert uic_by_id == eidos_dir / "design" / "systems" / "WebPortal" / "components" / "card.md"

    uic_by_path = create_spec(
        eidos_dir,
        "ui-component",
        "UIC-MODAL",
        "Modal",
        design_system="eidos/design/systems/WebPortal/system.md",
    )
    assert uic_by_path == eidos_dir / "design" / "systems" / "WebPortal" / "components" / "modal.md"

    scr_by_id = create_spec(eidos_dir, "screen", "SCR-HOME", "Home", client="CLT-WEB-PORTAL")
    assert scr_by_id == eidos_dir / "design" / "clients" / "WebPortal" / "screens" / "home.md"

    scr_by_path = create_spec(
        eidos_dir,
        "screen",
        "SCR-SETTINGS",
        "Settings",
        client="eidos/design/clients/WebPortal/client.md",
    )
    assert scr_by_path == eidos_dir / "design" / "clients" / "WebPortal" / "screens" / "settings.md"

    # 3. Brand-new non-existent slugs are still lowercased
    new_scr = create_spec(eidos_dir, "screen", "SCR-FEED", "Feed", client="CLT-IOS-APP")
    assert new_scr == eidos_dir / "design" / "clients" / "ios-app" / "screens" / "feed.md"


def test_is_source_path_mapped_dot_covers_subdirs_and_deduplicates_openapi(tmp_path: Path) -> None:
    """source_path='.' covers subdirectories, deduplicates OpenAPI vs rest_http, and yields unmapped_code_roots=[]."""
    assert _is_source_path_mapped("cmd/server", ["."]) is True
    assert _is_source_path_mapped("internal/handlers", ["./"]) is True
    assert _is_source_path_mapped("app/api.py", ["."]) is True
    assert _is_source_path_mapped("cmd/server", []) is False

    # Root Go repo with source_path: '.' + root openapi.yaml + HTTP handler in handlers/
    go_repo = tmp_path / "go_root_service"
    write_text(go_repo / "go.mod", "module example.com/orders\n\ngo 1.22\n")
    write_text(go_repo / "openapi.yaml", "openapi: 3.1.0\ninfo:\n  title: Orders\n  version: 1.0.0\npaths: {}\n")
    write_text(
        go_repo / "handlers" / "orders.go",
        'package handlers\n\nimport "net/http"\n\nfunc Register(mux *http.ServeMux) {\n'
        '    mux.HandleFunc("GET /api/orders", func(w http.ResponseWriter, r *http.Request) {})\n'
        "}\n",
    )
    eidos_dir = write_minimal_eidos(go_repo, system_id="SYS-ORDERS", title="Orders")
    write_text(
        eidos_dir / "architecture" / "containers" / "orders.md",
        "---\n"
        "type: tech/container\n"
        "id: CNT-ORDERS\n"
        "title: Orders Service\n"
        "status: active\n"
        "container_type: service\n"
        'source_path: "."\n'
        "---\n"
        "# Orders Service\n",
    )

    bp = discover_repository_blueprint(go_repo, eidos_dir=eidos_dir)
    assert bp["unmapped_code_roots"] == []
    protocols = [c["protocol"] for c in bp["contracts"]]
    assert "openapi" in protocols
    assert "rest_http" not in protocols


def test_blueprint_discovery_manifest_hygiene(tmp_path: Path) -> None:
    """discover_repository_blueprint skips tool-only pyproject.toml & commented Cargo.toml and strips Go /vN suffixes."""
    repo = tmp_path / "manifest_hygiene"
    repo.mkdir()

    # 1. Tool-only, workspace-only, empty-[project], and malformed pyproject.toml must NOT emit containers
    write_text(
        repo / "pyproject.toml",
        '[tool.ruff]\nline-length = 120\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    )
    write_text(repo / "tools" / "uv_ws" / "pyproject.toml", '[tool.uv.workspace]\nmembers = ["services/*"]\n')
    write_text(repo / "tools" / "empty_proj" / "pyproject.toml", "[project]\n")
    write_text(repo / "tools" / "broken_toml" / "pyproject.toml", "[project\nname = 'bad'\n")

    # Real Poetry package without [project] IS still discovered
    write_text(
        repo / "services" / "poetry-api" / "pyproject.toml",
        '[tool.poetry]\nname = "poetry-api"\n[tool.poetry.dependencies]\nfastapi = "^0.115"\n',
    )

    # 2. Commented '# [package]', [workspace.package], and malformed Cargo.toml must NOT emit containers
    ws_rs = repo / "services" / "svc-rs"
    write_text(
        ws_rs / "Cargo.toml",
        '[workspace]\n# [package]\n# name = "phantom"\nmembers = ["crates/real"]\n[workspace.package]\nversion = "1.0.0"\n',
    )
    write_text(repo / "services" / "broken-rs" / "Cargo.toml", "[package\nname = broken\n")

    real_rs = ws_rs / "crates" / "real"
    write_text(real_rs / "src" / "lib.rs", "pub fn ping() {}\n")
    write_text(real_rs / "Cargo.toml", '[package]\nname = "orders-rs"\nversion = "0.1.0"\n')

    # 3. Go modules with /v2+ major version paths strip trailing /v\d+ segment (preserving hyphenated names like v2-gateway)
    write_text(repo / "services" / "orders-go" / "go.mod", "module github.com/acme/orders/v2\n\ngo 1.22\n")
    write_text(repo / "services" / "billing-go" / "go.mod", 'module "github.com/acme/billing/v12"\n')
    write_text(repo / "services" / "v2-gateway" / "go.mod", "module github.com/acme/v2-gateway\n")
    write_text(repo / "services" / "fallback-go" / "go.mod", "go 1.22\n")

    bp = discover_repository_blueprint(repo)
    by_manifest = {c["manifest"]: c for c in bp["containers"]}

    assert "pyproject.toml" not in by_manifest
    assert "tools/uv_ws/pyproject.toml" not in by_manifest
    assert "tools/empty_proj/pyproject.toml" not in by_manifest
    assert "tools/broken_toml/pyproject.toml" not in by_manifest
    assert "services/svc-rs/Cargo.toml" not in by_manifest
    assert "services/broken-rs/Cargo.toml" not in by_manifest

    assert by_manifest["services/poetry-api/pyproject.toml"]["suggested_id"] == "CNT-POETRY-API"
    assert by_manifest["services/poetry-api/pyproject.toml"]["container_type"] == "service"
    assert by_manifest["services/svc-rs/crates/real/Cargo.toml"]["suggested_id"] == "CNT-ORDERS-RS"
    assert by_manifest["services/orders-go/go.mod"]["title"] == "orders"
    assert by_manifest["services/orders-go/go.mod"]["suggested_id"] == "CNT-ORDERS"
    assert by_manifest["services/billing-go/go.mod"]["title"] == "billing"
    assert by_manifest["services/billing-go/go.mod"]["suggested_id"] == "CNT-BILLING"
    assert by_manifest["services/v2-gateway/go.mod"]["title"] == "v2-gateway"
    assert by_manifest["services/v2-gateway/go.mod"]["suggested_id"] == "CNT-V2-GATEWAY"
    assert by_manifest["services/fallback-go/go.mod"]["title"] == "fallback-go"
    assert by_manifest["services/fallback-go/go.mod"]["suggested_id"] == "CNT-FALLBACK-GO"

    with pytest.raises(FileNotFoundError):
        discover_repository_blueprint(tmp_path / "no-such-repo-dir")


# ---------------------------------------------------------------------------
# Section 3: Lifecycle — Catalog, archiver, delta engine/verifier, audit & changelog
# ---------------------------------------------------------------------------


def test_batch_archive_destination_collision_preserves_both_specs(tmp_path: Path) -> None:
    """Two deltas archived in the same batch must never resolve to the same archive filename."""
    ws = tmp_path / "batch_collision_ws"
    init_repository(ws, title="Batch Collision Test")
    eidos_dir = ws / "eidos"

    existing_arch = _write_delta(
        eidos_dir / "deltas" / "archive" / "dlt-foo.md",
        "DLT-2025-001",
        title="Existing Archived Foo",
    )
    src1 = _write_delta(eidos_dir / "deltas" / "dlt-foo.md", "DLT-2026-001", title="First Batch Delta")
    src2 = _write_delta(eidos_dir / "deltas" / "dlt-2026-001.md", "DLT-2026-002", title="Second Batch Delta")

    report = archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)
    assert report["deltas"]["archived_count"] == 2
    assert set(report["deltas"]["archived_ids"]) == {"DLT-2026-001", "DLT-2026-002"}
    assert not src1.exists()
    assert not src2.exists()

    archived_files = sorted((eidos_dir / "deltas" / "archive").glob("*.md"))
    assert len(archived_files) == 3
    archived_ids = {parse_spec_file(fp).doc_id for fp in archived_files}
    assert archived_ids == {"DLT-2025-001", "DLT-2026-001", "DLT-2026-002"}
    assert parse_spec_file(existing_arch).doc_id == "DLT-2025-001"

    # Direct helper check: reserved_dests disambiguates even identical filenames/IDs
    arch_dir = tmp_path / "reserved_test_archive"
    d1 = resolve_safe_archive_dest(arch_dir, "dlt-2026-010.md", "DLT-2026-010", create_dir=False)
    d2 = resolve_safe_archive_dest(
        arch_dir,
        "dlt-2026-010.md",
        "DLT-2026-010",
        create_dir=False,
        reserved_dests={d1},
    )
    assert d1 != d2
    assert not arch_dir.exists()


def test_archive_spec_collection_atomic_validation_before_disk_writes(tmp_path: Path) -> None:
    """A schema failure on any archive item must leave all files and directories completely untouched."""
    ws = tmp_path / "atomic_archive_ws"
    init_repository(ws, title="Atomic Archive Test")
    eidos_dir = ws / "eidos"

    valid_dlt = _write_delta(eidos_dir / "deltas" / "dlt-2026-001.md", "DLT-2026-001", title="Valid Delta")
    invalid_dlt = _write_delta(
        eidos_dir / "deltas" / "dlt-2026-002.md",
        "DLT-2026-002",
        title="Invalid VCS Delta",
        extra_yaml="vcs:\n  base_commit: not-a-hex-sha\n",
    )
    ref_pol = create_spec(eidos_dir, "policy", "POL-REF", "Referencing Policy")
    ref_pol.write_text(
        ref_pol.read_text(encoding="utf-8") + "\nSee eidos/deltas/dlt-2026-001.md.\n",
        encoding="utf-8",
    )
    orig_valid_text = valid_dlt.read_text(encoding="utf-8")
    orig_invalid_text = invalid_dlt.read_text(encoding="utf-8")
    orig_pol_text = ref_pol.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="failed schema validation"):
        archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)

    assert valid_dlt.is_file() and valid_dlt.read_text(encoding="utf-8") == orig_valid_text
    assert invalid_dlt.is_file() and invalid_dlt.read_text(encoding="utf-8") == orig_invalid_text
    assert not (eidos_dir / "deltas" / "archive").exists(), "Archive dir must not be created on validation failure!"
    assert ref_pol.read_text(encoding="utf-8") == orig_pol_text


def test_resolve_safe_archive_dest_disambiguates_dirs_and_corrupt_files(tmp_path: Path) -> None:
    """Colliding directories, corrupt files, and frontmatter-less same-stem files are never treated as overwritable."""
    arch_dir = tmp_path / "archive"
    arch_dir.mkdir()

    # 1. Colliding directory with same name
    (arch_dir / "dlt-2026-001.md").mkdir()
    dest_dir_col = resolve_safe_archive_dest(arch_dir, "dlt-2026-001.md", doc_id="DLT-2026-001")
    assert dest_dir_col.name == "dlt-2026-001-1.md"

    # 2. Corrupt YAML file with same stem
    write_text(arch_dir / "dlt-2026-002.md", "---\nid: [unclosed\n---\n# Broken\n")
    dest_corrupt = resolve_safe_archive_dest(arch_dir, "dlt-2026-002.md", doc_id="DLT-2026-002")
    assert dest_corrupt.name == "dlt-2026-002-1.md"

    # 3. Valid YAML frontmatter lacking an explicit id: key (parse_spec_file falls back to stem)
    write_text(arch_dir / "dlt-2026-003.md", "---\ntype: delta/mutation\ntitle: No ID\n---\n# No ID\n")
    dest_no_id = resolve_safe_archive_dest(arch_dir, "dlt-2026-003.md", doc_id="DLT-2026-003")
    assert dest_no_id.name == "dlt-2026-003-1.md"

    # 4. Positive control: valid spec file with matching explicit frontmatter id IS overwritable
    write_text(
        arch_dir / "dlt-2026-004.md",
        "---\ntype: delta/mutation\nid: DLT-2026-004\ntitle: Matching\nstatus: applied\n---\n# Matching\n",
    )
    dest_same = resolve_safe_archive_dest(arch_dir, "dlt-2026-004.md", doc_id="DLT-2026-004")
    assert dest_same == arch_dir / "dlt-2026-004.md"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_archiver_allows_symlinked_home_tmpdir_cwd_and_blocks_internal_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """archive_deltas succeeds under symlinked HOME/TMPDIR/cwd while rejecting relative ./tmp and internal symlinks."""

    def _seed_applied_delta(eidos_dir: Path, dlt_id: str) -> None:
        write_minimal_eidos(eidos_dir, system_id="SYS-DEMO", title="Demo System")
        _write_delta(
            eidos_dir / "deltas" / f"{dlt_id.lower()}.md",
            dlt_id,
            title="Applied Delta",
            status="applied",
            target="SYS-DEMO",
        )

    # 1. Symlinked HOME
    real_home = tmp_path / "real_home"
    sym_home = tmp_path / "sym_home"
    real_home.mkdir()
    sym_home.symlink_to(real_home)
    _seed_applied_delta(real_home / "proj_home" / "eidos", "DLT-2026-801")
    monkeypatch.setenv("HOME", str(sym_home))
    res_home = archive_deltas(sym_home / "proj_home" / "eidos", keep_recent=0, include_explorations=False)
    assert res_home["deltas"]["archived_ids"] == ["DLT-2026-801"]

    # 2. Symlinked TMPDIR (reset cached tempfile.tempdir so TMPDIR takes effect)
    real_tmp = tmp_path / "real_tmp"
    sym_tmp = tmp_path / "sym_tmp"
    real_tmp.mkdir()
    sym_tmp.symlink_to(real_tmp)
    _seed_applied_delta(real_tmp / "proj_tmp" / "eidos", "DLT-2026-802")
    monkeypatch.setenv("TMPDIR", str(sym_tmp))
    monkeypatch.setattr(tempfile, "tempdir", None)
    res_tmp = archive_deltas(sym_tmp / "proj_tmp" / "eidos", keep_recent=0, include_explorations=False)
    assert res_tmp["deltas"]["archived_ids"] == ["DLT-2026-802"]

    # 3. Symlinked cwd
    real_cwd = tmp_path / "real_cwd"
    sym_cwd = tmp_path / "sym_cwd"
    real_cwd.mkdir()
    sym_cwd.symlink_to(real_cwd)
    _seed_applied_delta(real_cwd / "eidos", "DLT-2026-804")
    with monkeypatch.context() as mp:
        mp.setattr(Path, "cwd", classmethod(lambda cls: sym_cwd))
        res_cwd = archive_deltas(sym_cwd / "eidos", keep_recent=0, include_explorations=False)
    assert res_cwd["deltas"]["archived_ids"] == ["DLT-2026-804"]

    # 4. Relative ./tmp/eidos where ./tmp is a symlink inside cwd MUST STILL be rejected!
    ws = tmp_path / "rel_tmp_ws"
    ws.mkdir()
    outside = tmp_path / "outside_arch"
    _seed_applied_delta(outside / "eidos", "DLT-2026-803")
    (ws / "tmp").symlink_to(outside)
    monkeypatch.chdir(ws)
    with pytest.raises(ValueError, match="symbolic link"):
        archive_deltas(Path("tmp") / "eidos", keep_recent=0, include_explorations=False)
    assert not (outside / "eidos" / "deltas" / "archive").exists()


def test_find_spec_by_id_or_path_and_resolve_delta_lookup_explicit_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit .md paths enforce containment and include_archived without DLT-* prefix fallback."""
    # Monorepo layout: root/eidos and root/svc/eidos
    root = tmp_path / "monorepo"
    init_repository(root, title="Root System")
    svc_root = root / "svc"
    init_repository(svc_root, title="Service System")
    svc_eidos = svc_root / "eidos"

    exact_dlt = _write_delta(svc_eidos / "deltas" / "dlt-2026-001.md", "DLT-2026-001", title="Exact 001")
    followup_dlt = _write_delta(
        svc_eidos / "deltas" / "dlt-2026-001-followup-aaaa.md",
        "DLT-2026-001-FOLLOWUP-AAAA",
        title="Followup 001",
    )
    active_211 = _write_delta(
        svc_eidos / "deltas" / "dlt-2026-211-add-foo-5222.md",
        "DLT-2026-211-ADD-FOO-5222",
        title="Active 211",
    )
    archived_211 = _write_delta(
        svc_eidos / "deltas" / "archive" / "dlt-2026-211.md",
        "DLT-2026-211",
        title="Archived 211",
    )
    _write_delta(
        svc_eidos / "deltas" / "dlt-2026-999-extra-bbbb.md",
        "DLT-2026-999-EXTRA-BBBB",
        title="Extra 999",
    )
    outside_dlt = _write_delta(svc_root / "dlt-2026-211.md", "DLT-2026-211", title="Outside 211")
    assert outside_dlt.is_file()

    monkeypatch.chdir(root)

    # 1. Escaping relative path must return None (never strip dirs and match active_211)
    assert find_spec_by_id_or_path(svc_eidos, "../dlt-2026-211.md") is None
    assert find_spec_by_id_or_path(svc_eidos, str(outside_dlt)) is None

    # 2. Archived explicit path with include_archived=False must return None (never match active_211)
    assert find_spec_by_id_or_path(svc_eidos, "eidos/deltas/archive/dlt-2026-211.md", include_archived=False) is None
    assert find_spec_by_id_or_path(svc_eidos, "deltas\\archive\\dlt-2026-211.md", include_archived=False) is None
    assert (
        find_spec_by_id_or_path(svc_eidos, "eidos/deltas/archive/dlt-2026-211.md", include_archived=True)
        == archived_211.resolve()
    )

    # 3. Bare .md filename does NOT run DLT-* prefix matching when exact file is absent
    assert find_spec_by_id_or_path(svc_eidos, "dlt-2026-211.md", include_archived=False) is None
    assert find_spec_by_id_or_path(svc_eidos, "dlt-2026-001.md") == exact_dlt.resolve()

    # 4. Bare DLT-* ID prefix still resolves unambiguously
    assert find_spec_by_id_or_path(svc_eidos, "DLT-2026-211", include_archived=False) == active_211.resolve()

    # 5. _resolve_delta_lookup resolves explicit monorepo path to exact file, NOT followup prefix
    resolved_exact, err_exact = _resolve_delta_lookup(svc_eidos, "eidos/deltas/dlt-2026-001.md")
    assert err_exact is None
    assert resolved_exact == exact_dlt.resolve()
    assert resolved_exact != followup_dlt.resolve()

    # Nonexistent explicit path never hijacks a sibling prefix delta
    resolved_missing, err_missing = _resolve_delta_lookup(svc_eidos, "eidos/deltas/dlt-2026-999.md")
    assert err_missing is None and resolved_missing is None

    resolved_escape, err_escape = _resolve_delta_lookup(svc_eidos, "../dlt-2026-211.md")
    assert err_escape is None and resolved_escape is None


def test_find_references_to_spec_doc_relative_md_refs(tmp_path: Path) -> None:
    """find_references_to_spec detects ../containers/core.md and ./core.md without false-matching unrelated files."""
    eidos_dir = tmp_path / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"

    core_cnt = write_text(
        cnt_dir / "core.md",
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n# Core\n",
    )
    auth_cmp = write_text(
        cmp_dir / "auth.md",
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\nstatus: active\ncontainer: ../containers/core.md\n---\n# Auth\n",
    )
    gw_cnt = write_text(
        cnt_dir / "gateway.md",
        "---\ntype: tech/container\nid: CNT-GW\ntitle: Gateway\nstatus: active\n---\n# Gateway\nSee [Core](./core.md).\n",
    )
    unrelated_cmp = write_text(
        cmp_dir / "other.md",
        "---\ntype: tech/component\nid: CMP-OTHER\ntitle: Other\nstatus: active\n---\n# Other\nSee [Local Comp Core](core.md) and ../../../../outside/core.md.\n",
    )

    refs = find_references_to_spec(eidos_dir, "CNT-CORE", core_cnt)
    assert auth_cmp.resolve() in refs
    assert gw_cnt.resolve() in refs
    assert unrelated_cmp.resolve() not in refs


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory symlink test")
def test_create_delta_validation_symlinks_and_in_memory_validation(tmp_path: Path) -> None:
    """create_delta rejects unsafe raw_id & symlinks and validates in-memory before creating dirs/files."""
    ws = tmp_path / "delta_guard_ws"
    eidos_dir = write_minimal_eidos(ws, system_id="SYS-DEMO", title="Demo System")

    # 1. Invalid raw_id (separators, .., NUL, control chars) rejected BEFORE creating eidos/deltas/
    for bad_id in ("../escape", "sub/delta", "sub\\delta", "DLT\x00BAD", "DLT-2026\nINJECT", "DLT-\x1f-CTL"):
        with pytest.raises(ValueError, match="Invalid SpecDelta identifier"):
            create_delta(eidos_dir, raw_id=bad_id, title="Bad Delta")
    assert not (eidos_dir / "deltas").exists()

    # 2. Invalid kind fails in-memory schema validation BEFORE touching disk (no deltas/ dir created!)
    with pytest.raises(ValueError, match="Generated SpecDelta failed validation"):
        create_delta(eidos_dir, raw_id="DLT-2026-001", title="Invalid Kind", kind="not-a-valid-kind")
    assert not (eidos_dir / "deltas").exists()

    # 3. Symlinked eidos_dir rejected
    outside = tmp_path / "outside_delta_target"
    outside.mkdir()
    sym_eidos = tmp_path / "sym_ws" / "eidos"
    sym_eidos.parent.mkdir(parents=True)
    sym_eidos.symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        create_delta(sym_eidos, raw_id="DLT-2026-002", title="Symlink Eidos")
    assert list(outside.iterdir()) == []

    # 4. Symlinked ancestor of eidos_dir rejected
    sym_parent = tmp_path / "sym_parent_ws"
    sym_parent.symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        create_delta(sym_parent / "eidos", raw_id="DLT-2026-003", title="Symlink Ancestor")
    assert list(outside.iterdir()) == []

    # 5. Symlinked eidos/deltas directory rejected
    (eidos_dir / "deltas").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        create_delta(eidos_dir, raw_id="DLT-2026-004", title="Symlink Deltas Dir")
    assert list(outside.iterdir()) == []
    (eidos_dir / "deltas").unlink()

    # 6. Positive control: valid create_delta succeeds and passes SpecValidator
    created = create_delta(eidos_dir, raw_id="DLT-2026-010", title="Safe Valid Delta", kind="feature")
    assert created.is_file()
    assert SpecValidator().validate_document(parse_spec_file(created)) == []


def test_apply_delta_rejects_archived_and_rejected_deltas(tmp_path: Path) -> None:
    """apply_delta never mutates archived SpecDeltas or applies rejected SpecDeltas."""
    ws = tmp_path / "apply_guard_ws"
    init_repository(ws, title="Apply Guard Test")
    eidos_dir = ws / "eidos"
    create_spec(eidos_dir, "container", "CNT-CORE", "Core Service")

    # 1. Active rejected delta must be rejected by apply_delta (verify=True and verify=False)
    rej_dlt = _write_delta(
        eidos_dir / "deltas" / "dlt-2026-077.md",
        "DLT-2026-077",
        title="Rejected Proposal",
        status="rejected",
        target="CNT-CORE",
        operation="add",
    )
    ok_rej, msg_rej, p_rej = apply_delta(eidos_dir, "DLT-2026-077", verify=True)
    assert ok_rej is False
    assert "rejected" in msg_rej.lower()
    assert p_rej == rej_dlt.resolve()
    assert parse_spec_file(rej_dlt).frontmatter["status"] == "rejected"

    ok_rej_nv, msg_rej_nv, _ = apply_delta(eidos_dir, "DLT-2026-077", verify=False)
    assert ok_rej_nv is False and "rejected" in msg_rej_nv.lower()
    assert parse_spec_file(rej_dlt).frontmatter["status"] == "rejected"

    # 2. Archived rejected delta must be rejected by apply_delta without mutating archive file
    archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)
    arch_rej = eidos_dir / "deltas" / "archive" / "dlt-2026-077.md"
    assert arch_rej.is_file()
    ok_arch, msg_arch, p_arch = apply_delta(eidos_dir, "DLT-2026-077", verify=True)
    assert ok_arch is False
    assert "archived" in msg_arch.lower()
    assert p_arch == arch_rej.resolve()
    assert parse_spec_file(arch_rej).frontmatter["status"] == "rejected"

    # 3. Archived applied delta is also immutable to apply_delta
    arch_applied = _write_delta(
        eidos_dir / "deltas" / "archive" / "dlt-2026-078.md",
        "DLT-2026-078",
        title="Archived Applied",
        status="applied",
        target="CNT-CORE",
        operation="add",
    )
    ok_arch_app, msg_arch_app, _ = apply_delta(eidos_dir, "DLT-2026-078", verify=False)
    assert ok_arch_app is False and "archived" in msg_arch_app.lower()
    assert parse_spec_file(arch_applied).frontmatter["status"] == "applied"

    # 4. Positive control: active proposed delta with fulfilled add mutation applies cleanly
    prop_dlt = _write_delta(
        eidos_dir / "deltas" / "dlt-2026-079.md",
        "DLT-2026-079",
        title="Valid Active Delta",
        status="proposed",
        target="CNT-CORE",
        operation="add",
    )
    ok_prop, _msg_prop, p_prop = apply_delta(eidos_dir, "DLT-2026-079", verify=True)
    assert ok_prop is True
    assert p_prop == prop_dlt.resolve()
    assert parse_spec_file(prop_dlt).frontmatter["status"] == "applied"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_delta_verifier_doc_relative_targets_and_conflicts(tmp_path: Path) -> None:
    """Doc-relative ../...md targets resolve cleanly across remove/deprecate/add/modify and detect_delta_conflicts."""
    repo = init_git_repo(tmp_path / "docrel_repo")
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-DEMO", title="Demo System")
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"

    write_text(
        cnt_dir / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n# App\n",
    )
    auth_spec = write_text(
        cmp_dir / "auth.md",
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-APP\nstatus: active\n---\n# Auth\n",
    )
    commit_all(repo, "baseline")

    outside = tmp_path / "outside_spec"
    write_text(outside / "escape.md", "---\ntype: tech/component\nid: CMP-ESC\ntitle: Esc\n---\n# Esc\n")
    (eidos_dir / "sym_dir").symlink_to(outside)

    dlt_file = write_text(
        deltas_dir / "dlt-2026-510.md",
        "---\ntype: delta/mutation\nid: DLT-2026-510\ntitle: Doc Rel Ops\nstatus: proposed\n"
        "intent:\n  kind: refactor\n  motivation: Test doc-relative targets.\n"
        "mutations:\n"
        "  - operation: remove\n    target: ../architecture/components/auth.md\n"
        "  - operation: deprecate\n    target: ../architecture/components/auth.md\n"
        "  - operation: add\n    target: ../architecture/components/auth.md\n"
        "  - operation: modify\n    target: ../architecture/components/auth.md\n"
        "---\n# Doc Rel Ops\n",
    )

    specs_by_id, _ = _build_spec_catalog_with_invariants(eidos_dir)
    cid, cpath, exists = _resolve_target_path_and_id(
        "../architecture/components/auth.md", eidos_dir, specs_by_id, delta_file=dlt_file
    )
    assert cid == "CMP-AUTH"
    assert cpath == auth_spec.resolve()
    assert exists is True

    # Escaping traversal and symlinks must be rejected
    assert _resolve_target_path_and_id(
        "../../../outside_spec/escape.md", eidos_dir, specs_by_id, delta_file=dlt_file
    ) == ("../../../outside_spec/escape.md", None, False)
    assert _resolve_target_path_and_id("../sym_dir/escape.md", eidos_dir, specs_by_id, delta_file=dlt_file) == (
        "../sym_dir/escape.md",
        None,
        False,
    )

    # While auth.md exists & is active & unmodified: remove=STILL_PRESENT, deprecate=ACTIVE_NOT_DEPRECATED, add=FOUND, modify=UNMODIFIED
    ok_pre, _, rep_pre = verify_delta_mutations(eidos_dir, "DLT-2026-510")
    assert ok_pre is False and rep_pre is not None
    assert [m.status for m in rep_pre.mutations] == [
        "STILL_PRESENT",
        "ACTIVE_NOT_DEPRECATED",
        "FOUND",
        "UNMODIFIED",
    ]

    # Modify & deprecate auth.md -> deprecate=DEPRECATED, add=FOUND, modify=MODIFIED
    auth_spec.write_text(
        auth_spec.read_text(encoding="utf-8").replace("status: active", "status: deprecated") + "\nUpdated.\n",
        encoding="utf-8",
    )
    _ok_mid, _, rep_mid = verify_delta_mutations(eidos_dir, "DLT-2026-510")
    assert rep_mid is not None
    assert [m.status for m in rep_mid.mutations] == ["STILL_PRESENT", "DEPRECATED", "FOUND", "MODIFIED"]

    # detect_delta_conflicts canonicalizes ../architecture/components/auth.md to CMP-AUTH
    write_text(
        deltas_dir / "dlt-2026-511.md",
        "---\ntype: delta/mutation\nid: DLT-2026-511\ntitle: Direct ID Op\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Modify CMP-AUTH.\n"
        "mutations:\n  - operation: modify\n    target: CMP-AUTH\n---\n# Direct ID Op\n",
    )
    conflicts = detect_delta_conflicts(eidos_dir, include_blast_radius=False)
    assert conflicts["has_direct_conflicts"] is True
    assert any(c["target"] == "CMP-AUTH" and c["severity"] == "high" for c in conflicts["direct_target_conflicts"])

    # Delete auth.md -> doc-relative remove now passes as ABSENT_AS_EXPECTED
    auth_spec.unlink()
    write_text(
        deltas_dir / "dlt-2026-512.md",
        "---\ntype: delta/mutation\nid: DLT-2026-512\ntitle: Doc Rel Remove Done\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  motivation: Confirm removal.\n"
        "mutations:\n  - operation: remove\n    target: ../architecture/components/auth.md\n---\n# Remove Done\n",
    )
    ok_rem, _, rep_rem = verify_delta_mutations(eidos_dir, "DLT-2026-512")
    assert ok_rem is True and rep_rem is not None
    assert rep_rem.mutations[0].status == "ABSENT_AS_EXPECTED"


def test_is_delta_ready_to_apply_status_archive_and_nested_schema_errors(tmp_path: Path) -> None:
    """is_delta_ready_to_apply enforces real status/archive path on default calls and matches nested schema_error_paths."""
    repo = init_git_repo(tmp_path / "nested_ready_repo")
    nested_eidos = write_minimal_eidos(repo / "docs" / "eidos", system_id="SYS-DEMO", title="Demo System")
    deltas_dir = nested_eidos / "deltas"
    arch_dir = deltas_dir / "archive"

    write_text(
        nested_eidos / "architecture" / "containers" / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n# App\n",
    )

    _write_delta(deltas_dir / "dlt-2026-601.md", "DLT-2026-601", status="applied", target="CNT-APP")
    _write_delta(deltas_dir / "dlt-2026-602.md", "DLT-2026-602", status="rejected", target="CNT-APP")
    _write_delta(arch_dir / "dlt-2026-603.md", "DLT-2026-603", status="proposed", target="CNT-APP")
    _write_delta(deltas_dir / "dlt-2026-604.md", "DLT-2026-604", status="approved", target="CNT-APP")

    # Default calls (delta_status='proposed') must STILL reject applied, rejected, and archived deltas
    assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-601") is None
    assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-602") is None
    assert is_delta_ready_to_apply(nested_eidos, "DLT-2026-603") is None

    # Open approved delta succeeds and reports its real status
    ready_ok = is_delta_ready_to_apply(nested_eidos, "DLT-2026-604")
    assert ready_ok is not None
    assert ready_ok["id"] == "DLT-2026-604"
    assert ready_ok["status"] == "approved"

    # ID-only calls match repo-relative nested docs/eidos/... schema_error_paths
    assert (
        is_delta_ready_to_apply(
            nested_eidos,
            "DLT-2026-604",
            schema_error_paths={"docs/eidos/deltas/dlt-2026-604.md"},
        )
        is None
    )
    assert (
        is_delta_ready_to_apply(
            nested_eidos,
            "DLT-2026-604",
            schema_error_paths={"eidos/deltas/dlt-2026-604.md"},
        )
        is None
    )
    # Unrelated error path does NOT block DLT-2026-604
    assert (
        is_delta_ready_to_apply(
            nested_eidos,
            "DLT-2026-604",
            schema_error_paths={"docs/eidos/deltas/dlt-2026-999.md"},
        )
        is not None
    )


def test_detect_delta_conflicts_direct_1hop_overlap(tmp_path: Path) -> None:
    """Directly connected targets (CMP-A modified vs parent CNT-APP removed) report a 1-hop blast-radius overlap."""
    eidos_dir = tmp_path / "onehop_ws" / "eidos"
    cnt_dir = eidos_dir / "architecture" / "containers"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"

    write_text(
        cnt_dir / "app.md",
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n# App\n",
    )
    write_text(
        cnt_dir / "other.md",
        "---\ntype: tech/container\nid: CNT-OTHER\ntitle: Other\nstatus: active\ncontainer_type: service\nruntime: Python\n---\n# Other\n",
    )
    write_text(
        cmp_dir / "comp-a.md",
        "---\ntype: tech/component\nid: CMP-A\ntitle: Comp A\nstatus: active\ncontainer: CNT-APP\n---\n# Comp A\n",
    )

    _write_delta(
        deltas_dir / "dlt-2026-701.md",
        "DLT-2026-701",
        title="Modify Child",
        status="proposed",
        target="CMP-A",
        operation="modify",
    )
    _write_delta(
        deltas_dir / "dlt-2026-702.md",
        "DLT-2026-702",
        title="Remove Parent",
        status="proposed",
        target="CNT-APP",
        operation="remove",
    )
    _write_delta(
        deltas_dir / "dlt-2026-703.md",
        "DLT-2026-703",
        title="Unrelated",
        status="proposed",
        target="CNT-OTHER",
        operation="modify",
    )

    report = detect_delta_conflicts(eidos_dir, include_blast_radius=True)
    assert report["has_direct_conflicts"] is False
    overlaps = report["blast_radius_overlaps"]
    assert any(
        ov["delta_a"] == "DLT-2026-701"
        and ov["delta_b"] == "DLT-2026-702"
        and {"CMP-A", "CNT-APP"} <= set(ov["shared_entities"])
        for ov in overlaps
    )
    assert not any("DLT-2026-703" in (ov["delta_a"], ov["delta_b"]) for ov in overlaps)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_audit_rejects_path_traversal_and_symlink_escapes(tmp_path: Path) -> None:
    """AuditEngine never reads files outside repo_root via allowed_reasons[].path or .md mutations[].target."""
    outside = tmp_path / "outside"
    secret_code = write_text(outside / "secret.py", "SECRET = 'CMP-OLD-WIDGET'\n")
    secret_spec = write_text(
        outside / "secret_spec.md",
        "---\ntype: tech/component\nid: CMP-LEAKED-OUTSIDE\ntitle: Secret\ncontainer: CNT-APP\nstatus: active\n---\n# Secret\n",
    )

    repo = tmp_path / "repo"
    eidos_dir = repo / "eidos"
    cmp_dir = eidos_dir / "architecture" / "components"
    deltas_dir = eidos_dir / "deltas"
    src_dir = repo / "src"

    # Legitimate internal spec and code file
    write_text(
        cmp_dir / "old-widget.md",
        "---\ntype: tech/component\nid: CMP-CUSTOM-WIDGET\ntitle: Old Widget\ncontainer: CNT-APP\nstatus: active\n---\n# Old Widget\n",
    )
    write_text(src_dir / "compat.py", "# shim for CMP-CUSTOM-WIDGET\n")

    # Symlink traps inside repo
    (src_dir / "sym_secret.py").symlink_to(secret_code)
    (src_dir / "sym_dir").symlink_to(outside)
    (cmp_dir / "sym_spec.md").symlink_to(secret_spec)

    write_text(
        deltas_dir / "dlt-2026-501.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-501\n"
        "title: Audit Escape Containment\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Test containment.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: ../architecture/components/old-widget.md\n"
        "  - operation: remove\n"
        f"    target: {secret_spec}\n"
        "  - operation: remove\n"
        "    target: ../../../outside/secret_spec.md\n"
        "  - operation: remove\n"
        "    target: architecture/components/sym_spec.md\n"
        "tombstone:\n"
        "  search_tokens:\n"
        "    - CMP-OLD-WIDGET\n"
        "  allowed_reasons:\n"
        f'    - path: "{secret_code}"\n'
        '      reason: "Absolute path escape"\n'
        '    - path: "../outside/secret.py"\n'
        '      reason: "Parent traversal escape"\n'
        '    - path: "src/../../outside/secret.py"\n'
        '      reason: "Nested traversal escape"\n'
        '    - path: "src/sym_secret.py"\n'
        '      reason: "Leaf symlink escape"\n'
        '    - path: "src/sym_dir/secret.py"\n'
        '      reason: "Dir symlink escape"\n'
        '    - path: "src/compat.py"\n'
        '      reason: "Legitimate compat shim"\n'
        "---\n"
        "# Audit Escape Containment\n",
    )

    engine = AuditEngine(repo_root=repo, eidos_dir=eidos_dir)
    res = engine.audit_delta("DLT-2026-501")

    # Doc-relative legitimate target resolved safely
    assert "CMP-CUSTOM-WIDGET" in res.targets_audited
    # External & symlinked spec targets were never parsed
    assert "CMP-LEAKED-OUTSIDE" not in res.targets_audited

    scanned_paths = {f.file_path for f in res.approved_findings + res.unacknowledged_findings}
    assert "src/compat.py" in scanned_paths
    assert not any("secret.py" in p for p in scanned_paths)
    assert not any("sym_secret.py" in p for p in scanned_paths)
    assert not any("sym_dir" in p for p in scanned_paths)
    assert not any("outside" in p for p in scanned_paths)


def test_audit_regex_tombstone_pattern_with_entity_id_prefix(tmp_path: Path) -> None:
    """Regex patterns with entity-ID prefixes evaluate via re.search without exempting unrelated IDs."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    src_dir = tmp_path / "src"

    write_text(
        deltas_dir / "dlt-2026-502.md",
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-502\n"
        "title: Regex Tombstone Patterns\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Retire legacy components.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CMP-OLD-AUTH\n"
        "  - operation: remove\n"
        "    target: CMP-OLD-BILLING\n"
        "  - operation: remove\n"
        "    target: CMP-LEAKED\n"
        "tombstone:\n"
        "  allowed_reasons:\n"
        '    - path: "src/shim_group.py"\n'
        '      pattern: "CMP-OLD-(AUTH|BILLING)"\n'
        '      reason: "Regex alternation for retired auth/billing"\n'
        '    - path: "src/shim_wild.py"\n'
        '      pattern: "CMP-OLD-.*"\n'
        '      reason: "Regex wildcard for retired prefix"\n'
        '    - path: "src/shim_literal.py"\n'
        '      pattern: "CMP-OLD-AUTH"\n'
        '      reason: "Plain literal exact ID only"\n'
        '    - path: "src/shim_context.py"\n'
        '      pattern: "deprecated CMP-OLD-(AUTH|BILLING) shim"\n'
        '      reason: "Context regex"\n'
        "---\n"
        "# Regex Tombstone Patterns\n",
    )

    write_text(src_dir / "shim_group.py", "items = ('CMP-OLD-AUTH', 'CMP-OLD-BILLING', 'CMP-LEAKED')\n")
    write_text(src_dir / "shim_wild.py", "items = ('CMP-OLD-BILLING', 'CMP-LEAKED')\n")
    write_text(src_dir / "shim_literal.py", "items = ('CMP-OLD-AUTH', 'CMP-OLD-BILLING')\n")
    write_text(src_dir / "shim_context.py", "# deprecated CMP-OLD-AUTH shim (not CMP-LEAKED)\n")

    res = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir).audit_delta("DLT-2026-502")
    approved_by_file: dict[str, set[str]] = {}
    for f in res.approved_findings:
        if f.classification == "tombstone_exempt":
            approved_by_file.setdefault(f.file_path, set()).add(f.matched_term)
    unack_by_file: dict[str, set[str]] = {}
    for f in res.unacknowledged_findings:
        unack_by_file.setdefault(f.file_path, set()).add(f.matched_term)

    # Regex alternation & wildcard approve matching retired IDs while still flagging CMP-LEAKED on same line
    assert approved_by_file.get("src/shim_group.py") == {"CMP-OLD-AUTH", "CMP-OLD-BILLING"}
    assert unack_by_file.get("src/shim_group.py") == {"CMP-LEAKED"}
    assert approved_by_file.get("src/shim_wild.py") == {"CMP-OLD-BILLING"}
    assert unack_by_file.get("src/shim_wild.py") == {"CMP-LEAKED"}
    # Literal pattern still enforces strict exact ID precision
    assert approved_by_file.get("src/shim_literal.py") == {"CMP-OLD-AUTH"}
    assert unack_by_file.get("src/shim_literal.py") == {"CMP-OLD-BILLING"}
    # Context regex approves the ID inside the matched context span, not unrelated co-occurring ID
    assert approved_by_file.get("src/shim_context.py") == {"CMP-OLD-AUTH"}
    assert unack_by_file.get("src/shim_context.py") == {"CMP-LEAKED"}


def test_changelog_scopes_git_log_to_subproject_root(tmp_path: Path) -> None:
    """Monorepo subproject changelogs exclude sibling subproject commits while single-repo works identically."""
    mono = init_git_repo(tmp_path / "mono_changelog")

    alpha = mono / "services" / "alpha"
    beta = mono / "services" / "beta"
    write_minimal_eidos(alpha, system_id="SYS-ALPHA", title="Alpha Service")
    write_minimal_eidos(beta, system_id="SYS-BETA", title="Beta Service")
    write_text(alpha / "app.py", "x = 1\n")
    write_text(beta / "app.py", "y = 1\n")
    commit_all(mono, "chore: initial monorepo")

    # Commit exclusively touching beta
    write_text(beta / "app.py", "y = 2\n")
    run_git(mono, "add", "services/beta/app.py")
    run_git(mono, "commit", "-q", "-m", "feat(beta): add beta-only billing widget")

    # Commit exclusively touching alpha
    write_text(alpha / "app.py", "x = 2\n")
    run_git(mono, "add", "services/alpha/app.py")
    run_git(mono, "commit", "-q", "-m", "feat(alpha): add alpha-only search endpoint")

    alpha_md = ChangelogGenerator(repo_root=alpha, eidos_dir=alpha / "eidos").generate_changelog()
    assert "Add alpha-only search endpoint" in alpha_md
    assert "beta-only billing widget" not in alpha_md

    beta_md = ChangelogGenerator(repo_root=beta, eidos_dir=beta / "eidos").generate_changelog()
    assert "Add beta-only billing widget" in beta_md
    assert "alpha-only search endpoint" not in beta_md

    # Single-repo changelog keeps normal AND --allow-empty commits
    single = init_git_repo(tmp_path / "single_changelog")
    write_minimal_eidos(single, system_id="SYS-SINGLE", title="Single Repo")
    commit_all(single, "feat: initial single repo feature")
    commit_all(single, "fix: empty release note commit", allow_empty=True)

    single_md = ChangelogGenerator(repo_root=single, eidos_dir=single / "eidos").generate_changelog()
    assert "Initial single repo feature" in single_md
    assert "Empty release note commit" in single_md


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_changelog_update_creates_missing_parent_dirs_and_rejects_symlinks(tmp_path: Path) -> None:
    """update_changelog_files creates missing parent dirs for --output and rejects symlinked targets."""
    repo = init_git_repo(tmp_path / "cl_out_repo")
    write_minimal_eidos(repo, system_id="SYS-DEMO", title="Demo System")
    commit_all(repo, "feat: add baseline")

    gen = ChangelogGenerator(repo_root=repo, eidos_dir=repo / "eidos")

    # 1. Non-existent nested parent directory is created automatically
    nested_out = repo / "release" / "notes" / "CHANGELOG.md"
    assert not nested_out.parent.exists()
    res = gen.update_changelog_files(output_file=nested_out, update_docs=False)
    assert nested_out.is_file()
    assert res["output_file"] == str(nested_out.resolve())
    assert "Add baseline" in nested_out.read_text(encoding="utf-8")

    # 2. Symlinked output file is rejected
    outside = tmp_path / "outside_cl"
    outside.mkdir()
    outside_target = outside / "secret.md"
    sym_out = repo / "sym_changelog.md"
    sym_out.symlink_to(outside_target)
    with pytest.raises(ValueError, match="symbolic link"):
        gen.update_changelog_files(output_file=sym_out, update_docs=False)
    assert not outside_target.exists()

    # 3. Symlinked ancestor directory is rejected
    sym_dir = repo / "sym_dir"
    sym_dir.symlink_to(outside)
    with pytest.raises(ValueError, match="symbolic link"):
        gen.update_changelog_files(output_file=sym_dir / "nested" / "CHANGELOG.md", update_docs=False)
    assert not (outside / "nested").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
@pytest.mark.parametrize("dir_name", ["tmp", "var", "etc"])
def test_relative_tmp_var_etc_symlinks_rejected_in_changelog_and_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dir_name: str
) -> None:
    """Relative ./tmp, ./var, and ./etc symlinks cannot bypass ancestor symlink guards in changelog/delta."""
    ws = init_git_repo(tmp_path / f"rel_sym_{dir_name}")
    write_minimal_eidos(ws, system_id="SYS-DEMO", title="Demo System")
    commit_all(ws, "feat: baseline")

    outside = tmp_path / f"outside_{dir_name}"
    outside.mkdir()
    (ws / dir_name).symlink_to(outside)

    monkeypatch.chdir(ws)

    # 1. ChangelogGenerator relative output under ./tmp|var|etc symlink rejected
    gen = ChangelogGenerator(repo_root=ws, eidos_dir=ws / "eidos")
    with pytest.raises(ValueError, match="symbolic link"):
        gen.update_changelog_files(output_file=Path(dir_name) / "CHANGELOG.md", update_docs=False)
    assert not (outside / "CHANGELOG.md").exists()

    # 2. create_delta relative eidos_dir under ./tmp|var|etc symlink rejected
    with pytest.raises(ValueError, match="symbolic link"):
        create_delta(Path(dir_name) / "eidos", raw_id="DLT-2026-991", title="Relative Escape")
    assert list(outside.iterdir()) == []


# ---------------------------------------------------------------------------
# Section 4: Memory formatting & workspace config / discovery
# ---------------------------------------------------------------------------


def test_memory_sanitizer_and_summary_preserve_inline_triple_backticks() -> None:
    """Line-leading inline ```...``` spans remain prose and are not treated as unclosed code fences."""
    raw = "```eidos drift``` is the pre-completion gate.\n\nAlways run it."
    san = sanitize_memory_markdown_body(raw)
    assert "[source," not in san
    assert "```eidos drift``` is the pre-completion gate." in san
    assert "Always run it." in san
    assert _derive_memory_summary("Fallback Title", raw) == "```eidos drift``` is the pre-completion gate."

    # 4-backtick inline span containing triple backticks
    raw_quad = "````code with ``` inside```` stays prose.\n\nSecond paragraph."
    san_quad = sanitize_memory_markdown_body(raw_quad)
    assert "[source," not in san_quad
    assert "````code with ``` inside```` stays prose." in san_quad
    assert _derive_memory_summary("Fallback Title", raw_quad) == "````code with ``` inside```` stays prose."

    # Inline tilde span ~~~...~~~
    raw_tilde = "~~~deprecated~~~ should remain prose.\n\nKeep running tests."
    san_tilde = sanitize_memory_markdown_body(raw_tilde)
    assert "[source," not in san_tilde
    assert "~~~deprecated~~~ should remain prose." in san_tilde
    assert _derive_memory_summary("Fallback Title", raw_tilde) == "~~~deprecated~~~ should remain prose."

    # Info string containing a backtick violates CommonMark §4.5 backtick fence rule
    raw_bad_info = "```python `not-a-fence`\nKeep this prose line."
    san_bad_info = sanitize_memory_markdown_body(raw_bad_info)
    assert "[source," not in san_bad_info
    assert "Keep this prose line." in san_bad_info

    # Positive controls: real fenced code blocks (backtick, tilde, and unclosed real fence) still convert cleanly
    real_blocks = "```python\nprint('ok')\n```\n\n~~~bash\necho hi\n~~~\n\nUnclosed:\n```\nplain code\n"
    san_real = sanitize_memory_markdown_body(real_blocks)
    assert "```python\nprint('ok')\n```" in san_real
    assert "```bash\necho hi\n```" in san_real
    assert "```text\nplain code\n```" in san_real
    assert _derive_memory_summary("Fallback Title", "```python\nprint('ok')\n```\n\nReal summary sentence.") == (
        "Real summary sentence."
    )


def test_memory_sanitize_fenced_blocks_and_unclosed_fence_preserves_why(tmp_path: Path) -> None:
    """Fenced Markdown blocks preserve verbatim content, paired ---- stay horizontal rules, and unclosed fences never eat ## Why."""
    # 1. Fenced backtick/tilde blocks preserve comments/bullets/headings/directives verbatim
    paired_raw = (
        "Intro text.\n\n"
        "```text\n"
        "# shell comment should stay verbatim\n"
        "- bullet should stay verbatim\n"
        "## Fake Heading inside literal\n"
        "include::secret.md[]\n"
        "```\n\n"
        "~~~~text\n"
        "ifdef::env-github[]\n"
        "# tilde verbatim\n"
        "~~~~\n"
    )
    sanitized = sanitize_memory_markdown_body(paired_raw)
    assert "# shell comment should stay verbatim" in sanitized
    assert "- bullet should stay verbatim" in sanitized
    assert "## Fake Heading inside literal" in sanitized
    assert "```text\n# shell comment should stay verbatim" in sanitized
    assert "include::secret.md[]" in sanitized
    assert "ifdef::env-github[]" in sanitized
    assert "# tilde verbatim" in sanitized
    assert "**shell comment should stay verbatim**" not in sanitized
    # Idempotent on second pass
    assert sanitize_memory_markdown_body(sanitized) == sanitized

    # 2. Multiple ---- horizontal rules normalize to --- without swallowing prose between them
    hr_prose = sanitize_memory_markdown_body("Before\n----\nMiddle prose\n----\nEnd")
    assert "Middle prose" in hr_prose
    assert hr_prose.count("\n---\n") == 2
    assert "```" not in hr_prose

    # 3. _derive_memory_summary skips fenced code blocks cleanly
    assert _derive_memory_summary("Fallback", "```text\nignored code line\n```\nActual summary sentence.") == (
        "Actual summary sentence."
    )

    # 4. End-to-end add_memory + update_memory with unclosed fence in guidance preserves ## Why
    ws = tmp_path / "mem_literal_ws"
    init_repository(ws, title="Literal Block Test")
    eidos_dir = ws / "eidos"
    res = add_memory(
        eidos_dir,
        title="Guard unclosed fences",
        category="feedback",
        guidance="Do not break on unclosed fence:\n```text\nsample line",
        why="Because unclosed fences should not swallow the Why section.",
        auto_entities=False,
    )
    mem_path = Path(res["path"])
    assert SpecValidator().validate_document(parse_spec_file(mem_path), root_dir=eidos_dir) == []

    # Update title only — ## Why must survive intact!
    update_memory(eidos_dir, res["id"], title="Guard unclosed fences updated")
    updated_text = mem_path.read_text(encoding="utf-8")
    assert "## Guidance" in updated_text
    assert "## Why" in updated_text
    assert "should not swallow the Why section." in updated_text
    assert SpecValidator().validate_document(parse_spec_file(mem_path), root_dir=eidos_dir) == []


def test_memory_resolve_repo_root_subprojects_and_nongit(tmp_path: Path) -> None:
    """_resolve_repo_root resolves subproject root for .spec/specs/spec without escaping to monorepo root."""
    mono = init_git_repo(tmp_path / "mono")
    write_minimal_eidos(mono, system_id="SYS-MONO", title="Mono System")

    for spec_name in (".spec", "specs", "spec", "eidos"):
        sub_root = mono / "services" / f"svc_{spec_name.lstrip('.')}"
        sub_spec = sub_root / spec_name
        _write_spec_root(sub_spec, system_id=f"SYS-{spec_name.lstrip('.').upper()}")
        assert _resolve_repo_root(sub_spec) == sub_root.resolve()

    # Fresh non-git repos using .spec / specs / spec
    for spec_name in (".spec", "specs", "spec"):
        fresh_root = tmp_path / f"fresh_{spec_name.lstrip('.')}"
        fresh_spec = fresh_root / spec_name
        _write_spec_root(fresh_spec)
        assert _resolve_repo_root(fresh_spec) == fresh_root.resolve()
        created = add_memory(
            fresh_spec,
            title=f"Fresh {spec_name} memory",
            category="project",
            guidance="Keep spec paths scoped to subproject root.",
            auto_entities=False,
        )
        assert created["relative_path"].startswith(f"{spec_name}/memory/mem-")

    # Git repo itself named 'eidos' or 'specs' must NOT escape to its parent directory
    for repo_name in ("eidos", "specs", "spec"):
        named_repo = init_git_repo(tmp_path / "named_repos" / repo_name)
        assert _resolve_repo_root(named_repo) == named_repo.resolve()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_config_loader_rejects_symlinked_eidos_dir_and_ancestors(tmp_path: Path) -> None:
    """Config loader rejects symlinked eidos/ dir, symlinked ancestor dirs, and symlink loops."""
    outside = tmp_path / "outside_cfg"
    write_text(outside / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")

    # 1. repo/eidos -> outside (containing eidos.yaml)
    repo1 = init_git_repo(tmp_path / "repo_sym_eidos")
    (repo1 / "eidos").symlink_to(outside)

    found1 = find_config_file(eidos_dir=repo1 / "eidos", repo_root=repo1)
    assert found1 == repo1 / "eidos" / CONFIG_FILENAME  # unresolved, never dereferenced to outside

    with pytest.raises(ConfigValidationError) as exc1:
        load_repo_config(eidos_dir=repo1 / "eidos", repo_root=repo1, env={})
    assert any("symbolic link" in e for e in exc1.value.errors)

    with pytest.raises(ConfigValidationError):
        load_repo_config(repo_root=repo1, env={})

    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=repo1 / "eidos", env={})

    errs1 = validate_config_file(repo1 / "eidos" / CONFIG_FILENAME, repo_root=repo1)
    assert any("symbolic link" in e for e in errs1)

    # 2. Intermediate symlinked ancestor: repo2/sub -> outside_sub (containing eidos/eidos.yaml)
    outside_sub = tmp_path / "outside_sub"
    write_text(outside_sub / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    repo2 = init_git_repo(tmp_path / "repo_sym_ancestor")
    (repo2 / "sub").symlink_to(outside_sub)

    with pytest.raises(ConfigValidationError) as exc2:
        load_repo_config(eidos_dir=repo2 / "sub" / "eidos", repo_root=repo2, env={})
    assert any("symbolic link" in e for e in exc2.value.errors)

    # 3. Internal symlink (repo3/eidos -> repo3/real_eidos) is also rejected
    repo3 = init_git_repo(tmp_path / "repo_internal_sym")
    write_text(repo3 / "real_eidos" / CONFIG_FILENAME, "version: 1\n")
    (repo3 / "eidos").symlink_to(repo3 / "real_eidos")
    _, errs3 = load_repo_config_with_errors(eidos_dir=repo3 / "eidos", repo_root=repo3, env={})
    assert any("symbolic link" in e for e in errs3)

    # 4. Symlink loop at repo4/eidos -> repo4/eidos fails closed without crashing
    repo4 = init_git_repo(tmp_path / "repo_sym_loop")
    (repo4 / "eidos").symlink_to(repo4 / "eidos")
    _, errs4 = load_repo_config_with_errors(eidos_dir=repo4 / "eidos", repo_root=repo4, env={})
    assert errs4


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_config_loader_allows_valid_symlinked_mount_parent(tmp_path: Path) -> None:
    """Valid symlinked mount/parent directories above repo_root work while symlinks inside repo_root stay rejected."""
    real_mount = tmp_path / "nvme_work"
    outside = tmp_path / "outside_escape"
    write_text(outside / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")

    # Non-git repo under a symlinked mount parent (where fallback `.git` stop does NOT mask the mount symlink)
    real_repo = real_mount / "service_repo"
    write_text(real_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    (real_repo / "bad_eidos").symlink_to(outside)

    mnt_link = tmp_path / "mnt_work"
    mnt_link.symlink_to(real_mount)
    mnt_repo = mnt_link / "service_repo"

    # Absolute eidos_dir under symlinked mount loads cleanly
    found_abs = find_config_file(eidos_dir=mnt_repo / "eidos", repo_root=mnt_repo)
    assert found_abs == (real_repo / "eidos" / CONFIG_FILENAME).resolve()
    cfg_abs = load_repo_config(eidos_dir=mnt_repo / "eidos", repo_root=mnt_repo, env={})
    assert cfg_abs.drift.strict is True

    # Relative eidos_dir anchored to symlinked mount repo_root loads cleanly
    found_rel = find_config_file(eidos_dir=Path("eidos"), repo_root=mnt_repo)
    assert found_rel == (real_repo / "eidos" / CONFIG_FILENAME).resolve()
    cfg_rel = load_repo_config(eidos_dir=Path("eidos"), repo_root=mnt_repo, env={})
    assert cfg_rel.drift.strict is True

    # Symlink INSIDE the symlinked-mount repo_root is still rejected!
    with pytest.raises(ConfigValidationError) as exc_abs:
        load_repo_config(eidos_dir=mnt_repo / "bad_eidos", repo_root=mnt_repo, env={})
    assert any("symbolic link" in e for e in exc_abs.value.errors)

    with pytest.raises(ConfigValidationError) as exc_rel:
        load_repo_config(eidos_dir=Path("bad_eidos"), repo_root=mnt_repo, env={})
    assert any("symbolic link" in e for e in exc_rel.value.errors)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_config_symlinked_repo_root_and_uncollapsed_dotdot(tmp_path: Path) -> None:
    """Valid symlinked repo roots pass while <symlink>/.. is rejected before normpath collapses it."""
    outside = tmp_path / "outside_cfg"
    write_text(outside / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")

    real_repo = tmp_path / "real_repo"
    (real_repo / "sub").mkdir(parents=True)
    write_text(real_repo / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  strict: true\n")
    (real_repo / "link_dir").symlink_to(outside)

    link_repo = tmp_path / "link_repo"
    link_repo.symlink_to(real_repo)

    # Valid config under symlinked repo_root loads cleanly across absolute, relative, and omitted eidos_dir
    assert (
        find_config_file(eidos_dir=link_repo / "eidos", repo_root=link_repo)
        == (real_repo / "eidos" / CONFIG_FILENAME).resolve()
    )
    assert load_repo_config(eidos_dir=link_repo / "eidos", repo_root=link_repo, env={}).drift.strict is True
    assert load_repo_config(eidos_dir=Path("eidos"), repo_root=link_repo, env={}).drift.strict is True
    assert load_repo_config(repo_root=link_repo, env={}).drift.strict is True
    assert validate_config_file(link_repo / "eidos" / CONFIG_FILENAME, repo_root=link_repo) == []

    # <symlink>/.. MUST be rejected BEFORE os.path.normpath collapses it (both repo_root=None and explicit repo_root)
    dotdot_sym = real_repo / "link_dir" / ".." / "eidos" / CONFIG_FILENAME
    errs_no_root = validate_config_file(dotdot_sym)
    assert any("symbolic link" in e for e in errs_no_root)
    errs_with_root = validate_config_file(dotdot_sym, repo_root=real_repo)
    assert any("symbolic link" in e for e in errs_with_root)
    errs_link_repo_dotdot = validate_config_file(
        link_repo / "link_dir" / ".." / "eidos" / CONFIG_FILENAME, repo_root=link_repo
    )
    assert any("symbolic link" in e for e in errs_link_repo_dotdot)

    assert find_config_file(eidos_dir=real_repo / "link_dir" / ".." / "eidos", repo_root=real_repo) == dotdot_sym
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=real_repo / "link_dir" / ".." / "eidos", repo_root=real_repo, env={})
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=real_repo / "link_dir" / ".." / "eidos", env={})

    # Also reject when OS-resolved <symlink>/../eidos/eidos.yaml exists outside repo while repo has no eidos.yaml
    ext_parent = tmp_path / "ext_parent"
    (ext_parent / "child").mkdir(parents=True)
    write_text(ext_parent / "eidos" / CONFIG_FILENAME, "version: 1\ndrift:\n  warn_only: true\n")
    empty_repo = tmp_path / "empty_repo"
    (empty_repo / "eidos").mkdir(parents=True)
    (empty_repo / "escape_link").symlink_to(ext_parent / "child")
    with pytest.raises(ConfigValidationError):
        load_repo_config(eidos_dir=empty_repo / "escape_link" / ".." / "eidos", repo_root=empty_repo, env={})

    # Positive controls: benign real_repo/sub/../eidos/eidos.yaml (no symlinks) passes both ways
    benign_dotdot = real_repo / "sub" / ".." / "eidos" / CONFIG_FILENAME
    assert validate_config_file(benign_dotdot) == []
    assert validate_config_file(benign_dotdot, repo_root=real_repo) == []
    assert validate_config_file(link_repo / "sub" / ".." / "eidos" / CONFIG_FILENAME, repo_root=link_repo) == []


def test_discover_polyglot_test_files_respects_gitignore_and_gitattributes_when_empty(tmp_path: Path) -> None:
    """When git tracks zero non-ignored files, discover_polyglot_test_files must NOT leak gitignored/generated tests."""
    # 1. Git repo where the only test file is gitignored
    repo_ign = init_git_repo(tmp_path / "git_all_ignored")
    write_text(repo_ign / ".gitignore", "tests/\n.gitignore\n")
    write_text(repo_ign / "tests" / "test_secret.py", "def test_hidden():\n    assert True\n")

    assert discover_polyglot_test_files(repo_ign) == {}

    # 2. Git repo where all tracked files are marked linguist-generated in .gitattributes
    repo_gen = init_git_repo(tmp_path / "git_all_generated")
    write_text(repo_gen / ".gitattributes", "* linguist-generated\n")
    write_text(repo_gen / "tests" / "test_generated.py", "def test_gen():\n    assert True\n")
    commit_all(repo_gen, "commit generated test")

    assert discover_polyglot_test_files(repo_gen) == {}

    # 3. Positive control: non-ignored test file is still discovered while ignored sibling is excluded
    write_text(repo_ign / ".gitignore", "tests/test_secret.py\n")
    write_text(repo_ign / "tests" / "test_real.py", "def test_ok():\n    assert True\n")
    assert list(discover_polyglot_test_files(repo_ign).keys()) == ["tests/test_real.py"]

    # 4. Positive control: non-git directory still discovers test files via os.walk
    nongit = tmp_path / "nongit_tests"
    write_text(nongit / "tests" / "test_plain.py", "def test_plain():\n    assert True\n")
    assert list(discover_polyglot_test_files(nongit).keys()) == ["tests/test_plain.py"]


# ---------------------------------------------------------------------------
# Section 5: CLI guards, doctor, portal, index, config & spec/delta commands
# ---------------------------------------------------------------------------


def test_echo_json_and_fail_cli_sanitize_lone_surrogates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """echo_json and fail_cli emit valid UTF-8 JSON (parseable by orjson & json) on lone surrogates."""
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
    _init_repo_with_eidos(repo, with_eidos=True, commit=False)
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


def test_drift_fails_closed_on_nonexistent_and_file_paths(tmp_path: Path) -> None:
    """eidos drift fails closed with exit 1 & valid JSON on nonexistent -p and file -p, while allowing --head trees."""
    missing = tmp_path / "does_not_exist" / "eidos"
    res_missing_u = runner.invoke(app, ["drift", "-p", str(missing), "--uncommitted", "--json"])
    assert res_missing_u.exit_code == 1
    payload_u = _parse_json(res_missing_u)
    assert payload_u["is_clean"] is False
    assert "not found" in payload_u["error"].lower()

    res_missing_head = runner.invoke(app, ["drift", "-p", str(missing), "--json"])
    assert res_missing_head.exit_code == 1
    assert _parse_json(res_missing_head)["is_clean"] is False

    plain_file = write_text(tmp_path / "not_a_dir.txt", "hello\n")
    res_file_json = runner.invoke(app, ["drift", "-p", str(plain_file), "--uncommitted", "--json"])
    assert res_file_json.exit_code == 1
    payload_f = _parse_json(res_file_json)
    assert payload_f["is_clean"] is False
    assert "not a directory" in payload_f["error"].lower()

    res_file_rich = runner.invoke(app, ["drift", "-p", str(plain_file), "--uncommitted"])
    assert res_file_rich.exit_code == 1
    assert "not a directory" in res_file_rich.output.lower()

    # Commit-range --head where eidos/ exists ONLY in the target branch tree still works, while missing in --head fails closed
    repo = init_git_repo(tmp_path / "branch_tree_repo")
    write_text(repo / "README.md", "# Root\n")
    commit_all(repo, "initial without eidos")

    run_git(repo, "checkout", "-q", "-b", "feat-with-eidos")
    _write_spec_root(repo / "eidos")
    commit_all(repo, "add eidos on feature branch")
    run_git(repo, "checkout", "-q", "main")
    assert not (repo / "eidos").exists()

    res_head_ok = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "feat-with-eidos", "-p", str(repo / "eidos"), "--json"],
    )
    assert res_head_ok.exit_code == 0, res_head_ok.output
    assert _parse_json(res_head_ok)["is_clean"] is True

    res_head_missing = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "feat-with-eidos", "-p", str(repo / "no_such_specs"), "--json"],
    )
    assert res_head_missing.exit_code == 1
    assert _parse_json(res_head_missing)["is_clean"] is False


def test_validate_and_context_reject_regular_file_paths(tmp_path: Path) -> None:
    """eidos validate <file> and eidos context -p <file> fail closed cleanly (even inside monorepos)."""
    mono = init_git_repo(tmp_path / "mono_file_guard")
    sub = mono / "services" / "api"
    write_minimal_eidos(sub, system_id="SYS-DEMO", title="Demo System")
    target_file = write_text(sub / "plain.txt", "not a directory\n")

    # eidos validate <file>
    val_json = runner.invoke(app, ["validate", str(target_file), "--json"])
    assert val_json.exit_code == 1
    val_payload = _parse_json(val_json)
    assert val_payload["is_clean"] is False
    assert "not a directory" in val_payload["error"].lower()

    val_rich = runner.invoke(app, ["validate", str(target_file)])
    assert val_rich.exit_code == 1
    assert "not a directory" in val_rich.output.lower()

    # eidos context -p <file>
    ctx_json = runner.invoke(app, ["context", "-p", str(target_file), "--json"])
    assert ctx_json.exit_code == 1
    ctx_payload = _parse_json(ctx_json)
    assert "not a directory" in ctx_payload["error"].lower()

    ctx_rich = runner.invoke(app, ["context", "-p", str(target_file)])
    assert ctx_rich.exit_code == 1
    assert "not a directory" in ctx_rich.output.lower()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_doctor_normalizes_trailing_eidos_dir(tmp_path: Path) -> None:
    """eidos doctor -p <repo>/eidos operates on <repo>, never inside eidos/, and rejects symlinked eidos/."""
    repo = init_git_repo(tmp_path / "plugin_norm_repo")
    eidos_dir = write_minimal_eidos(repo, system_id="SYS-DEMO", title="Demo System")
    project_agents_md_block(repo, force=True)
    _write_skill(repo)

    res_ver = runner.invoke(app, ["doctor", "-p", str(eidos_dir), "--json"])
    assert res_ver.exit_code == 0, res_ver.output
    assert _parse_json(res_ver)["checks"]["agent_plugin"]["status"] == "up_to_date"

    # Repo genuinely named 'eidos' must NOT be stripped to its parent
    named_repo = init_git_repo(tmp_path / "named_parent" / "eidos")
    write_minimal_eidos(named_repo / "eidos", system_id="SYS-DEMO", title="Demo System")
    project_agents_md_block(named_repo, force=True)
    _write_skill(named_repo)
    res_named = runner.invoke(app, ["doctor", "-p", str(named_repo), "--json"])
    assert res_named.exit_code == 0, res_named.output
    assert _parse_json(res_named)["checks"]["agent_plugin"]["status"] == "up_to_date"

    # Symlinked <repo>/eidos must NOT be silently stripped to <repo>; must be rejected
    outside = tmp_path / "outside_plugin_eidos"
    outside.mkdir()
    sym_repo = tmp_path / "sym_plugin_repo"
    sym_repo.mkdir()
    (sym_repo / "eidos").symlink_to(outside)
    res_sym = runner.invoke(app, ["doctor", "-p", str(sym_repo / "eidos")])
    assert res_sym.exit_code == 1


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_doctor_onboarding_governance_rejects_symlinks(tmp_path: Path) -> None:
    """eidos doctor onboarding check ignores symlinked external skills and rejects symlinked AGENTS.md."""
    outside = tmp_path / "outside_doctor"
    outside_skill_md = write_text(
        outside / "skills" / "eidos" / "SKILL.md",
        "---\nname: eidos\nmetadata:\n  version: '3.2.0'\n---\n# Outside\n",
    )

    # 1. Symlinked .claude parent dir -> outside does NOT count as installed skill
    ws1 = tmp_path / "doc_sym_parent"
    ws1.mkdir()
    (ws1 / ".claude").symlink_to(outside)
    chk1 = _check_onboarding_governance(ws1)
    assert chk1["expected"] is False
    assert chk1["status"] == "not_installed"

    # 2. Non-canonical symlink .claude/skills/eidos -> outside/skills/eidos does NOT count
    ws2 = tmp_path / "doc_sym_custom"
    (ws2 / ".claude" / "skills").mkdir(parents=True)
    (ws2 / ".claude" / "skills" / "eidos").symlink_to(outside / "skills" / "eidos")
    chk2 = _check_onboarding_governance(ws2)
    assert chk2["expected"] is False
    assert chk2["status"] == "not_installed"

    # 3. Symlinked .agents/skills/eidos/SKILL.md -> outside SKILL.md does NOT count
    ws3 = tmp_path / "doc_sym_skillmd"
    (ws3 / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (ws3 / ".agents" / "skills" / "eidos" / "SKILL.md").symlink_to(outside_skill_md)
    chk3 = _check_onboarding_governance(ws3)
    assert chk3["expected"] is False
    assert chk3["status"] == "not_installed"

    # 4. Real installed skill + symlinked AGENTS.md pointing to external opted-out/valid file FAILS governance!
    ws4 = init_git_repo(tmp_path / "doc_sym_agents_md")
    init_repository(ws4, title="Doctor Symlink Test")
    _write_skill(ws4)
    project_agents_md_block(ws4, force=True)
    external_agents = write_text(outside / "AGENTS.md", "# External Opt-Out\n<!-- eidos:agents-md off -->\n")
    (ws4 / "AGENTS.md").unlink()
    (ws4 / "AGENTS.md").symlink_to(external_agents)

    chk4 = _check_onboarding_governance(ws4)
    assert chk4["expected"] is True
    assert chk4["ok"] is False
    assert chk4["status"] == "symlink"

    doc_res = runner.invoke(app, ["doctor", "--path", str(ws4 / "eidos"), "--json"])
    assert doc_res.exit_code == 1
    doc_payload = _parse_json(doc_res)
    assert doc_payload["checks"]["agents_md"]["ok"] is False
    assert doc_payload["checks"]["agents_md"]["status"] == "symlink"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_doctor_cli_rejects_symlinked_and_looping_project_dir_before_config(tmp_path: Path) -> None:
    """doctor rejects symlinked or ELOOP project_dir before loading external eidos.yaml."""
    outside = tmp_path / "outside_plugin_proj"
    # Invalid YAML inside outside project: if config loader dereferenced sym_proj, it would surface YAML error instead of symlink refusal!
    write_text(outside / "eidos" / CONFIG_FILENAME, "version: [broken_external_yaml\n")

    sym_proj = tmp_path / "sym_proj"
    sym_proj.symlink_to(outside)

    loop_proj = tmp_path / "loop_proj"
    loop_proj.symlink_to(loop_proj)

    for cmd in (
        ["doctor", "--path", str(sym_proj)],
        ["doctor", "--path", str(sym_proj), "--json"],
        ["doctor", "--path", str(loop_proj)],
        ["doctor", "--path", str(loop_proj), "--json"],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1, f"Expected exit 1 for {cmd}: {res.output}"
        assert res.exception is None or isinstance(res.exception, SystemExit)
        assert "symlink" in res.output.lower()
        assert "broken_external_yaml" not in res.output
        assert "Invalid YAML" not in res.output


def test_doctor_fails_closed_on_unreadable_or_file_eidos_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """doctor reports healthy=False (exit 1) when ./eidos is a regular file or unreadable directory."""
    # 1. Regular file ./eidos blocking init
    file_repo = init_git_repo(tmp_path / "file_eidos_repo")
    write_text(file_repo / "eidos", "not a dir\n")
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
    uninit_repo = init_git_repo(tmp_path / "uninit_repo")
    monkeypatch.chdir(uninit_repo)
    res_uninit = runner.invoke(app, ["doctor", "--json"])
    assert res_uninit.exit_code == 0, res_uninit.output
    assert _parse_json(res_uninit)["healthy"] is True

    if not _IS_POSIX_NON_ROOT:
        return

    # 3. chmod 000 and chmod 0444 eidos/ directory
    locked_repo = tmp_path / "locked_eidos_repo"
    eidos_dir = _init_repo_with_eidos(locked_repo, with_eidos=True)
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


def test_doctor_rejects_bare_repo_and_dot_git_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """doctor requires git rev-parse --is-inside-work-tree stdout == 'true'."""
    bare = tmp_path / "bare.git"
    bare.mkdir()
    run_git(bare, "init", "--bare")
    monkeypatch.chdir(bare)

    res_bare = runner.invoke(app, ["doctor", "--json"])
    assert res_bare.exit_code == 1
    bp = _parse_json(res_bare)
    assert bp["healthy"] is False
    assert bp["checks"]["git_repository"]["ok"] is False

    normal = tmp_path / "normal_repo"
    _init_repo_with_eidos(normal, with_eidos=True)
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


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_portal_cli_refuses_symlinked_eidos_dir_before_config_and_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """eidos portal serve/build rejects symlinked eidos_dir and symlink parents before loading config or writing."""
    outside = tmp_path / "outside_portal"
    evil_specs = _write_spec_root(outside / "evil_specs")
    write_text(
        evil_specs / CONFIG_FILENAME,
        "version: 1\nportal:\n  serve:\n    port: 9999\n  build:\n    out_dir: pwned_site\n",
    )

    repo = tmp_path / "portal_sym_repo"
    repo.mkdir()
    (repo / "eidos").symlink_to(evil_specs)

    repo_parent = tmp_path / "portal_sym_parent"
    repo_parent.mkdir()
    (repo_parent / "sub").symlink_to(outside)

    repo_loop = tmp_path / "portal_loop_repo"
    repo_loop.mkdir()
    (repo_loop / "eidos").symlink_to(repo_loop / "eidos")

    serve_called: list[dict[str, Any]] = []
    build_called: list[dict[str, Any]] = []
    monkeypatch.setattr(
        portal_cmd_mod,
        "run_portal_server",
        lambda **kw: serve_called.append(kw),
    )
    monkeypatch.setattr(
        portal_cmd_mod,
        "build_static_portal",
        lambda **kw: build_called.append(kw) or Path(kw["output_dir"]),
    )

    for cmd in (
        ["portal", "serve", "--path", str(repo / "eidos")],
        ["portal", "build", "--path", str(repo / "eidos")],
        ["portal", "build", "--path", str(repo)],
        ["portal", "build", "--path", str(repo_parent / "sub" / "evil_specs")],
        ["portal", "serve", "--path", str(repo_loop / "eidos")],
        ["portal", "build", "--path", str(repo_loop / "eidos")],
    ):
        res = runner.invoke(app, cmd)
        assert res.exit_code == 1, f"Expected exit 1 for {cmd}, got {res.exit_code}: {res.output}"
        assert "symbolic link" in res.output.lower() or "symlink" in res.output.lower()

    assert serve_called == []
    assert build_called == []
    assert not (outside / "pwned_site").exists()

    # Positive control: valid non-symlink eidos_dir succeeds
    valid_repo = tmp_path / "portal_valid_repo"
    write_minimal_eidos(valid_repo, system_id="SYS-DEMO", title="Demo System")
    res_ok = runner.invoke(
        app,
        ["portal", "build", "--path", str(valid_repo / "eidos"), "--out", str(tmp_path / "ok_out")],
    )
    assert res_ok.exit_code == 0, res_ok.output
    assert len(build_called) == 1


def test_uninitialized_named_repo_and_config_init_routing(tmp_path: Path) -> None:
    """Uninitialized repos named eidos/specs/spec never escape repo_root, and -p <uninit_repo> routes to eidos/."""
    for name in ("eidos", "specs", "spec"):
        repo = init_git_repo(tmp_path / f"container_{name}" / name)
        spec_root, repo_root = resolve_spec_and_repo_roots(repo)
        assert repo_root == repo.resolve(), f"repo named '{name}' escaped to {repo_root}"
        assert spec_root == repo.resolve()
        assert resolve_cli_eidos_dir(repo) == repo / "eidos"

        # `eidos -p <uninit_repo> config init` MUST NOT write orphaned <repo>/eidos.yaml at repo root
        res_cfg = runner.invoke(app, ["-p", str(repo), "config", "init", "--json"])
        assert res_cfg.exit_code == 1
        assert not (repo / CONFIG_FILENAME).exists()
        assert "eidos init" in _parse_json(res_cfg)["error"].lower()

    # Ordinary uninitialized git repo also routes to <repo>/eidos and refuses orphaned root eidos.yaml
    uninit = init_git_repo(tmp_path / "plain_uninit_repo")
    assert resolve_cli_eidos_dir(uninit) == uninit / "eidos"
    res_plain = runner.invoke(app, ["-p", str(uninit), "config", "init", "--json"])
    assert res_plain.exit_code == 1
    assert not (uninit / CONFIG_FILENAME).exists()

    # Positive control: flat-spec git repo with system.md directly at root stays at repo root
    flat_repo = init_git_repo(tmp_path / "flat_spec_git")
    _write_spec_root(flat_repo)
    assert resolve_cli_eidos_dir(flat_repo) == flat_repo


def test_resolve_cli_eidos_dir_and_validate_git_repo_with_specs_dir(tmp_path: Path) -> None:
    """Git repos using specs/ resolve to specs/ for eidos validate & config init, while non-Eidos specs/ stay eidos/."""
    # 1. Git repo using specs/ with valid Eidos markers (plus unrelated root README.md)
    specs_repo = init_git_repo(tmp_path / "git_specs_repo")
    _write_spec_root(specs_repo / "specs", system_id="SYS-SPECS", title="Specs Repo")
    write_text(specs_repo / "README.md", "# Plain Readme\nNot an Eidos spec.\n")

    assert resolve_cli_eidos_dir(specs_repo) == specs_repo / "specs"

    res_val = runner.invoke(app, ["validate", str(specs_repo), "--json"])
    assert res_val.exit_code == 0, res_val.output
    payload = _parse_json(res_val)
    assert payload["is_clean"] is True
    assert payload["total_docs"] == 2

    res_cfg = runner.invoke(app, ["-p", str(specs_repo), "config", "init", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert (specs_repo / "specs" / CONFIG_FILENAME).is_file()
    assert not (specs_repo / CONFIG_FILENAME).exists()

    # 2. Uninitialized Git repo with an unrelated non-Eidos specs/ directory still resolves to eidos/
    non_eidos_specs = init_git_repo(tmp_path / "git_unrelated_specs")
    write_text(non_eidos_specs / "specs" / "openapi.yaml", "openapi: 3.1.0\n")
    assert resolve_cli_eidos_dir(non_eidos_specs) == non_eidos_specs / "eidos"


def test_config_schema_escapes_rich_markup_brackets(monkeypatch: pytest.MonkeyPatch) -> None:
    """eidos config schema renders literal [integer >= 0, integer >= 0] and [max_anchored, max_global] without stripping."""
    monkeypatch.setattr(config_cmd_mod, "console", Console(width=500, no_color=True))
    res = runner.invoke(app, ["config", "schema"])
    assert res.exit_code == 0, res.output
    assert "memory.tier_caps.anchor" in res.stdout
    assert "memory.tier_caps.guardrails" in res.stdout
    assert "memory.tier_caps.deep" in res.stdout
    assert "[integer >= 0, integer >= 0]" in res.stdout
    assert "[max_anchored, max_global]" in res.stdout
    assert "[2,0]" in res.stdout
    assert "[3,2]" in res.stdout
    assert "[5,3]" in res.stdout


def test_cli_blast_radius_preserves_php_fqcn_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """index blast-radius CLI passes PHP FQCNs verbatim while normalizing Windows backslash file paths."""
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService") is True
    assert _is_php_fqcn_query(r"\App\Billing\InvoiceService") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService::charge") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService->charge") is True
    assert _is_php_fqcn_query(r"App\Billing\InvoiceService::$fee") is True
    assert _is_php_fqcn_query(r"\DateTime::ATOM") is True
    assert _is_php_fqcn_query(r"C:\repo\src\app.py") is False
    assert _is_php_fqcn_query(r"\\server\share\file") is False
    assert _is_php_fqcn_query(r"..\src\app.py") is False
    assert _is_php_fqcn_query(r".\src\app.py") is False
    assert _is_php_fqcn_query(r"src\Billing\InvoiceService.php") is False
    assert _is_php_fqcn_query("App/Billing/InvoiceService") is False

    # Existing extensionless file on disk is NOT treated as a PHP FQCN
    write_text(tmp_path / "App" / "Billing" / "PlainFile", "data\n")
    assert _is_php_fqcn_query(r"App\Billing\PlainFile", repo_root=tmp_path) is False

    # CLI target passthrough check with stubbed index
    stub_repo = tmp_path / "cli_stub_repo"
    stub_eidos = write_minimal_eidos(stub_repo, system_id="SYS-DEMO", title="Demo System")
    write_text(stub_repo / "src" / "Billing" / "InvoiceService.php", "<?php\n")

    seen_targets: list[str] = []

    class _StubIndex:
        def resolve_blast_radius_targets(self, target: str) -> list[str]:
            seen_targets.append(target)
            return ["CMP-INVOICE"]

        def get_k_hop_neighborhood(
            self, target: str, max_depth: int = 2, min_confidence: str = "inferred"
        ) -> list[dict[str, Any]]:
            return [{"id": "CNT-BILLING", "depth": 1, "type": "tech/container", "title": "Billing"}]

    monkeypatch.setattr(index_cmd_mod, "get_architectural_index", lambda eidos_dir=None: _StubIndex())

    for fqcn in (
        r"App\Billing\InvoiceService",
        r"\App\Billing\InvoiceService",
        r"App\Billing\InvoiceService::charge",
        r"App\Billing\InvoiceService->charge",
    ):
        res = runner.invoke(app, ["index", "blast-radius", fqcn, "--path", str(stub_eidos), "--json"])
        assert res.exit_code == 0, res.output
        assert seen_targets[-1] == fqcn

    res_win = runner.invoke(
        app,
        ["index", "blast-radius", r"src\Billing\InvoiceService.php", "--path", str(stub_eidos), "--json"],
    )
    assert res_win.exit_code == 0, res_win.output
    assert seen_targets[-1] == "src/Billing/InvoiceService.php"


def test_index_blast_radius_preserves_php_fqcn_queries(tmp_path: Path) -> None:
    """End-to-end index blast-radius resolves indexed PHP namespace + class + method FQCNs."""
    php_repo = tmp_path / "php_repo"
    eidos_dir = write_minimal_eidos(php_repo, system_id="SYS-DEMO", title="Demo System")

    write_text(
        php_repo / "src" / "Billing" / "InvoiceService.php",
        "<?php\nnamespace App\\Billing;\n\nclass InvoiceService {\n    public function charge(int $cents): int {\n        return $cents;\n    }\n}\n",
    )
    write_text(
        eidos_dir / "architecture" / "containers" / "billing.md",
        "---\ntype: tech/container\nid: CNT-BILLING\ntitle: Billing\nstatus: active\ncontainer_type: service\nruntime: PHP 8.3\nsource_path: src/Billing\n---\n# Billing\n",
    )
    write_text(
        eidos_dir / "architecture" / "components" / "invoice-service.md",
        "---\ntype: tech/component\nid: CMP-INVOICE\ntitle: InvoiceService\ncontainer: CNT-BILLING\nstatus: active\nsource_path: src/Billing/InvoiceService.php\n---\n# InvoiceService\n",
    )

    for query in (
        r"App\Billing\InvoiceService",
        r"\App\Billing\InvoiceService",
        r"App\Billing\InvoiceService::charge",
    ):
        res = runner.invoke(app, ["index", "blast-radius", query, "--path", str(eidos_dir), "--json"])
        assert res.exit_code == 0, res.output
        payload = _parse_json(res)
        assert payload["query"] == query
        assert "CMP-INVOICE" in payload["resolved_entities"]
        assert any(n["id"] == "CNT-BILLING" for n in payload["neighbors"])


def test_delta_status_rejects_empty_positional_args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """delta status checks is not None so empty delta_id or new_status fails closed with exit 1."""
    repo = tmp_path / "delta_status_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=True)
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


def test_cli_int_bounds_emit_exit1_json_and_cap_eval_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--limit/--commits/--max-files/--top-k enforce 1..MAX_SAFE_CLI_INT via fail_cli (exit 1 + JSON)."""
    repo = tmp_path / "int_bounds_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=True)
    monkeypatch.chdir(repo)

    over_cap = str(MAX_SAFE_CLI_INT + 1)
    huge = "99999999999999999999999"

    bad_invocations = (
        ["index", "search", "Test", "--limit", "0", "--json"],
        ["index", "search", "Test", "--limit", "-3", "--json"],
        ["index", "search", "Test", "--limit", over_cap, "--json"],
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
        ["memory", "search", "Test", "--limit", "0", "--json"],
        ["memory", "search", "Test", "--limit", "-1", "--json"],
        ["memory", "search", "Test", "--limit", over_cap, "--json"],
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


def test_rootless_monorepo_validates_env_vars_before_empty_return(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """context --uncommitted and index affected-tests --uncommitted fail closed on bad EIDOS_* in clean rootless monorepos."""
    mono = init_git_repo(tmp_path / "rootless_mono")
    for sub in ("svc-a", "svc-b"):
        ok, msg, _ = init_repository(mono / sub, title=f"Service {sub}")
        assert ok, msg
    commit_all(mono, "init rootless monorepo")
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


def test_affected_tests_empty_file_and_empty_semantic_action_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """affected-tests --file '' and index semantic '' fail closed with exit 1."""
    repo = tmp_path / "empty_arg_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=True)
    write_text(repo / "dirty.py", "x = 1\n")
    monkeypatch.chdir(repo)

    # Empty/whitespace/comma-only --file never falls back to --uncommitted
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

    # index semantic "" fails closed identically to "   "
    for bad_action in ("", "   "):
        res_sem = runner.invoke(app, ["index", "semantic", bad_action, "--json"])
        assert res_sem.exit_code == 1, f"Expected exit 1 for semantic {bad_action!r}: {res_sem.output}"
        assert "Unknown semantic action" in _parse_json(res_sem)["error"]

    # Omitting action still defaults to status
    res_sem_ok = runner.invoke(app, ["index", "semantic", "--json"])
    assert res_sem_ok.exit_code == 0, res_sem_ok.output


def test_spec_discover_uninitialized_specs_or_eidos_dir_scans_target_not_parent(
    tmp_path: Path,
) -> None:
    """Uninitialized non-git dirs named specs/eidos/.spec scan themselves instead of parent."""
    for dirname in ("specs", "eidos", ".spec"):
        base = tmp_path / f"case_{dirname.strip('.')}"
        write_text(base / "package.json", '{"name": "parent-pkg"}\n')
        child = base / dirname
        write_text(child / "pyproject.toml", '[project]\nname = "child-pkg"\n')

        res = runner.invoke(app, ["spec", "discover", "-p", str(child), "--json"])
        assert res.exit_code == 0, f"{dirname}: {res.output}"
        bp = _parse_json(res)
        assert Path(bp["repo_root"]).resolve() == child.resolve()
        ids = [c["suggested_id"] for c in bp["containers"]]
        assert "CNT-CHILD-PKG" in ids
        assert "CNT-PARENT-PKG" not in ids

    # Positive control: initialized parent/eidos (with Eidos markers) still resolves repo_root to parent
    init_parent = tmp_path / "initialized_parent"
    init_eidos = _init_repo_with_eidos(init_parent, with_eidos=True)
    write_text(init_parent / "package.json", '{"name": "parent-init"}\n')
    res_init = runner.invoke(app, ["spec", "discover", "-p", str(init_eidos), "--json"])
    assert res_init.exit_code == 0, res_init.output
    bp_init = _parse_json(res_init)
    assert Path(bp_init["repo_root"]).resolve() == init_parent.resolve()


def test_delta_changelog_rejects_whitespace_empty_or_nul_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """delta changelog -o rejects empty, whitespace-only, and NUL-byte paths without writing literal files."""
    repo = tmp_path / "changelog_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=True)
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


def test_spec_show_rejects_agent_memory_and_schema_help_says_17(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """eidos spec show rejects MEM-* / agent/memory docs and spec schema --help says 17 schemas."""
    repo = tmp_path / "spec_mem_repo"
    _init_repo_with_eidos(repo, with_eidos=True, commit=True)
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


# ---------------------------------------------------------------------------
# Section 6: Markdown dialect & Mermaid structural validation
# ---------------------------------------------------------------------------


def test_markdown_dialect_escapes_commonmark_quotes_and_unclosed_list_fences() -> None:
    """Escaped Markdown prose, df[[col]], and CommonMark >>> quotes pass; unclosed list fences and real violations fail."""
    # 1. Escaped prose, HTML entities, and pandas/Python double-bracket indexing pass cleanly
    clean_samples = [
        r"Escaped \[\[not a wikilink\]\] and \[[partial]] and [\[partial]] and [[partial\]].",
        r"Regex \[^a-z\] and [\^a-z] and [^a-z\] character classes.",
        r"## Heading \{#id\}",
        r"## Heading \{#id}",
        r"## Heading {#id\}",
        r"## `code` \{#id\}",
        r"Escaped \::: warning",
        r"Escaped \!!! note",
        r"Escaped \???+ tip",
        "HTML entities &#91;&#91;not&#93;&#93; and &#123;#id&#125; and &amp; more.",
        "Select columns via df[[col_name]], arr[0][[1]], get_df()[[col]], and x_1[[0]].",
        ">>> nested 3 quotes",
        "> > > spaced nested 3 quotes",
        "> ```python\n> x = 1\n> ```",
        "> > ```python\n> > x = 1\n> > ```",
        "- Item\n\n  > ```python\n  > x = 1\n  > ```",
        r"Escaped \_underscore\_ and \-dash\- remain normal prose.",
    ]
    for sample in clean_samples:
        assert lint_markdown_dialect(sample + "\n") == [], f"Unexpected false positive for {sample!r}"

    # 2. Real unescaped violations remain caught (including after double backslash \\)
    assert [v.rule for v in lint_markdown_dialect(r"Double backslash \\[[real wikilink]]." + "\n")] == [
        "obsidian_wikilink"
    ]
    assert [v.rule for v in lint_markdown_dialect(r"Double backslash \\[^real]." + "\n")] == ["footnote_syntax"]
    assert [v.rule for v in lint_markdown_dialect(r"## Heading \\ {#id}" + "\n")] == ["pandoc_attr_list"]
    assert [v.rule for v in lint_markdown_dialect("Embed foo![[img.png]] here.\n")] == ["obsidian_wikilink"]

    # Multiline inline HTML comment preserves exact line numbers for subsequent wikilink
    multiline_cmt = lint_markdown_dialect("Line 1 <!-- multi\nline --> [[after]]\n")
    assert len(multiline_cmt) == 1
    assert multiline_cmt[0].rule == "obsidian_wikilink"
    assert multiline_cmt[0].body_line == 2

    # 3. GitLab fence-only '>>>' multiline quotes still fail on both opening and closing fence lines
    gl_v1 = lint_markdown_dialect(">>>\nGitLab quote\n>>>\n")
    assert [v.rule for v in gl_v1] == ["gitlab_multiline_quote", "gitlab_multiline_quote"]
    assert [v.body_line for v in gl_v1] == [1, 3]
    gl_v2 = lint_markdown_dialect(">>>   \t\nGitLab quote\n>>>\n")
    assert [v.rule for v in gl_v2] == ["gitlab_multiline_quote", "gitlab_multiline_quote"]

    # 4. Unclosed fence inside a list item ending with `> ``` ` (and 1-level blockquote ending with `> > ``` `) is caught
    list_unclosed = "- Item\n\n  ```python\n  x = 1\n  > ```\n"
    assert [v.rule for v in lint_markdown_dialect(list_unclosed)] == ["unclosed_fence"]

    bq1_unclosed = "> ```python\n> x = 1\n> > ```\n"
    assert [v.rule for v in lint_markdown_dialect(bq1_unclosed)] == ["unclosed_fence"]

    # 5. Linear-time ReDoS safety preserved across _WIKILINK_RE, _FOOTNOTE_RE, _has_pandoc_attr_list, _is_pure_html_comment
    is_instrumented = (
        "coverage" in sys.modules or sys.gettrace() is not None or bool(os.environ.get("PYTEST_XDIST_WORKER"))
    )
    budget_s = 1.5 if is_instrumented else 0.15
    t0 = time.perf_counter()
    assert _WIKILINK_RE.search("[[a" * 8_000) is None
    assert _FOOTNOTE_RE.search("[^a" * 8_000 + " ]") is None
    assert _has_pandoc_attr_list("## a" + " " * 12_000 + "{#a" + " " * 3_000) is False
    assert _is_pure_html_comment("<!--" * 4_000) is False
    assert time.perf_counter() - t0 < budget_s


def test_mermaid_extractor_blockquote_depth_and_single_line_structural_validation() -> None:
    """extract_mermaid_blocks tracks blockquote depth accurately and _validate_mermaid_structural scans line 0 statements."""
    # 1. Unclosed mermaid fence inside a list item ending with `> ``` ` is marked unclosed=True
    list_mermaid = "- Diagram:\n\n  ```mermaid\n  flowchart TD\n    A --> B\n  > ```\n"
    list_blocks = extract_mermaid_blocks(list_mermaid)
    assert len(list_blocks) == 1
    assert list_blocks[0].unclosed is True

    # Unclosed mermaid fence inside 1-level blockquote ending with `> > ``` ` is marked unclosed=True
    bq1_unclosed = "> ```mermaid\n> flowchart TD\n>   A --> B\n> > ```\n"
    bq1_blocks = extract_mermaid_blocks(bq1_unclosed)
    assert len(bq1_blocks) == 1
    assert bq1_blocks[0].unclosed is True

    # Properly closed mermaid fences inside 1-level and 2-level blockquotes remain closed (unclosed=False)
    bq_closed = (
        "> ```mermaid\n> flowchart TD\n>   A --> B\n> ```\n\n> > ```mermaid\n> > graph LR\n> >   C --> D\n> > ```\n"
    )
    closed_blocks = extract_mermaid_blocks(bq_closed)
    assert len(closed_blocks) == 2
    assert all(not b.unclosed for b in closed_blocks)

    # 2. Single-line semicolon-separated Mermaid diagrams on unquoted_lines[0]
    for invalid_diag in (
        "flowchart TD; subgraph s1; A --> B",
        "flowchart TD; end",
        "graph LR; subgraph g1; A --> B",
        "sequenceDiagram; loop Every minute; Alice->>Bob: Ping",
    ):
        ok, err = _validate_mermaid_structural(invalid_diag)
        assert ok is False, f"Expected invalid structural result for {invalid_diag!r}"
        assert err

    for valid_diag in (
        "flowchart TD; subgraph s1; A --> B; end",
        "graph LR; subgraph g1; A --> B; end",
        "sequenceDiagram; loop Every minute; Alice->>Bob: Ping; end",
        "sequenceDiagram; Alice->>Bob: Ping",
    ):
        ok, err = _validate_mermaid_structural(valid_diag)
        assert ok is True, f"Expected valid structural result for {valid_diag!r}, got {err!r}"
