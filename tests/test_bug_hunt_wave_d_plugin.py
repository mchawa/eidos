"""Regression tests for Wave D plugin, scaffolder/init, blueprint discovery, and Markdown/Mermaid dialect fixes (D3, D4, D10, D11, D12, D13, D17)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import warnings
from pathlib import Path

import orjson
import pytest
from typer.testing import CliRunner

import eidos.plugin.agents_md as agents_md_mod
from eidos.cli.main import app
from eidos.core.lifecycle.blueprint_discovery import discover_repository_blueprint
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import create_spec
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
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import (
    BlockStatus,
    _mask_fenced_code_blocks,
    find_managed_block,
    is_managed_block_opted_out,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.version import (
    check_plugin_version_status,
    find_installed_eidos_skill,
    get_bundled_plugin_version,
)

runner = CliRunner()


def _write_skill(
    root: Path,
    rel_dir: str,
    *,
    name: str = "eidos",
    version: str | None = None,
    min_cli_version: str | None = None,
    raw_frontmatter: str | None = None,
) -> Path:
    skill_md = root / rel_dir / "SKILL.md"
    skill_md.parent.mkdir(parents=True, exist_ok=True)
    if raw_frontmatter is not None:
        skill_md.write_text(raw_frontmatter, encoding="utf-8")
        return skill_md
    lines = ["---", f"name: {name}", "description: Test skill", "metadata:"]
    if version is not None:
        lines.append(f'  version: "{version}"')
    if min_cli_version is not None:
        lines.append(f'  min_cli_version: "{min_cli_version}"')
    lines.extend(["---", f"# {name}", ""])
    skill_md.write_text("\n".join(lines), encoding="utf-8")
    return skill_md


def _set_spec_status(spec_path: Path, status: str) -> None:
    doc = parse_spec_file(spec_path)
    doc.frontmatter["status"] = status
    spec_path.write_text(dump_spec_document(doc.frontmatter, doc.body), encoding="utf-8")


# ---------------------------------------------------------------------------
# D3: Managed-block parser (indented/list-nested code blocks & multi-comment lines)
# ---------------------------------------------------------------------------


def test_d3_managed_block_masks_indented_and_list_fences_and_preserves_multicomment_text(tmp_path: Path) -> None:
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

    agents_md = tmp_path / "list_repo" / "AGENTS.md"
    agents_md.parent.mkdir(parents=True)
    agents_md.write_text(list_doc, encoding="utf-8")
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
    doc_repo = tmp_path / "doctor_list_repo"
    doc_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=doc_repo, check=True)
    (doc_repo / "AGENTS.md").write_text(list_doc, encoding="utf-8")
    _write_skill(doc_repo, ".agents/skills/eidos", version=get_bundled_plugin_version(), min_cli_version="0.41.0")
    res_init = runner.invoke(app, ["init", str(doc_repo), "--title", "List Fence App", "--force"])
    assert res_init.exit_code == 0, res_init.output
    assert (doc_repo / "AGENTS.md").read_text(encoding="utf-8").startswith(list_doc)
    res_doc = runner.invoke(app, ["doctor", "--path", str(doc_repo), "--json"])
    assert res_doc.exit_code == 0, res_doc.output
    assert orjson.loads(res_doc.stdout)["checks"]["agents_md"]["status"] == "valid"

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
    indented_path = tmp_path / "indented_agents.md"
    indented_path.write_text(indented_doc, encoding="utf-8")
    assert is_managed_block_opted_out(indented_path, "agents-md") is False
    res_ind = upsert_managed_block(indented_path, "agents-md", "real rules\n", force=True)
    assert res_ind.status is BlockStatus.APPENDED
    assert indented_path.read_text(encoding="utf-8").startswith(indented_doc)

    # 4-space indented marker without preceding blank line is also rejected by <=3-space rule
    lazy_indented = "Paragraph\n    <!-- eidos:begin agents-md -->\n    body\n    <!-- eidos:end agents-md -->\n"
    assert find_managed_block(lazy_indented, "agents-md") is None

    # <=3 spaces indentation still works as a real top-level managed block
    three_space = tmp_path / "three_space.md"
    three_space.write_text(
        "   <!-- eidos:begin agents-md sha256:000000000000 -->\nold\n   <!-- eidos:end agents-md -->\n",
        encoding="utf-8",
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
    mc_path = tmp_path / "multi_comment.md"
    mc_path.write_text(multi_comment_with_end, encoding="utf-8")
    res_mc = upsert_managed_block(mc_path, "agents-md", "rules\n", force=True)
    assert res_mc.status is BlockStatus.MALFORMED
    assert "KEEP THIS USER TEXT" in mc_path.read_text(encoding="utf-8")

    multi_comment_only = "<!-- eidos:begin agents-md --> KEEP THIS USER TEXT <!-- user comment -->\n"
    mc_only_path = tmp_path / "multi_comment_only.md"
    mc_only_path.write_text(multi_comment_only, encoding="utf-8")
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
    claude_ws.mkdir()
    (claude_ws / "CLAUDE.md").write_text(
        "# Claude\n\n- Example:\n\n    ```markdown\n    @AGENTS.md\n    ```\n\n    @AGENTS.md\n",
        encoding="utf-8",
    )
    res_cl = project_claude_import_block(claude_ws)
    assert res_cl is not None and res_cl.status is BlockStatus.APPENDED
    assert "<!-- eidos:begin claude-import" in (claude_ws / "CLAUDE.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# D10: remove_managed_block(..., force=False) protects hand-edited blocks
# ---------------------------------------------------------------------------


def test_d10_remove_managed_block_protects_hand_edited_content_on_full_removal(tmp_path: Path) -> None:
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
    no_sha_path.write_text(no_sha_text, encoding="utf-8")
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


# ---------------------------------------------------------------------------
# D4: Multi-client skill discovery in version.py / eidos doctor
# ---------------------------------------------------------------------------


def test_d4_doctor_detects_outdated_and_invalid_skills_across_secondary_client_dirs(tmp_path: Path) -> None:
    """check_plugin_version_status and eidos doctor evaluate non-symlinked Eidos skills across all .*/skills/ dirs."""
    expected_ver = get_bundled_plugin_version()

    # 1. Primary .claude up-to-date + secondary .cursor outdated -> doctor fails reporting .cursor copy
    ws = tmp_path / "multi_client_ws"
    ws.mkdir()
    init_repository(ws, title="Multi Client WS")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=ws, check=True)
    project_agents_md_block(ws, force=True)
    _write_skill(ws, ".claude/skills/eidos", version=expected_ver, min_cli_version="0.41.0")
    _write_skill(ws, ".cursor/skills/eidos", version="1.0.0", min_cli_version="0.41.0")

    st_out = check_plugin_version_status(ws)
    assert st_out["status"] == "outdated"
    assert st_out["skill_path"] == ".cursor/skills/eidos/SKILL.md"
    assert st_out["installed_version"] == "1.0.0"

    res_doc = runner.invoke(app, ["doctor", "--path", str(ws), "--json"])
    assert res_doc.exit_code == 1
    doc_payload = orjson.loads(res_doc.stdout)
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


# ---------------------------------------------------------------------------
# D11: Atomic initializer validation & scaffolder parent filtering/validation
# ---------------------------------------------------------------------------


def test_d11_initializer_prevalidates_in_memory_and_rolls_back_on_validation_failure(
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
    existing_eidos.mkdir(parents=True)
    user_spec = existing_eidos / "system.md"
    user_spec.write_text("# Pre-existing broken file\n", encoding="utf-8")
    ok_force_rb, _msg_f, created_f = init_repository(existing_repo, force=True)
    assert ok_force_rb is False
    assert created_f == []
    assert user_spec.read_text(encoding="utf-8") == "# Pre-existing broken file\n"
    assert not (existing_eidos / "policies" / ".gitkeep").exists()
    assert not (existing_eidos / ".gitignore").exists()


def test_d11_scaffolder_skips_deprecated_retired_parents_and_validates_parent_existence(tmp_path: Path) -> None:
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
    from eidos.core.lifecycle.scaffolder import list_specs

    with pytest.raises(ValueError, match="Unknown specification type"):
        create_spec(eidos_dir, "bogus-type", "BOG-1", "Bogus")
    with pytest.raises(ValueError, match="eidos memory add"):
        create_spec(eidos_dir, "memory", "MEM-1", "Memory")
    with pytest.raises(ValueError, match="Invalid --design-system"):
        create_spec(eidos_dir, "client", "CLT-EMPTY-DS", "Empty DS", design_system="   ")
    assert list_specs(tmp_path / "missing_eidos_dir") == []


# ---------------------------------------------------------------------------
# D12: Markdown dialect & Mermaid validator precision and parity
# ---------------------------------------------------------------------------


def test_d12_markdown_dialect_escapes_commonmark_quotes_and_unclosed_list_fences() -> None:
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


def test_d12_mermaid_extractor_blockquote_depth_and_single_line_structural_validation() -> None:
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


# ---------------------------------------------------------------------------
# D13: Blueprint discovery manifest hygiene (pyproject.toml, Cargo.toml, go.mod)
# ---------------------------------------------------------------------------


def test_d13_blueprint_discovery_manifest_hygiene(tmp_path: Path) -> None:
    """discover_repository_blueprint skips tool-only pyproject.toml & commented Cargo.toml and strips Go /vN suffixes."""
    repo = tmp_path / "manifest_hygiene"
    repo.mkdir()

    # 1. Tool-only, workspace-only, empty-[project], and malformed pyproject.toml must NOT emit containers
    (repo / "pyproject.toml").write_text(
        '[tool.ruff]\nline-length = 120\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        encoding="utf-8",
    )
    (repo / "tools" / "uv_ws").mkdir(parents=True)
    (repo / "tools" / "uv_ws" / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["services/*"]\n',
        encoding="utf-8",
    )
    (repo / "tools" / "empty_proj").mkdir(parents=True)
    (repo / "tools" / "empty_proj" / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (repo / "tools" / "broken_toml").mkdir(parents=True)
    (repo / "tools" / "broken_toml" / "pyproject.toml").write_text("[project\nname = 'bad'\n", encoding="utf-8")

    # Real Poetry package without [project] IS still discovered
    poetry_svc = repo / "services" / "poetry-api"
    poetry_svc.mkdir(parents=True)
    (poetry_svc / "pyproject.toml").write_text(
        '[tool.poetry]\nname = "poetry-api"\n[tool.poetry.dependencies]\nfastapi = "^0.115"\n',
        encoding="utf-8",
    )

    # 2. Commented '# [package]', [workspace.package], and malformed Cargo.toml must NOT emit containers
    ws_rs = repo / "services" / "svc-rs"
    ws_rs.mkdir(parents=True)
    (ws_rs / "Cargo.toml").write_text(
        '[workspace]\n# [package]\n# name = "phantom"\nmembers = ["crates/real"]\n[workspace.package]\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    bad_rs = repo / "services" / "broken-rs"
    bad_rs.mkdir(parents=True)
    (bad_rs / "Cargo.toml").write_text("[package\nname = broken\n", encoding="utf-8")

    real_rs = ws_rs / "crates" / "real"
    (real_rs / "src").mkdir(parents=True)
    (real_rs / "src" / "lib.rs").write_text("pub fn ping() {}\n", encoding="utf-8")
    (real_rs / "Cargo.toml").write_text('[package]\nname = "orders-rs"\nversion = "0.1.0"\n', encoding="utf-8")

    # 3. Go modules with /v2+ major version paths strip trailing /v\d+ segment (preserving hyphenated names like v2-gateway)
    go_v2 = repo / "services" / "orders-go"
    go_v2.mkdir(parents=True)
    (go_v2 / "go.mod").write_text("module github.com/acme/orders/v2\n\ngo 1.22\n", encoding="utf-8")

    go_v12 = repo / "services" / "billing-go"
    go_v12.mkdir(parents=True)
    (go_v12 / "go.mod").write_text('module "github.com/acme/billing/v12"\n', encoding="utf-8")

    go_keep = repo / "services" / "v2-gateway"
    go_keep.mkdir(parents=True)
    (go_keep / "go.mod").write_text("module github.com/acme/v2-gateway\n", encoding="utf-8")

    go_nomod = repo / "services" / "fallback-go"
    go_nomod.mkdir(parents=True)
    (go_nomod / "go.mod").write_text("go 1.22\n", encoding="utf-8")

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
# D17: Graceful non-UTF-8 & directory AGENTS.md / CLAUDE.md handling in init
# ---------------------------------------------------------------------------


def test_d17_agents_md_and_claude_md_non_utf8_and_directory_handling(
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
    assert project_agents_md_block(race_repo).status is BlockStatus.SKIPPED  # type: ignore[union-attr]
    assert project_claude_import_block(race_repo).status is BlockStatus.SKIPPED  # type: ignore[union-attr]

    monkeypatch.setattr(agents_md_mod, "upsert_managed_block", _raise_unicode)
    assert project_agents_md_block(race_repo).status is BlockStatus.MALFORMED  # type: ignore[union-attr]
    assert project_claude_import_block(race_repo).status is BlockStatus.MALFORMED  # type: ignore[union-attr]
