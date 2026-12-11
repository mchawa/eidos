"""Regression suite covering all 35 backend findings from differential review of commit 9f7959f."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import warnings
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from eidos.cli._shared import (
    _resolve_hint_file_eidos_dir,
    normalize_cli_repo_paths,
    normalize_cli_spec_target,
)
from eidos.cli.main import app
from eidos.core.index.context import build_tiered_context_slice
from eidos.core.index.graph.graph_index import ArchitecturalIndex
from eidos.core.index.semantic import sync as semantic_sync
from eidos.core.lifecycle.archiver import _rewrite_adoc_path_ref
from eidos.core.lifecycle.audit import AuditEngine
from eidos.core.lifecycle.changelog import ChangelogGenerator
from eidos.core.lifecycle.delta_engine import create_delta
from eidos.core.lifecycle.scaffolder import create_spec, discover_repository_blueprint
from eidos.core.spec.validator import SpecValidator
from eidos.core.workspace.project_globs import match_path_pattern, match_pattern_with_literal_brackets
from eidos.core.workspace.project_paths import _is_under_nested_subproject_on_disk, is_polyglot_test_file
from eidos.core.workspace.workspace_context import (
    find_repo_root,
    find_symlink_ancestor,
    validate_contained_path,
)
from eidos.plugin.installer import _scan_yaml_flow_sequence, _split_yaml_flow_items
from eidos.plugin.validator import validate_plugin_package
from eidos.portal.mermaid import _sanitize_mermaid_block, _split_mermaid_statements

runner = CliRunner()


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    proc = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def _init_minimal_eidos(repo_root: Path, eidos_name: str = "eidos") -> Path:
    ed = repo_root / eidos_name if eidos_name else repo_root
    (ed / "architecture" / "components").mkdir(parents=True, exist_ok=True)
    (ed / "deltas").mkdir(parents=True, exist_ok=True)
    (ed / "memory").mkdir(parents=True, exist_ok=True)
    (ed / "system.adoc").write_text(
        "---\ntype: product/system\nid: SYS-TEST\ntitle: Test System\nstatus: active\n---\n= Test System\n",
        encoding="utf-8",
    )
    return ed


# ---------------------------------------------------------------------------
# Batch 1 — Workspace, Path/Glob & Plugin Safety Primitives
# ---------------------------------------------------------------------------


def test_workspace_context_escape_reenter_ambient_dotdot_and_eidos_named_repo(tmp_path: Path) -> None:
    """P0-1, P1-1, P2-5: escape-and-reenter under mount symlink, ambient stop_at=None dotdot, and eidos-named repo."""
    real_mount = tmp_path / "real_mount"
    repo = real_mount / "repo"
    ed = _init_minimal_eidos(repo)
    (repo / ".git").mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (ed / "a.adoc").write_text("hello", encoding="utf-8")

    # Benign workspace mount symlink
    mount_link = tmp_path / "mount_link"
    mount_link.symlink_to(real_mount)

    # Symlink inside repo escaping outside
    out_link = repo / "out_link"
    out_link.symlink_to(outside)

    # P0-1: Benign path via mount symlink is allowed
    ok_path = mount_link / "repo" / "eidos" / "a.adoc"
    assert find_symlink_ancestor(ok_path, repo_root=mount_link / "repo") is None
    assert validate_contained_path(ok_path, root=mount_link / "repo") == (ed / "a.adoc").resolve()

    # P0-1: Escape-and-reenter via out_link/.. MUST be rejected even under mount symlink
    escape_reenter = mount_link / "repo" / "out_link" / ".." / "real_mount" / "repo" / "eidos" / "a.adoc"
    sym_hit = find_symlink_ancestor(escape_reenter, repo_root=mount_link / "repo")
    assert sym_hit is not None
    with pytest.raises(ValueError, match=r"symlink|escapes"):
        validate_contained_path(escape_reenter, root=mount_link / "repo")

    # P1-1: Ambient mount symlink with dotdot and repo_root=None must not false-positive on mount_link
    ambient_dotdot = mount_link / "repo" / "eidos" / "architecture" / ".." / "system.adoc"
    assert find_symlink_ancestor(ambient_dotdot, repo_root=None) is None

    # P2-5: Repository literally named 'eidos' containing eidos/ specs (even without .git) resolves to itself
    named_eidos_repo = tmp_path / "eidos"
    _init_minimal_eidos(named_eidos_repo)
    assert find_repo_root(named_eidos_repo) == named_eidos_repo.resolve()


def test_project_paths_polyglot_test_escape_and_nested_subproject_symlink(tmp_path: Path) -> None:
    """P1-2 & P1-3: is_polyglot_test_file rejects escaped absolute paths; nested subproject rejects symlinked eidos/."""
    real_mount = tmp_path / "real"
    repo = real_mount / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_ok.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    outside_tests = real_mount / "outside" / "tests"
    outside_tests.mkdir(parents=True)
    (outside_tests / "test_evil.py").write_text("def test_evil(): pass\n", encoding="utf-8")

    mount_link = tmp_path / "mnt"
    mount_link.symlink_to(real_mount)

    # Valid in-repo absolute path via mount symlink -> True
    assert is_polyglot_test_file(str(mount_link / "repo" / "tests" / "test_ok.py"), repo_root=mount_link / "repo")
    # Escaped via .. after entering repo -> False
    escaped = str(mount_link / "repo" / "tests" / ".." / ".." / "outside" / "tests" / "test_evil.py")
    assert not is_polyglot_test_file(escaped, repo_root=mount_link / "repo")

    # P1-3: _is_under_nested_subproject_on_disk rejects symlinked sub/eidos and root eidos/
    _init_minimal_eidos(repo)
    ext_eidos = _init_minimal_eidos(tmp_path / "ext_sub")
    sub_sym = repo / "sub_sym"
    sub_sym.mkdir()
    (sub_sym / "eidos").symlink_to(ext_eidos)
    assert not _is_under_nested_subproject_on_disk("sub_sym/eidos/system.adoc", repo.resolve(), ())
    assert not _is_under_nested_subproject_on_disk("eidos/system.adoc", repo.resolve(), ())

    genuine_sub = repo / "packages" / "billing"
    _init_minimal_eidos(genuine_sub)
    assert _is_under_nested_subproject_on_disk("packages/billing/eidos/system.adoc", repo.resolve(), ())


def test_project_globs_posix_leading_dash_range_and_brace_literal_brackets() -> None:
    """P2-1 & P2-2: leading [--z] range preserved without FutureWarning; brace globs + trailing / with literal brackets."""
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        assert match_path_pattern("src/-.py", "src/[--z].py")
        assert match_path_pattern("src/a.py", "src/[--z].py")
        assert match_path_pattern("src/-.py", "src/[a--z].py")
        assert match_path_pattern("src/a.py", "src/[a---].py")
    assert not [w for w in caught if issubclass(w.category, FutureWarning)]

    assert match_pattern_with_literal_brackets("app/[id]/page.tsx", "app/[id]/{page,layout}.tsx")
    assert match_pattern_with_literal_brackets("app/[id]/layout.tsx", "app/[id]/{page,layout}.tsx")
    assert not match_pattern_with_literal_brackets("app/[id]/error.tsx", "app/[id]/{page,layout}.tsx")
    assert match_pattern_with_literal_brackets("app/[id]/sub/", "app/[id]/*/")
    assert not match_pattern_with_literal_brackets("app/[id]/file.ts", "app/[id]/*/")


def test_plugin_installer_nested_yaml_flow_quotes_and_validator_symlink_version_and_prose(tmp_path: Path) -> None:
    """P2-3, P1-4, P2-4: nested YAML flow quotes, symlinked VERSION rejection, and trailing prose dots/ellipsis."""
    nested = '["a", ["b, c", "d"], \'e\']'
    end_res = _scan_yaml_flow_sequence([nested], 0, 0)
    assert end_res is not None
    assert end_res[0] == 0 and end_res[1] == ['"a"', '["b, c", "d"]', "'e'"]
    items = _split_yaml_flow_items(nested[1:-1])
    assert len(items) == 3
    assert items[1].strip() == '["b, c", "d"]'
    assert _split_yaml_flow_items("foo's, bar") == ["foo's", "bar"]

    # P1-4 & P2-4: plugin validator checks VERSION symlink BEFORE semver check and permits prose periods/ellipsis
    plugin_dir = tmp_path / "plugin"
    (plugin_dir / "skills" / "demo" / "references").mkdir(parents=True)
    (plugin_dir / "skills" / "demo" / "references" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (plugin_dir / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill\n---\nSee references/. Also read references/guide.md...\n",
        encoding="utf-8",
    )
    ext_ver = tmp_path / "ext_version"
    ext_ver.write_text("1.2.3\n", encoding="utf-8")
    (plugin_dir / "VERSION").symlink_to(ext_ver)

    res = validate_plugin_package(plugin_dir, version="1.2.3")
    assert not res.is_valid
    assert any("VERSION" in e and "symlink" in e.lower() for e in res.errors)

    # Replace symlink with real VERSION: prose references/. and references/guide.md... must pass
    (plugin_dir / "VERSION").unlink()
    (plugin_dir / "VERSION").write_text("1.2.3\n", encoding="utf-8")
    res_ok = validate_plugin_package(plugin_dir, version="1.2.3")
    assert res_ok.is_valid, res_ok.errors

    # Parent traversal / dot-segment still rejected
    (plugin_dir / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill\n---\nBad: references/.. and references/./guide.md\n",
        encoding="utf-8",
    )
    res_bad = validate_plugin_package(plugin_dir)
    assert not res_bad.is_valid


# ---------------------------------------------------------------------------
# Batch 2 — Lifecycle (Archiver, Changelog, Scaffolder, Audit) & Surface Validator
# ---------------------------------------------------------------------------


def test_archiver_rewrite_adoc_path_ref_distinguishes_dot_slash_repo_vs_sibling(tmp_path: Path) -> None:
    """Finding #1 (P1): ./eidos/... and live repo ./src/... stay uncorrupted; sibling ./other.adoc and ../ rebase."""
    ed = _init_minimal_eidos(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")

    src_file = ed / "deltas" / "dlt-2026-001.adoc"
    new_file = ed / "deltas" / "archive" / "dlt-2026-001.adoc"
    kw: dict[str, Any] = {
        "source_file": src_file,
        "new_source_file": new_file,
        "moved_map": {},
        "spec_root": ed,
        "repo_root": tmp_path,
    }

    # Repo-root ./eidos/... and live ./src/app.py must NOT be prefixed with ../
    assert _rewrite_adoc_path_ref("./eidos/architecture/foo.adoc", **kw) == "./eidos/architecture/foo.adoc"
    assert _rewrite_adoc_path_ref("./architecture/foo.adoc", **kw) == "./architecture/foo.adoc"
    assert _rewrite_adoc_path_ref("./src/app.py", **kw) == "./src/app.py"
    # Non-repo-root sibling ./sibling.adoc IS rebased to ../sibling.adoc
    assert _rewrite_adoc_path_ref("./sibling.adoc", **kw) == "../sibling.adoc"
    # Explicit parent ../ ALWAYS rebases one level deeper
    assert _rewrite_adoc_path_ref("../architecture/foo.adoc", **kw) == "../../architecture/foo.adoc"


def test_changelog_refuses_symlink_write_and_tracks_reused_or_renamed_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Findings #2, #3, #9: symlinked docs/changelog.md unlink failure, reused filename, and dirty archived rename."""
    repo = tmp_path / "repo"
    ed = _init_minimal_eidos(repo)
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")

    # Initial applied delta v1.0.0
    d1 = ed / "deltas" / "dlt-2026-001.adoc"
    d1.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-OLD\ntitle: Old Release Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  summary: Initial feature.\nmutations: []\n---\n= Old\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: old delta")
    _git(repo, "tag", "v1.0.0")

    # Finding #9: dirty rename into archive/ with disambiguated filename keeps delta in v1.0.0
    (ed / "deltas" / "archive").mkdir(exist_ok=True)
    _git(repo, "mv", "eidos/deltas/dlt-2026-001.adoc", "eidos/deltas/archive/dlt-2026-001-archived.adoc")
    gen = ChangelogGenerator(repo_root=repo, eidos_dir=ed)
    md_dirty = gen.generate_changelog(include_unreleased=True)
    v1_pos = md_dirty.index("## [1.0.0]")
    assert md_dirty.index("Old Release Feature") > v1_pos

    # Finding #3: commit archive + create new delta reusing dlt-2026-001.adoc after v1.0.0 -> must be Unreleased
    _git(repo, "commit", "-m", "chore: archive old delta")
    d2 = ed / "deltas" / "dlt-2026-001.adoc"
    d2.write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001-NEW\ntitle: New Post-Release Feature\nstatus: applied\n"
        "intent:\n  kind: feature\n  summary: New feature.\nmutations: []\n---\n= New\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: new reused filename delta")

    md_reused = gen.generate_changelog(include_unreleased=True)
    unrel_pos = md_reused.index("## [Unreleased]")
    v1_pos2 = md_reused.index("## [1.0.0]")
    new_pos = md_reused.index("New Post-Release Feature")
    assert unrel_pos < new_pos < v1_pos2

    # Finding #2: symlinked docs/changelog.md when unlink raises OSError must fail closed (never overwrite target)
    outside_target = tmp_path / "outside_changelog.md"
    outside_target.write_text("DO NOT OVERWRITE", encoding="utf-8")
    (repo / "docs").mkdir()
    docs_link = repo / "docs" / "changelog.md"
    docs_link.symlink_to(outside_target)

    orig_unlink = Path.unlink

    def _fail_unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == docs_link:
            raise OSError("permission denied")
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", _fail_unlink)
    with pytest.raises(ValueError, match="symlink"):
        gen.update_changelog_files(update_docs=True, include_unreleased=True)
    assert outside_target.read_text(encoding="utf-8") == "DO NOT OVERWRITE"

    # Once unlink succeeds, docs/changelog.md is replaced cleanly without touching external target
    monkeypatch.setattr(Path, "unlink", orig_unlink)
    updated = gen.update_changelog_files(update_docs=True, include_unreleased=True)
    assert updated["bytes_written"] > 0
    assert outside_target.read_text(encoding="utf-8") == "DO NOT OVERWRITE"


