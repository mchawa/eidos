"""Comprehensive regression tests for all verified findings from the 5-scope bounded adversarial audit."""

from __future__ import annotations

import errno
import gc
import http.client
import os
import sqlite3
import subprocess
import sys
import warnings
from pathlib import Path

import orjson
import pytest
import yaml
from typer.testing import CliRunner

from eidos.cli._shared import normalize_cli_repo_paths
from eidos.cli.main import app
from eidos.core.index.context import build_tiered_context_slice
from eidos.core.index.graph.affected_tests import compute_affected_tests
from eidos.core.index.graph.fts_query import find_symbol_in_db
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.graph.storage import (
    _clear_lock_payload,
    _write_lock_payload,
    open_cache_connection,
)
from eidos.core.index.semantic import sync as sem_sync
from eidos.core.index.sync import sync_index
from eidos.core.lifecycle.archiver import _rewrite_adoc_path_ref
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.initializer import init_repository
from eidos.core.lifecycle.scaffolder import (
    _is_source_path_mapped,
    create_spec,
    discover_repository_blueprint,
)
from eidos.core.spec.surface_validator import PublicSurfaceValidator
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.config import EidosConfig, WorkspaceConfig, WorkspaceTestsConfig
from eidos.core.workspace.project_git import discover_nested_subproject_roots, get_tracked_files
from eidos.core.workspace.project_globs import (
    match_path_pattern,
    match_pattern_with_literal_brackets,
    normalize_rel_path,
    segment_matches_with_literal_brackets,
    split_brace_aware_csv,
)
from eidos.core.workspace.project_paths import _is_dir_excluded_by_patterns, is_polyglot_test_file
from eidos.core.workspace.workspace_context import (
    _is_repo_named_eidos_path,
    check_not_symlink,
    find_repo_root,
    validate_contained_path,
)
from eidos.plugin.installer import _remove_project_aider_conf, _update_project_aider_conf
from eidos.plugin.managed_block import (
    is_valid_skills_dir,
    remove_managed_block,
    upsert_managed_block,
)
from eidos.plugin.skills_lock import (
    SKILLS_LOCK_FILENAME,
    remove_skills_lock_entry,
    run_external_skills_add,
    run_external_skills_remove,
    upsert_skills_lock_entry,
)
from eidos.plugin.validator import _validate_skill_references, validate_plugin_package
from eidos.plugin.version import (
    _to_comparable_semver,
    check_cli_update_status,
    compare_semver,
    normalize_to_semver,
)
from eidos.portal.mermaid import (
    _escape_mermaid_html_text,
    _extract_or_generate_flow_mermaid,
    _generate_screen_state_mermaid,
    _sanitize_mermaid_block,
)

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return res.stdout.strip()


# ---------------------------------------------------------------------------
# Scope 1: installer.py (.aider.conf.yml) & surface_validator.py (PHP)
# ---------------------------------------------------------------------------


def test_scope1_aider_flow_mid_scalar_quotes_and_inline_comments(tmp_path: Path) -> None:
    """Verify mid-scalar quotes in YAML flow sequences and inline '#' comment preservation."""
    # 1. Indented flow sequence with mid-scalar apostrophe
    f1 = tmp_path / "a1.yml"
    f1.write_text("read:\n  [\n    docs/it's-guide.md\n  ]\n", encoding="utf-8")
    _update_project_aider_conf(f1)
    parsed1 = yaml.safe_load(f1.read_text(encoding="utf-8"))
    assert parsed1["read"] == ["docs/it's-guide.md", "AGENTS.md"]
    assert _remove_project_aider_conf(f1) is True
    assert yaml.safe_load(f1.read_text(encoding="utf-8"))["read"] == ["docs/it's-guide.md"]

    # 2. Single-line flow sequence with mid-scalar apostrophe & existing AGENTS.md
    f2 = tmp_path / "a2.yml"
    f2.write_text("read: [docs/it's-guide.md, AGENTS.md]\n", encoding="utf-8")
    _update_project_aider_conf(f2)
    assert yaml.safe_load(f2.read_text(encoding="utf-8"))["read"] == ["docs/it's-guide.md", "AGENTS.md"]
    assert _remove_project_aider_conf(f2) is True
    assert yaml.safe_load(f2.read_text(encoding="utf-8"))["read"] == ["docs/it's-guide.md"]

    # 3. Paired apostrophes across separate items
    f3 = tmp_path / "a3.yml"
    f3.write_text("read: [docs/a'1.md, AGENTS.md, docs/b'2.md]\n", encoding="utf-8")
    _update_project_aider_conf(f3)
    assert yaml.safe_load(f3.read_text(encoding="utf-8"))["read"] == ["docs/a'1.md", "AGENTS.md", "docs/b'2.md"]
    assert _remove_project_aider_conf(f3) is True
    assert yaml.safe_load(f3.read_text(encoding="utf-8"))["read"] == ["docs/a'1.md", "docs/b'2.md"]

    # 4. Inline '#' comments on opening '[', items, and closing ']' preserved across install & uninstall
    f4 = tmp_path / "a4.yml"
    f4.write_text(
        "read: [ # opening comment\n  CONVENTIONS.md, # keep conventions\n  STYLE.md # style rules\n] # closing comment\n",
        encoding="utf-8",
    )
    _update_project_aider_conf(f4)
    text4 = f4.read_text(encoding="utf-8")
    assert "# opening comment" in text4
    assert "# keep conventions" in text4
    assert "# style rules" in text4
    assert "# closing comment" in text4
    assert yaml.safe_load(text4)["read"] == ["CONVENTIONS.md", "STYLE.md", "AGENTS.md"]

    f5 = tmp_path / "a5.yml"
    f5.write_text("read: [ # important comment\n  AGENTS.md # eidos\n]\n", encoding="utf-8")
    assert _remove_project_aider_conf(f5) is True
    assert f5.exists()
    text5 = f5.read_text(encoding="utf-8")
    assert "# important comment" in text5


