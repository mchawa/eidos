"""Regression tests for Bug Hunt v4.1 Section 1 (Bugs 1.1 through 1.10: Plugin & Lifecycle)."""

from __future__ import annotations

import json
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from eidos.core.lifecycle.archiver import archive_deltas
from eidos.core.lifecycle.catalog import find_spec_by_id_or_path, resolve_safe_archive_dest
from eidos.core.lifecycle.delta_engine import apply_delta
from eidos.core.lifecycle.delta_verifier import _resolve_delta_lookup
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory.format import _derive_memory_summary, sanitize_memory_asciidoc_body
from eidos.core.lifecycle.scaffolder import create_spec
from eidos.core.spec.parser import parse_spec_file
from eidos.plugin import installer as installer_mod
from eidos.plugin.installer import (
    _any_eidos_skill_installed,
    _is_target_still_installed,
    install_plugin,
    uninstall_plugin,
)
from eidos.plugin.managed_block import BlockStatus, read_managed_block, remove_managed_block
from eidos.plugin.version import (
    _discover_installed_targets,
    _resolve_installed_eidos_skill_dir,
    _to_comparable_semver,
    check_cli_update_status,
    compare_semver,
    get_installed_plugin_version,
)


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
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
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
        f"= SpecDelta: {title}\n"
    )
    path.write_text(text, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Bug 1.1 [High]: Symlinked plugin parent / non-canonical skill traversal guard
# ---------------------------------------------------------------------------


def test_bug_1_1_uninstall_and_discovery_never_traverse_symlinked_plugin_parents(tmp_path: Path) -> None:
    """Uninstall, pruning, and discovery must never traverse symlinked parent dirs or external skill symlinks."""
    # 1. Symlinked parent directory: proj/.claude -> outside_claude
    outside_claude = tmp_path / "outside_claude"
    outside_skill_md = outside_claude / "skills" / "eidos" / "SKILL.md"
    outside_skill_md.parent.mkdir(parents=True)
    outside_skill_md.write_text("---\nname: eidos\nmetadata:\n  version: '3.2.0'\n---\n# Outside\n", encoding="utf-8")

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".claude").symlink_to(outside_claude)

    assert _any_eidos_skill_installed(proj, {}) is False
    assert _is_target_still_installed(proj, "claude", ".claude/skills") is False
    assert _discover_installed_targets(proj) == []
    assert _resolve_installed_eidos_skill_dir(proj)[1] is None
    assert get_installed_plugin_version(proj) is None

    res = uninstall_plugin("claude", project_dir=proj, allow_external_cli=False)
    assert len(res) == 1
    assert outside_skill_md.is_file(), "External SKILL.md must not be deleted through symlinked .claude!"
    assert (outside_claude / "skills").is_dir(), "External skills directory must not be pruned!"
    assert (proj / ".claude").is_symlink()

    # 2. Non-canonical custom skill symlink escaping project root: proj/.windsurf/skills/eidos -> outside_skill
    outside_ws_skill = tmp_path / "outside_ws_skill"
    outside_ws_skill.mkdir()
    outside_ws_md = outside_ws_skill / "SKILL.md"
    outside_ws_md.write_text("---\nname: eidos\nmetadata:\n  version: '3.2.0'\n---\n# External\n", encoding="utf-8")

    (proj / ".windsurf" / "skills").mkdir(parents=True)
    ws_link = proj / ".windsurf" / "skills" / "eidos"
    ws_link.symlink_to(outside_ws_skill)

    assert _resolve_installed_eidos_skill_dir(proj)[1] is None
    assert _discover_installed_targets(proj) == []
    assert _any_eidos_skill_installed(proj, {}) is False
    assert _is_target_still_installed(proj, "windsurf", ".windsurf/skills") is False

    uninstall_plugin("windsurf", project_dir=proj, allow_external_cli=False)
    assert outside_ws_md.is_file(), "External skill target must never be deleted!"
    assert ws_link.is_symlink(), "Non-canonical user symlink must not be removed!"

    # 3. Symlinked .agents parent directory: proj_agents/.agents -> outside_agents
    outside_agents = tmp_path / "outside_agents"
    outside_agents_md = outside_agents / "skills" / "eidos" / "SKILL.md"
    outside_agents_md.parent.mkdir(parents=True)
    outside_agents_md.write_text("---\nname: eidos\nmetadata:\n  version: '3.2.0'\n---\n# Outside\n", encoding="utf-8")

    proj_agents = tmp_path / "proj_agents"
    proj_agents.mkdir()
    (proj_agents / ".agents").symlink_to(outside_agents)

    assert _resolve_installed_eidos_skill_dir(proj_agents)[1] is None
    assert _discover_installed_targets(proj_agents) == []
    uninstall_plugin("cursor", project_dir=proj_agents, allow_external_cli=False)
    assert outside_agents_md.is_file()
    assert (outside_agents / "skills").is_dir()

    # 4. Positive control: real in-project claude + cursor install/discover/uninstall still works
    clean_ws = tmp_path / "clean_ws"
    clean_ws.mkdir()
    install_plugin(["claude", "cursor"], project_dir=clean_ws, allow_external_cli=False)
    assert get_installed_plugin_version(clean_ws) is not None
    assert _discover_installed_targets(clean_ws) == ["claude", "cursor"]
    uninstall_plugin(["claude", "cursor"], project_dir=clean_ws, allow_external_cli=False)
    assert not (clean_ws / ".claude").exists()
    assert not (clean_ws / ".agents").exists()