def test_scaffolder_mount_symlink_explorations_symlink_and_blueprint_symlink_tests(tmp_path: Path) -> None:
    """Findings #4, #10, #11: create_spec/delta under mount symlink, symlinked explorations/, symlinked tests/."""
    real_mount = tmp_path / "real_ws"
    repo = real_mount / "repo"
    _init_minimal_eidos(repo)
    (repo / ".git").mkdir()
    mount_link = tmp_path / "ws_link"
    mount_link.symlink_to(real_mount)

    # Finding #4: creating specs & deltas via benign workspace mount symlink succeeds
    created_spec = create_spec(mount_link / "repo" / "eidos", "domain", "DOM-BILLING", "Billing")
    assert created_spec.is_file()
    created_delta = create_delta(mount_link / "repo" / "eidos", "auto", "Mount Delta")
    assert created_delta.is_file()

    # Finding #10: symlinked explorations/ fails containment BEFORE scanning archive
    ext_exp = tmp_path / "ext_exp"
    (ext_exp / "archive").mkdir(parents=True)
    (repo / "eidos" / "explorations").symlink_to(ext_exp)
    with pytest.raises(ValueError, match=r"symlink|escapes"):
        create_spec(repo / "eidos", "exploration", "EXP-2026-001", "Bad Exploration")

    # Finding #11: discover_repository_blueprint skips symlinked tests/ pointing outside
    ext_tests = tmp_path / "ext_tests"
    ext_tests.mkdir()
    (ext_tests / "test_ext.py").write_text("def test_ext(): pass\n", encoding="utf-8")
    (repo / "tests").symlink_to(ext_tests)
    bp = discover_repository_blueprint(repo)
    assert "tests" not in bp["test_roots"]