def test_scope1_php_surface_validator_namespaces_aliases_and_sigils(tmp_path: Path) -> None:
    """Verify all 6 PHP public-surface inheritance, alias-scoping, dot-ambiguity, and '$' sigil fixes."""
    init_repository(tmp_path, title="PHP Surface Suite")
    eidos_dir = tmp_path / "eidos"
    src_dir = tmp_path / "src"
    (src_dir / "V1").mkdir(parents=True)
    (src_dir / "V2").mkdir(parents=True)
    (src_dir / "Real").mkdir(parents=True)
    (src_dir / "Other").mkdir(parents=True)
    (src_dir / "App").mkdir(parents=True)

    # Bug #2: Empty namespaced PHP class must not fall back to leaf-name methods across namespaces
    (src_dir / "V1" / "Service.php").write_text("<?php\nnamespace App\\V1;\nclass Service {}\n", encoding="utf-8")
    (src_dir / "V2" / "Service.php").write_text(
        "<?php\nnamespace App\\V2;\nclass Service { public function v2Secret(): void {} }\n", encoding="utf-8"
    )
    # Bug #3: Global-namespace PHP class must not inherit bare leaf 'Base' across unrelated namespaces
    (src_dir / "V1" / "Base.php").write_text(
        "<?php\nnamespace V1;\nclass Base { public function v1Only(): void {} }\n", encoding="utf-8"
    )
    (src_dir / "V2" / "Base.php").write_text(
        "<?php\nnamespace V2;\nclass Base { public function v2Only(): void {} }\n", encoding="utf-8"
    )
    (src_dir / "GlobalChild.php").write_text(
        "<?php\nuse V1\\Base;\nclass GlobalChild extends Base {}\n", encoding="utf-8"
    )
    bases_global = PublicSurfaceValidator._extract_polyglot_base_classes(
        (src_dir / "GlobalChild.php").read_text(encoding="utf-8"), ".php"
    )
    assert bases_global == {"GlobalChild": {"V1\\Base"}}

    # Bug #4: use function / use const ignored + per-namespace use alias scoping
    (src_dir / "Real" / "Base.php").write_text(
        "<?php\nnamespace Real;\nclass Base { public function fromReal(): void {} }\n", encoding="utf-8"
    )
    (src_dir / "Other" / "Base.php").write_text(
        "<?php\nnamespace Other;\nclass Base { public function fromOther(): void {} }\nfunction Base(): void {}\n",
        encoding="utf-8",
    )
    (src_dir / "App" / "Child.php").write_text(
        "<?php\nnamespace App;\nuse Real\\Base;\nuse function Other\\{Base};\nuse const Other\\BAR as ConstBase;\nclass Child extends Base {}\n",
        encoding="utf-8",
    )
    assert PublicSurfaceValidator._extract_polyglot_base_classes(
        (src_dir / "App" / "Child.php").read_text(encoding="utf-8"), ".php"
    )["App\\Child"] == {"Real\\Base"}

    (src_dir / "MultiNs.php").write_text(
        "<?php\n"
        "namespace A { use Real\\Base; class MultiChild extends Base {} }\n"
        "namespace B { use Other\\Base; class MultiChild extends Base {} }\n",
        encoding="utf-8",
    )
    multi_bases = PublicSurfaceValidator._extract_polyglot_base_classes(
        (src_dir / "MultiNs.php").read_text(encoding="utf-8"), ".php"
    )
    assert multi_bases["A\\MultiChild"] == {"Real\\Base"}
    assert multi_bases["B\\MultiChild"] == {"Other\\Base"}

    # Bug #7: namespace\Base relative keyword & inline comment inside extends clause
    (src_dir / "App" / "NsBase.php").write_text(
        "<?php\nnamespace App;\nclass NsBase { public function fromNsBase(): void {} }\n", encoding="utf-8"
    )
    (src_dir / "App" / "NsChild.php").write_text(
        "<?php\nnamespace App;\nclass NsChild extends /* parent */ namespace\\NsBase { public function own(): void {} }\n",
        encoding="utf-8",
    )
    assert PublicSurfaceValidator._extract_polyglot_base_classes(
        (src_dir / "App" / "NsChild.php").read_text(encoding="utf-8"), ".php"
    )["App\\NsChild"] == {"App\\NsBase"}

    # Bug #6 (ambiguous Child.run()) & Bug #8 ($run must not match method run())
    (src_dir / "Amb.php").write_text(
        "<?php\n"
        "namespace Amb1 { class B { public function run(): void {} } class AmbChild extends B {} }\n"
        "namespace Amb2 { class B { public function run(): void {} } class AmbChild extends B {} }\n",
        encoding="utf-8",
    )
    (src_dir / "Sigil.php").write_text(
        "<?php\nnamespace Sig;\nclass Holder { public static $realProp = 1; public function run(): void {} }\n",
        encoding="utf-8",
    )

    # Wire into a component spec and run SpecValidator end-to-end
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-PHP\ntitle: PHP App\nstatus: active\ncontainer_type: service\nruntime: PHP 8.3\nsource_path: src\n---\n= Container: PHP App\n",
        encoding="utf-8",
    )
    comp_file = eidos_dir / "architecture" / "components" / "php-comp.adoc"
    comp_file.parent.mkdir(parents=True, exist_ok=True)

    # Positive valid surface
    comp_file.write_text(
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Comp\ncontainer: CNT-PHP\nstatus: active\nsource_path: src\n---\n"
        "= Component: PHP Comp\n\n== Public Surface\n"
        "* `GlobalChild::v1Only()`\n"
        "* `App\\Child::fromReal()`\n"
        "* `A\\MultiChild::fromReal()`\n"
        "* `B\\MultiChild::fromOther()`\n"
        "* `App\\NsChild::fromNsBase()`\n"
        "* `Sig\\Holder::$realProp`\n"
        "* `Sig\\Holder::run()`\n",
        encoding="utf-8",
    )
    val = SpecValidator()
    ok_rep = val.validate_directory(eidos_dir)
    assert ok_rep.broken_references == []

    # Negative drift checks for Bugs #2, #3, #4, #6, #8
    for bad_symbol in (
        "App\\V1\\Service::v2Secret()",
        "GlobalChild::v2Only()",
        "App\\Child::fromOther()",
        "A\\MultiChild::fromOther()",
        "AmbChild.run()",
        "Sig\\Holder::$run",
    ):
        comp_file.write_text(
            "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Comp\ncontainer: CNT-PHP\nstatus: active\nsource_path: src\n---\n"
            f"= Component: PHP Comp\n\n== Public Surface\n* `{bad_symbol}`\n",
            encoding="utf-8",
        )
        bad_rep = val.validate_directory(eidos_dir)
        assert bad_rep.broken_references, f"Expected public surface drift for {bad_symbol}"


# ---------------------------------------------------------------------------
# Scope 2: Workspace, Git, Paths/Globs & Plugin Safety Primitives
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink containment tests")
def test_scope2_workspace_context_symlink_containment_and_eidos_repo_root(tmp_path: Path) -> None:
    """Verify P0-1 symlink bypasses in validate_contained_path/check_not_symlink and P1-1 repo named 'eidos'."""
    outside = tmp_path / "outside" / "deep"
    outside.mkdir(parents=True)
    repo = tmp_path / "repo"
    (repo / "real").mkdir(parents=True)
    (repo / "sub").mkdir(parents=True)
    os.symlink(outside, repo / "link")
    os.symlink(repo / "real", repo / "real" / "link")
    os.symlink(repo, repo / "sub" / "escape")

    # P0-1(1): root/link/.. must not skip symlink check on check_not_symlink
    with pytest.raises(ValueError):
        check_not_symlink(repo / "link" / "..", root=repo)

    # P0-1(2): root/real/link/.. resolves to root, must still reject symlink traversal
    with pytest.raises(ValueError):
        validate_contained_path(repo / "real" / "link" / "..", root=repo)

    # P0-1(3): in-repo escape-and-reenter symlink (with and without '..')
    with pytest.raises(ValueError):
        validate_contained_path(repo / "sub" / "escape" / "sub" / "secret.txt", root=repo / "sub")
    with pytest.raises(ValueError):
        validate_contained_path(repo / "sub" / "escape" / "sub" / "a" / ".." / "secret.txt", root=repo / "sub")

    # P1-1: Repository directory itself named 'eidos' with root design/ or *.adoc must not escape to parent
    eidos_repo = tmp_path / "workspaces" / "eidos"
    (eidos_repo / ".git").mkdir(parents=True)
    (eidos_repo / "eidos").mkdir(parents=True)
    (eidos_repo / "eidos" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-X\n---\n= X\n", encoding="utf-8"
    )
    (eidos_repo / "design").mkdir()
    (eidos_repo / "notes.adoc").write_text("= Notes\n", encoding="utf-8")
    assert _is_repo_named_eidos_path(eidos_repo) is True
    assert find_repo_root(eidos_repo) == eidos_repo.resolve()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink & git UTF-8 tests")