# ---------------------------------------------------------------------------
# Bug 1.2 [High]: Batch archive destination collision prevention
# ---------------------------------------------------------------------------


def test_bug_1_2_batch_archive_destination_collision_preserves_both_specs(tmp_path: Path) -> None:
    """Two deltas archived in the same batch must never resolve to the same archive filename."""
    ws = tmp_path / "batch_collision_ws"
    init_repository(ws, title="Batch Collision Test")
    eidos_dir = ws / "eidos"

    existing_arch = _write_delta(
        eidos_dir / "deltas" / "archive" / "dlt-foo.adoc",
        "DLT-2025-001",
        title="Existing Archived Foo",
    )
    src1 = _write_delta(eidos_dir / "deltas" / "dlt-foo.adoc", "DLT-2026-001", title="First Batch Delta")
    src2 = _write_delta(eidos_dir / "deltas" / "dlt-2026-001.adoc", "DLT-2026-002", title="Second Batch Delta")

    report = archive_deltas(eidos_dir, keep_recent=0, include_explorations=False)
    assert report["deltas"]["archived_count"] == 2
    assert set(report["deltas"]["archived_ids"]) == {"DLT-2026-001", "DLT-2026-002"}
    assert not src1.exists()
    assert not src2.exists()

    archived_files = sorted((eidos_dir / "deltas" / "archive").glob("*.adoc"))
    assert len(archived_files) == 3
    archived_ids = {parse_spec_file(fp).doc_id for fp in archived_files}
    assert archived_ids == {"DLT-2025-001", "DLT-2026-001", "DLT-2026-002"}
    assert parse_spec_file(existing_arch).doc_id == "DLT-2025-001"

    # Direct helper check: reserved_dests disambiguates even identical filenames/IDs
    arch_dir = tmp_path / "reserved_test_archive"
    d1 = resolve_safe_archive_dest(arch_dir, "dlt-2026-010.adoc", "DLT-2026-010", create_dir=False)
    d2 = resolve_safe_archive_dest(
        arch_dir,
        "dlt-2026-010.adoc",
        "DLT-2026-010",
        create_dir=False,
        reserved_dests={d1},
    )
    assert d1 != d2
    assert not arch_dir.exists()


# ---------------------------------------------------------------------------
# Bug 1.3 [High]: remove_managed_block with content=None preserves remaining targets
# ---------------------------------------------------------------------------