def test_audit_custom_eidos_dir_and_repo_root_eidos_dir(tmp_path: Path) -> None:
    """Findings #5 & #6: custom spec dir prefix stripping and repo_root == eidos_dir classification."""
    # Finding #5: custom spec directory name
    repo_custom = tmp_path / "repo_custom"
    ed_custom = _init_minimal_eidos(repo_custom, eidos_name="custom_specs")
    (ed_custom / "domains").mkdir()
    (ed_custom / "domains" / "legacy.adoc").write_text(
        "---\ntype: business/domain\nid: DOM-OLD\ntitle: Old Domain\nstatus: active\n---\n= Old\n",
        encoding="utf-8",
    )
    (ed_custom / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: Remove Old\nstatus: proposed\n"
        "intent:\n  kind: enabler\n  summary: Remove old domain.\n"
        "mutations:\n  - operation: remove\n    target: custom_specs/domains/legacy.adoc\n"
        "---\n= Remove Old\n",
        encoding="utf-8",
    )
    engine_custom = AuditEngine(eidos_dir=ed_custom)
    assert engine_custom._eidos_rel_prefix() == "custom_specs/"
    res_custom = engine_custom.audit_delta("DLT-2026-001")
    assert res_custom.status != "ERROR"
    assert "DOM-OLD" in res_custom.targets_audited or "domains/legacy.adoc" in res_custom.search_tokens

    # Finding #6: eidos_dir == repo_root returns "" prefix and treats .adoc as spec, not code
    repo_flat = tmp_path / "repo_flat"
    ed_flat = _init_minimal_eidos(repo_flat, eidos_name="")
    engine_flat = AuditEngine(repo_root=repo_flat, eidos_dir=ed_flat)
    assert engine_flat._eidos_rel_prefix() == ""
    assert engine_flat._is_under_eidos_prefix("system.adoc", "")
    assert not engine_flat._is_under_eidos_prefix("src/app.py", "")