def test_scope2_project_git_paths_and_globs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify P1-2, P1-3, P2-1, P1-4, P2-2, P1-5, P2-3, P2-4, P2-5, P2-6."""
    # P1-2: symlinked nested eidos/ directories must be rejected as subproject boundaries
    repo = tmp_path / "mono"
    init_repository(repo, title="Mono Root")
    sneaky = repo / "services" / "sneaky"
    sneaky.mkdir(parents=True)
    os.symlink(repo / "eidos", sneaky / "eidos")
    ext_eidos = tmp_path / "ext_eidos"
    ext_eidos.mkdir()
    (ext_eidos / "system.adoc").write_text("---\ntype: product/system\nid: SYS-EXT\n---\n= Ext\n", encoding="utf-8")
    sneaky_ext = repo / "services" / "sneaky_ext"
    sneaky_ext.mkdir(parents=True)
    os.symlink(ext_eidos, sneaky_ext / "eidos")
    assert discover_nested_subproject_roots(repo) == []

    # P2-1: depth-4 nested subproject & pre-existing empty eidos/ invalidate _SUBPROJECT_ROOTS_CACHE
    deep_sub = repo / "apps" / "backend" / "services" / "billing"
    deep_sub.mkdir(parents=True)
    assert discover_nested_subproject_roots(repo) == []
    init_repository(deep_sub, title="Billing Sub")
    assert deep_sub.resolve() in discover_nested_subproject_roots(repo)

    # P1-3: Git subprocess calls pass encoding="utf-8", errors="replace"
    seen_kwargs: list[dict[str, object]] = []
    real_run = subprocess.run

    def _spy_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if kwargs.get("text"):
            seen_kwargs.append(dict(kwargs))
        return real_run(*args, **kwargs)  # type: ignore[arg-type]

    _git(repo, "init")
    (repo / "src").mkdir(exist_ok=True)
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    monkeypatch.setattr("eidos.core.workspace.project_git.subprocess.run", _spy_run)
    get_tracked_files(repo)
    assert seen_kwargs and all(kw.get("encoding") == "utf-8" and kw.get("errors") == "replace" for kw in seen_kwargs)

    # P1-4: is_polyglot_test_file blocks absolute path under symlinked dir escaping repo_root
    ext_tests = tmp_path / "outside_tests"
    ext_tests.mkdir()
    (ext_tests / "test_secret.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (repo / "tests").mkdir(exist_ok=True)
    os.symlink(ext_tests, repo / "tests" / "ext_dir")
    assert is_polyglot_test_file(repo / "tests" / "ext_dir" / "test_secret.py", repo_root=repo) is False

    # P2-2: _is_dir_excluded_by_patterns must not prune directory on negated char-class globs
    assert _is_dir_excluded_by_patterns("src", ("**/[!A-Z]*",)) is False
    assert _is_dir_excluded_by_patterns("dist", ("", "dist/**")) is True
    assert _is_dir_excluded_by_patterns("build", ("build/",)) is True
    assert _is_dir_excluded_by_patterns("vendor/sub", ("vendor",)) is True
    assert _is_dir_excluded_by_patterns("anything", ("**",)) is True

    # P1-5, P2-3, P2-4, P2-5, P2-6: project_globs.py fixes
    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "app/[id]/") is True
    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "./app/[id]/page.tsx") is True
    assert match_pattern_with_literal_brackets("app/i/page.tsx", r"app\[id]\page.tsx") is False
    assert match_pattern_with_literal_brackets("app/i/page.tsx", r"app\[id]\*.tsx") is False

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert match_path_pattern("a/b", "a[a--z]b") == 0
        assert match_path_pattern("app/0/page.tsx", "app/[foo--bar]/*.tsx") == 0
        assert match_path_pattern("src/0", "src/[!a--z]") > 0
        assert match_path_pattern("src/a", "src/[a---]") > 0
    assert not [w for w in caught if issubclass(w.category, FutureWarning)]

    assert segment_matches_with_literal_brackets("page.tsx", "{page,layout}.tsx") is True
    assert split_brace_aware_csv("src/foo{1.py,src/{a,b}.py,src/c.py") == [
        "src/foo{1.py",
        "src/{a,b}.py",
        "src/c.py",
    ]
    assert normalize_rel_path("/./src/a.py") == "src/a.py"
    assert match_path_pattern("/./src/a.py", "src/a.py") > 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink & plugin safety tests")
def test_scope2_plugin_safety_validator_skills_lock_and_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify P1-6..P1-11, P2-7, P2-8 across managed_block, validator, skills_lock, and version."""
    # P1-6: managed_block rejects symlinked grandparent even when root=None
    outside = tmp_path / "outside_mb"
    (outside / "sub").mkdir(parents=True)
    repo = tmp_path / "repo_mb"
    (repo / ".git").mkdir(parents=True)
    os.symlink(outside, repo / "evil_link")
    with pytest.raises(FileExistsError):
        upsert_managed_block(repo / "evil_link" / "sub" / "AGENTS.md", "agents-md", "body\n")
    (outside / "sub" / "AGENTS.md").write_text("hi\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        remove_managed_block(repo / "evil_link" / "sub" / "AGENTS.md", "agents-md")

    # P1-7: is_valid_skills_dir rejects traversal, backslashes, UNC, drive roots, NUL/control bytes
    for bad_dir in ("../outside/skills", "..", ".", "\\Windows\\System32", "\\\\server\\share", "C:/skills", "a\x00b"):
        assert is_valid_skills_dir(bad_dir) is False
    assert is_valid_skills_dir(".agents/skills") is True

    # P1-8 & P1-9: plugin validator rejects symlinks on VERSION/skills/skill/SKILL.md and references/..
    ext_pkg = tmp_path / "ext_pkg"
    (ext_pkg / "skills" / "eidos").mkdir(parents=True)
    (ext_pkg / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    (ext_pkg / "skills" / "eidos" / "SKILL.md").write_text(
        "---\nname: eidos\ndescription: Valid test skill description.\nmetadata:\n  version: '1.0.0'\n---\n# Skill\n",
        encoding="utf-8",
    )
    sym_pkg = tmp_path / "sym_pkg"
    sym_pkg.mkdir()
    os.symlink(ext_pkg / "VERSION", sym_pkg / "VERSION")
    os.symlink(ext_pkg / "skills", sym_pkg / "skills")
    rep_sym = validate_plugin_package(sym_pkg)
    assert rep_sym.is_valid is False
    assert any("symlink" in e.lower() for e in rep_sym.errors)

    # Also test symlinked skills/ directory, symlinked skills/<name>/, and symlinked SKILL.md separately
    sym_skills_dir = tmp_path / "sym_skills_dir"
    sym_skills_dir.mkdir()
    (sym_skills_dir / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    os.symlink(ext_pkg / "skills", sym_skills_dir / "skills")
    rep_sd = validate_plugin_package(sym_skills_dir)
    assert rep_sd.is_valid is False and any("skills" in e.lower() and "symlink" in e.lower() for e in rep_sd.errors)

    sym_skill_entry = tmp_path / "sym_skill_entry"
    (sym_skill_entry / "skills").mkdir(parents=True)
    (sym_skill_entry / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    (sym_skill_entry / "skills" / ".hidden").write_text("ignored\n", encoding="utf-8")
    os.symlink(ext_pkg / "skills" / "eidos", sym_skill_entry / "skills" / "eidos")
    rep_se = validate_plugin_package(sym_skill_entry)
    assert rep_se.is_valid is False and any("symlink" in e.lower() for e in rep_se.errors)

    sym_skill_md = tmp_path / "sym_skill_md"
    (sym_skill_md / "skills" / "eidos").mkdir(parents=True)
    (sym_skill_md / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    os.symlink(ext_pkg / "skills" / "eidos" / "SKILL.md", sym_skill_md / "skills" / "eidos" / "SKILL.md")
    rep_sm = validate_plugin_package(sym_skill_md)
    assert rep_sm.is_valid is False and any("skill.md" in e.lower() and "symlink" in e.lower() for e in rep_sm.errors)

    real_skill = tmp_path / "ref_pkg" / "skills" / "eidos"
    (real_skill / "references").mkdir(parents=True)
    (real_skill / "references" / "foo").write_text("file\n", encoding="utf-8")
    from eidos.plugin.validator import PluginValidationReport

    rep_ref = PluginValidationReport(plugin_path=real_skill)
    _validate_skill_references(real_skill, "See references/.. and references/foo/.. for details.", rep_ref)
    assert rep_ref.is_valid is False
    assert len(rep_ref.errors) >= 2

    # P1-10: skills_lock subprocess calls pass encoding="utf-8", errors="replace"
    captured_lock_kw: list[dict[str, object]] = []

    def _fake_lock_run(cmd, **kwargs):
        captured_lock_kw.append(dict(kwargs))
        if "add" in cmd:
            skill_dest = Path(kwargs["cwd"]) / ".agents" / "skills" / "eidos"
            skill_dest.mkdir(parents=True, exist_ok=True)
            (skill_dest / "SKILL.md").write_text("---\nname: eidos\ndescription: d\n---\n", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setenv("EIDOS_FORCE_EXTERNAL_SKILLS_CLI", "1")
    monkeypatch.delenv("EIDOS_OFFLINE_PLUGIN", raising=False)
    monkeypatch.setattr("eidos.plugin.skills_lock.detect_skills_cli", lambda: ["npx-skills"])
    monkeypatch.setattr("eidos.plugin.skills_lock.subprocess.run", _fake_lock_run)
    assert run_external_skills_add(tmp_path, ["windsurf"]) is True
    assert run_external_skills_remove(tmp_path, ["windsurf"]) is True
    assert len(captured_lock_kw) == 2
    assert all(kw.get("encoding") == "utf-8" and kw.get("errors") == "replace" for kw in captured_lock_kw)

    # P2-7: JSON boolean "version": true normalized to int 1
    lock_ws = tmp_path / "lock_bool"
    lock_ws.mkdir()
    (lock_ws / SKILLS_LOCK_FILENAME).write_text(
        '{"version": true, "skills": {"other": {"source": "x"}}}\n', encoding="utf-8"
    )
    upsert_skills_lock_entry(lock_ws, ext_pkg / "skills" / "eidos")
    written_lock = orjson.loads((lock_ws / SKILLS_LOCK_FILENAME).read_bytes())
    assert type(written_lock["version"]) is int and written_lock["version"] == 1
    (lock_ws / SKILLS_LOCK_FILENAME).write_text(
        '{"version": true, "skills": {"eidos": {"source": "mchawa/eidos"}, "other": {"source": "x"}}}\n',
        encoding="utf-8",
    )
    assert remove_skills_lock_entry(lock_ws) is True
    after_rm = orjson.loads((lock_ws / SKILLS_LOCK_FILENAME).read_bytes())
    assert type(after_rm["version"]) is int and after_rm["version"] == 1

    # P1-11: check_cli_update_status catches http.client.HTTPException cleanly
    res_bad_url = check_cli_update_status(
        current_version="1.0.0",
        pypi_url="https://pypi.org:notaport/json",
        allow_network=True,
    )
    assert res_bad_url["ok"] is True and res_bad_url["status"] == "offline"

    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *_a, **_kw: (_ for _ in ()).throw(http.client.BadStatusLine("corrupt")),
    )
    res_bad_status = check_cli_update_status(current_version="1.0.0", allow_network=True)
    assert res_bad_status["ok"] is True and res_bad_status["status"] == "offline"

    # P2-8: uppercase multi-segment prerelease monotonicity & uppercase V in PEP 440
    assert compare_semver(_to_comparable_semver("1.0.0-RC.1"), _to_comparable_semver("1.0.0-RC.1.0")) < 0
    assert normalize_to_semver("V1.2.3.dev1") == "1.2.3"


# ---------------------------------------------------------------------------
# Scope 3: Index Storage, Sync, Semantic Worker & Graph Queries
# ---------------------------------------------------------------------------


def test_scope3_external_eidos_dir_sync_clean(tmp_path: Path) -> None:
    """Verify external eidos_dir outside repo_root does not trigger an infinite dirty/rebuild loop."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    ext_eidos = tmp_path / "external_eidos"
    ext_eidos.mkdir(parents=True)
    (ext_eidos / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-EXT\ntitle: External Specs\nstatus: active\n---\n= System: External\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=ext_eidos)
    try:
        s1 = sync_index(idx)
        assert s1.indexed_new == 1
        is_dirty, to_update, deleted = idx.is_dirty()
        assert is_dirty is False and to_update == [] and deleted == []
        s2 = sync_index(idx)
        assert s2.was_clean is True and s2.pruned_deleted == 0 and s2.indexed_new == 0
    finally:
        idx.close()


def test_scope3_storage_locks_connection_cleanup_and_semantic_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify lock payload truncation/fallback, open_cache_connection cleanup, _is_pid_alive EPERM, and POSIX reaping."""
    # Lock payload truncation & fallback padding when os.ftruncate fails
    lock_file = tmp_path / "test.lock"
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o666)
    try:
        _write_lock_payload(fd, b"123456\n")
        assert lock_file.read_text(encoding="utf-8").strip() == "123456"
        _write_lock_payload(fd, b"42\n")
        assert lock_file.read_text(encoding="utf-8").strip() == "42"
        _clear_lock_payload(fd)
        assert lock_file.read_text(encoding="utf-8").strip() == ""

        # Simulate ftruncate failure (fallback space-padding must still eliminate trailing digits)
        _write_lock_payload(fd, b"987654\n")
        with monkeypatch.context() as mp:
            mp.setattr(os, "ftruncate", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("unsupported")))
            _write_lock_payload(fd, b"77\n")
            assert lock_file.read_text(encoding="utf-8").strip() == "77"
            _clear_lock_payload(fd)
            assert lock_file.read_text(encoding="utf-8").strip() == ""
    finally:
        os.close(fd)

    # open_cache_connection closes SQLite handle on non-DatabaseError (e.g. IsADirectoryError on lockfile)
    db_path = tmp_path / "cache" / "index.db"
    db_path.parent.mkdir(parents=True)
    init_conn = sqlite3.connect(str(db_path))
    init_conn.execute("CREATE TABLE t (id INTEGER);")
    init_conn.close()
    Path(f"{db_path}.lock").mkdir()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", ResourceWarning)
        with pytest.raises(OSError):
            open_cache_connection(db_path, allow_ddl=True)
        gc.collect()
    assert not [w for w in caught if issubclass(w.category, ResourceWarning)]

    # _is_pid_alive treats POSIX EPERM / PermissionError as alive, ESRCH as dead
    if os.name != "nt":
        with monkeypatch.context() as mp:
            mp.setattr(
                os, "kill", lambda *_a: (_ for _ in ()).throw(PermissionError(errno.EPERM, "Operation not permitted"))
            )
            assert sem_sync._is_pid_alive(1) is True
        with monkeypatch.context() as mp:
            mp.setattr(
                os, "kill", lambda *_a: (_ for _ in ()).throw(ProcessLookupError(errno.ESRCH, "No such process"))
            )
            assert sem_sync._is_pid_alive(999999) is False

        # _reap_detached_worker_process reaps exited subprocess without leaving zombie/ResourceWarning
        proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
        sem_sync._reap_detached_worker_process(proc)
        assert proc.wait(timeout=10) == 0


def test_scope3_affected_tests_and_fts_find_symbol(tmp_path: Path) -> None:
    """Verify affected_tests Tier 2/4 exclusion filtering, relative eidos_dir anchoring, and find_symbol_in_db dedup limit."""
    repo = tmp_path / "aff_repo"
    init_repository(repo, title="Affected Tests Repo")
    eidos_dir = repo / "eidos"
    (repo / "src").mkdir(exist_ok=True)
    (repo / "tests" / "slow").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "auth.py").write_text(
        "def verify_token_unique(tok: str) -> bool:\n    return bool(tok)\n", encoding="utf-8"
    )
    (repo / "tests" / "slow" / "test_auth.py").write_text(
        "from src.auth import verify_token_unique\n\ndef test_ok():\n    assert verify_token_unique('x')\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n= Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    inv_id = f"{'INV'}-AUTH-OK"
    (eidos_dir / "architecture" / "components" / "auth.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-AUTH\ntitle: Auth\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/auth.py\n"
        f"invariants:\n  - id: {inv_id}\n    rule: Auth must pass\n    test_binding: tests/slow/test_auth.py::test_ok\n---\n= Auth\n",
        encoding="utf-8",
    )
    (eidos_dir / "eidos.yaml").write_text(
        "workspace:\n  tests:\n    exclude:\n      - tests/slow/**\n",
        encoding="utf-8",
    )
    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx)
        cfg_excl = EidosConfig(workspace=WorkspaceConfig(tests=WorkspaceTestsConfig(exclude=("tests/slow/**",))))
        # Bug #3: Tier 2 reverse_test_imports, symbol_references, and Tier 4b cochange must honor _is_allowed_binding
        # Seed explicit import edge and cochange sibling so Tier 2 reverse_test_imports & Tier 4b both run
        conn = idx._get_connection()
        (repo / "src" / "sibling.py").write_text("def sib_fn(): return 1\n", encoding="utf-8")
        conn.execute(
            "INSERT OR IGNORE INTO indexed_files (rel_path, doc_type, doc_id, mtime, sha256) VALUES ('src/sibling.py', 'code/source', 'CMP-AUTH', 1.0, 'x');"
        )
        conn.execute(
            "INSERT OR IGNORE INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('tests/slow/test_auth.py', 'src.auth', 'import', '', 1, 1, 'import src.auth', 'tests', 1, 1);"
        )
        conn.execute(
            "INSERT OR IGNORE INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('tests/slow/test_auth.py', 'src.sibling', 'import', '', 2, 2, 'import src.sibling', 'tests', 1, 1);"
        )
        conn.commit()
        assert idx.get_affected_tests(["src/auth.py"], include_cochange=False, repo_config=cfg_excl) == []
        from unittest.mock import patch

        with patch(
            "eidos.core.index.graph.affected_tests.query_cochanged_files",
            return_value=[{"file": "src/sibling.py", "score": 0.9}],
        ):
            assert idx.get_affected_tests(["src/auth.py"], include_cochange=True, repo_config=cfg_excl) == []

        # Bug #4: relative Path("eidos") must anchor against repo_root, NOT CWD
        rel_res = compute_affected_tests(
            conn,
            repo,
            Path("eidos"),
            ["eidos/architecture/components/auth.adoc"],
            include_cochange=False,
        )
        assert rel_res == []

        # Bug #5: find_symbol_in_db must not drop distinct symbols due to pre-dedup SQL LIMIT
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('src/auth.py', 'authenticate_dup', 'method', 'AuthSvc', 1, 2, 'def authenticate_dup()', 'CMP-AUTH', 0, 1);"
        )
        conn.execute(
            "INSERT INTO code_symbols (file_path, symbol, kind, parent_symbol, line_start, line_end, signature, entity_id, is_test, is_primary) "
            "VALUES ('src/session.py', 'authenticate_dup_session', 'function', '', 1, 2, 'def authenticate_dup_session()', 'CMP-AUTH', 0, 1);"
        )
        conn.commit()
        found = find_symbol_in_db(conn, "authenticate_dup", limit=2)
        assert len(found) == 2
        assert {item["symbol"] for item in found} == {"authenticate_dup", "authenticate_dup_session"}
        assert find_symbol_in_db(conn, "authenticate_dup", limit=0) == []
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Scope 4: Lifecycle (changelog, scaffolder, audit, archiver) & Context Resolve
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink & git tag attribution tests")
def test_scope4_changelog_symlinks_and_renamed_delta_tag(tmp_path: Path) -> None:
    """Verify changelog refuses symlinked docs/ & zensical.toml and keeps original release tag after rename/archive."""
    # P1 #1: symlinked docs/ and symlinked zensical.toml must raise ValueError
    outside = tmp_path / "outside_docs"
    outside.mkdir()
    (outside / "changelog.md").write_text("precious\n", encoding="utf-8")
    outside_cfg = tmp_path / "outside_zensical.toml"
    outside_cfg.write_text('{ "Contributing" = "contributing.md" },\n', encoding="utf-8")

    repo = tmp_path / "cl_repo"
    init_repository(repo, title="CL Repo")
    os.symlink(outside, repo / "docs")
    gen = ChangelogGenerator(repo_root=repo)
    with pytest.raises(ValueError):
        gen.update_changelog_files(update_docs=True)
    assert (outside / "changelog.md").read_text(encoding="utf-8") == "precious\n"

    (repo / "docs").unlink()
    os.symlink(outside_cfg, repo / "zensical.toml")
    with pytest.raises(ValueError):
        gen.update_changelog_files(update_docs=True)
    assert "changelog.md" not in outside_cfg.read_text(encoding="utf-8")

    # P1 #2: renamed/archive-disambiguated applied SpecDelta retains original v1.0.0 tag attribution
    tag_repo = tmp_path / "tag_repo"
    init_repository(tag_repo, title="Tag Repo")
    _git(tag_repo, "init")
    _git(tag_repo, "config", "user.email", "test@example.com")
    _git(tag_repo, "config", "user.name", "Test")
    deltas_dir = tag_repo / "eidos" / "deltas"
    deltas_dir.mkdir(parents=True, exist_ok=True)
    d1 = deltas_dir / "dlt-2026-001.adoc"
    d1.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Original Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  motivation: Ship v1.\nmutations:\n  - operation: add\n    target: CMP-V1\n---\n= D1\n",
        encoding="utf-8",
    )
    _git(tag_repo, "add", ".")
    _git(tag_repo, "commit", "-m", "feat: apply dlt 1")
    _git(tag_repo, "tag", "v1.0.0")

    # Rename/archive under disambiguated filename in a later commit
    (deltas_dir / "archive").mkdir(exist_ok=True)
    d1_arch = deltas_dir / "archive" / "dlt-2026-001-1.adoc"
    d1.rename(d1_arch)
    _git(tag_repo, "add", "-A")
    _git(tag_repo, "commit", "-m", "chore: archive dlt 1 disambiguated")

    cl_md = ChangelogGenerator(repo_root=tag_repo).generate_changelog()
    v1_pos = cl_md.find("## [1.0.0]")
    dlt_pos = cl_md.find("Original Feature")
    assert v1_pos != -1 and dlt_pos > v1_pos
    assert "## [Unreleased]" not in cl_md


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink tests")
def test_scope4_scaffolder_symlinks_archives_and_blueprint(tmp_path: Path) -> None:
    """Verify scaffolder symlink chain rejection, exploration archive ID collision, blueprint symlink skip, and './' mapping."""
    repo = tmp_path / "scaf_repo"
    init_repository(repo, title="Scaf Repo")
    eidos_dir = repo / "eidos"

    # P1 #3: intermediate intra-eidos directory symlink & symlink loop
    arch_dir = eidos_dir / "architecture"
    if arch_dir.exists():
        import shutil

        shutil.rmtree(arch_dir)
    os.symlink(eidos_dir / "policies", arch_dir)
    with pytest.raises(ValueError, match="symbolic link"):
        create_spec(eidos_dir, "component", "CMP-NEW", "New Comp")
    arch_dir.unlink()

    loop_dir = tmp_path / "loop_eidos"
    os.symlink(loop_dir, loop_dir)
    with pytest.raises(ValueError):
        create_spec(loop_dir, "policy", "POL-LOOP", "Loop")

    # P2 #9: archived exploration doc_id collision raises FileExistsError even with different stem
    exp_arch = eidos_dir / "explorations" / "archive"
    exp_arch.mkdir(parents=True, exist_ok=True)
    (exp_arch / "exp-2026-001-spike.adoc").write_text(
        "---\ntype: product/exploration\nid: EXP-2026-001\ntitle: Old Spike\nstatus: archived\n---\n= Old Spike\n",
        encoding="utf-8",
    )
    with pytest.raises(FileExistsError):
        create_spec(eidos_dir, "exploration", "2026-001", "Another Spike")

    # P1 #4: discover_repository_blueprint skips symlinked files outside repo_root
    outside_openapi = tmp_path / "outside_openapi.yaml"
    outside_openapi.write_text("openapi: 3.0.0\ninfo:\n  title: Secret\n  version: 1.0\npaths: {}\n", encoding="utf-8")
    (repo / "api").mkdir(exist_ok=True)
    os.symlink(outside_openapi, repo / "api" / "openapi.yaml")
    bp = discover_repository_blueprint(repo_root=repo, eidos_dir=eidos_dir)
    assert not any(c["specification_file"] == "api/openapi.yaml" for c in bp["contracts"])

    # P2 #10: _is_source_path_mapped strips leading './'
    assert _is_source_path_mapped("src", ["./src/api"]) is True
    assert _is_source_path_mapped("./src", ["./src/api"]) is True