def test_bug_1_3_remove_managed_block_preserves_remaining_targets_when_content_is_none(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pruning one target with content=None must keep AGENTS.md and remaining sibling targets intact."""
    ws = tmp_path / "managed_block_ws"
    ws.mkdir()
    install_plugin(["cursor", "claude"], project_dir=ws, allow_external_cli=False)
    agents_md = ws / "AGENTS.md"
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
    install_plugin(["cursor", "claude"], project_dir=ws_mod, allow_external_cli=False)
    mod_agents = ws_mod / "AGENTS.md"
    mod_agents.write_text(
        mod_agents.read_text(encoding="utf-8").replace("Living Specifications", "Hand-Edited Specs"),
        encoding="utf-8",
    )
    res_mod = remove_managed_block(mod_agents, "agents-md", remove_target="claude")
    assert res_mod.status is BlockStatus.MODIFIED
    assert mod_agents.is_file()
    assert "Hand-Edited Specs" in mod_agents.read_text(encoding="utf-8")

    # 3. Uninstalling claude when locate_plugin_bundle() fails must NOT wipe cursor, .agents/skills, or skills-lock.json
    ws_uninst = tmp_path / "bundle_missing_ws"
    ws_uninst.mkdir()
    install_plugin(["cursor", "claude"], project_dir=ws_uninst, allow_external_cli=False)

    def _fail_bundle() -> Path:
        raise FileNotFoundError("Simulated missing bundle")

    monkeypatch.setattr(installer_mod, "locate_plugin_bundle", _fail_bundle)
    u_claude = uninstall_plugin("claude", project_dir=ws_uninst, allow_external_cli=False)
    assert u_claude[0].success is True
    assert (ws_uninst / "AGENTS.md").is_file()
    rem_block = read_managed_block(ws_uninst / "AGENTS.md", "agents-md")
    assert rem_block is not None and rem_block.targets == {"cursor": ".agents/skills"}
    assert (ws_uninst / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_uninst / "skills-lock.json").is_file()

    # Uninstalling the last remaining target (cursor) removes everything cleanly even without bundle
    u_cursor = uninstall_plugin("cursor", project_dir=ws_uninst, allow_external_cli=False)
    assert u_cursor[0].success is True
    assert not (ws_uninst / "AGENTS.md").exists()
    assert not (ws_uninst / ".agents" / "skills" / "eidos").exists()
    assert not (ws_uninst / "skills-lock.json").exists()


# ---------------------------------------------------------------------------
# Bug 1.4 [High]: Atomic all-or-nothing validation before archive writes/unlinks
# ---------------------------------------------------------------------------


def test_bug_1_4_archive_spec_collection_atomic_validation_before_disk_writes(tmp_path: Path) -> None:
    """A schema failure on any archive item must leave all files and directories completely untouched."""
    ws = tmp_path / "atomic_archive_ws"
    init_repository(ws, title="Atomic Archive Test")
    eidos_dir = ws / "eidos"

    valid_dlt = _write_delta(eidos_dir / "deltas" / "dlt-2026-001.adoc", "DLT-2026-001", title="Valid Delta")
    invalid_dlt = _write_delta(
        eidos_dir / "deltas" / "dlt-2026-002.adoc",
        "DLT-2026-002",
        title="Invalid VCS Delta",
        extra_yaml="vcs:\n  base_commit: not-a-hex-sha\n",
    )
    ref_pol = create_spec(eidos_dir, "policy", "POL-REF", "Referencing Policy")
    ref_pol.write_text(
        ref_pol.read_text(encoding="utf-8") + "\nSee eidos/deltas/dlt-2026-001.adoc.\n",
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


# ---------------------------------------------------------------------------
# Bug 1.5 [High]: Explicit path containment & no DLT-* prefix fallback
# ---------------------------------------------------------------------------


def test_bug_1_5_find_spec_by_id_or_path_and_resolve_delta_lookup_explicit_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit .adoc paths must enforce containment and include_archived without DLT-* prefix fallback."""
    # Monorepo layout: root/eidos and root/svc/eidos
    root = tmp_path / "monorepo"
    init_repository(root, title="Root System")
    svc_root = root / "svc"
    init_repository(svc_root, title="Service System")
    svc_eidos = svc_root / "eidos"

    exact_dlt = _write_delta(svc_eidos / "deltas" / "dlt-2026-001.adoc", "DLT-2026-001", title="Exact 001")
    followup_dlt = _write_delta(
        svc_eidos / "deltas" / "dlt-2026-001-followup-aaaa.adoc",
        "DLT-2026-001-FOLLOWUP-AAAA",
        title="Followup 001",
    )
    active_211 = _write_delta(
        svc_eidos / "deltas" / "dlt-2026-211-add-foo-5222.adoc",
        "DLT-2026-211-ADD-FOO-5222",
        title="Active 211",
    )
    archived_211 = _write_delta(
        svc_eidos / "deltas" / "archive" / "dlt-2026-211.adoc",
        "DLT-2026-211",
        title="Archived 211",
    )
    _write_delta(
        svc_eidos / "deltas" / "dlt-2026-999-extra-bbbb.adoc",
        "DLT-2026-999-EXTRA-BBBB",
        title="Extra 999",
    )
    outside_dlt = _write_delta(svc_root / "dlt-2026-211.adoc", "DLT-2026-211", title="Outside 211")
    assert outside_dlt.is_file()

    monkeypatch.chdir(root)

    # 1. Escaping relative path must return None (never strip dirs and match active_211)
    assert find_spec_by_id_or_path(svc_eidos, "../dlt-2026-211.adoc") is None
    assert find_spec_by_id_or_path(svc_eidos, str(outside_dlt)) is None

    # 2. Archived explicit path with include_archived=False must return None (never match active_211)
    assert find_spec_by_id_or_path(svc_eidos, "eidos/deltas/archive/dlt-2026-211.adoc", include_archived=False) is None
    assert find_spec_by_id_or_path(svc_eidos, "deltas\\archive\\dlt-2026-211.adoc", include_archived=False) is None
    assert (
        find_spec_by_id_or_path(svc_eidos, "eidos/deltas/archive/dlt-2026-211.adoc", include_archived=True)
        == archived_211.resolve()
    )

    # 3. Bare .adoc filename does NOT run DLT-* prefix matching when exact file is absent
    assert find_spec_by_id_or_path(svc_eidos, "dlt-2026-211.adoc", include_archived=False) is None
    assert find_spec_by_id_or_path(svc_eidos, "dlt-2026-001.adoc") == exact_dlt.resolve()

    # 4. Bare DLT-* ID prefix still resolves unambiguously
    assert find_spec_by_id_or_path(svc_eidos, "DLT-2026-211", include_archived=False) == active_211.resolve()

    # 5. _resolve_delta_lookup resolves explicit monorepo path to exact file, NOT followup prefix
    resolved_exact, err_exact = _resolve_delta_lookup(svc_eidos, "eidos/deltas/dlt-2026-001.adoc")
    assert err_exact is None
    assert resolved_exact == exact_dlt.resolve()
    assert resolved_exact != followup_dlt.resolve()

    # Nonexistent explicit path never hijacks a sibling prefix delta
    resolved_missing, err_missing = _resolve_delta_lookup(svc_eidos, "eidos/deltas/dlt-2026-999.adoc")
    assert err_missing is None and resolved_missing is None

    resolved_escape, err_escape = _resolve_delta_lookup(svc_eidos, "../dlt-2026-211.adoc")
    assert err_escape is None and resolved_escape is None


# ---------------------------------------------------------------------------
# Bug 1.6 [High]: Switching canonical symlink target to --copy preserves local edits
# ---------------------------------------------------------------------------


def test_bug_1_6_switch_canonical_symlink_to_copy_preserves_local_edits(tmp_path: Path) -> None:
    """Switching a symlinked custom skill target to --copy with force=False must preserve local edits and warn."""
    ws = tmp_path / "copy_preserve_ws"
    ws.mkdir()

    install_plugin("claude", project_dir=ws, copy=False, allow_external_cli=False)
    claude_skill_dir = ws / ".claude" / "skills" / "eidos"
    assert claude_skill_dir.is_symlink()

    skill_md = claude_skill_dir / "SKILL.md"
    custom_marker = "\n<!-- local team customization -->\n"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + custom_marker, encoding="utf-8")
    extra_note = claude_skill_dir / "references" / "local-team-note.md"
    extra_note.write_text("# Local Team Note\n", encoding="utf-8")

    # Switch to --copy with force=False: edits and extra files must survive + warning reported
    res_copy = install_plugin("claude", project_dir=ws, copy=True, force=False, allow_external_cli=False)
    assert len(res_copy) == 1 and res_copy[0].success is True
    assert not claude_skill_dir.is_symlink() and claude_skill_dir.is_dir()
    assert custom_marker in (claude_skill_dir / "SKILL.md").read_text(encoding="utf-8")
    assert (claude_skill_dir / "references" / "local-team-note.md").read_text(encoding="utf-8") == "# Local Team Note\n"
    assert "locally modified skill file(s) skipped" in res_copy[0].message
    assert not (ws / ".agents" / "skills" / "eidos").exists()

    # Negative/force control: switching to --copy with force=True DOES overwrite local edits
    ws_force = tmp_path / "copy_force_ws"
    ws_force.mkdir()
    install_plugin("claude", project_dir=ws_force, copy=False, allow_external_cli=False)
    f_skill_md = ws_force / ".claude" / "skills" / "eidos" / "SKILL.md"
    f_skill_md.write_text(f_skill_md.read_text(encoding="utf-8") + custom_marker, encoding="utf-8")
    res_force = install_plugin("claude", project_dir=ws_force, copy=True, force=True, allow_external_cli=False)
    assert res_force[0].success is True
    assert not (ws_force / ".claude" / "skills" / "eidos").is_symlink()
    assert custom_marker not in (ws_force / ".claude" / "skills" / "eidos" / "SKILL.md").read_text(encoding="utf-8")
    assert "locally modified" not in res_force[0].message

    # Unmodified symlink -> --copy with force=False emits zero warnings
    ws_clean = tmp_path / "copy_clean_ws"
    ws_clean.mkdir()
    install_plugin("claude", project_dir=ws_clean, copy=False, allow_external_cli=False)
    res_clean = install_plugin("claude", project_dir=ws_clean, copy=True, force=False, allow_external_cli=False)
    assert res_clean[0].success is True
    assert not (ws_clean / ".claude" / "skills" / "eidos").is_symlink()
    assert "locally modified" not in res_clean[0].message