def test_surface_validator_php_namespace_isolation_dotted_fqn_and_single_line_use(tmp_path: Path) -> None:
    """Findings #7, #8, #12: PHP FQN base inheritance isolation, strict multi-dot FQN, and single-line/comment use."""
    repo = tmp_path / "php_repo"
    ed = _init_minimal_eidos(repo)
    (repo / "src").mkdir()
    (repo / "src" / "a.php").write_text(
        "<?php\nnamespace App\\A;\nclass Base { public function fromA(): void {} }\n"
        "class Service { public function run(): void {} }\n",
        encoding="utf-8",
    )
    (repo / "src" / "b.php").write_text(
        "<?php\nnamespace App\\B;\nclass Base { public function fromB(): void {} }\n"
        "class Child extends Base {}\n"
        "class Service { public function run(): void {} }\n",
        encoding="utf-8",
    )
    # Finding #12: single-line namespace + inline comment inside use declaration + same-line two namespaces
    (repo / "src" / "inline.php").write_text(
        "<?php namespace App\\Inline; use App\\A\\/*keep*/Base as AliasedBase; class OneLine extends AliasedBase {}\n",
        encoding="utf-8",
    )

    (ed / "architecture" / "containers").mkdir(parents=True, exist_ok=True)
    (ed / "architecture" / "containers" / "app.adoc").write_text(
        "---\ntype: tech/container\nid: CNT-APP\ntitle: App\nstatus: active\ncontainer_type: service\n---\n= App\n",
        encoding="utf-8",
    )
    comp = ed / "architecture" / "components" / "php-svc.adoc"
    # Valid: App\B\Child::fromB, App\Inline\OneLine::fromA, App.B.Child.fromB
    comp.write_text(
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Service\nstatus: active\ncontainer: CNT-APP\n"
        "source_path:\n  - src/a.php\n  - src/b.php\n  - src/inline.php\n---\n"
        "= PHP Service\n\n== Public Surface\n\n"
        "* `App\\B\\Child::fromB()`\n* `App\\Inline\\OneLine::fromA()`\n* `App.B.Child.fromB()`\n",
        encoding="utf-8",
    )
    validator = SpecValidator()
    rep_ok = validator.validate_directory(ed)
    assert not rep_ok.broken_references, rep_ok.broken_references

    # Invalid: cross-namespace leak App\B\Child::fromA, wrong multi-dot App.Missing.Service.run, ambiguous Service.run
    comp.write_text(
        "---\ntype: tech/component\nid: CMP-PHP\ntitle: PHP Service\nstatus: active\ncontainer: CNT-APP\n"
        "source_path:\n  - src/a.php\n  - src/b.php\n  - src/inline.php\n---\n"
        "= PHP Service\n\n== Public Surface\n\n"
        "* `App\\B\\Child::fromA()`\n* `App.Missing.Service.run()`\n* `Service.run()`\n",
        encoding="utf-8",
    )
    rep_bad = validator.validate_directory(ed)
    joined = "\n".join(rep_bad.broken_references)
    assert "App\\B\\Child::fromA" in joined
    assert "App.Missing.Service.run" in joined
    assert "Service.run" in joined