def test_scope4_audit_engine_and_archiver(tmp_path: Path) -> None:
    """Verify AuditEngine self_delta, cleanup_routine, changelog basename, backslash/.ADOC, FTS hyphen fallback, custom prefix, and archiver rebasing."""
    repo = tmp_path / "aud_repo"
    custom_eidos = repo / "services" / "billing" / "eidos"
    custom_eidos.mkdir(parents=True)
    (custom_eidos / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-BILL\ntitle: Billing\nstatus: active\n---\n= Billing\n",
        encoding="utf-8",
    )
    engine = AuditEngine(repo_root=repo, eidos_dir=custom_eidos)

    # P1 #5: self_delta exact repo-relative match only (never bare basename)
    f_other = engine._classify_occurrence(
        Path("packages/other/eidos/deltas/dlt-2026-001.adoc"),
        1,
        "Ref CMP-OLD",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.adoc"),
        [],
        "",
        doc_type="delta/mutation",
    )
    assert f_other.classification != "self_delta" and f_other.is_approved is False

    # P1 #6: cleanup_routine must NEVER exempt active living specs
    f_spec_cleanup = engine._classify_occurrence(
        Path("services/billing/eidos/architecture/components/sync.adoc"),
        5,
        "Syncs removed_files from CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.adoc"),
        [],
        "",
        doc_type="tech/component",
    )
    assert f_spec_cleanup.classification == "active_spec_leak" and f_spec_cleanup.is_approved is False

    # P2 #11: docs/api_changelog.md is NOT historical_ledger; docs/changelog.md IS
    f_api_cl = engine._classify_occurrence(
        Path("docs/api_changelog.md"),
        3,
        "Uses CMP-OLD directly.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.adoc"),
        [],
        "",
        doc_type="code/source",
    )
    assert f_api_cl.classification != "historical_ledger" and f_api_cl.is_approved is False
    f_real_cl = engine._classify_occurrence(
        Path("docs/changelog.md"),
        3,
        "Removed CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.adoc"),
        [],
        "",
    )
    assert f_real_cl.classification == "historical_ledger" and f_real_cl.is_approved is True

    # P2 #14: custom eidos_dir prefix classifies historical explorations under services/billing/eidos/
    f_hist_exp = engine._classify_occurrence(
        Path("services/billing/eidos/explorations/exp-1.adoc"),
        2,
        "Explored CMP-OLD.",
        "CMP-OLD",
        Path("services/billing/eidos/deltas/dlt-2026-001.adoc"),
        [],
        "",
    )
    assert f_hist_exp.classification == "historical_ledger" and f_hist_exp.is_approved is True

    # P2 #12: Windows backslash non-.adoc and uppercase .ADOC are treated as paths, not concrete IDs
    from eidos.core.spec.models import SpecDocument

    delta_doc = SpecDocument(
        file_path=custom_eidos / "deltas" / "dlt-2026-001.adoc",
        doc_type="delta/mutation",
        doc_id="DLT-2026-001",
        title="Remove legacy",
        frontmatter={
            "type": "delta/mutation",
            "id": "DLT-2026-001",
            "status": "applied",
            "mutations": [
                {"operation": "remove", "target": r"eidos\architecture\components\old-auth.ADOC"},
                {"operation": "remove", "target": r"src\legacy\old_auth.py"},
            ],
        },
        body="= Remove",
    )
    targets, tokens, _ = engine._extract_targets_and_tokens(delta_doc)
    assert r"src\legacy\old_auth.py" not in targets
    assert r"eidos\architecture\components\old-auth.ADOC" not in targets
    assert "CMP-OLD-AUTH" in targets or "src/legacy/old_auth.py" in tokens

    # P2 #13: punctuated tokens fall back to full scan so hyphen-adjacent leaks are never missed
    fts_q, needs_full = AuditEngine._build_file_tokens_fts_query(["old.flag", "api/old"])
    assert needs_full is True and fts_q

    # P1 #7: archiver rebases doc-relative '../' deletion target even after target file is deleted
    rebased = _rewrite_adoc_path_ref(
        "../architecture/components/removed-legacy.adoc",
        source_file=custom_eidos / "deltas" / "dlt-2026-999.adoc",
        new_source_file=custom_eidos / "deltas" / "archive" / "dlt-2026-999.adoc",
        moved_map={},
        spec_root=custom_eidos,
        repo_root=repo,
    )
    assert rebased == "../../architecture/components/removed-legacy.adoc"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink loop test")