# ---------------------------------------------------------------------------
# Bug 1.7 [Medium]: apply_delta rejects archived and rejected SpecDeltas
# ---------------------------------------------------------------------------


def test_bug_1_7_apply_delta_rejects_archived_and_rejected_deltas(tmp_path: Path) -> None:
    """apply_delta must never mutate archived SpecDeltas or apply rejected SpecDeltas."""
    ws = tmp_path / "apply_guard_ws"
    init_repository(ws, title="Apply Guard Test")
    eidos_dir = ws / "eidos"
    create_spec(eidos_dir, "container", "CNT-CORE", "Core Service")

    # 1. Active rejected delta must be rejected by apply_delta (verify=True and verify=False)
    rej_dlt = _write_delta(
        eidos_dir / "deltas" / "dlt-2026-077.adoc",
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
    arch_rej = eidos_dir / "deltas" / "archive" / "dlt-2026-077.adoc"
    assert arch_rej.is_file()
    ok_arch, msg_arch, p_arch = apply_delta(eidos_dir, "DLT-2026-077", verify=True)
    assert ok_arch is False
    assert "archived" in msg_arch.lower()
    assert p_arch == arch_rej.resolve()
    assert parse_spec_file(arch_rej).frontmatter["status"] == "rejected"

    # 3. Archived applied delta is also immutable to apply_delta
    arch_applied = _write_delta(
        eidos_dir / "deltas" / "archive" / "dlt-2026-078.adoc",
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
        eidos_dir / "deltas" / "dlt-2026-079.adoc",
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


# ---------------------------------------------------------------------------
# Bug 1.8 [Medium]: _to_comparable_semver SemVer 2.0.0 & PEP 440 precedence
# ---------------------------------------------------------------------------


def test_bug_1_8_to_comparable_semver_semver_and_pep440_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    """_to_comparable_semver must preserve both SemVer 2.0.0 pre-release and PEP 440 pre/post/dev precedence."""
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


# ---------------------------------------------------------------------------
# Bug 1.9 [Medium]: create_spec duplicate ID guard & 0-byte system.adoc placeholder
# ---------------------------------------------------------------------------


def test_bug_1_9_create_spec_duplicate_id_and_empty_system_placeholder(tmp_path: Path) -> None:
    """create_spec must overwrite empty system.adoc placeholders and reject duplicate entity IDs across all types."""
    # 1. Bare init_repository creates 0-byte system.adoc; create_spec("system", ...) must succeed
    ws = tmp_path / "bare_init_ws"
    ok, _msg, _created = init_repository(ws)
    assert ok is True
    eidos_dir = ws / "eidos"
    sys_file = eidos_dir / "system.adoc"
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

    # Whitespace-only placeholder system.adoc is also replaceable, while prose-only system.adoc is protected
    ws_blank = tmp_path / "blank_sys_ws"
    (ws_blank / "eidos").mkdir(parents=True)
    (ws_blank / "eidos" / "system.adoc").write_text("   \n\t\n", encoding="utf-8")
    create_spec(ws_blank / "eidos", "system", "SYS-BLANK", "Blank Replaced")
    assert parse_spec_file(ws_blank / "eidos" / "system.adoc").doc_id == "SYS-BLANK"

    ws_prose = tmp_path / "prose_sys_ws"
    (ws_prose / "eidos").mkdir(parents=True)
    (ws_prose / "eidos" / "system.adoc").write_text("= User Notes\nDo not overwrite.\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        create_spec(ws_prose / "eidos", "system", "SYS-PROSE", "Should Fail")
    assert "Do not overwrite." in (ws_prose / "eidos" / "system.adoc").read_text(encoding="utf-8")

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

    custom_cmp = eidos_dir / "architecture" / "components" / "custom-auth-file.adoc"
    custom_cmp.parent.mkdir(parents=True, exist_ok=True)
    custom_cmp.write_text(
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-APP\nstatus: active\nsource_path: src\n---\n= Auth\n",
        encoding="utf-8",
    )
    with pytest.raises(FileExistsError, match="CMP-AUTH"):
        create_spec(eidos_dir, "component", "CMP-AUTH", "Auth Duplicate")


# ---------------------------------------------------------------------------
# Bug 1.10 [Medium]: CommonMark fence rules in memory sanitizer & summary derivation
# ---------------------------------------------------------------------------


def test_bug_1_10_memory_sanitizer_and_summary_preserve_inline_triple_backticks() -> None:
    """Line-leading inline ```...``` spans must remain prose and not be treated as unclosed code fences."""
    raw = "```eidos drift``` is the pre-completion gate.\n\nAlways run it."
    san = sanitize_memory_asciidoc_body(raw)
    assert "[source," not in san
    assert "```eidos drift``` is the pre-completion gate." in san
    assert "Always run it." in san
    assert _derive_memory_summary("Fallback Title", raw) == "```eidos drift``` is the pre-completion gate."

    # 4-backtick inline span containing triple backticks
    raw_quad = "````code with ``` inside```` stays prose.\n\nSecond paragraph."
    san_quad = sanitize_memory_asciidoc_body(raw_quad)
    assert "[source," not in san_quad
    assert "````code with ``` inside```` stays prose." in san_quad
    assert _derive_memory_summary("Fallback Title", raw_quad) == "````code with ``` inside```` stays prose."

    # Inline tilde span ~~~...~~~
    raw_tilde = "~~~deprecated~~~ should remain prose.\n\nKeep running tests."
    san_tilde = sanitize_memory_asciidoc_body(raw_tilde)
    assert "[source," not in san_tilde
    assert "~~~deprecated~~~ should remain prose." in san_tilde
    assert _derive_memory_summary("Fallback Title", raw_tilde) == "~~~deprecated~~~ should remain prose."

    # Info string containing a backtick violates CommonMark §4.5 backtick fence rule
    raw_bad_info = "```python `not-a-fence`\nKeep this prose line."
    san_bad_info = sanitize_memory_asciidoc_body(raw_bad_info)
    assert "[source," not in san_bad_info
    assert "Keep this prose line." in san_bad_info

    # Positive controls: real fenced code blocks (backtick, tilde, and unclosed real fence) still convert cleanly
    real_blocks = "```python\nprint('ok')\n```\n\n~~~bash\necho hi\n~~~\n\nUnclosed:\n```\nplain code\n"
    san_real = sanitize_memory_asciidoc_body(real_blocks)
    assert "[source,python]\n----\nprint('ok')\n----" in san_real
    assert "[source,bash]\n----\necho hi\n----" in san_real
    assert "[source,text]\n----\nplain code\n----" in san_real
    assert _derive_memory_summary("Fallback Title", "```python\nprint('ok')\n```\n\nReal summary sentence.") == (
        "Real summary sentence."
    )


def test_bug_1_8_get_cli_release_semver_never_leaks_sort_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """get_cli_release_semver must return display SemVer, never synthetic _to_comparable_semver sort tags."""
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