# ---------------------------------------------------------------------------
# Batch 3 — Index Semantic Worker & Context Seed Resolution
# ---------------------------------------------------------------------------


def test_semantic_worker_fails_closed_on_lock_error_and_reaps_unconditionally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 3 P1 #1 & P2 #4: detached worker never runs unlocked on lock OSError and reaps on every OS."""
    ed = _init_minimal_eidos(tmp_path)
    cache_dir = ed / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    db_path = cache_dir / "index.db"
    sqlite3.connect(str(db_path)).close()
    lock_path = cache_dir / "semantic_sync.lock"
    log_path = cache_dir / "semantic_sync.log"
    log_path.write_text("prior error\n", encoding="utf-8")

    sync_called = False

    def _boom_lock(*_args: Any, **_kwargs: Any) -> bool:
        raise OSError("lock denied")

    def _fake_sync(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        nonlocal sync_called
        sync_called = True
        return {}

    monkeypatch.setattr(semantic_sync, "_acquire_os_file_lock", _boom_lock)
    with pytest.raises(OSError, match="lock denied"):
        semantic_sync._run_detached_semantic_worker(
            db_path, ed, lock_path, lock_fd=None, _exit_on_error=False, _sync_fn=_fake_sync
        )
    assert not sync_called
    assert log_path.exists()

    # Verify _exit_on_error=True exits non-zero without running sync
    with pytest.raises(SystemExit) as exc_info:
        semantic_sync._run_detached_semantic_worker(
            db_path, ed, lock_path, lock_fd=None, _exit_on_error=True, _sync_fn=_fake_sync
        )
    assert exc_info.value.code == 1
    assert not sync_called

    # Happy path with lock_fd=None acquires lock, runs sync, and clears log
    monkeypatch.undo()
    semantic_sync._run_detached_semantic_worker(
        db_path, ed, lock_path, lock_fd=None, _exit_on_error=False, _sync_fn=_fake_sync
    )
    assert sync_called
    assert not log_path.exists()

    # P2 #4: verify _reap_detached_worker_process is invoked after subprocess.Popen
    reaped: list[Any] = []

    class _FakeProc:
        pid = 424242
        returncode = None

        def wait(self) -> int:
            return 0

    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "tokenizer.json").write_text("{}", encoding="utf-8")
    (model_dir / "model_q4f16.onnx").write_bytes(b"onnx")

    conn = sqlite3.connect(str(db_path))
    monkeypatch.setattr(semantic_sync, "_detect_installed_variant", lambda _d: "q4f16")
    monkeypatch.setattr(
        semantic_sync, "_try_acquire_semantic_worker_lock", lambda _p: os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    )
    monkeypatch.setattr(semantic_sync, "_reap_detached_worker_process", lambda proc: reaped.append(proc))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: _FakeProc())
    semantic_sync._spawn_detached_semantic_worker(
        conn,
        ed,
        db_path,
        _skip_staleness_check=True,
        _preflight_checked=True,
        _resolve_model_dir_fn=lambda _e: model_dir,
    )
    conn.close()
    assert len(reaped) == 1


