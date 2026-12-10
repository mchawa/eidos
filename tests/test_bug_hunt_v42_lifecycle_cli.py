"""Regression tests for Track F Bug Hunt v4.2 (Lifecycle, Workspace, Config, Plugin & CLI — Bugs 1-15)."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from eidos.cli._shared import resolve_cli_eidos_dir
from eidos.cli.doctor_commands import _check_onboarding_governance
from eidos.cli.main import app
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import create_delta
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.memory_engine import add_memory, update_memory
from eidos.core.lifecycle.memory_format import (
    _derive_memory_summary,
    _resolve_repo_root,
    sanitize_memory_asciidoc_body,
)
from eidos.core.lifecycle.scaffolder import (
    _is_source_path_mapped,
    create_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.parser import parse_spec_file
from eidos.core.spec.validator import SpecValidator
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
from eidos.plugin.installer import install_plugin, uninstall_plugin

runner = CliRunner()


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
# Bug 1: memory_format._resolve_repo_root for .spec/specs/spec subprojects & non-git repos
# ---------------------------------------------------------------------------


def test_bug_01_memory_resolve_repo_root_subprojects_and_nongit(tmp_path: Path) -> None:
    """Bug 1: _resolve_repo_root resolves subproject root for .spec/specs/spec without escaping to monorepo root."""
    mono = tmp_path / "mono"
    _init_git_repo(mono)
    _write_minimal_eidos(mono / "eidos", system_id="SYS-MONO")

    for spec_name in (".spec", "specs", "spec", "eidos"):
        sub_root = mono / "services" / f"svc_{spec_name.lstrip('.')}"
        sub_spec = sub_root / spec_name
        _write_minimal_eidos(sub_spec, system_id=f"SYS-{spec_name.lstrip('.').upper()}")
        assert _resolve_repo_root(sub_spec) == sub_root.resolve()

    # Fresh non-git repos using .spec / specs / spec
    for spec_name in (".spec", "specs", "spec"):
        fresh_root = tmp_path / f"fresh_{spec_name.lstrip('.')}"
        fresh_spec = fresh_root / spec_name
        _write_minimal_eidos(fresh_spec)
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
        named_repo = tmp_path / "named_repos" / repo_name
        _init_git_repo(named_repo)
        assert _resolve_repo_root(named_repo) == named_repo.resolve()


# ---------------------------------------------------------------------------
# Bug 2: sanitize_memory_asciidoc_body AsciiDoc literal blocks (.... / \.{4,})
# ---------------------------------------------------------------------------


def test_bug_02_sanitize_memory_asciidoc_literal_blocks_paired_and_unpaired(tmp_path: Path) -> None:
    """Bug 2: Paired .... / ..... preserve verbatim content & escape preprocessors; unpaired never eat == Why."""
    # 1. Paired 4-dot and 5-dot literal blocks preserve comments/bullets/headings and escape preprocessors
    paired_raw = (
        "Intro text.\n\n"
        "....\n"
        "# shell comment should stay verbatim\n"
        "- bullet should stay verbatim\n"
        "== Fake Heading inside literal\n"
        "include::secret.adoc[]\n"
        "....\n\n"
        ".....\n"
        "ifdef::env-github[]\n"
        "# five-dot verbatim\n"
        ".....\n"
    )
    sanitized = sanitize_memory_asciidoc_body(paired_raw)
    assert "# shell comment should stay verbatim" in sanitized
    assert "- bullet should stay verbatim" in sanitized
    assert "== Fake Heading inside literal" in sanitized
    assert "\\include::secret.adoc[]" in sanitized
    assert "\\ifdef::env-github[]" in sanitized
    assert "# five-dot verbatim" in sanitized
    assert "*shell comment should stay verbatim*" not in sanitized
    # Idempotent on second pass
    assert sanitize_memory_asciidoc_body(sanitized) == sanitized

    # 2. Unpaired standalone .... / ..... are neutralized so they never open an unterminated literal block
    unpaired = sanitize_memory_asciidoc_body("Before\n....\nAfter\n.....\nEnd")
    assert "`....`" in unpaired
    assert "`.....`" in unpaired
    assert "\n....\n" not in f"\n{unpaired}\n"
    assert "\n.....\n" not in f"\n{unpaired}\n"

    # 3. _derive_memory_summary skips 5-dot literal blocks too
    assert _derive_memory_summary("Fallback", ".....\nignored literal line\n.....\nActual summary sentence.") == (
        "Actual summary sentence."
    )

    # 4. End-to-end add_memory + update_memory with unpaired .... in both guidance and why preserves == Why
    ws = tmp_path / "mem_literal_ws"
    init_repository(ws, title="Literal Block Test")
    eidos_dir = ws / "eidos"
    res = add_memory(
        eidos_dir,
        title="Guard unpaired literal dots",
        category="feedback",
        guidance="Do not break on dots:\n....\nCheck carefully.",
        why="Because unpaired dots:\n....\nshould not swallow the Why section.",
        auto_entities=False,
    )
    mem_path = Path(res["path"])
    assert SpecValidator().validate_document(parse_spec_file(mem_path), root_dir=eidos_dir) == []

    # Update title only — == Why must survive intact!
    update_memory(eidos_dir, res["id"], title="Guard unpaired literal dots updated")
    updated_text = mem_path.read_text(encoding="utf-8")
    assert "== Guidance" in updated_text
    assert "== Why" in updated_text
    assert "should not swallow the Why section." in updated_text
    assert SpecValidator().validate_document(parse_spec_file(mem_path), root_dir=eidos_dir) == []


# ---------------------------------------------------------------------------
# Bug 3: create_delta raw_id validation, symlink/containment guards, validate-before-write
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX directory symlink test")
def test_bug_03_create_delta_validation_symlinks_and_in_memory_validation(tmp_path: Path) -> None:
    """Bug 3: create_delta rejects unsafe raw_id & symlinks and validates in-memory before creating dirs/files."""
    ws = tmp_path / "delta_guard_ws"
    eidos_dir = ws / "eidos"
    _write_minimal_eidos(eidos_dir)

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


# ---------------------------------------------------------------------------
# Bug 4: _is_source_path_mapped treats '.' as covering subdirectories
# ---------------------------------------------------------------------------


def test_bug_04_is_source_path_mapped_dot_covers_subdirs_and_deduplicates_openapi(tmp_path: Path) -> None:
    """Bug 4: source_path='.' covers subdirectories, deduplicates OpenAPI vs rest_http, and yields unmapped_code_roots=[]."""
    assert _is_source_path_mapped("cmd/server", ["."]) is True
    assert _is_source_path_mapped("internal/handlers", ["./"]) is True
    assert _is_source_path_mapped("app/api.py", ["."]) is True
    assert _is_source_path_mapped("cmd/server", []) is False

    # Root Go repo with source_path: '.' + root openapi.yaml + HTTP handler in handlers/
    go_repo = tmp_path / "go_root_service"
    go_repo.mkdir()
    (go_repo / "go.mod").write_text("module example.com/orders\n\ngo 1.22\n", encoding="utf-8")
    (go_repo / "openapi.yaml").write_text(
        "openapi: 3.1.0\ninfo:\n  title: Orders\n  version: 1.0.0\npaths: {}\n", encoding="utf-8"
    )
    (go_repo / "handlers").mkdir()
    (go_repo / "handlers" / "orders.go").write_text(
        'package handlers\n\nimport "net/http"\n\nfunc Register(mux *http.ServeMux) {\n'
        '    mux.HandleFunc("GET /api/orders", func(w http.ResponseWriter, r *http.Request) {})\n'
        "}\n",
        encoding="utf-8",
    )
    eidos_dir = go_repo / "eidos"
    _write_minimal_eidos(eidos_dir, system_id="SYS-ORDERS", title="Orders")
    cnt_dir = eidos_dir / "architecture" / "containers"
    cnt_dir.mkdir(parents=True, exist_ok=True)
    (cnt_dir / "orders.adoc").write_text(
        "---\n"
        "type: tech/container\n"
        "id: CNT-ORDERS\n"
        "title: Orders Service\n"
        "status: active\n"
        "container_type: service\n"
        'source_path: "."\n'
        "---\n"
        "= Orders Service\n",
        encoding="utf-8",
    )

    bp = discover_repository_blueprint(go_repo, eidos_dir=eidos_dir)
    assert bp["unmapped_code_roots"] == []
    protocols = [c["protocol"] for c in bp["contracts"]]
    assert "openapi" in protocols
    assert "rest_http" not in protocols


# ---------------------------------------------------------------------------
# Bug 5: ChangelogGenerator._get_commits_between scopes git log to self.root
# ---------------------------------------------------------------------------


def test_bug_05_changelog_scopes_git_log_to_subproject_root(tmp_path: Path) -> None:
    """Bug 5: Monorepo subproject changelogs exclude sibling subproject commits while single-repo works identically."""
    mono = tmp_path / "mono_changelog"
    _init_git_repo(mono)

    alpha = mono / "services" / "alpha"
    beta = mono / "services" / "beta"
    _write_minimal_eidos(alpha / "eidos", system_id="SYS-ALPHA", title="Alpha Service")
    _write_minimal_eidos(beta / "eidos", system_id="SYS-BETA", title="Beta Service")
    (alpha / "app.py").write_text("x = 1\n", encoding="utf-8")
    (beta / "app.py").write_text("y = 1\n", encoding="utf-8")
    _git(mono, "add", ".")
    _git(mono, "commit", "-m", "chore: initial monorepo")

    # Commit exclusively touching beta
    (beta / "app.py").write_text("y = 2\n", encoding="utf-8")
    _git(mono, "add", "services/beta/app.py")
    _git(mono, "commit", "-m", "feat(beta): add beta-only billing widget")

    # Commit exclusively touching alpha
    (alpha / "app.py").write_text("x = 2\n", encoding="utf-8")
    _git(mono, "add", "services/alpha/app.py")
    _git(mono, "commit", "-m", "feat(alpha): add alpha-only search endpoint")

    alpha_md = ChangelogGenerator(repo_root=alpha, eidos_dir=alpha / "eidos").generate_changelog()
    assert "Add alpha-only search endpoint" in alpha_md
    assert "beta-only billing widget" not in alpha_md

    beta_md = ChangelogGenerator(repo_root=beta, eidos_dir=beta / "eidos").generate_changelog()
    assert "Add beta-only billing widget" in beta_md
    assert "alpha-only search endpoint" not in beta_md

    # Single-repo changelog keeps normal AND --allow-empty commits
    single = tmp_path / "single_changelog"
    _init_git_repo(single)
    _write_minimal_eidos(single / "eidos", system_id="SYS-SINGLE", title="Single Repo")
    _git(single, "add", ".")
    _git(single, "commit", "-m", "feat: initial single repo feature")
    _git(single, "commit", "--allow-empty", "-m", "fix: empty release note commit")

    single_md = ChangelogGenerator(repo_root=single, eidos_dir=single / "eidos").generate_changelog()
    assert "Initial single repo feature" in single_md
    assert "Empty release note commit" in single_md


# ---------------------------------------------------------------------------
# Bug 6: ChangelogGenerator.update_changelog_files creates missing parent dirs & guards symlinks
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_06_changelog_update_creates_missing_parent_dirs_and_rejects_symlinks(tmp_path: Path) -> None:
    """Bug 6: update_changelog_files creates missing parent dirs for --output and rejects symlinked targets."""
    repo = tmp_path / "cl_out_repo"
    _init_git_repo(repo)
    _write_minimal_eidos(repo / "eidos")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: add baseline")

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


# ---------------------------------------------------------------------------
# Bug 7: design_engine preserves ds-/clt- prefixes on .adoc path refs & mixed-case parent folders
# ---------------------------------------------------------------------------


def test_bug_07_design_engine_preserves_prefixed_and_mixed_case_parent_dirs(tmp_path: Path) -> None:
    """Bug 7: Existing ds-/clt- and mixed-case parent folder names are preserved for both ID and .adoc path refs."""
    ws = tmp_path / "design_case_ws"
    eidos_dir = ws / "eidos"
    _write_minimal_eidos(eidos_dir)

    # 1. Existing prefixed directories: clt-web/client.adoc and ds-core/system.adoc
    clt_prefixed = eidos_dir / "design" / "clients" / "clt-web" / "client.adoc"
    clt_prefixed.parent.mkdir(parents=True)
    clt_prefixed.write_text(
        "---\ntype: design/client\nid: CLT-WEB\ntitle: Web Client\nstatus: active\nplatform: web\ndesign_system: DS-CORE\n---\n= Web Client\n",
        encoding="utf-8",
    )
    ds_prefixed = eidos_dir / "design" / "systems" / "ds-core" / "system.adoc"
    ds_prefixed.parent.mkdir(parents=True)
    ds_prefixed.write_text(
        "---\ntype: design/system\nid: DS-CORE\ntitle: Core DS\nstatus: active\ntokens:\n  spec_format: w3c_design_tokens\n  manifest: tokens.json\n---\n= Core DS\n",
        encoding="utf-8",
    )

    scr_from_path = create_spec(
        eidos_dir,
        "screen",
        "SCR-LOGIN",
        "Login Screen",
        client="eidos/design/clients/clt-web/client.adoc",
    )
    assert scr_from_path == eidos_dir / "design" / "clients" / "clt-web" / "screens" / "login.adoc"

    uic_from_path = create_spec(
        eidos_dir,
        "ui-component",
        "UIC-BUTTON",
        "Button",
        design_system="eidos/design/systems/ds-core/system.adoc",
    )
    assert uic_from_path == eidos_dir / "design" / "systems" / "ds-core" / "components" / "button.adoc"
    assert parse_spec_file(uic_from_path).frontmatter["design_system"] == "DS-CORE"

    # 2. Existing mixed-case directories: WebPortal/system.adoc and WebPortal/client.adoc
    ds_mixed = eidos_dir / "design" / "systems" / "WebPortal" / "system.adoc"
    ds_mixed.parent.mkdir(parents=True)
    ds_mixed.write_text(
        "---\ntype: design/system\nid: DS-WEB-PORTAL\ntitle: WebPortal DS\nstatus: active\ntokens:\n  spec_format: w3c_design_tokens\n  manifest: tokens.json\n---\n= WebPortal DS\n",
        encoding="utf-8",
    )
    clt_mixed = eidos_dir / "design" / "clients" / "WebPortal" / "client.adoc"
    clt_mixed.parent.mkdir(parents=True)
    clt_mixed.write_text(
        "---\ntype: design/client\nid: CLT-WEB-PORTAL\ntitle: WebPortal Client\nstatus: active\nplatform: web\ndesign_system: DS-WEB-PORTAL\n---\n= WebPortal Client\n",
        encoding="utf-8",
    )

    uic_by_id = create_spec(eidos_dir, "ui-component", "UIC-CARD", "Card", design_system="DS-WEB-PORTAL")
    assert uic_by_id == eidos_dir / "design" / "systems" / "WebPortal" / "components" / "card.adoc"

    uic_by_path = create_spec(
        eidos_dir,
        "ui-component",
        "UIC-MODAL",
        "Modal",
        design_system="eidos/design/systems/WebPortal/system.adoc",
    )
    assert uic_by_path == eidos_dir / "design" / "systems" / "WebPortal" / "components" / "modal.adoc"

    scr_by_id = create_spec(eidos_dir, "screen", "SCR-HOME", "Home", client="CLT-WEB-PORTAL")
    assert scr_by_id == eidos_dir / "design" / "clients" / "WebPortal" / "screens" / "home.adoc"

    scr_by_path = create_spec(
        eidos_dir,
        "screen",
        "SCR-SETTINGS",
        "Settings",
        client="eidos/design/clients/WebPortal/client.adoc",
    )
    assert scr_by_path == eidos_dir / "design" / "clients" / "WebPortal" / "screens" / "settings.adoc"

    # 3. Brand-new non-existent slugs are still lowercased
    new_scr = create_spec(eidos_dir, "screen", "SCR-FEED", "Feed", client="CLT-IOS-APP")
    assert new_scr == eidos_dir / "design" / "clients" / "ios-app" / "screens" / "feed.adoc"


# ---------------------------------------------------------------------------
# Bug 8: plugin installer preserves .agents/skills/eidos & skills-lock.json when AGENTS.md opted out/absent/malformed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("agents_mode", ["opted_out", "absent", "malformed"])
def test_bug_08_plugin_uninstall_and_copy_preserve_canonical_skills(tmp_path: Path, agents_mode: str) -> None:
    """Bug 8: Uninstalling an uninstalled or --copy custom target never destroys .agents/skills/eidos or skills-lock.json."""

    def _apply_agents_mode(ws: Path) -> None:
        agents_md = ws / "AGENTS.md"
        if agents_mode == "opted_out":
            agents_md.write_text("# Team Guide\n<!-- eidos:agents-md off -->\n", encoding="utf-8")
        elif agents_mode == "absent":
            if agents_md.exists():
                agents_md.unlink()
        elif agents_mode == "malformed":
            agents_md.write_text("<!-- eidos:begin agents-md sha256:bad -->\nunclosed\n", encoding="utf-8")

    # Case A: cursor installed, AGENTS.md opted_out/absent/malformed; uninstalling UNINSTALLED claude must be a no-op
    ws_uninst = tmp_path / f"uninstalled_custom_{agents_mode}"
    ws_uninst.mkdir()
    install_plugin("cursor", project_dir=ws_uninst, allow_external_cli=False)
    _apply_agents_mode(ws_uninst)

    res = uninstall_plugin("claude", project_dir=ws_uninst, allow_external_cli=False)
    assert len(res) == 1 and res[0].success is True and res[0].removed is False
    assert (ws_uninst / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_uninst / "skills-lock.json").is_file()

    # Case B: cursor + claude (--copy) installed; uninstalling claude preserves cursor's .agents/skills/eidos & lockfile
    ws_copy = tmp_path / f"copy_custom_{agents_mode}"
    ws_copy.mkdir()
    install_plugin("cursor", project_dir=ws_copy, allow_external_cli=False)
    install_plugin("claude", project_dir=ws_copy, copy=True, allow_external_cli=False)
    _apply_agents_mode(ws_copy)

    res_copy = uninstall_plugin("claude", project_dir=ws_copy, allow_external_cli=False)
    assert res_copy[0].success is True and res_copy[0].removed is True
    assert not (ws_copy / ".claude" / "skills" / "eidos").exists()
    assert (ws_copy / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_copy / "skills-lock.json").is_file()

    # Case C: cursor + claude (symlink) installed; converting claude to --copy preserves .agents/skills/eidos
    ws_conv = tmp_path / f"convert_copy_{agents_mode}"
    ws_conv.mkdir()
    install_plugin(["cursor", "claude"], project_dir=ws_conv, allow_external_cli=False)
    _apply_agents_mode(ws_conv)

    install_plugin("claude", project_dir=ws_conv, copy=True, force=True, allow_external_cli=False)
    assert not (ws_conv / ".claude" / "skills" / "eidos").is_symlink()
    assert (ws_conv / ".claude" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_conv / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()

    # Case D: explicit uninstall of canonical cursor (even with opted-out/absent/malformed AGENTS.md) DOES clean up
    ws_canon = tmp_path / f"explicit_canon_{agents_mode}"
    ws_canon.mkdir()
    install_plugin("cursor", project_dir=ws_canon, allow_external_cli=False)
    _apply_agents_mode(ws_canon)

    res_canon = uninstall_plugin("cursor", project_dir=ws_canon, allow_external_cli=False)
    assert res_canon[0].success is True and res_canon[0].removed is True
    assert not (ws_canon / ".agents" / "skills" / "eidos").exists()
    assert not (ws_canon / "skills-lock.json").exists()


def test_bug_08_positive_last_target_and_batch_uninstall_clean_canonical(tmp_path: Path) -> None:
    """Bug 8 positive controls: uninstalling the last target(s) still cleans .agents/skills/eidos and skills-lock.json."""
    # 1. Sole custom target with intact AGENTS.md
    ws_sole = tmp_path / "sole_claude"
    ws_sole.mkdir()
    install_plugin("claude", project_dir=ws_sole, allow_external_cli=False)
    res = uninstall_plugin("claude", project_dir=ws_sole, allow_external_cli=False)
    assert res[0].success is True and res[0].removed is True
    assert not (ws_sole / ".claude").exists()
    assert not (ws_sole / ".agents").exists()
    assert not (ws_sole / "skills-lock.json").exists()

    # 2. Batch uninstall of two custom targets with intact AGENTS.md
    ws_batch = tmp_path / "batch_custom"
    ws_batch.mkdir()
    install_plugin(["claude", "windsurf"], project_dir=ws_batch, allow_external_cli=False)
    res_b = uninstall_plugin(["claude", "windsurf"], project_dir=ws_batch, allow_external_cli=False)
    assert all(r.success and r.removed for r in res_b)
    assert not (ws_batch / ".claude").exists()
    assert not (ws_batch / ".windsurf").exists()
    assert not (ws_batch / ".agents").exists()
    assert not (ws_batch / "skills-lock.json").exists()

    # 3. Batch uninstall of [cursor, claude] even when AGENTS.md is opted out
    ws_opt_batch = tmp_path / "opt_batch_canon"
    ws_opt_batch.mkdir()
    install_plugin(["cursor", "claude"], project_dir=ws_opt_batch, allow_external_cli=False)
    (ws_opt_batch / "AGENTS.md").write_text("<!-- eidos:agents-md off -->\n", encoding="utf-8")
    res_ob = uninstall_plugin(["cursor", "claude"], project_dir=ws_opt_batch, allow_external_cli=False)
    assert all(r.success for r in res_ob)
    assert not (ws_opt_batch / ".claude").exists()
    assert not (ws_opt_batch / ".agents" / "skills" / "eidos").exists()
    assert not (ws_opt_batch / "skills-lock.json").exists()


# ---------------------------------------------------------------------------
# Bug 9: Config loader symlink containment when eidos/ or an ancestor dir is a symlink
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_09_config_loader_rejects_symlinked_eidos_dir_and_ancestors(tmp_path: Path) -> None:
    """Bug 9: Config loader rejects symlinked eidos/ dir, symlinked ancestor dirs, and symlink loops."""
    outside = tmp_path / "outside_cfg"
    outside.mkdir()
    (outside / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")

    # 1. repo/eidos -> outside (containing eidos.yaml)
    repo1 = tmp_path / "repo_sym_eidos"
    _init_git_repo(repo1)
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
    (outside_sub / "eidos").mkdir(parents=True)
    (outside_sub / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
    repo2 = tmp_path / "repo_sym_ancestor"
    _init_git_repo(repo2)
    (repo2 / "sub").symlink_to(outside_sub)

    with pytest.raises(ConfigValidationError) as exc2:
        load_repo_config(eidos_dir=repo2 / "sub" / "eidos", repo_root=repo2, env={})
    assert any("symbolic link" in e for e in exc2.value.errors)

    # 3. Internal symlink (repo3/eidos -> repo3/real_eidos) is also rejected
    repo3 = tmp_path / "repo_internal_sym"
    _init_git_repo(repo3)
    (repo3 / "real_eidos").mkdir()
    (repo3 / "real_eidos" / CONFIG_FILENAME).write_text("version: 1\n", encoding="utf-8")
    (repo3 / "eidos").symlink_to(repo3 / "real_eidos")
    _, errs3 = load_repo_config_with_errors(eidos_dir=repo3 / "eidos", repo_root=repo3, env={})
    assert any("symbolic link" in e for e in errs3)

    # 4. Symlink loop at repo4/eidos -> repo4/eidos fails closed without crashing
    repo4 = tmp_path / "repo_sym_loop"
    _init_git_repo(repo4)
    (repo4 / "eidos").symlink_to(repo4 / "eidos")
    _, errs4 = load_repo_config_with_errors(eidos_dir=repo4 / "eidos", repo_root=repo4, env={})
    assert errs4


# ---------------------------------------------------------------------------
# Bug 10: eidos drift -p <nonexistent> and eidos drift -p <file>
# ---------------------------------------------------------------------------


def test_bug_10_drift_fails_closed_on_nonexistent_and_file_paths(tmp_path: Path) -> None:
    """Bug 10: eidos drift fails closed with exit 1 & valid JSON on nonexistent -p and file -p, while allowing --head trees."""
    missing = tmp_path / "does_not_exist" / "eidos"
    res_missing_u = runner.invoke(app, ["drift", "-p", str(missing), "--uncommitted", "--json"])
    assert res_missing_u.exit_code == 1
    payload_u = json.loads(res_missing_u.stdout)
    assert payload_u["is_clean"] is False
    assert "not found" in payload_u["error"].lower()

    res_missing_head = runner.invoke(app, ["drift", "-p", str(missing), "--json"])
    assert res_missing_head.exit_code == 1
    assert json.loads(res_missing_head.stdout)["is_clean"] is False

    plain_file = tmp_path / "not_a_dir.txt"
    plain_file.write_text("hello\n", encoding="utf-8")
    res_file_json = runner.invoke(app, ["drift", "-p", str(plain_file), "--uncommitted", "--json"])
    assert res_file_json.exit_code == 1
    payload_f = json.loads(res_file_json.stdout)
    assert payload_f["is_clean"] is False
    assert "not a directory" in payload_f["error"].lower()

    res_file_rich = runner.invoke(app, ["drift", "-p", str(plain_file), "--uncommitted"])
    assert res_file_rich.exit_code == 1
    assert "not a directory" in res_file_rich.output.lower()

    # Commit-range --head where eidos/ exists ONLY in the target branch tree still works, while missing in --head fails closed
    repo = tmp_path / "branch_tree_repo"
    _init_git_repo(repo)
    (repo / "README.md").write_text("# Root\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial without eidos")

    _git(repo, "checkout", "-b", "feat-with-eidos")
    _write_minimal_eidos(repo / "eidos")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add eidos on feature branch")
    _git(repo, "checkout", "main")
    assert not (repo / "eidos").exists()

    res_head_ok = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "feat-with-eidos", "-p", str(repo / "eidos"), "--json"],
    )
    assert res_head_ok.exit_code == 0, res_head_ok.output
    assert json.loads(res_head_ok.stdout)["is_clean"] is True

    res_head_missing = runner.invoke(
        app,
        ["drift", "--base", "main", "--head", "feat-with-eidos", "-p", str(repo / "no_such_specs"), "--json"],
    )
    assert res_head_missing.exit_code == 1
    assert json.loads(res_head_missing.stdout)["is_clean"] is False


# ---------------------------------------------------------------------------
# Bug 11: Subcommand eidos plugin <cmd> -p <repo>/eidos normalizes to project root
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_11_plugin_subcommand_normalizes_trailing_eidos_dir(tmp_path: Path) -> None:
    """Bug 11: eidos plugin install/version/uninstall -p <repo>/eidos operates on <repo>, never inside eidos/."""
    repo = tmp_path / "plugin_norm_repo"
    _init_git_repo(repo)
    eidos_dir = repo / "eidos"
    _write_minimal_eidos(eidos_dir)

    res_inst = runner.invoke(app, ["plugin", "install", "cursor", "-p", str(eidos_dir)])
    assert res_inst.exit_code == 0, res_inst.output
    assert (repo / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (repo / "AGENTS.md").is_file()
    assert (repo / "skills-lock.json").is_file()
    assert not (eidos_dir / ".agents").exists()
    assert not (eidos_dir / "AGENTS.md").exists()

    res_ver = runner.invoke(app, ["plugin", "version", "-p", str(eidos_dir)])
    assert res_ver.exit_code == 0, res_ver.output
    assert "Up to date" in res_ver.output

    res_uninst = runner.invoke(app, ["plugin", "uninstall", "cursor", "-p", str(eidos_dir)])
    assert res_uninst.exit_code == 0, res_uninst.output
    assert not (repo / ".agents").exists()
    assert not (repo / "AGENTS.md").exists()

    # Repo genuinely named 'eidos' must NOT be stripped to its parent
    named_repo = tmp_path / "named_parent" / "eidos"
    _init_git_repo(named_repo)
    res_named = runner.invoke(app, ["plugin", "install", "cursor", "-p", str(named_repo)])
    assert res_named.exit_code == 0, res_named.output
    assert (named_repo / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert not (named_repo.parent / ".agents").exists()

    # Symlinked <repo>/eidos must NOT be silently stripped to <repo>; must be rejected
    outside = tmp_path / "outside_plugin_eidos"
    outside.mkdir()
    sym_repo = tmp_path / "sym_plugin_repo"
    sym_repo.mkdir()
    (sym_repo / "eidos").symlink_to(outside)
    res_sym = runner.invoke(app, ["plugin", "install", "cursor", "-p", str(sym_repo / "eidos")])
    assert res_sym.exit_code == 1
    assert not (sym_repo / ".agents").exists()
    assert not (outside / ".agents").exists()


# ---------------------------------------------------------------------------
# Bug 12: Missing is_dir() guard on eidos validate <file> and eidos context -p <file>
# ---------------------------------------------------------------------------


def test_bug_12_validate_and_context_reject_regular_file_paths(tmp_path: Path) -> None:
    """Bug 12: eidos validate <file> and eidos context -p <file> fail closed cleanly (even inside monorepos)."""
    mono = tmp_path / "mono_file_guard"
    _init_git_repo(mono)
    sub = mono / "services" / "api"
    _write_minimal_eidos(sub / "eidos")
    target_file = sub / "plain.txt"
    target_file.write_text("not a directory\n", encoding="utf-8")

    # eidos validate <file>
    val_json = runner.invoke(app, ["validate", str(target_file), "--json"])
    assert val_json.exit_code == 1
    val_payload = json.loads(val_json.stdout)
    assert val_payload["is_clean"] is False
    assert "not a directory" in val_payload["error"].lower()

    val_rich = runner.invoke(app, ["validate", str(target_file)])
    assert val_rich.exit_code == 1
    assert "not a directory" in val_rich.output.lower()

    # eidos context -p <file>
    ctx_json = runner.invoke(app, ["context", "-p", str(target_file), "--json"])
    assert ctx_json.exit_code == 1
    ctx_payload = json.loads(ctx_json.stdout)
    assert "not a directory" in ctx_payload["error"].lower()

    ctx_rich = runner.invoke(app, ["context", "-p", str(target_file)])
    assert ctx_rich.exit_code == 1
    assert "not a directory" in ctx_rich.output.lower()


# ---------------------------------------------------------------------------
# Bug 13: eidos doctor onboarding governance check symlink containment
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_13_doctor_onboarding_governance_rejects_symlinks(tmp_path: Path) -> None:
    """Bug 13: eidos doctor onboarding check ignores symlinked external skills and rejects symlinked AGENTS.md."""
    outside = tmp_path / "outside_doctor"
    outside_skill_md = outside / "skills" / "eidos" / "SKILL.md"
    outside_skill_md.parent.mkdir(parents=True)
    outside_skill_md.write_text("---\nname: eidos\nmetadata:\n  version: '3.2.0'\n---\n# Outside\n", encoding="utf-8")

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

    # 4. Real installed plugin + symlinked AGENTS.md pointing to external opted-out/valid file FAILS governance!
    ws4 = tmp_path / "doc_sym_agents_md"
    _init_git_repo(ws4)
    init_repository(ws4, title="Doctor Symlink Test")
    install_plugin("cursor", project_dir=ws4, allow_external_cli=False)
    external_agents = outside / "AGENTS.md"
    external_agents.write_text("# External Opt-Out\n<!-- eidos:agents-md off -->\n", encoding="utf-8")
    (ws4 / "AGENTS.md").unlink()
    (ws4 / "AGENTS.md").symlink_to(external_agents)

    chk4 = _check_onboarding_governance(ws4)
    assert chk4["expected"] is True
    assert chk4["ok"] is False
    assert chk4["status"] == "symlink"

    doc_res = runner.invoke(app, ["doctor", "--path", str(ws4 / "eidos"), "--json"])
    assert doc_res.exit_code == 1
    doc_payload = json.loads(doc_res.stdout)
    assert doc_payload["checks"]["agents_md"]["ok"] is False
    assert doc_payload["checks"]["agents_md"]["status"] == "symlink"


# ---------------------------------------------------------------------------
# Bug 14: Uninitialized repo named eidos/spec/specs & -p <uninit_repo> config init routing
# ---------------------------------------------------------------------------


def test_bug_14_uninitialized_named_repo_and_config_init_routing(tmp_path: Path) -> None:
    """Bug 14: Uninitialized repos named eidos/specs/spec never escape repo_root, and -p <uninit_repo> routes to eidos/."""
    for name in ("eidos", "specs", "spec"):
        repo = tmp_path / f"container_{name}" / name
        _init_git_repo(repo)
        spec_root, repo_root = resolve_spec_and_repo_roots(repo)
        assert repo_root == repo.resolve(), f"repo named '{name}' escaped to {repo_root}"
        assert spec_root == repo.resolve()
        assert resolve_cli_eidos_dir(repo) == repo / "eidos"

        # `eidos -p <uninit_repo> config init` MUST NOT write orphaned <repo>/eidos.yaml at repo root
        res_cfg = runner.invoke(app, ["-p", str(repo), "config", "init", "--json"])
        assert res_cfg.exit_code == 1
        assert not (repo / CONFIG_FILENAME).exists()
        assert "eidos init" in json.loads(res_cfg.stdout)["error"].lower()

    # Ordinary uninitialized git repo also routes to <repo>/eidos and refuses orphaned root eidos.yaml
    uninit = tmp_path / "plain_uninit_repo"
    _init_git_repo(uninit)
    assert resolve_cli_eidos_dir(uninit) == uninit / "eidos"
    res_plain = runner.invoke(app, ["-p", str(uninit), "config", "init", "--json"])
    assert res_plain.exit_code == 1
    assert not (uninit / CONFIG_FILENAME).exists()

    # Positive control: flat-spec git repo with system.adoc directly at root stays at repo root
    flat_repo = tmp_path / "flat_spec_git"
    _init_git_repo(flat_repo)
    _write_minimal_eidos(flat_repo)
    assert resolve_cli_eidos_dir(flat_repo) == flat_repo


# ---------------------------------------------------------------------------
# Bug 15: discover_polyglot_test_files does NOT fall through to os.walk when get_tracked_files() == []
# ---------------------------------------------------------------------------


def test_bug_15_discover_polyglot_test_files_respects_gitignore_and_gitattributes_when_empty(tmp_path: Path) -> None:
    """Bug 15: When git tracks zero non-ignored files, discover_polyglot_test_files must NOT leak gitignored/generated tests."""
    # 1. Git repo where the only test file is gitignored
    repo_ign = tmp_path / "git_all_ignored"
    _init_git_repo(repo_ign)
    (repo_ign / ".gitignore").write_text("tests/\n.gitignore\n", encoding="utf-8")
    (repo_ign / "tests").mkdir()
    (repo_ign / "tests" / "test_secret.py").write_text("def test_hidden():\n    assert True\n", encoding="utf-8")

    discovered_ign = discover_polyglot_test_files(repo_ign)
    assert discovered_ign == {}

    # 2. Git repo where all tracked files are marked linguist-generated in .gitattributes
    repo_gen = tmp_path / "git_all_generated"
    _init_git_repo(repo_gen)
    (repo_gen / ".gitattributes").write_text("* linguist-generated\n", encoding="utf-8")
    (repo_gen / "tests").mkdir()
    (repo_gen / "tests" / "test_generated.py").write_text("def test_gen():\n    assert True\n", encoding="utf-8")
    _git(repo_gen, "add", ".")
    _git(repo_gen, "commit", "-m", "commit generated test")

    discovered_gen = discover_polyglot_test_files(repo_gen)
    assert discovered_gen == {}

    # 3. Positive control: non-ignored test file is still discovered while ignored sibling is excluded
    (repo_ign / ".gitignore").write_text("tests/test_secret.py\n", encoding="utf-8")
    (repo_ign / "tests" / "test_real.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    discovered_pos = discover_polyglot_test_files(repo_ign)
    assert list(discovered_pos.keys()) == ["tests/test_real.py"]

    # 4. Positive control: non-git directory still discovers test files via os.walk
    nongit = tmp_path / "nongit_tests"
    (nongit / "tests").mkdir(parents=True)
    (nongit / "tests" / "test_plain.py").write_text("def test_plain():\n    assert True\n", encoding="utf-8")
    assert list(discover_polyglot_test_files(nongit).keys()) == ["tests/test_plain.py"]


# ---------------------------------------------------------------------------
# Adversarial review regressions: opted-out/MODIFIED AGENTS.md authority,
# relative ./tmp|var|etc symlink guards, symlinked mount parents, specs/ CLI
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tamper_mode", ["opt_out_with_block", "hand_edited_block"])
def test_bug_08_opted_out_or_hand_edited_agents_md_preserves_canonical_skills(tmp_path: Path, tamper_mode: str) -> None:
    """Opted-out (with existing block) or hand-edited (MODIFIED) AGENTS.md is never treated as authoritative."""

    def _tamper(ws: Path) -> None:
        agents_md = ws / "AGENTS.md"
        text = agents_md.read_text(encoding="utf-8")
        if tamper_mode == "opt_out_with_block":
            agents_md.write_text("# Team Guide\n<!-- eidos:agents-md off -->\n\n" + text, encoding="utf-8")
        else:
            agents_md.write_text(
                text.replace("Eidos Living Specifications", "Hand-Edited Living Specifications"),
                encoding="utf-8",
            )

    # 1. install claude -> opt-out/hand-edit AGENTS.md -> install cursor -> uninstall claude preserves cursor's skills
    ws_uninst = tmp_path / f"uninst_{tamper_mode}"
    ws_uninst.mkdir()
    install_plugin("claude", project_dir=ws_uninst, allow_external_cli=False)
    _tamper(ws_uninst)
    install_plugin("cursor", project_dir=ws_uninst, allow_external_cli=False)

    res = uninstall_plugin("claude", project_dir=ws_uninst, allow_external_cli=False)
    assert res[0].success is True and res[0].removed is True
    assert not (ws_uninst / ".claude" / "skills" / "eidos").exists()
    assert (ws_uninst / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_uninst / "skills-lock.json").is_file()

    # 2. install claude -> opt-out/hand-edit AGENTS.md -> install cursor -> install claude --copy preserves cursor's skills
    ws_copy = tmp_path / f"copy_{tamper_mode}"
    ws_copy.mkdir()
    install_plugin("claude", project_dir=ws_copy, allow_external_cli=False)
    _tamper(ws_copy)
    install_plugin("cursor", project_dir=ws_copy, allow_external_cli=False)

    install_plugin("claude", project_dir=ws_copy, copy=True, force=True, allow_external_cli=False)
    assert not (ws_copy / ".claude" / "skills" / "eidos").is_symlink()
    assert (ws_copy / ".claude" / "skills" / "eidos" / "SKILL.md").is_file()
    assert (ws_copy / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()

    # 3. Hand-edited AGENTS.md with two canonical targets (cursor + codex) preserves .agents/skills/eidos on single uninstall
    if tamper_mode == "hand_edited_block":
        ws_two = tmp_path / "hand_edited_two_canonical"
        ws_two.mkdir()
        install_plugin(["cursor", "codex"], project_dir=ws_two, allow_external_cli=False)
        _tamper(ws_two)
        res_two = uninstall_plugin("cursor", project_dir=ws_two, allow_external_cli=False)
        assert res_two[0].success is False
        assert (ws_two / ".agents" / "skills" / "eidos" / "SKILL.md").is_file()
        assert (ws_two / "skills-lock.json").is_file()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
@pytest.mark.parametrize("dir_name", ["tmp", "var", "etc"])
def test_bug_03_06_relative_tmp_var_etc_symlinks_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dir_name: str
) -> None:
    """Relative ./tmp, ./var, and ./etc symlinks cannot bypass ancestor symlink guards in changelog/delta/plugin."""
    ws = tmp_path / f"rel_sym_{dir_name}"
    _init_git_repo(ws)
    _write_minimal_eidos(ws / "eidos")
    _git(ws, "add", ".")
    _git(ws, "commit", "-m", "feat: baseline")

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

    # 3. install_plugin relative project_dir under ./tmp|var|etc symlink rejected
    with pytest.raises(FileExistsError, match="symlink"):
        install_plugin("cursor", project_dir=Path(dir_name) / "proj", allow_external_cli=False)
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink test")
def test_bug_09_config_loader_allows_valid_symlinked_mount_parent(tmp_path: Path) -> None:
    """Valid symlinked mount/parent directories above repo_root work while symlinks inside repo_root stay rejected."""
    real_mount = tmp_path / "nvme_work"
    outside = tmp_path / "outside_escape"
    outside.mkdir()
    (outside / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  warn_only: true\n", encoding="utf-8")

    # Non-git repo under a symlinked mount parent (where fallback `.git` stop does NOT mask the mount symlink)
    real_repo = real_mount / "service_repo"
    (real_repo / "eidos").mkdir(parents=True)
    (real_repo / "eidos" / CONFIG_FILENAME).write_text("version: 1\ndrift:\n  strict: true\n", encoding="utf-8")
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


def test_bug_14_resolve_cli_eidos_dir_and_validate_git_repo_with_specs_dir(tmp_path: Path) -> None:
    """Git repos using specs/ resolve to specs/ for eidos validate & config init, while non-Eidos specs/ stay eidos/."""
    # 1. Git repo using specs/ with valid Eidos markers (plus unrelated root README.adoc)
    specs_repo = tmp_path / "git_specs_repo"
    _init_git_repo(specs_repo)
    _write_minimal_eidos(specs_repo / "specs", system_id="SYS-SPECS", title="Specs Repo")
    (specs_repo / "README.adoc").write_text("= Plain Readme\nNot an Eidos spec.\n", encoding="utf-8")

    assert resolve_cli_eidos_dir(specs_repo) == specs_repo / "specs"

    res_val = runner.invoke(app, ["validate", str(specs_repo), "--json"])
    assert res_val.exit_code == 0, res_val.output
    payload = json.loads(res_val.stdout)
    assert payload["is_clean"] is True
    assert payload["total_docs"] == 2

    res_cfg = runner.invoke(app, ["-p", str(specs_repo), "config", "init", "--json"])
    assert res_cfg.exit_code == 0, res_cfg.output
    assert (specs_repo / "specs" / CONFIG_FILENAME).is_file()
    assert not (specs_repo / CONFIG_FILENAME).exists()

    # 2. Uninitialized Git repo with an unrelated non-Eidos specs/ directory still resolves to eidos/
    non_eidos_specs = tmp_path / "git_unrelated_specs"
    _init_git_repo(non_eidos_specs)
    (non_eidos_specs / "specs").mkdir()
    (non_eidos_specs / "specs" / "openapi.yaml").write_text("openapi: 3.1.0\n", encoding="utf-8")
    assert resolve_cli_eidos_dir(non_eidos_specs) == non_eidos_specs / "eidos"
