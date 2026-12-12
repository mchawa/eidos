"""Regression tests for DLT-2026-233 (INV-LIFECYCLE-MEMORY-CONFIG-HARDENING).

Covers:
1. ChangelogGenerator: ancestry+SemVer --merged HEAD tag ordering, retroactive/same-second tags,
   merge-commit applied SpecDelta resolution (-m), and SemVer-only v-prefix stripping.
2. MemoryEngine overlaps: corpus-size-independent lexical Dice/query-coverage detection in small repos.
3. Shared CommonMark fence opener (match_markdown_fence_open): inline ~~~...~~~ spans in AGENTS.md,
   CLAUDE.md, and memory sanitization, plus CommonMark §4.5 backtick info-string rejection.
4. project_claude_import_block: opt-out marker precedence ahead of malformed begin/end markers.
5. AuditEngine: removal of blanket test_audit.py filename auto-approval.
6. Monorepo --from-diff routing: exclude_memory=True ignores uncommitted memory files in other roots.
7. Plugin companion skill discovery: eidos-spec-only installation detected with skew reporting.
8. Archiver: bare sibling .adoc frontmatter reference rewritten to ../sibling.adoc.
9. Fail-closed invalid EIDOS_NO_UPDATE_CHECK even when EIDOS_FORCE_UPDATE_CHECK=1.
10. DesignEngine: post-prefix empty alphanumeric slug rejection across ui-component/screen/client/flow.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli.main import app
from eidos.core.lifecycle.archiver import _rewrite_adoc_path_ref
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.design_engine import build_design_spec
from eidos.core.lifecycle.memory import (
    add_memory,
    audit_memories,
    detect_memory_overlaps,
    sanitize_memory_asciidoc_body,
)
from eidos.core.spec.parser import match_markdown_fence_open, strip_asciidoc_fenced_blocks
from eidos.core.workspace.config import load_repo_config_with_errors
from eidos.plugin.agents_md import project_agents_md_block, project_claude_import_block
from eidos.plugin.managed_block import BlockStatus
from eidos.plugin.version import (
    check_cli_update_status,
    check_plugin_version_status,
    find_installed_eidos_skill,
    get_bundled_plugin_version,
)

runner = CliRunner()


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> str:
    merged_env = dict(os.environ)
    merged_env.setdefault("GIT_AUTHOR_NAME", "Eidos Test")
    merged_env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    merged_env.setdefault("GIT_COMMITTER_NAME", "Eidos Test")
    merged_env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        env=merged_env,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _init_git_repo(repo: Path) -> None:
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Eidos Test")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "tag.gpgSign", "false")


def _write_applied_delta(deltas_dir: Path, delta_id: str, title: str, status: str = "applied") -> Path:
    deltas_dir.mkdir(parents=True, exist_ok=True)
    path = deltas_dir / f"{delta_id.lower()}.adoc"
    path.write_text(
        "---\n"
        "type: delta/mutation\n"
        f"id: {delta_id}\n"
        f'title: "{title}"\n'
        f"status: {status}\n"
        "intent:\n"
        "  kind: feature\n"
        f'  motivation: "{title}."\n'
        "mutations:\n"
        "  - operation: modify\n"
        "    target: CMP-CORE\n"
        "---\n"
        f"= {title}\n",
        encoding="utf-8",
    )
    return path


def test_changelog_tag_ancestry_retroactive_unmerged_and_semver_label(tmp_path: Path) -> None:
    """Tags order by commit ancestry + SemVer (ignoring retroactive/same-second timestamps), exclude unmerged hotfix tags, and preserve version-2.0.0."""
    _init_git_repo(tmp_path)
    deltas_dir = tmp_path / "eidos" / "deltas"
    same_ts = {"GIT_AUTHOR_DATE": "2026-01-01T12:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T12:00:00Z"}
    later_ts = {"GIT_AUTHOR_DATE": "2026-06-01T12:00:00Z", "GIT_COMMITTER_DATE": "2026-06-01T12:00:00Z"}

    # Commit 1 -> v0.1.0 (annotated later retroactively!)
    _write_applied_delta(deltas_dir, "DLT-2026-001-FIRST-A1B2", "First Feature")
    _git(tmp_path, "add", ".", env=same_ts)
    _git(tmp_path, "commit", "-m", "feat: first", env=same_ts)
    c1 = _git(tmp_path, "rev-parse", "HEAD")

    # Commit 2 -> v0.2.0 (same timestamp as c1)
    _write_applied_delta(deltas_dir, "DLT-2026-002-SECOND-C3D4", "Second Feature")
    _git(tmp_path, "add", ".", env=same_ts)
    _git(tmp_path, "commit", "-m", "feat: second", env=same_ts)
    _git(tmp_path, "tag", "v0.2.0", env=same_ts)

    # Retroactively create annotated tag v0.1.0 on c1 with a MUCH later tagger date
    _git(tmp_path, "tag", "-a", "v0.1.0", c1, "-m", "retroactive release", env=later_ts)

    # Unmerged hotfix branch tag (must NOT appear on main changelog)
    _git(tmp_path, "checkout", "-b", "hotfix/isolated", c1)
    (tmp_path / "hotfix.txt").write_text("hotfix\n", encoding="utf-8")
    _git(tmp_path, "add", ".", env=later_ts)
    _git(tmp_path, "commit", "-m", "fix: isolated hotfix", env=later_ts)
    _git(tmp_path, "tag", "v0.1.1-hotfix", env=later_ts)
    _git(tmp_path, "checkout", "main")

    # Commit 3 -> version-2.0.0 (must not strip the leading 'v' from 'version-2.0.0')
    _write_applied_delta(deltas_dir, "DLT-2026-003-THIRD-E5F6", "Third Feature")
    _git(tmp_path, "add", ".", env=later_ts)
    _git(tmp_path, "commit", "-m", "feat: third", env=later_ts)
    _git(tmp_path, "tag", "version-2.0.0", env=later_ts)

    gen = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    tags = gen.get_git_tags()
    tag_names = [t["name"] for t in tags]

    assert "v0.1.1-hotfix" not in tag_names
    assert tag_names == ["v0.1.0", "v0.2.0", "version-2.0.0"]

    md = gen.generate_changelog(include_unreleased=True)
    assert "## [version-2.0.0]" in md
    assert ("## [" + "version-2.0.0"[1:] + "]") not in md
    assert "## [0.2.0]" in md
    assert "## [0.1.0]" in md
    assert md.index("## [version-2.0.0]") < md.index("## [0.2.0]") < md.index("## [0.1.0]")
    assert "DLT-2026-001-FIRST-A1B2" in md
    assert "DLT-2026-002-SECOND-C3D4" in md
    assert "DLT-2026-003-THIRD-E5F6" in md
    assert "## [Unreleased]" not in md

    # Same-commit SemVer pre-release numeric tie-break: rc.2 < rc.10 < final
    assert ChangelogGenerator._semver_sort_key("v1.0.0-rc.2") < ChangelogGenerator._semver_sort_key("v1.0.0-rc.10")
    assert ChangelogGenerator._semver_sort_key("v1.0.0-rc.10") < ChangelogGenerator._semver_sort_key("v1.0.0")
    assert ChangelogGenerator._semver_sort_key("release-2026-01") is None


def test_changelog_resolves_delta_applied_in_merge_commit(tmp_path: Path) -> None:
    """SpecDelta transitioned to status: applied inside a --no-ff merge commit resolves to its release tag, not [Unreleased]."""
    _init_git_repo(tmp_path)
    deltas_dir = tmp_path / "eidos" / "deltas"

    (tmp_path / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: init")
    _git(tmp_path, "tag", "v0.1.0")

    # Feature branch proposes delta
    _git(tmp_path, "checkout", "-b", "feat/merge-delta")
    delta_file = _write_applied_delta(deltas_dir, "DLT-2026-010-MERGE-ABCD", "Merge Applied Feature", status="proposed")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "feat: propose delta")

    # Main advances independently so merge creates a real 2-parent merge commit
    _git(tmp_path, "checkout", "main")
    (tmp_path / "main_only.txt").write_text("main\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: main work")

    # Merge with --no-commit, flip delta status to applied inside the merge commit itself, then tag v0.2.0
    _git(tmp_path, "merge", "--no-ff", "--no-commit", "feat/merge-delta")
    delta_file.write_text(
        delta_file.read_text(encoding="utf-8").replace("status: proposed", "status: applied"), encoding="utf-8"
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "Merge feat/merge-delta and apply delta")
    _git(tmp_path, "tag", "v0.2.0")

    gen = ChangelogGenerator(repo_root=tmp_path, eidos_dir=tmp_path / "eidos")
    md = gen.generate_changelog(include_unreleased=True)
    assert "## [0.2.0]" in md
    assert "DLT-2026-010-MERGE-ABCD" in md
    assert "## [Unreleased]" not in md


def test_memory_small_corpus_duplicate_and_spec_overlap_detection(tmp_path: Path) -> None:
    """Small repositories (< 23 specs) still detect 100% duplicate memories and formal policy overlaps without embeddings."""
    eidos_dir = tmp_path / "eidos"
    pol_dir = eidos_dir / "policies"
    pol_dir.mkdir(parents=True)
    (pol_dir / "pol-strict-migrations.adoc").write_text(
        "---\n"
        "type: product/policy\n"
        "id: POL-STRICT-MIGRATIONS\n"
        'title: "Database Schema Migration Safety"\n'
        "category: architecture\n"
        "enforcement: hard\n"
        "status: active\n"
        "---\n"
        "= Policy: Database Schema Migration Safety\n\n"
        "Always run database schema migrations inside explicit transactions with rollback verification before deploying workers.\n",
        encoding="utf-8",
    )

    first = add_memory(
        eidos_dir,
        title="PostgreSQL Advisory Lock Timeout Gotcha",
        summary="Always acquire PostgreSQL advisory locks with explicit statement timeout before altering hot tables.",
        guidance="Set lock_timeout before running ALTER TABLE on hot billing tables.",
        category="feedback",
        auto_entities=False,
    )

    # 1. Exact duplicate memory in a tiny 2-doc repo
    dup_overlaps = detect_memory_overlaps(
        eidos_dir,
        title="PostgreSQL Advisory Lock Timeout Gotcha",
        summary="Always acquire PostgreSQL advisory locks with explicit statement timeout before altering hot tables.",
        use_semantic=False,
    )
    assert any(m["id"] == first["id"] for m in dup_overlaps["duplicate_memories"])

    # 2. Overlap against formal policy in a tiny repo
    spec_overlaps = detect_memory_overlaps(
        eidos_dir,
        title="Database Schema Migration Safety",
        summary="Always run database schema migrations inside explicit transactions with rollback verification.",
        use_semantic=False,
    )
    assert any(s["id"] == "POL-STRICT-MIGRATIONS" for s in spec_overlaps["spec_overlaps"])

    # 3. Audit also surfaces duplicate pair across two identical memories
    add_memory(
        eidos_dir,
        title="PostgreSQL Advisory Lock Timeout Gotcha Copy",
        summary="Always acquire PostgreSQL advisory locks with explicit statement timeout before altering hot tables.",
        guidance="Set lock_timeout before running ALTER TABLE on hot billing tables.",
        category="feedback",
        auto_entities=False,
    )
    audit = audit_memories(eidos_dir, use_semantic=False)
    assert len(audit["duplicate_pairs"]) >= 1
    assert audit["duplicate_pairs"][0]["method"] == "lexical"

    # 4. Stopword-heavy unrelated memories must not false-positive as duplicates
    unrelated = detect_memory_overlaps(
        eidos_dir,
        title="Make sure their code does not break cache",
        summary="Use their other modules without breaking cache behavior.",
        use_semantic=False,
    )
    assert unrelated["duplicate_memories"] == []
    assert unrelated["spec_overlaps"] == []


def test_shared_commonmark_fence_rejects_inline_tildes_and_backtick_info(tmp_path: Path) -> None:
    """Inline ~~~...~~~ spans never open unclosed fences across SpecParser, managed_block, and memory sanitization."""
    from eidos.core.spec.parser import scan_asciidoc_h2_sections

    assert match_markdown_fence_open("~~~deleted~~~") is None
    assert match_markdown_fence_open("```python`extra") is None
    assert match_markdown_fence_open("```python") == ("`", 3, "python")
    assert match_markdown_fence_open("~~~yaml") == ("~", 3, "yaml")
    assert match_markdown_fence_open("    ```python", max_indent=3) is None
    assert match_markdown_fence_open("\t```python", max_indent=3) is None

    # SpecParser strip_asciidoc_fenced_blocks & scan_asciidoc_h2_sections keep text/headings before a later ~~~ block
    sample_doc = "~~~strike~~~\n== Real Heading\nVisible line after inline tilde\n~~~\ncode block\n~~~\n"
    stripped = strip_asciidoc_fenced_blocks(sample_doc)
    assert "Visible line after inline tilde" in stripped
    assert "code block" not in stripped
    sections, _ = scan_asciidoc_h2_sections(sample_doc)
    assert any(h == "Real Heading" for h, _ in sections)

    # Memory sanitizer keeps text after inline ~~~foo~~~ as prose (not an unclosed [source] block)
    sanitized = sanitize_memory_asciidoc_body("~~~deprecated~~~\nKeep this guidance visible.\n")
    assert "[source" not in sanitized
    assert "Keep this guidance visible." in sanitized

    # AGENTS.md with leading ~~~strike~~~ does NOT duplicate managed block on repeated runs or hide opt-out
    agents_md = tmp_path / "AGENTS.md"
    agents_md.write_text("# Team Notes\n~~~old note~~~\n", encoding="utf-8")
    r1 = project_agents_md_block(tmp_path)
    r2 = project_agents_md_block(tmp_path)
    assert r1 is not None and r1.status == BlockStatus.APPENDED
    assert r2 is not None and r2.status == BlockStatus.UNCHANGED
    text = agents_md.read_text(encoding="utf-8")
    assert text.count("eidos:begin agents-md") == 1

    # Opt-out after inline ~~~strike~~~ is honored
    agents_md.write_text("# Team Notes\n~~~old note~~~\n<!-- eidos:agents-md off -->\n", encoding="utf-8")
    r3 = project_agents_md_block(tmp_path)
    assert r3 is not None and r3.status == BlockStatus.OPTED_OUT


def test_claude_import_opt_out_takes_precedence_over_malformed_block(tmp_path: Path) -> None:
    """CLAUDE.md with <!-- eidos:claude-import off --> returns OPTED_OUT even if an unclosed begin marker exists."""
    claude_md = tmp_path / "CLAUDE.md"
    claude_md.write_text(
        "# Claude\n<!-- eidos:claude-import off -->\n<!-- eidos:begin claude-import -->\n@AGENTS.md\n",
        encoding="utf-8",
    )
    res = project_claude_import_block(tmp_path)
    assert res is not None
    assert res.status == BlockStatus.OPTED_OUT


def test_audit_does_not_blanket_exempt_user_test_audit_filename(tmp_path: Path) -> None:
    """User test file named tests/test_audit.py referencing a retired symbol is flagged as active_code_leak."""
    import eidos.core.index.graph.graph_index as gi

    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    tests_dir = tmp_path / "tests"
    deltas_dir.mkdir(parents=True)
    tests_dir.mkdir(parents=True)

    (deltas_dir / "dlt-2026-233-retire.adoc").write_text(
        "---\n"
        "type: delta/mutation\n"
        "id: DLT-2026-233-RETIRE\n"
        "title: Retire Legacy Engine\n"
        "status: proposed\n"
        "intent:\n"
        "  kind: enabler\n"
        "  motivation: Retire CMP-LEGACY-WIDGET.\n"
        "mutations:\n"
        "  - operation: remove\n"
        "    target: CMP-LEGACY-WIDGET\n"
        "tombstone:\n"
        "  search_tokens:\n"
        "    - legacy_widget_runner\n"
        "---\n"
        "= Retire Legacy Engine\n",
        encoding="utf-8",
    )
    (tests_dir / "test_audit.py").write_text(
        "def test_billing_audit_log():\n    result = legacy_widget_runner()\n    assert result is not None\n",
        encoding="utf-8",
    )

    try:
        engine = AuditEngine(repo_root=tmp_path, eidos_dir=eidos_dir)
        res = engine.audit_delta("DLT-2026-233-RETIRE")
        assert res.status == "LEAKS_DETECTED"
        assert any(
            f.file_path == "tests/test_audit.py" and f.classification == "active_code_leak"
            for f in res.unacknowledged_findings
        )
    finally:
        if gi._INDEX_INSTANCE is not None:
            gi._INDEX_INSTANCE.close()
            gi._INDEX_INSTANCE = None


def test_monorepo_memory_add_from_diff_ignores_other_root_memory_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """eidos memory add --from-diff ignores uncommitted eidos/memory/** files in another sub-project during auto-routing."""
    _init_git_repo(tmp_path)
    api_eidos = tmp_path / "packages" / "api" / "eidos"
    web_eidos = tmp_path / "packages" / "web" / "eidos"
    (api_eidos / "architecture").mkdir(parents=True)
    (web_eidos / "memory").mkdir(parents=True)
    (tmp_path / "packages" / "api" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "packages" / "web" / "index.ts").write_text("export const y = 1;\n", encoding="utf-8")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "chore: monorepo init")

    # Modify api source code + create an uncommitted memory file in web
    (tmp_path / "packages" / "api" / "app.py").write_text("x = 2\n", encoding="utf-8")
    (web_eidos / "memory" / "mem-unrelated-1234.adoc").write_text("draft\n", encoding="utf-8")

    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--title",
            "API Diff Gotcha",
            "--guidance",
            "Keep api app.py deterministic.",
            "--from-diff",
            "--no-auto-entities",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (api_eidos / "memory").exists()
    created_files = list((api_eidos / "memory").glob("mem-*.adoc"))
    assert len(created_files) == 1


def test_companion_only_eidos_skill_discovery_and_skew(tmp_path: Path) -> None:
    """Installing only a companion skill (e.g. eidos-spec) is discovered and checked for version skew."""
    skill_md = tmp_path / ".agents" / "skills" / "eidos-spec" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text(
        '---\nname: eidos-spec\ndescription: Author Eidos specs\nmetadata:\n  version: "0.0.1"\n---\n# Eidos Spec\n',
        encoding="utf-8",
    )

    found = find_installed_eidos_skill(tmp_path, resolve_git_root=False)
    assert found == skill_md

    status = check_plugin_version_status(tmp_path)
    assert status["status"] == "outdated"
    assert status["installed_version"] == "0.0.1"
    assert status["expected_version"] == get_bundled_plugin_version()


def test_archiver_rewrites_bare_sibling_adoc_reference(tmp_path: Path) -> None:
    """_rewrite_adoc_path_ref rewrites bare sibling .adoc refs to ../sibling.adoc when moving to archive/."""
    eidos_dir = tmp_path / "eidos"
    deltas_dir = eidos_dir / "deltas"
    archive_dir = deltas_dir / "archive"
    archive_dir.mkdir(parents=True)
    source_file = deltas_dir / "dlt-old.adoc"
    new_source_file = archive_dir / "dlt-old.adoc"
    sibling_file = deltas_dir / "sibling.adoc"
    sibling_file.write_text("= Sibling\n", encoding="utf-8")
    parent_file = eidos_dir / "parent.adoc"
    parent_file.write_text("= Parent\n", encoding="utf-8")

    kw = {
        "source_file": source_file,
        "new_source_file": new_source_file,
        "moved_map": {source_file.resolve(): new_source_file.resolve()},
        "spec_root": eidos_dir.resolve(),
        "repo_root": tmp_path.resolve(),
    }
    assert _rewrite_adoc_path_ref("sibling.adoc", **kw) == "../sibling.adoc"
    assert _rewrite_adoc_path_ref("./sibling.adoc", **kw) == "../sibling.adoc"
    assert _rewrite_adoc_path_ref("../parent.adoc", **kw) == "../../parent.adoc"
    assert _rewrite_adoc_path_ref("eidos/deltas/other.adoc", **kw) == "eidos/deltas/other.adoc"
    assert _rewrite_adoc_path_ref("https://example.com/a.adoc", **kw) == "https://example.com/a.adoc"


def test_invalid_eidos_no_update_check_fails_closed_even_with_force(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed EIDOS_NO_UPDATE_CHECK disables update checks and blocks EIDOS_FORCE_UPDATE_CHECK=1."""
    env = {"EIDOS_NO_UPDATE_CHECK": "not-a-bool", "EIDOS_FORCE_UPDATE_CHECK": "1"}
    cfg, errs = load_repo_config_with_errors(eidos_dir=tmp_path / "eidos", env=env)
    assert cfg.doctor.updates_check is False
    assert any("EIDOS_NO_UPDATE_CHECK" in err for err in errs)

    monkeypatch.setenv("EIDOS_NO_UPDATE_CHECK", "not-a-bool")
    monkeypatch.setenv("EIDOS_FORCE_UPDATE_CHECK", "1")
    called = False

    def _boom(*_args: object, **_kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("network must not be called")

    monkeypatch.setattr("urllib.request.urlopen", _boom)
    res = check_cli_update_status(current_version="0.44.0", allow_network=True)
    assert res["status"] == "offline"
    assert not called


def test_build_design_spec_rejects_post_prefix_empty_slugs(tmp_path: Path) -> None:
    """build_design_spec rejects bare/uppercase/slash post-prefix slugs across ui-component, screen, client, and flow."""
    eidos_dir = tmp_path / "eidos"
    (eidos_dir / "design" / "systems" / "core").mkdir(parents=True)
    (eidos_dir / "design" / "clients" / "web").mkdir(parents=True)

    for key, doc_id, bad_slugs, extra in (
        ("ui-component", "UIC-BTN", ("uic-", "UIC-", "uic---", "uic-___", "uic-sub/btn"), {"design_system": "DS-CORE"}),
        ("screen", "SCR-HOME", ("scr-", "SCR-", "scr---", "scr-sub/home"), {"client": "CLT-WEB"}),
        ("client", "CLT-WEB", ("clt-", "CLT-", "clt---", "clt-sub/web"), {"design_system": "DS-CORE"}),
        ("flow", "FLOW-LOGIN", ("flow-", "FLOW-", "flow---", "flow-sub/login"), {}),
    ):
        for bad_slug in bad_slugs:
            with pytest.raises(ValueError, match="must be non-empty"):
                build_design_spec(
                    key,
                    eidos_dir=eidos_dir,
                    doc_id=doc_id,
                    slug=bad_slug,
                    title="Empty",
                    heading="Empty",
                    write_tokens=False,
                    **extra,
                )


@pytest.mark.invariant("INV-LIFECYCLE-MEMORY-CONFIG-HARDENING")
def test_inv_lifecycle_memory_config_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-LIFECYCLE-MEMORY-CONFIG-HARDENING: umbrella verification across all Domain 3 hardening fixes."""
    dirs = [tmp_path / f"t{i}" for i in range(1, 12)]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    test_changelog_tag_ancestry_retroactive_unmerged_and_semver_label(dirs[0])
    test_changelog_resolves_delta_applied_in_merge_commit(dirs[1])
    test_memory_small_corpus_duplicate_and_spec_overlap_detection(dirs[2])
    test_shared_commonmark_fence_rejects_inline_tildes_and_backtick_info(dirs[3])
    test_claude_import_opt_out_takes_precedence_over_malformed_block(dirs[4])
    test_audit_does_not_blanket_exempt_user_test_audit_filename(dirs[5])
    test_monorepo_memory_add_from_diff_ignores_other_root_memory_files(dirs[6], monkeypatch)
    test_companion_only_eidos_skill_discovery_and_skew(dirs[7])
    test_archiver_rewrites_bare_sibling_adoc_reference(dirs[8])
    test_invalid_eidos_no_update_check_fails_closed_even_with_force(dirs[9], monkeypatch)
    test_build_design_spec_rejects_post_prefix_empty_slugs(dirs[10])