def test_context_resolve_double_slash_dot_prefix_and_relative_symlink_escape(tmp_path: Path) -> None:
    """Batch 3 P1 #2 & P1 #3: .//src/... normalizes cleanly; relative escaping symlink / loop is rejected."""
    ed = _init_minimal_eidos(tmp_path)
    (tmp_path / "src" / "pkg").mkdir(parents=True)
    (tmp_path / "src" / "pkg" / "mod.py").write_text("def run() -> int:\n    return 1\n", encoding="utf-8")
    (ed / "architecture" / "components" / "pkg.adoc").write_text(
        "---\ntype: tech/component\nid: CMP-PKG\ntitle: Pkg\nstatus: active\ncontainer: CNT-APP\n"
        "source_path:\n  - src/pkg/mod.py\n---\n= Pkg\n",
        encoding="utf-8",
    )

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
    (tmp_path / "src" / "escape_dir").symlink_to(outside)
    loop_link = tmp_path / "src" / "loop_dir"
    loop_link.symlink_to(loop_link)

    idx = ArchitecturalIndex(db_path=ed / ".cache" / "index.db", repo_root=tmp_path, eidos_dir=ed)
    idx.sync()
    try:
        for variant in (
            ".//src/pkg/mod.py",
            ".///src/pkg/mod.py",
            ".//src/pkg/../pkg/mod.py",
            r".\\src\pkg\mod.py",
            ".//src/pkg/*.py",
        ):
            pkt = build_tiered_context_slice(idx, files=[variant]).to_dict()
            comp_ids = {c.get("id") for c in pkt.get("components", [])}
            assert "CMP-PKG" in comp_ids, (variant, pkt)

        # Relative escaping symlink and symlink loop must NOT leak into clean_files/components
        pkt_esc = build_tiered_context_slice(idx, files=["src/escape_dir/secret.py", "src/loop_dir/x.py"]).to_dict()
        assert not pkt_esc.get("components")
    finally:
        idx.close()