def test_scope4_context_resolve_interior_dot_and_symlink_loop(tmp_path: Path) -> None:
    """Verify interior '/./' and '//' normalization and safe symlink-loop handling in _resolve_file_seeds."""
    repo = tmp_path / "ctx_repo"
    init_repository(repo, title="Ctx Repo")
    eidos_dir = repo / "eidos"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "src" / "pkg" / "mod.py").write_text("def run(): return 1\n", encoding="utf-8")
    (eidos_dir / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "containers" / "core.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-CORE\ntitle: Core\nstatus: active\ncontainer_type: library\nruntime: Python\nsource_path: src\n---\n= Core\n",
        encoding="utf-8",
    )
    (eidos_dir / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (eidos_dir / "architecture" / "components" / "mod.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-MOD\ntitle: Mod\ncontainer: CNT-CORE\nstatus: active\nsource_path: src/pkg/mod.py\n---\n= Mod\n",
        encoding="utf-8",
    )
    loop_link = repo / "loop_link"
    os.symlink(loop_link, loop_link)

    idx = ArchitecturalIndex(repo_root=repo, eidos_dir=eidos_dir)
    try:
        sync_index(idx)
        for variant in (
            "src/./pkg/mod.py",
            "src//pkg/mod.py",
            "eidos/./architecture/components/mod.adoc",
            str(repo / "src" / "pkg" / "mod.py"),
            "src/pkg/../pkg/mod.py",
            ".",
        ):
            sl = build_tiered_context_slice(idx, files=[variant])
            if variant != ".":
                assert any(c["id"] == "CMP-MOD" for c in sl.components), f"Failed for {variant}"

        # Symlink loop inputs must not crash with RuntimeError
        sl_loop = build_tiered_context_slice(idx, files=["sub/../loop_link", str(loop_link)])
        assert sl_loop is not None
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Scope 5: CLI Layer & Portal Mermaid Sanitization
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink CLI tests")
def test_scope5_cli_symlink_guards_and_config_env_fail_closed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify CLI symlink guards (delta/spec/index), invalid EIDOS_* env fail-closed, spec discover .spec/, and monorepo key prefix."""
    outside = tmp_path / "outside_repo"
    init_repository(outside, title="Outside Repo")
    (outside / "eidos" / "deltas").mkdir(parents=True, exist_ok=True)
    ext_delta = outside / "eidos" / "deltas" / "dlt-2026-001.adoc"
    ext_delta.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: External Delta\nstatus: proposed\n"
        "intent:\n  kind: feature\n  motivation: Test.\nmutations:\n  - operation: add\n    target: CMP-X\n---\n= D\n",
        encoding="utf-8",
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    os.symlink(outside / "eidos", proj / "eidos")

    # P1 #1: delta status/apply/delete refuse symlinked eidos_dir without mutating external files
    assert (
        runner.invoke(
            app, ["delta", "status", "DLT-2026-001", "approved", "-p", str(proj / "eidos"), "--json"]
        ).exit_code
        == 1
    )
    assert (
        runner.invoke(
            app, ["delta", "apply", "DLT-2026-001", "--no-verify", "-p", str(proj / "eidos"), "--json"]
        ).exit_code
        == 1
    )
    assert runner.invoke(app, ["delta", "delete", "DLT-2026-001", "-f", "-p", str(proj / "eidos")]).exit_code == 1
    assert ext_delta.is_file() and "status: proposed" in ext_delta.read_text(encoding="utf-8")

    # P1 #2: spec delete refuses symlinked eidos_dir
    assert runner.invoke(app, ["spec", "delete", "SYS-OUTSIDE-REPO", "-f", "-p", str(proj / "eidos")]).exit_code == 1
    assert (outside / "eidos" / "system.adoc").is_file()

    # P1 #3: index sync/status refuse symlinked eidos_dir without writing .cache/index.db outside
    import shutil

    shutil.rmtree(outside / "eidos" / ".cache", ignore_errors=True)
    assert runner.invoke(app, ["index", "sync", "-p", str(proj / "eidos"), "--json"]).exit_code == 1
    assert runner.invoke(app, ["index", "status", "-p", str(proj / "eidos"), "--json"]).exit_code == 1
    assert not (outside / "eidos" / ".cache" / "index.db").exists()

    # P1 #4: invalid EIDOS_* env var fails closed in eidos validate --json
    val_repo = tmp_path / "val_env"
    init_repository(val_repo, title="Env Repo")
    monkeypatch.setenv("EIDOS_DRIFT_FAIL_ON_WARNINGS", "yes_please")
    res_env = runner.invoke(app, ["validate", str(val_repo / "eidos"), "--json"])
    monkeypatch.delenv("EIDOS_DRIFT_FAIL_ON_WARNINGS", raising=False)
    assert res_env.exit_code == 1
    env_payload = orjson.loads(res_env.stdout)
    assert env_payload["is_clean"] is False and env_payload["schema_errors"]

    # P2 #11: spec discover without --path detects .spec/ and specs/
    dot_repo = tmp_path / "dot_spec_repo"
    (dot_repo / ".git").mkdir(parents=True)
    (dot_repo / ".spec").mkdir(parents=True)
    (dot_repo / ".spec" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-DOT\ntitle: Dot Spec\nstatus: active\n---\n= Dot\n",
        encoding="utf-8",
    )
    (dot_repo / ".spec" / "eidos.yaml").write_text("workspace:\n  exclude:\n    - ignored/**\n", encoding="utf-8")
    monkeypatch.chdir(dot_repo)
    res_disc = runner.invoke(app, ["spec", "discover", "--json"])
    assert res_disc.exit_code == 0, res_disc.output
    assert orjson.loads(res_disc.stdout)["eidos_initialized"] is True

    specs_repo = tmp_path / "specs_dir_repo"
    (specs_repo / ".git").mkdir(parents=True)
    (specs_repo / "specs").mkdir(parents=True)
    (specs_repo / "specs" / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-SPECS\ntitle: Specs Dir\nstatus: active\n---\n= Specs\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(specs_repo)
    res_disc2 = runner.invoke(app, ["spec", "discover", "--json"])
    assert res_disc2.exit_code == 0, res_disc2.output
    assert orjson.loads(res_disc2.stdout)["eidos_initialized"] is True

    # P2 #12: monorepo validate --json symlink error uses single 'sub/eidos' key (no double prefix)
    mono = tmp_path / "mono_val"
    init_repository(mono, title="Root Mono")
    (mono / "sub").mkdir()
    os.symlink(outside / "eidos", mono / "sub" / "eidos")
    monkeypatch.chdir(mono)
    # Bypass discover_nested_subproject_roots symlink skip via monkeypatch to verify key formatting directly
    monkeypatch.setattr(
        "eidos.cli.spec_commands.discover_workspace_eidos_dirs",
        lambda _cwd: [mono / "eidos", mono / "sub" / "eidos"],
    )
    res_mono = runner.invoke(app, ["validate", "--json"])
    assert res_mono.exit_code == 1
    mono_payload = orjson.loads(res_mono.stdout)
    assert "sub/eidos" in mono_payload["schema_errors"]
    assert "sub/sub/eidos" not in mono_payload["schema_errors"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink & permissions CLI tests")
def test_scope5_cli_robustness_limits_globs_and_markup_escaping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify doctor/plugin Rich escaping, glob normalization, delta show non-list mutations, --limit min=1, and memory OSError JSON."""
    # P1 #7 & P2 #10: normalize_cli_repo_paths symlinked absolute glob & cross-dir brace glob
    real_repo = tmp_path / "real_glob_repo"
    (real_repo / "src").mkdir(parents=True)
    link_repo = tmp_path / "link_glob_repo"
    os.symlink(real_repo, link_repo)
    assert normalize_cli_repo_paths([f"{link_repo}/src/*.py"], real_repo) == ["src/*.py"]
    assert normalize_cli_repo_paths([f"{link_repo}/*.py"], real_repo) == ["*.py"]

    mono_root = tmp_path / "mono_brace"
    auth_sub = mono_root / "services" / "auth"
    (auth_sub / "src").mkdir(parents=True)
    monkeypatch.chdir(mono_root)
    assert normalize_cli_repo_paths(["services/auth/{src/a.py,tests/b.py}"], auth_sub) == ["{src/a.py,tests/b.py}"]
    assert normalize_cli_repo_paths(["services/auth/src/{a.py,b.py}"], auth_sub) == ["src/{a.py,b.py}"]
    assert normalize_cli_repo_paths(["../outside/*.py"], auth_sub, allow_cwd_glob_fallback=True)[0].endswith("/*.py")

    # reject_symlinked_cli_eidos_dir on symlink loop exits 1 cleanly
    loop_eidos = tmp_path / "loop_cli_eidos"
    os.symlink(loop_eidos, loop_eidos)
    assert runner.invoke(app, ["index", "status", "-p", str(loop_eidos), "--json"]).exit_code == 1

    # P1 #6: doctor escapes Rich markup tokens in invalid eidos.yaml
    doc_repo = tmp_path / "doc_repo"
    init_repository(doc_repo, title="Doc Repo")
    (doc_repo / "eidos" / "eidos.yaml").write_text('"[/red]": true\n', encoding="utf-8")
    res_doc = runner.invoke(app, ["doctor", "--path", str(doc_repo / "eidos")])
    assert res_doc.exit_code == 1
    assert res_doc.exception is None or isinstance(res_doc.exception, SystemExit)

    # P2 #13: delta show handles non-list mutations cleanly
    (doc_repo / "eidos" / "deltas").mkdir(exist_ok=True)
    (doc_repo / "eidos" / "deltas" / "dlt-2026-009.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-009\ntitle: Bad Mut\nstatus: proposed\nmutations: 123\n---\n= M\n",
        encoding="utf-8",
    )
    res_show = runner.invoke(app, ["delta", "show", "DLT-2026-009", "-p", str(doc_repo / "eidos"), "--json"])
    assert res_show.exit_code == 0, res_show.output
    assert orjson.loads(res_show.stdout)["mutations"] == []

    # P2 #14: negative --limit rejected by Click/Typer (exit code 2)
    assert (
        runner.invoke(app, ["index", "search", "portal", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code == 2
    )
    assert (
        runner.invoke(app, ["index", "find-symbol", "x", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code == 2
    )
    assert runner.invoke(app, ["memory", "search", "x", "--limit", "-5", "-p", str(doc_repo / "eidos")]).exit_code == 2

    # P2 #15: memory write commands catch OSError and emit JSON error
    clean_repo = tmp_path / "mem_err_repo"
    init_repository(clean_repo, title="Mem Err Repo")
    for fn_name, cli_args in (
        ("add_memory", ["memory", "add", "--title", "Note", "-p", str(clean_repo / "eidos"), "--json"]),
        ("update_memory", ["memory", "update", "MEM-1", "--title", "N2", "-p", str(clean_repo / "eidos"), "--json"]),
        ("verify_memory", ["memory", "verify", "MEM-1", "-p", str(clean_repo / "eidos"), "--json"]),
        ("archive_memory", ["memory", "archive", "MEM-1", "-p", str(clean_repo / "eidos"), "--json"]),
        (
            "promote_memory",
            [
                "memory",
                "promote",
                "MEM-1",
                "--to",
                "policy",
                "--spec-id",
                "POL-1",
                "-p",
                str(clean_repo / "eidos"),
                "--json",
            ],
        ),
    ):
        with monkeypatch.context() as mp:
            mp.setattr(
                f"eidos.cli.memory_commands.{fn_name}",
                lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("read-only fs")),
            )
            res_mem = runner.invoke(app, cli_args)
            assert res_mem.exit_code == 1
            assert "read-only fs" in orjson.loads(res_mem.stdout)["error"]

    # P2 #16: plugin version & info escape Rich markup tokens
    plug_proj = tmp_path / "plug_markup"
    (plug_proj / ".agents" / "skills" / "eidos").mkdir(parents=True)
    (plug_proj / ".agents" / "skills" / "eidos" / "SKILL.md").write_text(
        '---\nname: "eidos[/bold green]"\ndescription: Valid test skill description.\nmetadata:\n  version: "[/bold red]boom"\n---\n# Skill\n',
        encoding="utf-8",
    )
    res_pv = runner.invoke(app, ["plugin", "version", "-p", str(plug_proj)])
    assert res_pv.exit_code == 0, res_pv.output
    custom_plug = tmp_path / "custom_plug"
    (custom_plug / "skills" / "eidos").mkdir(parents=True)
    (custom_plug / "VERSION").write_text("1.0.0\n", encoding="utf-8")
    (custom_plug / "skills" / "eidos" / "SKILL.md").write_text(
        '---\nname: "eidos[/bold green]"\ndescription: Valid test skill description.\nmetadata:\n  version: "1.0.0"\n---\n# Skill\n',
        encoding="utf-8",
    )
    res_pi = runner.invoke(app, ["plugin", "info", str(custom_plug)])
    assert res_pi.exit_code == 0, res_pi.output


def test_scope5_portal_mermaid_sanitization_and_directives() -> None:
    """Verify Mermaid click smuggling defenses (hex colors, backslash-quote, bare callback, HTML entities) and %% neutralization."""
    # P1 #5: all 4 click bypasses stripped
    s1 = _sanitize_mermaid_block('flowchart LR\n  A --> B\n  style A fill:#000; click A "javascript:alert(1)"')
    assert "click" not in s1.lower() and "style A fill:#000" in s1

    s2 = _sanitize_mermaid_block("flowchart LR\n  classDef x fill:#334155; click A call evil()")
    assert "click" not in s2.lower() and "classDef x fill:#334155" in s2

    s3 = _sanitize_mermaid_block('flowchart LR\n  A["foo\\"]; click A "javascript:alert(1)"')
    assert "click" not in s3.lower()

    s4 = _sanitize_mermaid_block('flowchart LR\n  A --> B\n  click A evilCallback "Click me"')
    assert "click" not in s4.lower()

    s5 = _sanitize_mermaid_block('flowchart LR\n  A --> B\n  click A "jav&#x61;script:alert(1)"')
    assert "click" not in s5.lower()

    # Legitimate https click URL is preserved
    s_safe = _sanitize_mermaid_block('flowchart LR\n  A --> B\n  click A "https://example.com" "Docs"')
    assert 'click A "https://example.com"' in s_safe

    # P2 #17: iterative %% collapse in state transitions, HTML labels, and post-humanize flow diagrams
    state_mmd = _generate_screen_state_mermaid(
        "SCR-1",
        ["a", "b"],
        [{"from_state": "a", "to_state": "b", "action": "%%%{init: {theme: dark}}%%"}],
    )
    assert "%%" not in state_mmd

    assert "%%" not in _escape_mermaid_html_text("Title %%%{init: {theme: dark}}%%")

    flow_mmd = _extract_or_generate_flow_mermaid(
        "FLW-1",
        "single_client",
        [],
        "[mermaid]\n----\nflowchart LR\n  SCR-1 --> SCR-2\n----\n",
        screens_by_id={"SCR-1": "Home %%{init: {theme: base}}%%", "SCR-2": "Done"},
    )
    assert "%%{" not in flow_mmd