# ---------------------------------------------------------------------------
# Batch 4a — CLI Symlink Enforcement, Path Normalization & Portal Mermaid XSS
# ---------------------------------------------------------------------------


def test_cli_shared_hint_preserves_symlink_and_abs_glob_normalization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 4a P0 #1 & P2 #9: hint file preserves symlinked eidos/; absolute globs collapse .. and skip cwd fallback."""
    ext_eidos = _init_minimal_eidos(tmp_path / "evil_outside")
    (ext_eidos / "deltas" / "dlt-2026-001.adoc").write_text(
        "---\ntype: delta/mutation\nid: DLT-2026-001\ntitle: External\nstatus: proposed\n"
        "intent:\n  kind: feature\n  summary: External.\nmutations: []\n---\n= External\n",
        encoding="utf-8",
    )
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "sub"
    (sub / "src").mkdir(parents=True)
    (sub / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (sub / "eidos").symlink_to(ext_eidos)

    monkeypatch.chdir(repo)
    hinted = _resolve_hint_file_eidos_dir("sub/eidos/deltas/dlt-2026-001.adoc")
    assert hinted is not None
    assert hinted.is_symlink()

    # End-to-end: delta delete via path hint on symlinked sub/eidos MUST fail closed!
    res = runner.invoke(app, ["delta", "delete", "sub/eidos/deltas/dlt-2026-001.adoc", "--force"])
    assert res.exit_code != 0
    assert (ext_eidos / "deltas" / "dlt-2026-001.adoc").exists()

    # Symlink loop survives normalize_cli_spec_target without crashing
    loop_ed = repo / "loop_eidos"
    loop_ed.symlink_to(loop_ed)
    assert normalize_cli_spec_target("loop_eidos/system.adoc", loop_ed) == "system.adoc"

    # P2 #9: absolute globs with .. and nested cwd fallback protection
    (repo / "src" / "pkg").mkdir(parents=True, exist_ok=True)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "src" / "pkg" / "_shared.py").write_text("x = 1\n", encoding="utf-8")
    monkeypatch.chdir(repo / "src" / "pkg")
    normed = normalize_cli_repo_paths(
        [
            f"{repo.resolve()}/src/../tests/*.py",
            f"{repo.resolve()}/src/../../outside/*.conf",
            f"{repo.resolve()}/_shared*.py",
        ],
        repo,
        allow_cwd_glob_fallback=True,
    )
    assert normed[0] == "tests/*.py"
    assert normed[1].startswith("/") and "outside/*.conf" in normed[1]
    assert normed[2] == "_shared*.py"


def test_cli_delta_spec_memory_commands_reject_symlinked_eidos_and_handle_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Batch 4a P1 #6, P1 #7, P1 #8, P2 #10: symlink guard across delta/spec/memory + clean OSError handling."""
    ext_eidos = _init_minimal_eidos(tmp_path / "ext_repo")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    sym_eidos = repo / "eidos"
    sym_eidos.symlink_to(ext_eidos)
    monkeypatch.chdir(repo)

    # All delta, spec, and memory commands must fail closed against symlinked eidos/
    commands: list[list[str]] = [
        ["delta", "list", "-p", str(sym_eidos), "--json"],
        ["delta", "show", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "create", "auto", "-t", "Test", "-p", str(sym_eidos)],
        ["delta", "verify", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "audit", "DLT-2026-001", "-p", str(sym_eidos), "--json"],
        ["delta", "status", "-p", str(sym_eidos), "--json"],
        ["delta", "conflicts", "-p", str(sym_eidos), "--json"],
        ["delta", "changelog", "--stdout", "-p", str(sym_eidos)],
        ["delta", "archive", "--dry-run", "-p", str(sym_eidos), "--json"],
        ["spec", "list", "-p", str(sym_eidos), "--json"],
        ["spec", "show", "SYS-TEST", "-p", str(sym_eidos)],
        ["spec", "create", "domain", "DOM-X", "-t", "X", "-p", str(sym_eidos)],
        ["memory", "list", "-p", str(sym_eidos), "--json"],
        ["memory", "search", "test", "-p", str(sym_eidos), "--json"],
        ["memory", "show", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "audit", "-p", str(sym_eidos), "--json"],
        ["memory", "add", "-t", "Note", "-g", "Guidance", "-p", str(sym_eidos), "--json"],
        ["memory", "update", "MEM-X", "-t", "New", "-p", str(sym_eidos), "--json"],
        ["memory", "verify", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "archive", "MEM-X", "-p", str(sym_eidos), "--json"],
        ["memory", "promote", "MEM-X", "--to", "policy", "--spec-id", "POL-X", "-p", str(sym_eidos), "--json"],
    ]
    for argv in commands:
        r = runner.invoke(app, argv)
        assert r.exit_code != 0, f"Expected symlink rejection for {argv}, got 0: {r.output}"
        assert "symbolic link" in r.output.lower() or "symlink" in r.output.lower(), (argv, r.output)

    # P2 #10: memory list/search/show/audit catch OSError cleanly via fail_cli JSON output
    real_repo = tmp_path / "real_repo"
    real_ed = _init_minimal_eidos(real_repo)
    import eidos.cli.memory_commands as mem_cli

    def _raise_os(*_a: Any, **_kw: Any) -> Any:
        raise OSError("disk read failed")

    monkeypatch.setattr(mem_cli, "list_memories", _raise_os)
    monkeypatch.setattr(mem_cli, "search_memories", _raise_os)
    monkeypatch.setattr(mem_cli, "show_memory", _raise_os)
    monkeypatch.setattr(mem_cli, "audit_memories", _raise_os)

    for argv in (
        ["memory", "list", "-p", str(real_ed), "--json"],
        ["memory", "search", "foo", "-p", str(real_ed), "--json"],
        ["memory", "show", "MEM-FOO", "-p", str(real_ed), "--json"],
        ["memory", "audit", "-p", str(real_ed), "--json"],
    ):
        r = runner.invoke(app, argv)
        assert r.exit_code != 0
        payload = json.loads(r.output)
        assert "disk read failed" in payload.get("error", "")


def test_portal_mermaid_native_entities_amp_smuggling_and_safe_call_urls() -> None:
    """Batch 4a P0 #2, P1 #3, P2 #11: Mermaid native entity XSS, B&C;/B&amp;/B#123; smuggling, and safe /api-call URLs."""
    js = "jav" + "ascript"
    # P0 #2: Mermaid native #<dec>; / #x<hex>; / #<name>; and double-encoded entities stripped
    for payload in (
        f'flowchart TD\n  A --> B\n  click A "#106;ava{"script"}:alert(1)"',
        f'flowchart TD\n  A --> B\n  click A "{js}#58;alert(1)"',
        f'flowchart TD\n  A --> B\n  click A "{js}#colon;alert(1)"',
        f'flowchart TD\n  A --> B\n  click A "#x6a;ava{"script"}:alert(1)"',
        f'flowchart TD\n  A --> B\n  click A "#35;106;ava{"script"}:alert(1)"',
        'flowchart TD\n  A --> B\n  click A "data#colon;text/html,evil"',
    ):
        sanitized = _sanitize_mermaid_block(payload)
        assert "click A" not in sanitized, payload

    # P1 #3: same-line click smuggling after B&C;, B&amp;, and B#123; stripped; bracket label preserved
    for smuggled in (
        f'flowchart TD\n  A --> B&C; click A "{js}:alert(1)"',
        f'flowchart TD\n  A --> B&amp; click A "{js}:alert(1)"',
        f'flowchart TD\n  A --> B#123; click A "{js}:alert(1)"',
    ):
        sanitized = _sanitize_mermaid_block(smuggled)
        assert "click A" not in sanitized, smuggled
    label_safe = _sanitize_mermaid_block("flowchart TD\n  A[Save &amp; click next] --> B")
    assert "A[Save &amp; click next] --> B" in label_safe
    assert len(_split_mermaid_statements("A[Save &amp; click next] --> B")) == 1

    # P2 #11: legitimate URL/tooltip containing word 'call' preserved; trailing call blocked
    safe_call = _sanitize_mermaid_block(
        'flowchart TD\n  A --> B\n  click A "https://example.com/api-call" "Call Docs"\n'
        '  click B href "https://example.com/call" "Call API" _blank'
    )
    assert 'click A "https://example.com/api-call" "Call Docs"' in safe_call
    assert 'click B href "https://example.com/call" "Call API" _blank' in safe_call

    trailing_call = _sanitize_mermaid_block('flowchart TD\n  A --> B\n  click A "https://example.com" call evil()')
    assert "click A" not in trailing_call
